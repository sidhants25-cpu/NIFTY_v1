import json
from datetime import datetime, timedelta

import pytest

import scripts.trader as tr
from desk.board import Board
from tests.test_agents import CAND, CID, IID, MARKET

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
              "REGIME": MARKET["REGIME"], "OPEN_POSITIONS": [],
              "IDEAS": [{"id": IID, "thesis": "FADE_DOWN", "family": "S4", "direction": "BULL", "status": "ARMED",
                         "since": "09:58", "enterable": True, "matrix": "IN", "by": "strategist",
                         "thread": "m9", "legs": ["SELL PE @OC.PUT_WALLS.PUT_WALL_1 -1"],
                         "trigger": [["PX.SPOT", ">", "PX.VWAP", 25512.35, True]],
                         "invalidation": [["PX.SPOT", "<", "OC.PUT_WALLS.PUT_WALL_1", 25512.35, False]],
                         "target": "none: the family's rule", "why": "Writers defend the wall.",
                         "support": ["chain"], "challenge": ["breadth"], "unanswered": ["m11 breadth"],
                         "cand": {"candidate_id": CID, "lots": 1, "max_loss": CAND["max_loss"], "today": CAND["today"]}},
                        {"id": "i2", "thesis": "PIN", "family": "S2", "direction": "NEUTRAL", "status": "TRACKED",
                         "enterable": "tracked: its trigger has not held", "legs": [], "trigger": [],
                         "invalidation": [], "target": [], "why": "Pin at max pain.", "issue": "not built yet"}],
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
    assert "matrix=IN" in out and "i1 FADE_DOWN S4 BULL  ARMED" in out and "enterable=True" in out
    assert "unanswered ['m11 breadth']" in out and "no candidate: not built yet" in out


def test_decide_with_invalidation_conditions(desk_dir, capsys):
    mesh_request(desk_dir)
    args = ["decide", "r1", "--action", "ENTER", "--idea", IID, "--size", "ONE", "--thesis", "Puts hold.",
            "--invalidation", "Spot under the put wall."]
    assert tr.main(args + ["--inval", "PX.SPOT < 25300"]) == 1                 # not a number in the packet
    assert "REJECTED" in capsys.readouterr().out
    assert tr.main([*args[:5], "i2", *args[6:]]) == 1                            # i2 is not enterable
    assert "unknown candidate id 'i2'" in capsys.readouterr().out
    assert tr.main(args + ["--inval", "PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 13.2"]) == 0
    d = json.loads((desk_dir / "decisions" / "r1.json").read_text())
    assert d["inval"][0] == {"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}


def test_decide_approves_the_trade_managers_recs(desk_dir, capsys):
    req = mesh_request(desk_dir)
    req["packet"]["RECS"] = [{"id": "r2", "position": CID, "action": "EXIT", "why": "Breadth rolled over."}]
    (desk_dir / "requests" / "r1.json").write_text(json.dumps(req))
    args = ["decide", "r1", "--action", "NO_TRADE", "--thesis", "Out of the fade.", "--invalidation", "n/a"]
    assert tr.main(args + ["--approve", "r3"]) == 1
    assert "no such recommendation in this round: r3" in capsys.readouterr().out
    assert tr.main(args + ["--approve", "r2"]) == 0
    assert json.loads((desk_dir / "decisions" / "r1.json").read_text())["approve"] == ["r2"]


def test_orders_are_checked_and_posted(desk_dir, capsys):
    mesh_request(desk_dir)
    assert tr.main(["order", "chain", "--task", "Is the wall at 25350 holding?"]) == 1
    assert tr.main(["order", "chain", "--task", "Is PUT_WALL_1 at 25400.0 still being added to?"]) == 0
    assert tr.main(["order", "vol", "--pause"]) == 0
    assert tr.main(["order", "price", "--challenge", IID]) == 1                 # challenges go to the devil
    assert tr.main(["order", "devil", "--challenge", IID]) == 0
    assert tr.main(["approve", "w1", "w2"]) == 0
    assert tr.main(["order", "chain", "--idea", "Fade the rally"]) == 1        # ideas come from the strategist
    assert tr.main(["order", "strategist", "--idea", "An up-break only with fresh longs"]) == 0
    assert tr.main(["kill", "i2"]) == 0 and tr.main(["arm", IID]) == 0
    msgs = Board(desk_dir / "desk.db", NOW.date()).messages()
    assert [(m["to"], m["say"]) for m in msgs] == [
        ("chain", "TASK: Is PUT_WALL_1 at 25400.0 still being added to?"), ("vol", "PAUSE"),
        ("devil", f"CHALLENGE: {IID}"), (None, "APPROVE: w1 w2"),
        ("strategist", "IDEA: An up-break only with fresh longs"), (None, "KILL: i2"), (None, f"ARM: {IID}")]
    capsys.readouterr()
    assert tr.main(["show", "board", "--since", "09:00"]) == 0
    assert "m1 10:00 opus->chain ORDER: TASK" in capsys.readouterr().out
    assert tr.main(["show", "thread", "m2"]) == 0
    assert "PAUSE" in capsys.readouterr().out


def test_a_rejected_decision_is_kept_whole(desk_dir, capsys):
    mesh_request(desk_dir)
    assert tr.main(["decide", "r1", "--action", "NO_TRADE", "--thesis", "Spot 25999 is the line.",
                    "--invalidation", "n/a"]) == 1
    rows = [json.loads(l) for f in (desk_dir / "faults").glob("*.jsonl") for l in f.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["request"] == "r1" and "25999" in rows[0]["reply"]["thesis"]
