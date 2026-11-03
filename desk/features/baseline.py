"""Numbers fixed for the whole session, computed once from completed daily candles: the
previous day's range and CPR, realised vol (and the forecast vol the strategy engine prices
with), VIX's previous close and its one-year window, and the front future's previous close
and OI. The live desk computes them at startup; the morning brief reads the same ones, so
the plan and the desk start from identical numbers."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from desk.features import indicators as ind
from desk.features.moves import prior_move

YEAR = 252


@dataclass(frozen=True)
class DailyBaseline:
    prev_high: float
    prev_low: float
    prev_close: float
    cpr: dict[str, float]
    rv10: float                    # decimal, annualised close-to-close
    rv20: float
    forecast_vol: float            # decimal; blend of rv10 and rv20
    vix_prev: float | None         # None when no VIX history was given
    vix_year: pd.Series            # last YEAR daily VIX closes (empty without VIX history)
    fut_prev_close: float | None   # front future, last bar before today (None if not given)
    fut_prev_oi: float | None
    move_15_prior: float | None = None   # the normal 15-minute move over the last sessions, points


def daily_baseline(spot_daily: pd.DataFrame, vix_daily: pd.DataFrame | None = None,
                   fut_before_today: pd.DataFrame | None = None,
                   spot_5m_before_today: pd.DataFrame | None = None) -> DailyBaseline:
    """spot_daily / vix_daily: completed sessions, oldest first. fut_before_today: the front
    future's intraday candles (with oi) up to the previous session. spot_5m_before_today: spot's
    5-minute candles over the last sessions, for the normal move (desk.features.moves)."""
    prev = spot_daily.iloc[-1]
    closes = spot_daily["close"].astype(float)
    rv10 = float(ind.realized_vol_cc(closes, 10).iloc[-1])
    rv20 = float(ind.realized_vol_cc(closes, 20).iloc[-1])
    vix = vix_daily["close"].astype(float) if vix_daily is not None else pd.Series(dtype=float)
    fut = fut_before_today if fut_before_today is not None and not fut_before_today.empty else None
    return DailyBaseline(
        prev_high=float(prev["high"]), prev_low=float(prev["low"]), prev_close=float(prev["close"]),
        cpr=ind.cpr(float(prev["high"]), float(prev["low"]), float(prev["close"])),
        rv10=rv10, rv20=rv20, forecast_vol=0.5 * rv10 + 0.5 * rv20,
        vix_prev=float(vix.iloc[-1]) if len(vix) else None, vix_year=vix.iloc[-YEAR:],
        fut_prev_close=float(fut["close"].iloc[-1]) if fut is not None else None,
        fut_prev_oi=float(fut["oi"].iloc[-1]) if fut is not None else None,
        move_15_prior=prior_move(spot_5m_before_today),
    )


def pctl_rank(window: pd.Series, value: float) -> float:
    """Percent of the window at or below `value` (0-100)."""
    return float((window <= value).mean() * 100)
