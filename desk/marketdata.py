"""Where each input of the market snapshot comes from, and how old it is.

  candles   previous sessions' 5-minute bars from REST (fetched once at start) + today's
            5-minute bars resampled from the feed's 1-minute bars (desk.bars)
  chain     the full REST option chain, refreshed in the background (ChainCache), with
            the feed's newer bid/ask/ltp and OI laid over the strikes it streams
  health    the DATA section: age of every input and a status per packet section

Nothing here touches the network on the event loop: the caller refreshes the cache and
re-seeds bars from worker threads.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, time as dtime, timedelta
from typing import Callable

import pandas as pd

from desk.bars import BarBuilder, resample
from desk.clock import naive_ist
from desk.store import MarketState
from desk.paper import valid_quote

# Seconds after which an input counts as stale (overridable in settings feed.stale_after_s).
STALE_AFTER_S = {"spot": 10, "futures": 10, "vix": 30, "option_oi": 180, "chain_rest": 360,
                 "constituents": 300, "bars": 120}

# The cash session opens at 09:15. The feed streams pre-open values before that (the index
# from about 09:08) and a desk started early builds 1-minute bars from them.
SESSION_OPEN = dtime(9, 15)


def stale_limits(cfg: dict) -> dict[str, float]:
    return {**STALE_AFTER_S, **(cfg.get("feed", {}).get("stale_after_s") or {})}


class ChainCache:
    """Latest REST option chain and when it was fetched. `refresh` blocks (call it in a thread)."""

    def __init__(self, fetch: Callable[[], pd.DataFrame], clock: Callable[[], float] = time.time):
        self._fetch, self._clock = fetch, clock
        self._lock = threading.Lock()
        self.chain: pd.DataFrame | None = None
        self.fetched_at: float | None = None

    def refresh(self) -> pd.DataFrame:
        chain = self._fetch()
        with self._lock:
            self.chain, self.fetched_at = chain, self._clock()
        return chain

    def get(self) -> tuple[pd.DataFrame | None, float]:
        """(chain copy, age in seconds); (None, inf) before the first fetch."""
        with self._lock:
            if self.chain is None:
                return None, float("inf")
            return self.chain.copy(), self._clock() - self.fetched_at


def overlay_live(chain: pd.DataFrame, state: MarketState, oi_max_age_s: float = STALE_AFTER_S["option_oi"]) -> pd.DataFrame:
    """Lay the newest feed bid/ask/ltp over the REST chain, so local IV uses the latest prices,
    and the feed's OI where it is fresher than the chain's. Adds `oi_src` (WS or REST)."""
    chain = chain.copy()
    # Float columns, so a feed value never meets an integer column from REST (pandas 3 refuses it).
    cols = [c for c in ("bid", "ask", "ltp", "oi") if c in chain]
    chain[cols] = chain[cols].astype(float)
    chain["oi_src"] = "REST"
    for i, key in chain["instrument_key"].items():
        t = state.get(key) or {}
        for col in ("bid", "ask", "ltp"):
            age = state.price_age_s(key) if col == "ltp" else state.quote_age_s(key)
            if t.get(col) is not None and age <= STALE_AFTER_S["spot"]:
                chain.at[i, col] = t[col]
        if t.get("oi") is not None and state.oi_age_s(key) <= oi_max_age_s:
            chain.at[i, "oi"] = t["oi"]
            chain.at[i, "oi_src"] = "WS"
    return chain


class QuoteBook:
    """Bid/ask for marking and exits. While the feed is live, its quotes; when it is down,
    REST quotes for the open legs (`refresh`, from a worker thread) while they are fresh;
    otherwise (0, 0), an unavailable quote that execution must never fill."""

    def __init__(self, state: MarketState, feed_live: Callable[[], bool], rest_max_age_s: float = 30.0,
                 clock: Callable[[], float] = time.time):
        self.state, self.feed_live, self.rest_max_age_s, self._clock = state, feed_live, rest_max_age_s, clock
        self._rest: dict[str, tuple[float, float, float]] = {}      # key -> (bid, ask, fetched at)
        self._lock = threading.Lock()

    def _feed(self, key: str) -> tuple[float, float]:
        t = self.state.get(key) or {}
        return float(t.get("bid") or 0.0), float(t.get("ask") or 0.0)

    def __call__(self, key: str) -> tuple[float, float]:
        if not self.feed_live() or self.state.quote_age_s(key) > self.rest_max_age_s:
            with self._lock:
                r = self._rest.get(key)
            if r and valid_quote(r[0], r[1]) and self._clock() - r[2] <= self.rest_max_age_s:
                return r[0], r[1]
            return 0.0, 0.0
        return self._feed(key)

    def source(self) -> str:
        """FEED, REST (feed down, REST quotes fresh for every key fetched) or STALE."""
        if self.feed_live():
            return "FEED"
        with self._lock:
            fresh = self._rest and all(self._clock() - r[2] <= self.rest_max_age_s for r in self._rest.values())
        return "REST" if fresh else "STALE"

    def refresh(self, fetch: Callable[[list[str]], dict], keys: list[str]) -> int:
        """Fetch REST quotes for `keys` (blocking). Returns how many came back two-sided."""
        if not keys:
            with self._lock:
                self._rest.clear()
            return 0
        got = fetch(sorted(keys))
        now, n = self._clock(), 0
        with self._lock:
            self._rest = {k: v for k, v in self._rest.items() if k in keys}
            for k, q in got.items():
                if q.get("bid") is not None and q.get("ask") is not None and valid_quote(float(q['bid']), float(q['ask'])):
                    self._rest[k] = (float(q["bid"]), float(q["ask"]), now)
                    n += 1
        return n


def intraday_5m(previous_5m: pd.DataFrame, bars: BarBuilder, key: str, now: datetime) -> pd.DataFrame:
    """Previous sessions' 5-minute candles + today's, resampled from the 1-minute bars of the
    session only. Bars before 09:15 are dropped: on 30 Oct the desk started at 09:12, its first
    bar was the pre-open 09:12, and the opening range covered about 09:10-09:25 (complete at
    09:25) instead of 09:15-09:30; VWAP and the 5-minute indicators took in the same minutes."""
    minutes = bars.frame(key, day=now.date())
    if not minutes.empty:
        minutes = minutes[pd.to_datetime(minutes["ts"]).dt.time >= SESSION_OPEN]
    today = resample(minutes, 5)
    prev = previous_5m.copy()
    if not prev.empty:
        prev["ts"] = naive_ist(prev["ts"])
        prev = prev[prev["ts"].dt.date < now.date()]
    out = pd.concat([f for f in (prev, today) if not f.empty] or [today], ignore_index=True)
    return out.sort_values("ts").reset_index(drop=True)


def _age(x: float) -> float | None:
    return None if x == float("inf") else round(x, 1)


def data_health(state: MarketState, bars: BarBuilder, chain_age_s: float, now: datetime,
                spot_key: str, vix_key: str, fut_key: str, option_keys: list[str],
                stock_keys: list[str], limits: dict[str, float]) -> dict:
    """The DATA section: ages in seconds and a status per packet section (OK or STALE).
    A stale input is shown as stale, never as 'unchanged'."""
    ages = {
        "SPOT_AGE_S": state.price_age_s(spot_key),
        "FUT_AGE_S": state.price_age_s(fut_key),
        "VIX_AGE_S": state.price_age_s(vix_key),
        "CHAIN_REST_AGE_S": chain_age_s,
        "OPTION_OI_AGE_S": max((state.oi_age_s(k) for k in option_keys), default=float("inf")),
        "STOCKS_MAX_AGE_S": max((state.price_age_s(k) for k in stock_keys), default=float("inf")),
    }
    last_bar = bars.last_minute(spot_key)
    bars_age = (now - last_bar).total_seconds() if last_bar else float("inf")
    stale = {
        "PX": ages["SPOT_AGE_S"] > limits["spot"] or ages["FUT_AGE_S"] > limits["futures"] or bars_age > limits["bars"],
        "OC": ages["CHAIN_REST_AGE_S"] > limits["chain_rest"] or ages["OPTION_OI_AGE_S"] > limits["option_oi"],
        "VOL": ages["VIX_AGE_S"] > limits["vix"],
        "BR": ages["STOCKS_MAX_AGE_S"] > limits["constituents"],
    }
    return {**{k: _age(v) for k, v in ages.items()}, "BARS_AGE_S": _age(bars_age),
            "STATUS": {k: "STALE" if v else "OK" for k, v in stale.items()}}


def seed_today(client, bars: BarBuilder, keys: list[str]) -> dict[str, int]:
    """Fill minutes the feed missed with REST 1-minute candles (blocking; run in a thread)."""
    out = {}
    for key in keys:
        try:
            out[key] = bars.seed(key, client.intraday_candles(key, "minutes", 1))
        except Exception:  # the next reconcile tries again
            out[key] = -1
    return out


def add_today(client, key: str, unit: str, interval: int, hist: pd.DataFrame) -> pd.DataFrame:
    """`hist` plus today's candles so far (the historical endpoint stops at yesterday; before
    the open there is no intraday bar, which is not an error)."""
    try:
        today = client.intraday_candles(key, unit, interval)
    except Exception:
        return hist
    if today.empty:
        return hist
    return pd.concat([hist, today]).drop_duplicates("ts", keep="last").sort_values("ts").reset_index(drop=True)


def candles(client, key: str, unit: str, interval: int, now: datetime, lookback_days: int,
            include_today: bool = True) -> pd.DataFrame:
    """Candles from `lookback_days` ago up to yesterday, plus today's so far unless
    include_today is False (blocking; the desk calls it from a worker thread)."""
    hist = client.historical_candles(key, unit, interval, (now - timedelta(days=1)).date(),
                                     (now - timedelta(days=lookback_days)).date())
    return add_today(client, key, unit, interval, hist) if include_today else hist


def previous_5m(client, key: str, now: datetime, days: int = 7) -> pd.DataFrame:
    """Completed sessions' 5-minute candles (blocking; once at start)."""
    return candles(client, key, "minutes", 5, now, days, include_today=False)
