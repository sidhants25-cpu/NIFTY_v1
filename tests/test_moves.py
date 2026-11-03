import math

import pandas as pd
import pytest

from desk.card import move_pts
from desk.features.baseline import daily_baseline
from desk.features.moves import LOOKBACK_SESSIONS, SCALE_5M, normal_move, prior_move
from desk.strategies import Context


def session(day: str, step: float, bars: int = 75) -> pd.DataFrame:
    """A day of 5-minute closes zig-zagging by `step` points: every change is exactly that size."""
    ts = pd.date_range(f"{day} 09:15", periods=bars, freq="5min")
    return pd.DataFrame({"ts": ts, "close": [25000 + step * (i % 2) for i in range(bars)]})


def moved(step: float) -> float:
    """The 15-minute figure for 5-minute changes of `step` points, worked by hand: three changes
    add up as the square root of three, less the scale for changes that partly reverse."""
    return step * math.sqrt(3) * SCALE_5M


def test_a_session_of_equal_changes_gives_its_scaled_up_move():
    assert prior_move(session("2026-10-28", 10)) == pytest.approx(moved(10))


def test_prior_move_averages_the_last_sessions_only():
    days = pd.bdate_range("2026-10-01", periods=LOOKBACK_SESSIONS + 3).strftime("%Y-%m-%d")
    old = [session(d, 100) for d in days[:3]]               # further back than the look-back: ignored
    recent = [session(d, 10) for d in days[3:]]
    assert prior_move(pd.concat(old + recent)) == pytest.approx(moved(10))


def test_the_overnight_gap_between_sessions_does_not_count():
    a, b = session("2026-10-28", 10), session("2026-10-29", 10)
    b["close"] += 500
    assert prior_move(pd.concat([a, b])) == pytest.approx(moved(10))


def test_no_history_gives_no_prior():
    assert prior_move(None) is None and prior_move(pd.DataFrame({"ts": [], "close": []})) is None


def test_the_figure_blends_the_prior_with_today():
    today = session("2026-10-29", 40)["close"]
    assert normal_move(moved(10), today) == pytest.approx(math.sqrt(moved(10) * moved(40)))


def test_too_early_today_uses_the_prior_alone():
    assert normal_move(30.0, session("2026-10-29", 40, bars=3)["close"]) == 30.0


def test_with_no_prior_today_is_used_and_with_nothing_there_is_no_figure():
    assert normal_move(None, session("2026-10-29", 40)["close"]) == pytest.approx(moved(40))
    assert normal_move(None, session("2026-10-29", 40, bars=2)["close"]) is None


def ctx(**kw):
    return Context(spot=25000.0, t_years=0.02, atm_iv=0.16, lot_size=65, max_loss_per_trade=9000.0, max_lots=1, **kw)


def test_card_distances_use_the_measured_move_and_grow_with_time():
    assert move_pts(ctx(move_15=30.0), 15) == 30.0
    assert move_pts(ctx(move_15=30.0), 60) == pytest.approx(60.0)


def test_with_no_measure_the_card_falls_back_on_implied_volatility():
    assert move_pts(ctx(), 15) == pytest.approx(25000 * 0.16 * math.sqrt(15 / (375 * 252)))


def test_the_baseline_carries_the_prior_move():
    daily = pd.DataFrame({"high": [101.0] * 30, "low": [99.0] * 30, "close": [100.0 + i % 2 for i in range(30)]})
    assert daily_baseline(daily, spot_5m_before_today=session("2026-10-28", 10)).move_15_prior == pytest.approx(moved(10))
    assert daily_baseline(daily).move_15_prior is None
