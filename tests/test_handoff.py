import json
import threading
from datetime import datetime

import pytest

import scripts.trader as trader
from desk.agents.handoff import InteractiveTraderTransport, pending_requests
from tests.test_agents import CID, ask_desk, fake_analyst
from tests.test_trader_cli import PUT_SPREAD, request_context


def answer_when_posted(root, decide_args, timeout=5.0):
    """Simulates the Claude Code session: waits for a request and decides via the CLI."""
    def run():
        import time
        end = time.time() + timeout
        while time.time() < end:
            reqs = pending_requests(root)
            if reqs:
                rc = trader.main(["decide", reqs[-1]["request_id"], *decide_args])
                results.append(rc)
                if rc == 0:
                    return
            time.sleep(0.02)
    results: list[int] = []
    t = threading.Thread(target=run)
    t.start()
    return t, results


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(trader, "DESK_DIR", tmp_path)
    return tmp_path


def test_round_trip_through_cli(root, capsys):
    transport = InteractiveTraderTransport(root, deadline_s=5, poll_s=0.02)
    t, rc = answer_when_posted(root, ["--action", "ENTER", "--trade", PUT_SPREAD, "--size", "FULL",
                                      "--thesis", "Puts defended at PUT_WALL_1 and IV rich.",
                                      "--invalidation", "Spot breaks PUT_WALL_1."])
    r = ask_desk(root / "desk", fake_analyst(), transport, context=request_context())
    t.join()
    assert rc[-1] == 0 and r.decision.action.value == "ENTER" and r.decision.candidate_id == CID
    assert r.decision.trade.legs[0].at == "OC.PUT_WALLS.PUT_WALL_1"
    req = json.loads(next((root / "requests").glob("*.json")).read_text())
    assert req["context"]["CHAIN"] and "schema" in req and "MARKET" not in req["packet"]


def test_cli_rejects_invented_numbers_then_accepts(root, capsys):
    transport = InteractiveTraderTransport(root, deadline_s=5, poll_s=0.02)
    bad = ["--action", "ENTER", "--trade", PUT_SPREAD, "--size", "FULL",
           "--thesis", "Nifty should rally 0.8% today.", "--invalidation", "n/a"]
    good = ["--action", "NO_TRADE", "--size", "NONE", "--thesis", "Views mixed.", "--invalidation", "n/a"]
    codes = []

    def session():
        import time
        while not pending_requests(root):
            time.sleep(0.02)
        rid = pending_requests(root)[-1]["request_id"]
        codes.append(trader.main(["decide", rid, *bad]))
        codes.append(trader.main(["decide", rid, *good]))

    t = threading.Thread(target=session)
    t.start()
    r = ask_desk(root / "desk", fake_analyst(), transport, context=request_context())
    t.join()
    assert codes == [1, 0] and "REJECTED: numbers not present" in capsys.readouterr().out
    assert r.decision.action.value == "NO_TRADE" and r.overridden is None


def test_missed_deadline_is_no_trade(root):
    transport = InteractiveTraderTransport(root, deadline_s=0.05, poll_s=0.01)
    r = ask_desk(root / "desk", fake_analyst(), transport)
    assert r.decision.action.value == "NO_TRADE" and "no head-trader decision" in r.overridden


def test_pending_shows_request(root, capsys):
    transport = InteractiveTraderTransport(root, deadline_s=5, poll_s=0.02)
    t, rc = answer_when_posted(root, ["--action", "NO_TRADE", "--thesis", "Pass.", "--invalidation", "n/a"])
    ask_desk(root / "desk", fake_analyst(), transport)
    t.join()
    assert trader.main(["pending"]) == 0
    assert "No open decision round" in capsys.readouterr().out  # answered rounds are not pending
