"""Assemble the market snapshot for one decision cycle.

Pure function of already-fetched data. Produces:
  - the regime `Snapshot` (inputs to the classifier)
  - the sectioned market packet the agents read (feature ids match the playbook)
  - the strategy `Context` inputs (forecast vol, ATM IV, time to expiry)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any

import numpy as np
import pandas as pd

from desk.features import breadth as br
from desk.features import futures as fu
from desk.features import indicators as ind
from desk.features import options as op
from desk.regime import Regime, Snapshot, classify

EXPIRY_TIME = time(15, 30)
SESSION_END = time(15, 30)


@dataclass
class Inputs:
    now: datetime
    spot_5m: pd.DataFrame          # index 5-min candles, a few sessions incl. today
    fut_5m: pd.DataFrame           # near-month futures 5-min candles (volume, oi), same span
    spot_daily: pd.DataFrame       # >= 1 year of daily index candles (completed sessions)
    vix_daily: pd.DataFrame        # >= 1 year of daily India VIX candles (completed sessions)
    vix_now: float
    chain: pd.DataFrame            # option chain for the trading expiry (UpstoxClient.option_chain)
    expiry: datetime               # trading expiry date (time ignored; 15:30 IST used)
    fut_expiry: datetime
    stocks: pd.DataFrame           # symbol, ltp, prev_close, vwap, weight
    weights_source: str            # e.g. "LIVE_FREE_FLOAT"
    events: list[dict]             # [{"name":..., "time": "HH:MM"}] for today
    groups: dict[str, list[str]] = field(default_factory=dict)   # e.g. {"BANKS": [...]} (config/sectors.yaml)
    health: dict | None = None     # DATA section: input ages and section status (desk.marketdata.data_health)


@dataclass
class Built:
    snapshot: Snapshot
    regime: Regime
    market: dict[str, Any]
    spot: float
    atm_iv: float                  # decimal
    forecast_vol: float            # decimal
    t_years: float
    expected_move: float
    strike_step: float
    is_expiry_day: bool
    chain: pd.DataFrame            # x.chain with locally solved iv/greeks (+ *_vendor columns)
    forward: float                 # put-call-parity forward for the trading expiry
    risk_free_rate: float


def _today(df: pd.DataFrame, now: datetime) -> pd.DataFrame:
    ts = pd.to_datetime(df["ts"])
    return df[ts.dt.date == now.date()]


def _before_today(df: pd.DataFrame, now: datetime) -> pd.DataFrame:
    ts = pd.to_datetime(df["ts"])
    return df[ts.dt.date < now.date()]


def _resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    d = df.set_index(pd.to_datetime(df["ts"]))
    out = d.resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
    return out.reset_index().rename(columns={"index": "ts"})


def _walls(chain: pd.DataFrame, spot: float, window: float) -> tuple[dict, dict, list[float], list[float]]:
    w = op.oi_walls(chain, top=3, spot=spot, window=window)
    calls = {f"CALL_WALL_{i + 1}": k for i, k in enumerate(w["call_walls"])}
    puts = {f"PUT_WALL_{i + 1}": k for i, k in enumerate(w["put_walls"])}
    return calls, puts, w["call_walls"], w["put_walls"]


def build(x: Inputs, regime_cfg: dict) -> Built:
    now = x.now
    spot_today = _today(x.spot_5m, now)
    fut_today = _today(x.fut_5m, now)
    spot = float(spot_today["close"].iloc[-1])
    fut = float(fut_today["close"].iloc[-1])

    # --- price / futures -----------------------------------------------------------
    closes = x.spot_5m["close"]
    ema9, ema21, ema50 = (float(ind.ema(closes, n).iloc[-1]) for n in (9, 21, 50))
    adx15 = float(ind.adx(_resample(x.spot_5m, "15min")).iloc[-1])
    fut_vwap = float(ind.session_vwap(fut_today).iloc[-1])
    vwap = fut_vwap - (fut - spot)            # futures VWAP shifted by the live basis
    or_high, or_low = ind.opening_range(spot_today, minutes=15)
    # Before the first 15 minutes are over the range is still forming (opening reviews from 09:16).
    session_start = pd.Timestamp(spot_today["ts"].iloc[0]).tz_localize(None)
    or_complete = pd.Timestamp(now) - session_start >= pd.Timedelta(minutes=15)

    prev = x.spot_daily.iloc[-1]
    cpr = ind.cpr(float(prev["high"]), float(prev["low"]), float(prev["close"]))
    fut_prev = _before_today(x.fut_5m, now)
    fut_prev_close = float(fut_prev["close"].iloc[-1])
    fut_prev_oi = float(fut_prev["oi"].iloc[-1])
    fut_oi = float(fut_today["oi"].iloc[-1])
    price_chg = (fut / fut_prev_close - 1) * 100
    oi_chg = (fut_oi / fut_prev_oi - 1) * 100 if fut_prev_oi else 0.0
    buildup = fu.classify_buildup(price_chg, oi_chg).value
    fut_days = max((datetime.combine(x.fut_expiry.date(), EXPIRY_TIME) - now).total_seconds() / 86400, 1e-6)
    basis = fu.basis(fut, spot, fut_days)

    # --- options chain: IV and greeks solved locally from the latest prices ------------
    expiry_dt = datetime.combine(x.expiry.date(), EXPIRY_TIME)
    t_years = op.year_fraction(now, expiry_dt)
    rate = regime_cfg["pricing"]["risk_free_rate"]
    ch, forward = op.with_local_greeks(x.chain, spot, t_years, rate)
    strikes = np.sort(ch["strike"].unique())
    step = float(pd.Series(strikes).diff().dropna().mode().iloc[0])
    pcr = op.pcr(ch)
    mp = op.max_pain(ch)
    em = op.straddle_expected_move(ch, spot)
    wall_window = regime_cfg["positioning"]["wall_window_em_mult"] * em["expected_move"]
    calls, puts, call_list, put_list = _walls(ch, spot, wall_window)
    atm = em["atm_strike"]
    atm_rows = ch[ch["strike"] == atm]
    atm_iv_pct = float(atm_rows["iv"].mean())
    atm_iv_vendor = float(atm_rows["iv_vendor"].mean()) if atm_rows["iv_vendor"].notna().any() else None
    skew = op.skew_25d(ch)

    # --- volatility -----------------------------------------------------------------
    vix_hist = x.vix_daily["close"].astype(float)
    vix_prev = float(vix_hist.iloc[-1])
    vix_chg = (x.vix_now / vix_prev - 1) * 100
    window = vix_hist.iloc[-252:]
    iv_pctl = float((window <= x.vix_now).mean() * 100)
    rv20 = float(ind.realized_vol_cc(x.spot_daily["close"], 20).iloc[-1])
    rv10 = float(ind.realized_vol_cc(x.spot_daily["close"], 10).iloc[-1])
    forecast_vol = 0.5 * rv10 + 0.5 * rv20
    vrp = atm_iv_pct - rv20 * 100
    bbw = ind.bollinger_width(closes)
    squeeze = bool(ind.percentile_rank(bbw.dropna(), min(75, len(bbw.dropna()))).iloc[-1] <= 20)

    # --- breadth --------------------------------------------------------------------
    prev_index_close = float(prev["close"])
    b = br.breadth(x.stocks, prev_index_close)
    contrib = br.contributions(x.stocks, prev_index_close).head(5)
    groups = {}
    for name, members in x.groups.items():
        inside = br.group_breadth(x.stocks, prev_index_close, set(members))
        rest = br.group_breadth(x.stocks, prev_index_close, set(x.stocks["symbol"]) - set(members))
        if inside and rest:
            groups[name.upper()], groups["REST"] = inside, rest

    # --- calendar -------------------------------------------------------------------
    is_expiry_day = x.expiry.date() == now.date()
    upcoming = [e for e in x.events if now.time() <= _hhmm(e["time"]) <= SESSION_END]
    event_risk = bool(upcoming)

    snap = Snapshot(
        spot=spot, adx=adx15, ema_fast=ema9, ema_mid=ema21, ema_slow=ema50, vwap=vwap,
        or_high=or_high, or_low=or_low, fut_buildup=buildup, pct_advancing=b["pct_advancing"],
        vix_chg_pct=vix_chg, iv_pctl=iv_pctl, vrp=vrp, max_pain=mp, pcr_oi=pcr["pcr_oi"],
        call_walls=call_list, put_walls=put_list, expected_move=em["expected_move"], strike_step=step,
        event_risk=event_risk,
    )
    regime = classify(snap, regime_cfg)

    market = {
        "SPOT": {"PX.SPOT": spot},
        "PX": {
            "SPOT": spot, "FUT": fut, "VWAP": vwap, "EMA9_5M": ema9, "EMA21_5M": ema21, "EMA50_5M": ema50,
            "ADX_15M": adx15, "OR_HIGH": or_high, "OR_LOW": or_low,
            "OR_BREAK": "ABOVE" if spot > or_high else "BELOW" if spot < or_low else "INSIDE",
            "OR_COMPLETE": or_complete,
            "PREV_HIGH": float(prev["high"]), "PREV_LOW": float(prev["low"]), "PREV_CLOSE": prev_index_close,
            "CPR_PIVOT": cpr["pivot"], "CPR_BC": cpr["bc"], "CPR_TC": cpr["tc"],
            "FUT_PRICE_CHG_PCT": price_chg, "FUT_OI_CHG_PCT": oi_chg, "FUT_BUILDUP": buildup,
            "BASIS_PTS": basis["basis_pts"], "BASIS_ANNUALISED_PCT": basis["basis_annualised_pct"],
        },
        "OC": {
            "EXPIRY": f"{x.expiry:%Y-%m-%d}", "PCR_OI": pcr["pcr_oi"], "PCR_OI_CHANGE": pcr["pcr_oi_change"],
            "MAX_PAIN": mp, "MAX_PAIN_DIST_PCT": (spot - mp) / spot * 100,
            "CALL_WALLS": calls, "PUT_WALLS": puts, "ATM_STRIKE": atm, "ATM_IV": atm_iv_pct,
            "EXPECTED_MOVE": em["expected_move"], "EXPECTED_UPPER": em["upper"], "EXPECTED_LOWER": em["lower"],
            "SKEW_25D": skew, "FORWARD": forward, "IV_SOURCE": "LOCAL_BLACK76",
        },
        "OC_EXPECTED": {"EXPECTED_MOVE": em["expected_move"], "ATM_IV": atm_iv_pct},
        "VOL": {
            "VIX": x.vix_now, "VIX_CHG_PCT": vix_chg, "IV_PCTL_1Y": iv_pctl, "IV_PCTL_SOURCE": "INDIA_VIX",
            "RV_10D": rv10 * 100, "RV_20D": rv20 * 100, "VRP": vrp, "SKEW_25D": skew, "SQUEEZE": squeeze,
        },
        "BR": {**{k.upper(): v for k, v in b.items()}, "WEIGHTS_SOURCE": x.weights_source,
               "WEIGHTS": dict(zip(x.stocks["symbol"], x.stocks["weight"])),
               "CONTRIBUTIONS": {r.symbol: {"chg_pct": r.chg_pct, "contribution_pts": r.contribution_pts}
                                 for r in contrib.itertuples()}, **groups},
        "BR_SUMMARY": {"PCT_ADVANCING": b["pct_advancing"], "PCT_ABOVE_VWAP": b["pct_above_vwap"],
                       "WEIGHTED_CONTRIBUTION_PTS": b["weighted_contribution_pts"]},
        "EV": {"TIME": now.strftime("%H:%M"), "IS_EXPIRY_DAY": is_expiry_day,
               "HOURS_TO_EXPIRY": t_years * 365 * 24, "EVENTS_TODAY": [e["name"] for e in upcoming],
               "EVENT_BEFORE_CLOSE": event_risk},
        "REGIME": {"TREND": regime.trend.value, "VOL": regime.vol.value,
                   "POSITIONING": regime.positioning.value, "EVENT_RISK": regime.event_risk,
                   "TREND_SCORE": regime.trend_score, "TREND_VOTES": regime.evidence["trend_votes"]},
        # Upstox's own numbers, journaled for comparison only; no agent or rule reads them.
        "VENDOR": {"ATM_IV": atm_iv_vendor},
    }
    if x.health is not None:
        market["DATA"] = x.health
    return Built(snap, regime, market, spot, atm_iv_pct / 100, forecast_vol, t_years,
                 em["expected_move"], step, is_expiry_day, ch, forward, rate)


def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))
