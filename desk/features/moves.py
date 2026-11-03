"""The normal 15-minute move of spot, in points, measured from what the market did.

Spreading a year's implied volatility over market minutes overstated it on all nine replay days (1.15 to
2.79 times the real move at 11:00): about a third of the year's variance is overnight, and implied usually
sits above realised. Implied volatility still prices options; it does not say how far spot moves in 15 minutes.

The figure blends the last sessions' move with today's so far (geometric mean), from 5-minute candles.
Tested without look-ahead on 115 days (data/replay_harness/v2/moments/normal_move.py): a stop one figure away
was touched within 15 minutes 25% of the time, against about 32% in theory for a correct figure with no trend.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

LOOKBACK_SESSIONS = 10
# Calendar days of 5-minute candles to fetch for that many sessions, with room for holidays.
LOOKBACK_CAL_DAYS = 20
# A real 15-minute change against 5-minute changes scaled up: the median of 125 days, since changes
# over a few minutes partly reverse.
SCALE_5M = 0.96
# Today's own reading is used once it has this many 5-minute changes; before that, the sessions before it.
MIN_TODAY_CHANGES = 4


def _scaled_up(closes: pd.Series) -> float | None:
    """The 15-minute move that a session's 5-minute changes imply."""
    changes = np.diff(np.asarray(closes, dtype=float))
    return float(math.sqrt(3 * np.mean(changes ** 2))) * SCALE_5M if len(changes) else None


def prior_move(spot_5m: pd.DataFrame | None) -> float | None:
    """The move over the last completed sessions (candles with ts and close), or None without any."""
    if spot_5m is None or spot_5m.empty:
        return None
    days = pd.to_datetime(spot_5m["ts"]).dt.date
    moves = [m for _, g in spot_5m.groupby(days, sort=True) if (m := _scaled_up(g["close"])) is not None]
    return float(np.mean(moves[-LOOKBACK_SESSIONS:])) if moves else None


def normal_move(prior: float | None, closes_today: pd.Series) -> float | None:
    """The figure now: `prior` blended with today's so far, or whichever exists."""
    today = _scaled_up(closes_today) if len(closes_today) > MIN_TODAY_CHANGES else None
    if prior and today:
        return math.sqrt(prior * today)
    return prior or today or None
