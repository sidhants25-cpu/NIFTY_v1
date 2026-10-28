import json
from datetime import datetime, timedelta

import pytest

import scripts.trader as tr
from desk.board import Board
from desk.ticket import BuildContext, chain_records
from tests.test_agents import CID, MARKET
from tests.test_strategies import SPOT, T, synthetic_chain

NOW = datetime(2026, 10, 28, 10, 0)
PUT_SPREAD = "S4 BULL: SELL PE OC.PUT_WALLS.PUT_WALL_1; BUY PE W2"


@pytest.fixture
def desk_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "DESK_DIR", tmp_path)
    monkeypatch.setattr(tr, "_now", lambda: NOW)
    return tmp_path


def request_context() -> dict:
    """What the desk attaches to a request: the snapshot, the chain (on the feed) and the build context."""
    return {"MARKET": dict(MARKET), "CHAIN": chain_records(synthetic_chain(), None),
            "BUILD": BuildContext(expiry="2026-11-03", spot=SPOT, t_years=T, atm_iv=0.13, forecast_vol=0.10,
                                  expected_move=150.0, strike_step=50.0, lot_size=65, max_loss_per_trade=10000.0,
                                  max_lots=4, playbook=["S4"], regime="UP/RICH").to_dict()}


def mesh_request(desk_dir, rid="r1", entries="OPEN"):
    """A request as the desk writes it: the head trader's packet, and the snapshot, chain and
    build context it does not read but `build`, `decide` and `show market` use."""
    read = {"stance": "BULL", "c": "MED", "t": "09:55", "msg": "m10", "headline": "Above VWAP", "why": "Bid all morning.",
            "evidence": {"PX.VWAP": [25480.1, 25480.1]}, "new": True, "fresh": True}
    packet = {"HEADER": {"KIND": "DECISION", "TIME": "10:00", "TRIGGER": ["HEARTBEAT"], "DATA": "OK",
                         "ENTRIES": entries},
              "BOOK": {"DAY_PNL": 0.0, "REALISED_TODAY": 0.0, "ROOM_TO_STOP": 20000.0, "TO_TARGET": 10000.0,
                       "CONSECUTIVE_LOSSES": 0},
              "SINCE_YOU_LOOKED": ["09:58 REGIME.TREND RANGE -> UP"],
              "TAPE": {"PX.SPOT": 25512.35, "OC.PUT_WALLS.PUT_WALL_1": 25400.0},
              "REGIME": {"TREND": "UP", "VOL": "RICH", "PLAYBOOK": ["S4"]},
              "DESK": {"price": read, "COVERAGE": 3, "TALLY": {"S4": "+price +chain -breadth"},
                       "LEVELS": {"S": [["OC.PUT_WALLS.PUT_WALL_1", 25400.0, "chain"]]}},
              "BRIEF": {"t": "09:56", "agree": "Desk leans up.", "splits": [["breakout", ["price"], ["breadth"], ["m11"]]]},
              "IDEA": {"t": "09:56", "ticket": PUT_SPREAD, "why": "chain and vol", "id": CID,
                       "legs": ["SELL 25400PE @10.0", "BUY 25300PE @5.0"], "lots": 2, "net": -5.0, "max_loss": 9000.0,
                       "max_profit": 600.0, "rr": 0.07, "pop": 80.0, "ev": 100.0, "be": [25395.0]}}
    context = request_context()
    req = {"request_id": rid, "created": datetime.now().isoformat(),
           "deadline": (datetime.now() + timedelta(minutes=5)).isoformat(), "rejected_previous_reply": None,
           "instructions": "", "packet": packet, "schema": {}, "context": context}
    (desk_dir / "requests").mkdir(parents=True, exist_ok=True)
    (desk_dir / "requests" / f"{rid}.json").write_text(json.dumps(req))
    return req


def test_parse_inval():
    assert tr.parse_inval("PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 14.2") == [
        {"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"},
        {"feature": "VOL.VIX", "op": ">", "threshold": "14.2"}]
    with pytest.raises(ValueError):
        tr.parse_inval("PX.SPOT below 25400")


def test_pending_shows_the_desks_work(desk_dir, capsys):
    mesh_request(desk_dir)
    assert tr.main(["pending"]) == 0
    out = capsys.readouterr().out
    assert "TRIGGER  HEARTBEAT" in out and "coverage 3 of 4" in out and "Desk leans up." in out
    assert "S4: +price +chain -breadth" in out and "OC.PUT_WALLS.PUT_WALL_1=25400.0 (chain)" in out
    assert f"IDEA     (09:56) {PUT_SPREAD}" in out and "split  breakout: price vs breadth  m11" in out
    assert "why: Bid all morning." in out and '"PX.VWAP":[25480.1,25480.1]' in out   # the whole read


