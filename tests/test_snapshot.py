from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from desk.features.options import year_fraction
from desk.regime import load_regime_config
from desk.snapshot import Inputs, build
from tests.test_strategies import SPOT, synthetic_chain

NOW = datetime(2026, 10, 28, 11, 0)


def intraday(days, drift, base, with_oi=False):
    frames = []
    for i, d in enumerate(days):
        ts = pd.date_range(f"{d} 09:15", periods=75, freq="5min")
        close = base + drift * np.arange(75) + i * 100
        if d == NOW.date().isoformat():
            ts, close = ts[ts <= f"{d} 11:00"], close[: (ts <= f"{d} 11:00").sum()]
        df = pd.DataFrame({"ts": ts, "open": close - 1, "high": close + 3, "low": close - 3,
                           "close": close, "volume": 1000.0})
        if with_oi:
            df["oi"] = 1e7 + i * 2e5 + np.arange(len(df)) * 1e3
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


@pytest.fixture
def inputs(monkeypatch):
    # This spot path is a straight line, so its measured move is about a point and no card built on it
    # would mean anything: these tests take the implied-volatility fallback. The measure itself is tested
    # in tests/test_moves.py, and its wiring below.
    monkeypatch.setattr("desk.snapshot.normal_move", lambda prior, closes: None)
    days = ["2026-10-26", "2026-10-27", "2026-10-28"]
    rng = np.random.default_rng(0)
    daily_close = 25000 * np.exp(np.cumsum(rng.normal(0, 0.008, 300)))
    spot_daily = pd.DataFrame({"ts": pd.date_range("2025-08-01", periods=300, freq="B"),
                               "open": daily_close, "high": daily_close * 1.004, "low": daily_close * 0.996,
                               "close": daily_close, "volume": 0.0})
    vix = pd.DataFrame({"ts": spot_daily["ts"], "close": np.linspace(11, 16, 300)})
    # Priced to the snapshot's own time to expiry and rate, so the locally solved IV is 13%.
    t = year_fraction(NOW, datetime(2026, 11, 3, 15, 30))
    chain = synthetic_chain(t=t, r=load_regime_config()["pricing"]["risk_free_rate"])
    chain["prev_oi"] = chain["oi"] * 0.9
    stocks = pd.DataFrame({"symbol": ["A", "B", "C", "D"], "ltp": [101, 102, 99, 100.5],
                           "prev_close": [100] * 4, "vwap": [100.5, 101, 99.5, 100], "weight": [12, 9, 8, 6]})
    return Inputs(now=NOW, spot_5m=intraday(days, 0.8, SPOT - 40), fut_5m=intraday(days, 0.8, SPOT + 40, True),
                  spot_daily=spot_daily, vix_daily=vix, vix_now=14.0, chain=chain,
                  expiry=datetime(2026, 11, 3), fut_expiry=datetime(2026, 11, 24), stocks=stocks,
                  weights_source="CONFIG", events=[{"name": "RBI policy", "time": "14:00"}])


def test_build_produces_consistent_packet(inputs):
    b = build(inputs, load_regime_config())
    m = b.market
    assert m["PX"]["SPOT"] == b.spot == b.snapshot.spot
    assert m["PX"]["FUT_BUILDUP"] == "LONG_BUILDUP"           # price and OI both rising
    assert m["PX"]["OR_BREAK"] == "ABOVE"
    assert m["OC"]["CALL_WALLS"] and m["OC"]["PUT_WALLS"]
    assert 0 < m["VOL"]["IV_PCTL_1Y"] <= 100 and m["VOL"]["IV_PCTL_SOURCE"] == "INDIA_VIX"
    assert m["EV"]["EVENT_BEFORE_CLOSE"] and b.regime.event_risk
    assert m["BR"]["ADVANCES"] == 3 and set(m["BR"]["CONTRIBUTIONS"]) == {"A", "B", "C", "D"}
    assert b.strike_step == 50 and 0 < b.t_years < 7 / 365
    assert b.atm_iv == pytest.approx(0.13, abs=0.002) and b.forecast_vol > 0
    assert b.forward == pytest.approx(SPOT, abs=1) and m["OC"]["IV_SOURCE"] == "LOCAL_BLACK76"
    assert m["REGIME"]["TREND"] in {"UP", "STRONG_UP"}


def test_event_after_now_only(inputs):
    inputs.events = [{"name": "Morning data", "time": "09:00"}]
    assert not build(inputs, load_regime_config()).regime.event_risk


