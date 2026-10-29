from datetime import timedelta

from desk.agents.conductor import Trigger
from tests.test_conductor import MARKET, at, make, minute


def test_failed_refresh_retains_view_and_recovers(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    prior = c.board.notebook("price")
    d.abstain.add("price")
    c._run({"price": ["REFRESH"]}, MARKET, at("09:31"), older_than=timedelta(minutes=10))
    assert c.coverage(at("09:31")) == 3
    packet = c._desk_view(Trigger("DECISION", []), MARKET, [], set(), at("09:31"), None)
    assert packet["DESK"]["price"]["view"] == prior["view"]
    assert "ABSTAIN" in packet["DESK"]["price"]["failure"]["reason"]
    lens = c.mesh.lens("chain", MARKET, [])
    assert lens["TAPE"]["price"][4] == prior["view"]
    assert "ABSTAIN" in lens["FAILURES"]["price"]["reason"]
    c._run_lead(MARKET, at("09:31"), ["REFRESH"])
    lead = [packet for role, packet in d.calls if role == "lead"][-1]
    assert "price" in lead["STALE"]
    assert "ABSTAIN" in lead["FAILURES"]["price"]["reason"]
    assert c._run({"price": ["REFRESH"]}, MARKET, at("09:32"), older_than=timedelta(minutes=10)) == {}
    d.abstain.remove("price")
    c._run({"price": ["REFRESH"]}, MARKET, at("09:41"), older_than=timedelta(minutes=10))
    assert not c.board.notebook("price").get("failure")
    assert "price" not in c.mesh.lens("chain", MARKET, []).get("FAILURES", {})
    assert c.coverage(at("09:41")) == 4


def test_strategist_heartbeat_restart_failure_and_guards(tmp_path):
    c, d, snaps, day = make(tmp_path)
    c.board.put("opening_reads", at("09:20").isoformat())
    assert "HEARTBEAT" in c.observe(MARKET, at("09:21")).woken["strategist"]
    d.abstain.add("strategist")
    c.work(MARKET, at("09:21"))
    c.wait_strategist()
    assert "strategist" not in c.observe(MARKET, at("09:22")).woken
    assert "HEARTBEAT" in c.observe(MARKET, at("09:51")).woken["strategist"]
    c.observe(MARKET, at("09:52"), quiet=True)
    assert "strategist" not in c.observe(MARKET, at("14:31")).woken
    nb = c.board.notebook("strategist")
    nb["paused"] = True
    c.board.save_notebook("strategist", nb, at("10:00"))
    assert "strategist" not in c.observe(MARKET, at("10:00")).woken
