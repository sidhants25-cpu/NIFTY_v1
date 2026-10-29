from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from desk.bars import BarBuilder
from desk.history import SnapshotLog, history_sections, intraday_rv_pct

IST = ZoneInfo("Asia/Kolkata")
T0 = datetime(2026, 10, 28, 9, 30)


def market(i, wall=23000.0):
    return {"PX": {"SPOT": 22700.0 + i, "VWAP": 22690.0, "ADX_15M": 12.0, "FUT_OI_CHG_PCT": 1.0},
            "OC": {"PCR_OI": 1.0 + i / 100, "ATM_IV": 15.0, "EXPECTED_MOVE": 200.0, "MAX_PAIN": 22700.0,
                   "CALL_WALLS": {"CALL_WALL_1": wall}, "PUT_WALLS": {"PUT_WALL_1": 22500.0}},
            "VOL": {"VIX": 14.0, "SKEW_25D": 2.0},
            "BR": {"PCT_ADVANCING": 50.0 + i, "PCT_ABOVE_VWAP": 60.0, "WEIGHTED_CONTRIBUTION_PTS": 5.0,
                   "BANKS": {"CONTRIBUTION_PTS": 3.0}, "REST": {"CONTRIBUTION_PTS": 2.0}}}


def filled_log(path=None, minutes=40):
    log = SnapshotLog(path)
    for i in range(minutes):
        log.append(T0 + timedelta(minutes=i), market(i, wall=23000.0 if i < 20 else 23100.0))
    return log


def test_log_ids_series_changes_and_moves(tmp_path):
    log = filled_log(tmp_path / "s.jsonl")
    assert log.latest["id"] == "S1009"
    s = log.series(["PX.SPOT", "BR.BANKS.CONTRIBUTION_PTS"], T0 + timedelta(minutes=39), step_min=5, n=4)
    assert s["T"] == ["09:54", "09:59", "10:04", "10:09"]
    assert s["SPOT"] == [22724.0, 22729.0, 22734.0, 22739.0] and s["BANKS_CONTRIBUTION_PTS"] == [3.0] * 4
    ch = log.changes("S0930", "S0931")
    assert ch["PX.SPOT"] == [22700.0, 22701.0] and "OC.MAX_PAIN" not in ch
    assert log.moves(["OC.CALL_WALLS.CALL_WALL_1"]) == [["09:50", "CALL_WALL_1", 23000.0, 23100.0]]


def test_log_survives_a_restart(tmp_path):
    filled_log(tmp_path / "s.jsonl", minutes=5)
    again = SnapshotLog(tmp_path / "s.jsonl")
    assert [r["id"] for r in again.items] == ["S0930", "S0931", "S0932", "S0933", "S0934"]
    assert again.value_at("PX.SPOT", T0 + timedelta(minutes=2, seconds=30)) == 22702.0


def test_series_start_where_the_log_starts():
    log = filled_log(minutes=3)
    assert log.series(["PX.SPOT"], T0 + timedelta(minutes=2), step_min=5, n=12)["T"] == ["09:32"]


def test_history_sections_wall_oi_from_bars():
    log = filled_log()
    now = T0 + timedelta(minutes=39)
    bars = BarBuilder()
    for i in range(40):
        ms = int((T0 + timedelta(minutes=i)).replace(tzinfo=IST).timestamp() * 1000)
        bars.apply({"instrument_key": "C23100", "recv_ts": ms, "oi": 1000.0 + 10 * i})
        bars.apply({"instrument_key": "FUT", "recv_ts": ms, "oi": 2000.0 + 20 * i, "ltp": 1.0})
    chain = pd.DataFrame({"strike": [23100.0, 22500.0], "side": ["CE", "PE"], "instrument_key": ["C23100", None],
                          "prev_oi": [900.0, 500.0]})
    spot = pd.DataFrame({"close": [100.0, 101.0, 100.5, 101.5, 101.0]})
    h = history_sections(log, market(39, wall=23100.0), chain, bars, "FUT", spot, now)
    w = h["HIST_OC"]["WALL_OI"]
    assert w["CALL_WALL_1"]["OI"] == 1390.0 and w["CALL_WALL_1"]["OI_CHG_15M"] == 150.0
    assert w["CALL_WALL_1"]["OI_CHG_30M"] == 300.0 and w["CALL_WALL_1"]["OI_CHG_DAY"] == 490.0  # against the previous session
    assert w["PUT_WALL_1"]["OI"] is None                       # no instrument on the feed: unknown, not zero
    assert h["HIST_OC"]["WALL_MOVES"] == [["09:50", "CALL_WALL_1", 23000.0, 23100.0]]
    assert h["HIST_PX"]["FUT_OI_CHG_15M_PCT"] == pytest.approx((2780 / 2480 - 1) * 100)
    assert h["HIST_VOL"]["RV_INTRADAY_PCT"] > 0 and len(h["HIST_BR"]["T"]) == 8


def test_intraday_rv_needs_a_few_bars():
    assert intraday_rv_pct(pd.DataFrame({"close": [1.0, 2.0]})) is None


def test_a_swap_of_wall_rank_is_not_a_move(tmp_path):
    log = SnapshotLog(tmp_path / "s.jsonl")
    walls = ["OC.CALL_WALLS.CALL_WALL_1", "OC.CALL_WALLS.CALL_WALL_2"]
    for i, (a, b) in enumerate([(23000.0, 22800.0), (22800.0, 23000.0), (22800.0, 23200.0)]):
        log.append(T0 + timedelta(minutes=i), {}, {walls[0]: a, walls[1]: b})
    assert log.moves(walls) == [["09:32", "CALL_WALL_2", 23000.0, 23200.0]]