def test_weighted_breadth_reaches_classifier_and_packet(inputs):
    # Three of four stocks rise, but the falling stock is 70% of live market cap.
    inputs.stocks['weight'] = [10, 10, 70, 10]
    built = build(inputs, load_regime_config())
    assert built.market['BR']['ADVANCES'] == 3
    assert built.market['BR']['PCT_ADVANCING'] == pytest.approx(30)
    assert built.market['BR_SUMMARY']['PCT_ADVANCING'] == pytest.approx(30)
    assert built.snapshot.pct_advancing == pytest.approx(30)
    assert built.regime.evidence['trend_votes']['BR.PCT_ADVANCING'] == -1


def test_group_breadth_and_data_section(inputs):
    inputs.groups = {"BANKS": ["A", "B"]}
    inputs.health = {"STATUS": {"PX": "OK", "OC": "STALE", "VOL": "OK", "BR": "OK"}}
    m = build(inputs, load_regime_config()).market
    banks, rest = m["BR"]["BANKS"], m["BR"]["REST"]
    assert banks["WEIGHT_PCT"] + rest["WEIGHT_PCT"] == pytest.approx(100)
    assert banks["PCT_ADVANCING"] == 100 and rest["PCT_ADVANCING"] == pytest.approx(6 / 14 * 100)
    assert banks["CONTRIBUTION_PTS"] + rest["CONTRIBUTION_PTS"] == pytest.approx(m["BR"]["WEIGHTED_CONTRIBUTION_PTS"])
    assert m["DATA"]["STATUS"]["OC"] == "STALE"


def test_opening_range_flagged_until_fifteen_minutes(inputs):
    assert build(inputs, load_regime_config()).market["PX"]["OR_COMPLETE"] is True
    early = datetime(2026, 10, 28, 9, 25)
    inputs.now = early
    for name in ("spot_5m", "fut_5m"):
        df = getattr(inputs, name)
        setattr(inputs, name, df[pd.to_datetime(df["ts"]) <= early])
    assert build(inputs, load_regime_config()).market["PX"]["OR_COMPLETE"] is False


def test_the_normal_move_reaches_the_cards_pricing_context(inputs, monkeypatch, tmp_path):
    from desk.card import NOISE_MIN, move_pts
    from desk.features.moves import normal_move, prior_move
    from desk.snapshot import _before_today, _today
    from tests.test_runner import make_desk, picking_trader

    monkeypatch.undo()                                                # the real measure, for once
    built = build(inputs, load_regime_config())
    expected = normal_move(prior_move(_before_today(inputs.spot_5m, NOW)), _today(inputs.spot_5m, NOW)["close"])
    assert built.move_15 == pytest.approx(expected)
    ctx = make_desk(inputs, picking_trader())[0].context(built, inputs, 65)
    assert ctx.move_15 == built.move_15 and move_pts(ctx, NOISE_MIN) == pytest.approx(built.move_15)


def test_a_baseline_computed_once_gives_the_same_snapshot(inputs):
    # The live desk computes the session's fixed numbers once at startup and passes them in.
    import dataclasses

    from desk.agents.validator import flatten
    from desk.features.baseline import daily_baseline
    from desk.snapshot import _before_today

    cfg = load_regime_config()
    base = daily_baseline(inputs.spot_daily, inputs.vix_daily, _before_today(inputs.fut_5m, inputs.now))
    assert flatten(build(inputs, cfg).market) == flatten(build(dataclasses.replace(inputs, baseline=base), cfg).market)


def test_brief_and_desk_share_the_session_numbers(inputs):
    from desk.brief.features import sessions_of, spot_section
    from desk.features.baseline import daily_baseline

    base = daily_baseline(inputs.spot_daily, inputs.vix_daily)
    last = spot_section(inputs.spot_daily, inputs.spot_5m, sessions_of(inputs.spot_daily, 2))
    market = build(inputs, load_regime_config()).market
    assert last["LAST"]["RV_20D"] == market["VOL"]["RV_20D"] == base.rv20 * 100
    assert last["NEXT_SESSION_CPR"]["PIVOT"] == market["PX"]["CPR_PIVOT"] == base.cpr["pivot"]


def test_vwap_is_shifted_by_the_session_basis_not_the_live_one():
    from desk.snapshot import _session_basis
    ts = pd.date_range("2026-10-29 09:15", periods=4, freq="5min")
    spot = pd.DataFrame({"ts": ts, "close": [100.0, 101.0, 102.0, 103.0]})
    fut = pd.DataFrame({"ts": ts, "close": [180.0, 181.0, 182.0, 183.0], "volume": [10, 10, 10, 10]})
    assert _session_basis(fut, spot, live=95.0) == pytest.approx(80.0)        # a noisy last trade does not move it
    assert _session_basis(fut.iloc[:0], spot, live=95.0) == 95.0
