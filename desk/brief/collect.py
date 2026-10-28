"""Fetch everything the morning brief needs from Upstox and scanx. No analytics here."""
from __future__ import annotations

import logging
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from urllib.parse import quote

import pandas as pd

from desk.brief import flows
from desk.upstox.client import UpstoxClient, _candles_df
from desk.upstox.instruments import Universe

log = logging.getLogger(__name__)


@dataclass
class BriefInputs:
    now: datetime
    lot_size: int
    spot_daily: pd.DataFrame            # >= 1 year of daily index candles, incl. the latest session
    vix_daily: pd.DataFrame
    spot_5m: pd.DataFrame               # 5-min index candles for the last few sessions
    futures: dict[str, pd.DataFrame]    # trading_symbol -> daily candles (with oi), nearest first
    fut_expiries: dict[str, date]
    chain: pd.DataFrame                 # option chain snapshot, nearest expiry
    expiry: date
    option_daily: pd.DataFrame          # ts, strike, side, close, volume, oi (nearest expiry, near ATM)
    stocks_daily: dict[str, pd.DataFrame]
    shares: dict[str, float]            # free-float shares (NIFTY_FF.xlsx)
    flows_raw: dict[str, dict]          # scanx data per segment
    recent_expiries: dict[date, str] = field(default_factory=dict)   # expired in the window: MONTHLY|WEEKLY
    events: list[dict] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)


def daily(client: UpstoxClient, key: str, now: datetime, lookback_days: int) -> pd.DataFrame:
    """Completed daily candles plus today's (the historical endpoint stops at yesterday)."""
    hist = client.historical_candles(key, "days", 1, (now - timedelta(days=1)).date(),
                                     (now - timedelta(days=lookback_days)).date())
    try:
        today = client.intraday_candles(key, "days", 1)
    except Exception:  # before the open there is no intraday bar
        today = hist.iloc[0:0]
    df = pd.concat([hist, today]) if not today.empty else hist
    df = df.assign(date=pd.to_datetime(df["ts"]).dt.date)
    return df.drop_duplicates("date", keep="last").sort_values("ts").reset_index(drop=True)


def five_min(client: UpstoxClient, key: str, now: datetime, lookback_days: int = 7) -> pd.DataFrame:
    hist = client.historical_candles(key, "minutes", 5, (now - timedelta(days=1)).date(),
                                     (now - timedelta(days=lookback_days)).date())
    try:
        today = client.intraday_candles(key, "minutes", 5)
    except Exception:
        today = hist.iloc[0:0]
    return pd.concat([hist, today]).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def collect(client: UpstoxClient, universe: Universe, shares: dict[str, float], now: datetime,
            days: int = 4, strikes_each_side: int = 10, events: list[dict] | None = None,
            pause_s: float = 0.15) -> BriefInputs:
    gaps: list[str] = []

    def pace():
        _time.sleep(pause_s)  # stay well inside Upstox's per-minute request limit

    spot_daily = daily(client, universe.index_key, now, 400)
    vix_daily = daily(client, universe.vix_key, now, 400)
    spot_5m = five_min(client, universe.index_key, now)

    futures, fut_exp = {}, {}
    for r in universe.futures.itertuples():
        futures[r.trading_symbol] = daily(client, r.instrument_key, now, 30)
        fut_exp[r.trading_symbol] = r.expiry_date
        pace()

    sessions = list(spot_daily["date"].iloc[-(days + 1):])
    recent = expired_in_window(client, universe.index_key, sessions[0], now.date())
    for exp, sym, df in expired_futures(client, universe.index_key, [e for e, k in recent.items() if k == "MONTHLY"]):
        futures[sym] = df
        fut_exp[sym] = exp

    expiry = universe.option_expiries[0]
    chain = client.option_chain(universe.index_key, f"{expiry:%Y-%m-%d}")
    spot = float(spot_daily["close"].iloc[-1])
    near = universe.strikes_near(spot, strikes_each_side)
    near = near[near["expiry_date"] == expiry]
    frames = []
    for r in near.itertuples():
        try:
            df = daily(client, r.instrument_key, now, 15)
        except Exception as exc:
            gaps.append(f"option candles missing for {r.trading_symbol}: {exc}")
            continue
        frames.append(df.assign(strike=float(r.strike_price), side=r.instrument_type))
        pace()
    option_daily = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    stocks = {}
    for r in universe.constituents.itertuples():
        try:
            stocks[r.trading_symbol] = daily(client, r.instrument_key, now, 15)
        except Exception as exc:
            gaps.append(f"daily candles missing for {r.trading_symbol}: {exc}")
        pace()

    try:
        raw = flows.fetch_all(flows.lookback_start(sessions), now.date())
        added = flows.fill_from_nse(raw, sessions[-days:])
        if added:
            log.info("participant OI for %s taken from NSE (not yet on scanx)", added)
    except Exception as exc:
        raw = {}
        gaps.append(f"FII/DII data unavailable: {exc}")

    return BriefInputs(now=now, lot_size=universe.lot_size, spot_daily=spot_daily, vix_daily=vix_daily,
                       spot_5m=spot_5m, futures=futures, fut_expiries=fut_exp, chain=chain, expiry=expiry,
                       option_daily=option_daily, stocks_daily=stocks, shares=shares, flows_raw=raw,
                       recent_expiries=recent, events=events or [], gaps=gaps)


def expired_in_window(client: UpstoxClient, underlying: str, start: date, end: date) -> dict[date, str]:
    """Nifty expiries between start and end (exclusive), tagged MONTHLY when a future expired too."""
    dates = [date.fromisoformat(d) for d in client._get("/v2/expired-instruments/expiries",
                                                        {"instrument_key": underlying})]
    out = {}
    for d in (d for d in dates if start <= d < end):
        futs = client._get("/v2/expired-instruments/future/contract",
                           {"instrument_key": underlying, "expiry_date": d.isoformat()})
        out[d] = "MONTHLY" if futs else "WEEKLY"
    return out


def expired_futures(client: UpstoxClient, underlying: str, expiries: list[date]):
    """Daily candles of futures that expired inside the window, so total OI spans the rollover."""
    for exp in expiries:
        futs = client._get("/v2/expired-instruments/future/contract",
                           {"instrument_key": underlying, "expiry_date": exp.isoformat()})
        for f in futs:
            key = quote(f["instrument_key"], safe="")
            start = exp - timedelta(days=40)
            df = _candles_df(client._get(f"/v2/expired-instruments/historical-candle/{key}/day/{exp}/{start}")["candles"])
            yield exp, f.get("trading_symbol") or f"NIFTY FUT {exp:%d %b %y}".upper(), df.assign(
                date=pd.to_datetime(df["ts"]).dt.date)
