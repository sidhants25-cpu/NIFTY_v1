import json
from datetime import datetime, timedelta

import pytest

import scripts.trader as tr
from desk.board import Board
from tests.test_agents import CANDS, CID, MARKET

NOW = datetime(2026, 10, 28, 10, 0)


@pytest.fixture
def desk_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "DESK_DIR", tmp_path)
    monkeypatch.setattr(tr, "_now", lambda: NOW)
    return tmp_path


def mesh_request(desk_dir, rid="r1"):
    packet = {"HEADER": {"KIND": "DECISION", "TIME": "10:00", "SNAP": "S0959", "TRIGGER": ["HEARTBEAT"],
                         "DATA_HEALTH": "OK"},
              "SINCE_YOU_LOOKED": ["09:58 REGIME.TREND RANGE -> UP"],
              "DESK": {"price": {"stance": "BULL", "c": "MED", "t": "09:55", "changed": True, "view": "Above VWAP"},
                       "COVERAGE": 3},
              "BRIEF": {"t": "09:56", "id": "m12", "text": "Desk leans up."}, "DEVIL": None, "WATCHES": [],
              "REGIME": MARKET["REGIME"], "CANDIDATES": [{**CANDS[0], "fits": "FITS UP"}], "OPEN_POSITIONS": [],
              "TIME": "10:00", "MARKET": {k: v for k, v in MARKET.items() if k != "REGIME"}}
    req = {"request_id": rid, "created": datetime.now().isoformat(),
           "deadline": (datetime.now() + timedelta(minutes=5)).isoformat(), "rejected_previous_reply": None,
           "instructions": "", "packet": packet, "schema": {}}
    (desk_dir / "requests").mkdir(parents=True, exist_ok=True)
    (desk_dir / "requests" / f"{rid}.json").write_text(json.dumps(req))
    return req


def test_parse_inval():
    assert tr.parse_inval("PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 14.2") == [
        {"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"},
        {"feature": "VOL.VIX", "op": ">", "threshold": "14.2"}]
    with pytest.raises(ValueError):
        tr.parse_inval("PX.SPOT below 25400")


def test_pending_shows_the_desk_view(desk_dir, capsys):
    mesh_request(desk_dir)
    assert tr.main(["pending"]) == 0
    out = capsys.readouterr().out
    assert "TRIGGER  HEARTBEAT" in out and "coverage 3 of 4" in out and "Desk leans up." in out
    assert "fits=FITS UP" in out


def test_decide_with_invalidation_conditions(desk_dir, capsys):
    mesh_request(desk_dir)
    args = ["decide", "r1", "--action", "ENTER", "--candidate", CID, "--size", "FULL", "--thesis", "Puts hold.",
            "--invalidation", "Spot under the put wall."]
    assert tr.main(args + ["--inval", "PX.SPOT < 25300"]) == 1                 # not a number in the packet
    assert "REJECTED" in capsys.readouterr().out
    assert tr.main(args + ["--inval", "PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 13.2"]) == 0
    d = json.loads((desk_dir / "decisions" / "r1.json").read_text())
    assert d["inval"][0] == {"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}


def test_orders_are_checked_and_posted(desk_dir, capsys):
    mesh_request(desk_dir)
    assert tr.main(["order", "chain", "--task", "Is the wall at 25350 holding?"]) == 1
    assert tr.main(["order", "chain", "--task", "Is PUT_WALL_1 at 25400.0 still being added to?"]) == 0
    assert tr.main(["order", "vol", "--pause"]) == 0
    assert tr.main(["order", "price", "--challenge", CID]) == 1                 # challenges go to the devil
    assert tr.main(["order", "devil", "--challenge", CID]) == 0
    assert tr.main(["approve", "w1", "w2"]) == 0
    msgs = Board(desk_dir / "desk.db", NOW.date()).messages()
    assert [(m["to"], m["say"]) for m in msgs] == [
        ("chain", "TASK: Is PUT_WALL_1 at 25400.0 still being added to?"), ("vol", "PAUSE"),
        ("devil", f"CHALLENGE: {CID}"), (None, "APPROVE: w1 w2")]
    capsys.readouterr()
    assert tr.main(["show", "board", "--since", "09:00"]) == 0
    assert "m1 10:00 opus->chain ORDER: TASK" in capsys.readouterr().out
    assert tr.main(["show", "thread", "m2"]) == 0
    assert "PAUSE" in capsys.readouterr().out
