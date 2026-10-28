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
from datetime import datetime, timedelta
from typing import Callable

import pandas as pd

from desk.bars import BarBuilder, resample
from desk.store import MarketState

# Seconds after which an input counts as stale (overridable in settings feed.stale_after_s).
STALE_AFTER_S = {"spot": 10, "futures": 10, "vix": 10, "option_oi": 180, "chain_rest": 360,
                 "constituents": 300, "bars": 120}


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
    chain["oi_src"] = "REST"
    for i, key in chain["instrument_key"].items():
        t = state.get(key) or {}
        for col in ("bid", "ask", "ltp"):
            if t.get(col):
                chain.at[i, col] = t[col]
        if t.get("oi") is not None and state.oi_age_s(key) <= oi_max_age_s:
            chain.at[i, "oi"] = t["oi"]
            chain.at[i, "oi_src"] = "WS"
    return chain


def naive_ist(ts: pd.Series) -> pd.Series:
    """Timestamps as naive IST (REST candles carry +05:30; the feed's bars are naive IST)."""
    ts = pd.to_datetime(ts)
    return ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None) if ts.dt.tz is not None else ts


def intraday_5m(previous_5m: pd.DataFrame, bars: BarBuilder, key: str, now: datetime) -> pd.DataFrame:
    """Previous sessions' 5-minute candles + today's, resampled from the 1-minute bars."""
    today = resample(bars.frame(key, day=now.date()), 5)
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
        "OPTION_OI_AGE_S": min((state.oi_age_s(k) for k in option_keys), default=float("inf")),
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


def previous_5m(client, key: str, now: datetime, days: int = 7) -> pd.DataFrame:
    """Completed sessions' 5-minute candles (blocking; once at start)."""
    return client.historical_candles(key, "minutes", 5, (now - timedelta(days=1)).date(),
                                     (now - timedelta(days=days)).date())