def test_build_prices_a_ticket_without_deciding(desk_dir, capsys):
    mesh_request(desk_dir)
    assert tr.main(["build", PUT_SPREAD]) == 0
    out = capsys.readouterr().out
    assert "SELL 25400PE" in out and "BUY 25300PE" in out and "max loss" in out and "CANNOT" not in out
    assert tr.main(["build", "S4 BULL: SELL PE 25400; BUY PE W2"]) == 1                 # a price, not a reference
    assert "CANNOT BUILD" in capsys.readouterr().out
    assert tr.main(["build", "S4 BULL: BUY PE OC.PUT_WALLS.PUT_WALL_1; SELL PE W2"]) == 1   # not a credit spread
    assert not (desk_dir / "decisions").exists()


def test_decide_enter_builds_the_ticket_and_checks_invalidation(desk_dir, capsys):
    mesh_request(desk_dir)
    args = ["decide", "r1", "--action", "ENTER", "--trade", PUT_SPREAD, "--size", "FULL", "--thesis", "Puts hold.",
            "--invalidation", "Spot under the put wall."]
    assert tr.main(args + ["--inval", "PX.SPOT < 25350"]) == 1                 # not a number in the packet
    assert "REJECTED" in capsys.readouterr().out
    assert tr.main(["decide", "r1", "--action", "ENTER", "--size", "FULL", "--thesis", "t", "--invalidation", "i"]) == 1
    assert tr.main(args + ["--inval", "PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 13.2"]) == 0
    d = json.loads((desk_dir / "decisions" / "r1.json").read_text())
    assert d["inval"][0] == {"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}
    assert d["trade"]["structure"] == "S4" and d["trade"]["legs"][0]["at"] == "OC.PUT_WALLS.PUT_WALL_1"
    assert d["candidate_id"] == "S4:2026-11-03:B25300PE/S25400PE"


def test_decide_refuses_a_trade_python_will_not_enter(desk_dir, capsys):
    req = mesh_request(desk_dir)
    req["context"]["BUILD"]["forecast_vol"] = 0.2                             # realised above implied: EV < 0
    (desk_dir / "requests" / "r1.json").write_text(json.dumps(req))
    assert tr.main(["decide", "r1", "--action", "ENTER", "--trade", PUT_SPREAD, "--size", "FULL",
                    "--thesis", "t", "--invalidation", "i"]) == 1
    out = capsys.readouterr().out
    assert "expected value not positive" in out and not (desk_dir / "decisions").exists()


def test_show_market_drills_into_the_snapshot(desk_dir, capsys):
    mesh_request(desk_dir)
    assert tr.main(["show", "market", "oc"]) == 0
    assert '"PCR_OI":1.18' in capsys.readouterr().out


def test_orders_are_checked_and_posted(desk_dir, capsys):
    mesh_request(desk_dir)
    assert tr.main(["order", "chain", "--task", "Is the wall at 25350 holding?"]) == 1
    assert tr.main(["order", "chain", "--task", "Is PUT_WALL_1 at 25400.0 still being added to?"]) == 0
    assert tr.main(["order", "vol", "--pause"]) == 0
    assert tr.main(["order", "price", "--challenge", PUT_SPREAD]) == 1          # challenges go to the devil
    assert tr.main(["order", "devil", "--challenge", "an iron condor please"]) == 1
    assert tr.main(["order", "devil", "--challenge", PUT_SPREAD]) == 0
    assert tr.main(["approve", "w1", "w2"]) == 0
    msgs = Board(desk_dir / "desk.db", NOW.date()).messages()
    assert [(m["to"], m["say"]) for m in msgs] == [
        ("chain", "TASK: Is PUT_WALL_1 at 25400.0 still being added to?"), ("vol", "PAUSE"),
        ("devil", f"CHALLENGE: {PUT_SPREAD}"), (None, "APPROVE: w1 w2")]
    capsys.readouterr()
    assert tr.main(["show", "board", "--since", "09:00"]) == 0
    assert "m1 10:00 opus->chain ORDER: TASK" in capsys.readouterr().out
    assert tr.main(["show", "thread", "m2"]) == 0
    assert "PAUSE" in capsys.readouterr().out
