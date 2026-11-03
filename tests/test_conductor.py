import json
from datetime import datetime

from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.daycontext import DayContext
from desk.agents.mesh import Mesh
from desk.agents.schemas import TraderDecision
from desk.board import Board
from desk.history import SnapshotLog
from desk.ideas import IdeaBook
from desk.agents.validator import flatten
from desk.strategies import candidate_from_dict
from desk.watches import Watches
from tests.test_agents import CAND, CID, IDEA, IID, MARKET, armed, offers, risk_go

DAY = datetime(2026, 10, 28)
PLAN = {"for": "2026-10-28", "lean": "UP", "lv": [["S", 25400.0, "put wall", "OC.PUT_WALLS.PUT_WALL_1"],
                                                 ["R", 25600.0, "call wall", "OC.CALL_WALLS.CALL_WALL_1"]],
        "watch": [{"id": "UP_TREND", "look": "trend up", "why": "breadth", "support": ["PX.ADX_15M"], "against": [],
                   "suits": ["S4"]}]}
MARKERS = {"price": "price and futures analyst", "chain": "options-chain analyst",
           "vol": "volatility and event analyst", "breadth": "breadth analyst", "devil": "devil's advocate",
           "strategist": "strategist, in the head trader's office"}
FIELDS = {"price": {"bias": "BULL"},
          "chain": {"bias": "BULL", "support_strike_ref": "PUT_WALL_1", "resistance_strike_ref": None,
                    "positioning": "PUT_SUPPORTED"},
          "vol": {"vol_view": "SELL_PREMIUM", "event_flags": [], "recommend_size": "ONE"},
          "breadth": {"confirms_trend": "YES", "leaders": ["HDFCBANK"]}}


def at(hhmm):
    h, m = map(int, hhmm.split(":"))
    return DAY.replace(hour=h, minute=m)


class Desk:
    """A scripted desk: who was called, with what, and what they answered."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.extra: dict[str, dict] = {}
        self.abstain: set[str] = set()
        self.lead: dict = {}
        self.ideas: list[dict] = []          # the strategist proposes these, one per call, in order
        self.answers: str | None = "Answered."   # its answer to objections before a decision
        self.decision: dict = {"action": "NO_TRADE", "candidate_id": None, "size_choice": "NONE",
                               "thesis": "Waiting for the range.", "invalidation": "n/a"}

    def analyst(self, system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        if "desk lead (chief of staff)" in system:
            self.calls.append(("lead", packet))
            return json.dumps({"desk_plan": {"story": "Quiet open.", "items": [
                                   {"id": "UP_TREND", "status": "OPEN", "note": "not shown yet"}]},
                               "threads": [], "brief": "Desk leans bullish.",
                               "escalate": None, "chase": [], **self.lead})
        if "Role: risk officer" in system:
            self.calls.append(("risk", packet))
            return risk_go(packet)
        if "Role: strategist answering objections" in system:
            self.calls.append(("answers", packet))
            if self.answers is None:
                return "{}{"
            return json.dumps({"post": [{"k": "ANSWER", "re": o["id"], "to": o["from"], "say": self.answers}
                                        for o in packet["OBJECTIONS"]]})
        role = next(r for r, m in MARKERS.items() if f"Role: {m}" in system)
        self.calls.append((role, packet))
        if role in self.abstain:
            return "{}"
        base = {"conviction": "MED", "evidence": ["REGIME.TREND"], "rationale": f"{role} read."}
        if role == "devil":
            return json.dumps({**base, "target_candidate_id": packet["TOP_CANDIDATE"]["id"],
                               "strongest_objection_ref": "TOP_CANDIDATE.cand.max_loss"})
        if role == "strategist":
            return json.dumps({**base, "bias": "BULL", "idea": self.ideas.pop(0) if self.ideas else None,
                               **self.extra.pop(role, {})})
        return json.dumps({**base, **FIELDS[role], **self.extra.pop(role, {})})

    def trader(self, system, user, schema):
        self.calls.append(("opus", json.loads(user.split("\n\nYour previous reply")[0])))
        return json.dumps(self.decision)

    def called(self, since=0):
        return [r for r, _ in self.calls[since:]]


def make(tmp_path, cfg=None):
    board = Board(tmp_path / "desk.db", DAY.date())
    snaps = SnapshotLog()
    day = DayContext(tmp_path / "state.json", DAY.date(), PLAN, confirm_min=1)
    d = Desk()
    book = IdeaBook(tmp_path / "desk.db", DAY.date(), board=board)
    c = Conductor(board, Mesh(board, snaps), Watches(tmp_path / "desk.db", DAY.date()), d.analyst, d.trader,
                  day, cfg or MeshConfig(), ideas=book)
    return c, d, snaps, day


def minute(c, snaps, day, t, market=MARKET, open_ids=frozenset()):
    """One minute as scripts.run_desk runs it: snapshot, the ideas (Python builds every proposal
    as CAND here), then the conductor."""
    snaps.append(at(t), market)
    day.update(market, at(t))
    for idea in c.ideas.live():
        c.ideas.built(idea.id, candidate_from_dict(CAND), None, at(t))
    c.ideas.evaluate(flatten(market), at(t))
    return c.tick(market, at(t), set(open_ids))


def test_opening_sequence_watches_and_first_decision(tmp_path):
    c, d, snaps, day = make(tmp_path)
    assert minute(c, snaps, day, "09:19").woken == {}
    d.extra["chain"] = {"watches": [{"feature": "PX.SPOT", "op": "<", "threshold_ref": "OC.PUT_WALLS.PUT_WALL_1",
                                     "note": "puts give way"}]}
    d.ideas = [IDEA]
    r = minute(c, snaps, day, "09:20")
    assert sorted(r.woken) == ["breadth", "chain", "price", "strategist", "vol"]
    assert r.woken["price"][0].startswith("OPENING") and r.woken["strategist"][0].startswith("OPENING")
    calls = d.called()
    assert sorted(calls[:4]) == ["breadth", "chain", "price", "vol"]
    assert sorted(calls[4:]) == ["lead", "strategist"] and c.board.desk_plan()["story"] == "Quiet open."  # side by side
    price = next(p for r, p in d.calls if r == "price")
    assert "lean" not in price["DAY_CONTEXT"] and price["DAY_CONTEXT"]["lv"][0][:2] == ["S", 25400.0]
    assert [w.status for w in c.watches.all()] == ["PROPOSED"]                    # live once the head trader approves
    [idea] = c.ideas.all()
    assert idea.status == "PROPOSED" and c.board.message(idea.thread)["k"] == "IDEA"
    # Built by Python the next minute: nobody writes a card for an idea that is only waiting.
    assert minute(c, snaps, day, "09:21").woken == {}
    assert c.ideas.get(IID).status == "TRACKED" and c.ideas.get(IID).card_set is None
    # Its trigger holds two snapshots: it arms, and the risk officer is woken to check its card.
    assert minute(c, snaps, day, "09:22").woken == {"risk": [f"CARD {IID}: write its trade card"]}
    assert c.ideas.get(IID).status == "ARMED" and c.ideas.get(IID).card_set["verdict"] == "GO"

    r = minute(c, snaps, day, "09:25")
    assert r.trigger.kind == "OPENING"
    d.decision = {**d.decision, "working_view": "Lean up while PUT_WALL_1 holds."}
    res = c.decide(r.trigger, MARKET, offers(c.ideas), set(), at("09:25"))
    opus = d.calls[-1][1]
    assert opus["HEADER"]["KIND"] == "OPENING" and opus["DESK"]["COVERAGE"] == 4
    assert opus["IDEAS"][0]["enterable"] == "no entry at the opening" and opus["DEVIL"].startswith("NOT RUN")
    assert res.decision.action.value == "NO_TRADE"
    c.board.post("opus", "ORDER", "APPROVE: all", at("09:26"))
    c.board.post("opus", "ORDER", "MANDATE: Watch the put writers at PUT_WALL_1.", at("09:26"), to="chain")

    n = len(d.calls)
    r = minute(c, snaps, day, "09:30")
    assert c.watches.get("w1").status == "LIVE" and c.board.notebook("chain")["mandate"].startswith("Watch")
    assert r.trigger.kind == "DECISION" and r.trigger.reasons[0] == "IDEA i1 ARMED: FADE_DOWN S4"
    assert "FIRST: opening range complete" in r.trigger.reasons
    d.decision = {"action": "ENTER", "idea_id": IID, "size_choice": "ONE", "thesis": "Puts defended.",
                  "invalidation": "Spot below PUT_WALL_1.",
                  "inval": [{"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}]}
    res = c.decide(r.trigger, MARKET, offers(c.ideas), set(), at("09:30"))
    called = d.called(n)
    assert {"price", "chain", "vol", "breadth"} <= set(called) and "devil" in called   # refreshed, then attacked
    opus = d.calls[-1][1]
    row = opus["IDEAS"][0]
    assert "fits" not in row and row["enterable"] is True and row["cand"]["candidate_id"] == CID
    assert opus["DESK_PLAN"]["items"][0]["id"] == "UP_TREND" and opus["DAY_CONTEXT"]["watch"][0]["id"] == "UP_TREND"
    assert opus["DEVIL"]["target_candidate_id"] == IID and row["devil"]["c"] == "MED"
    assert c.board.message(row["devil"]["msg"])["thread"] == row["thread"]       # the attack is on the idea's thread
    assert opus["MARKET"]["PX"]["SPOT"] == 25512.35 and opus["BRIEF"]["text"] == "Desk leans bullish."
    assert res.decision.action.value == "ENTER" and res.decision.inval[0].threshold == "OC.PUT_WALLS.PUT_WALL_1"
    assert c.coverage(at("09:31")) == 4
    c.ideas.enter(IID, CID, at("09:31"))

    # The trade's invalidation (and the idea's, the same here) becomes a POSITION watch owned by
    # price, checked every minute.
    [pw] = c.position_watches(res.decision, CID, MARKET, at("09:31"), extra=IDEA["invalidation"])
    assert pw.owner == "price" and pw.priority == "POSITION" and pw.thr_ref == "OC.PUT_WALLS.PUT_WALL_1"
    broken = json.loads(json.dumps(MARKET))
    broken["PX"]["SPOT"] = 25390.0
    minute(c, snaps, day, "09:32", broken, {CID})
    r = minute(c, snaps, day, "09:33", broken, {CID})
    assert r.trigger.position and any(x.startswith(f"POSITION {CID}") for x in r.trigger.reasons)  # inside the gap
    assert "price" in r.woken and any(w.startswith("WATCH") for w in r.woken["price"])
    minute(c, snaps, day, "09:34", MARKET, set())
    assert c.watches.get(pw.id).status == "DROPPED"                                  # position closed


def test_questions_changes_gap_and_heartbeat(tmp_path):
    # Wake reasons without pacing (reply gap 0); test_pacing_* cover the gap.
    c, d, snaps, day = make(tmp_path, MeshConfig(reply_gap_min=0))
    minute(c, snaps, day, "09:20")
    r = minute(c, snaps, day, "09:25")
    c.decide(r.trigger, MARKET, {}, set(), at("09:25"))
    r = minute(c, snaps, day, "09:30")
    c.decide(r.trigger, MARKET, {}, set(), at("09:30"))

    claim = c.board.notebook("breadth")["msg"]
    d.extra["price"] = {"post": [{"k": "ASK", "to": "breadth", "re": claim, "refs": ["BR.PCT_ADVANCING"],
                                  "say": "Do banks confirm the move?"}]}
    c.board.post("opus", "ORDER", "TASK: Re-check the walls.", at("09:31"), to="price")
    r = minute(c, snaps, day, "09:31")
    assert list(r.woken) == ["price"] and r.woken["price"][0].startswith("TASK")
    r = minute(c, snaps, day, "09:32")
    assert list(r.woken) == ["breadth"] and r.woken["breadth"][0].startswith("ASK")

    turned = json.loads(json.dumps(MARKET))
    turned["REGIME"]["TREND"] = "RANGE"
    r = minute(c, snaps, day, "09:33", turned)
    assert r.woken == {} and r.trigger is None                                    # a label counts once it holds
    minute(c, snaps, day, "09:34", turned)
    r = minute(c, snaps, day, "09:35", turned)
    assert set(r.woken) == {"price", "chain"}
    assert r.trigger and "REGIME.TREND UP -> RANGE" in r.trigger.reasons

    d.abstain.add("vol")
    n = len(d.calls)
    r = minute(c, snaps, day, "09:45", turned)
    assert r.woken == {"vol": ["HEARTBEAT"]}                                    # 15 minutes after the 09:30 refresh
    minute(c, snaps, day, "09:46", turned)
    assert d.called(n).count("vol") == 2      # one wake and its one bounce; an abstainer is not re-called each minute
    assert c.coverage(at("09:59")) == 3 and c.coverage(at("10:01")) == 3       # the latest vol attempt failed


def test_trader_cannot_trade_at_the_opening_and_held_requests_return(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    r = minute(c, snaps, day, "09:25")
    armed(c.ideas, at("09:22"))
    d.decision = {"action": "ENTER", "idea_id": IID, "size_choice": "ONE", "thesis": "Early.", "invalidation": "n/a"}
    res = c.decide(r.trigger, MARKET, offers(c.ideas), set(), at("09:25"))
    assert res.decision.action.value == "NO_TRADE"
    r = minute(c, snaps, day, "09:30")
    c.hold(r.trigger)                                                             # a request was still open
    r = minute(c, snaps, day, "09:31")
    assert r.trigger and "FIRST: opening range complete" in r.trigger.reasons


def _with(spot, iv=13.0):
    m = json.loads(json.dumps(MARKET))
    m["PX"]["SPOT"], m["OC"]["ATM_IV"] = spot, iv
    return m


def test_a_flat_desk_through_a_move_is_asked_with_the_devil_arguing_for_a_trade(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20", _with(25512.35))
    c.decide(minute(c, snaps, day, "09:25", _with(25512.35)).trigger, _with(25512.35), {}, set(), at("09:25"))
    armed(c.ideas, at("09:28"))
    c.decide(minute(c, snaps, day, "09:30", _with(25512.35)).trigger, _with(25512.35), offers(c.ideas), set(), at("09:30"))
    assert c.board.get("opus_spot") == ["09:30", 25512.35]

    up = _with(25650.0)                                     # through the 25600 call wall, 0.65 of a day's SD
    r = minute(c, snaps, day, "09:36", up)
    assert any(w.startswith("LEVEL spot crossed above 25600 (R call wall)") for w in r.woken["price"])
    assert "chain" in r.woken and "vol" not in r.woken and any(w.startswith("MOVE") for w in r.woken["strategist"])
    assert any(x.startswith("MOVE: spot +137.65 points") and x.endswith("desk flat") for x in r.trigger.reasons)
    assert "LEVEL: spot crossed above 25600 (R call wall), desk flat" in r.trigger.reasons
    res = c.decide(r.trigger, up, offers(c.ideas), set(), at("09:36"))
    devil = next(p for role, p in reversed(d.calls) if role == "devil")
    assert devil["DESK"]["WAKE"][0].startswith("CASE FOR: MOVE")
    opus = d.calls[-1][1]
    assert opus["DEVIL"]["case"] == "FOR" and opus["MOVE"]["SINCE_LAST_REQUEST_PTS"] == 137.65
    assert opus["MOVE"]["SINCE_OPEN_PTS"] == 137.65 and opus["DAY_CONTEXT"]["lv"][1][4] == "ABOVE"
    assert res.decision.action.value == "NO_TRADE"
    r = minute(c, snaps, day, "09:42", _with(25660.0))
    assert r.trigger is None or not any(x.startswith(("MOVE", "LEVEL")) for x in r.trigger.reasons)   # once


def test_no_case_for_trading_with_a_position_open(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20", _with(25512.35))
    c.decide(minute(c, snaps, day, "09:25", _with(25512.35)).trigger, _with(25512.35), {}, set(), at("09:25"))
    c.decide(minute(c, snaps, day, "09:30", _with(25512.35)).trigger, _with(25512.35), {}, set(), at("09:30"))
    r = minute(c, snaps, day, "09:36", _with(25650.0), {CID})
    assert not r.trigger or not any(x.startswith(("MOVE", "LEVEL")) for x in r.trigger.reasons)


def test_the_head_trader_can_order_the_lead_to_change_the_plan(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    c.board.post("opus", "ORDER", "PLAN: drop UP_TREND, the futures OI leg is unreachable today", at("09:27"), to="lead")
    minute(c, snaps, day, "09:28")
    lead = next(p for role, p in reversed(d.calls) if role == "lead")
    assert lead["WAKE"][0].startswith("PLAN ORDER") and "drop UP_TREND" in lead["WAKE"][0]


def test_position_invalidation_reaches_the_head_trader_without_waiting_for_the_models(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    c.decide(minute(c, snaps, day, "09:25").trigger, MARKET, {}, set(), at("09:25"))
    enter = TraderDecision(action="ENTER", candidate_id=CID, size_choice="ONE", thesis="t", invalidation="i",
                           inval=[{"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}])
    c.position_watches(enter, CID, MARKET, at("09:31"))
    broken = json.loads(json.dumps(MARKET))
    broken["PX"]["SPOT"] = 25390.0
    n = len(d.calls)
    for t in ("09:32", "09:33"):                       # observe only: the model calls are still busy
        snaps.append(at(t), broken)
        obs = c.observe(broken, at(t), {CID})
    assert obs.fired and len(d.calls) == n             # no model was called
    trig = c.position_trigger()
    assert trig.position and trig.reasons[0].startswith(f"POSITION {CID}")
    assert "price" in obs.woken                        # queued for the next work
    res = c.work(broken, at("09:33"))
    assert "price" in res.woken and d.called(n)[0] == "price"


def test_quiet_desk_wakes_nobody(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    c.decide(minute(c, snaps, day, "09:25").trigger, MARKET, {}, set(), at("09:25"))
    n = len(d.calls)
    snaps.append(at("14:45"), MARKET)
    r = c.tick(MARKET, at("14:45"), set(), quiet=True)      # heartbeats are due, but nothing can trade
    assert r.woken == {} and r.trigger is None and len(d.calls) == n


def test_a_refresh_waits_for_the_running_review_instead_of_calling_twice(tmp_path):
    import threading
    import time
    from datetime import timedelta

    c, d, snaps, day = make(tmp_path)
    snaps.append(at("10:00"), MARKET)
    release, inside = threading.Event(), threading.Event()
    slow = d.analyst

    def analyst(system, user, schema):
        inside.set()
        release.wait(5)
        return slow(system, user, schema)
    c.analyst = analyst
    t1 = threading.Thread(target=c._run, args=({"price": ["HEARTBEAT"]}, MARKET, at("10:00")))
    t1.start()
    inside.wait(5)
    t2 = threading.Thread(target=c._run, args=({"price": ["REFRESH"]}, MARKET, at("10:00")),
                          kwargs={"older_than": timedelta(minutes=10)})
    t2.start()
    time.sleep(0.1)
    release.set()
    t1.join(5), t2.join(5)
    assert d.called().count("price") == 1              # the refresh found a fresh read and skipped it


def test_an_agent_that_abstained_is_asked_again(tmp_path):
    c, d, snaps, day = make(tmp_path, MeshConfig(reply_gap_min=0))
    minute(c, snaps, day, "09:20")
    c.board.post("price", "ASK", "Are puts still being written?", at("10:00"), to="chain")
    d.abstain.add("chain")
    assert "chain" in minute(c, snaps, day, "10:01").woken
    d.abstain.discard("chain")
    assert any(r.startswith("ASK") for r in minute(c, snaps, day, "10:02").woken.get("chain", []))
    assert "chain" not in minute(c, snaps, day, "10:03").woken                    # answered: not again


def test_a_held_back_escalation_survives_a_restart(tmp_path):
    c, d, snaps, day = make(tmp_path)
    c.pending = ["ESCALATE: split on the active scenario"]
    again = Conductor(c.board, c.mesh, c.watches, d.analyst, d.trader, day, MeshConfig())
    assert again.pending == ["ESCALATE: split on the active scenario"]


def test_pacing_questions_wait_for_the_reply_gap_and_are_answered_together(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")                                   # every specialist reads at 09:20
    c.board.post("price", "ASK", "Are puts still being written?", at("09:21"), to="chain")
    assert "chain" not in minute(c, snaps, day, "09:21").woken      # called at 09:20: the question waits
    c.board.post("vol", "CHALLENGE", "Walls are stale.", at("09:22"), to="chain")
    assert "chain" not in minute(c, snaps, day, "09:22").woken
    woken = minute(c, snaps, day, "09:23").woken["chain"]           # 3 minutes on: both in one call
    assert any(r.startswith("ASK") for r in woken) and any(r.startswith("CHALLENGE") for r in woken)
    assert "chain" not in minute(c, snaps, day, "09:24").woken      # answered: not again


def test_pacing_market_events_do_not_wait(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    c.board.post("opus", "ORDER", "TASK: Re-check the walls.", at("09:21"), to="chain")
    assert minute(c, snaps, day, "09:21").woken["chain"][0].startswith("TASK")


def test_pacing_the_lead_runs_at_most_every_few_minutes_and_chases_only_old_questions(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    n = d.called().count("lead")
    c.board.post("opus", "ORDER", "TASK: Re-check the walls.", at("09:21"), to="chain")
    r = minute(c, snaps, day, "09:21")                               # a review, but the lead ran at 09:20
    assert r.lead is None and d.called().count("lead") == n and c.board.get("lead_due")
    r = minute(c, snaps, day, "09:25")
    assert isinstance(r.lead, dict) and not c.board.get("lead_due")
    ask = c.board.post("price", "ASK", "Banks?", at("09:25"), to="breadth")
    c.board.post("chain", "OBS", "Banks matter here too.", at("09:26"), re=ask)    # a thread the lead sees
    d.lead = {"chase": [{"k": "ASK", "to": "breadth", "re": ask, "say": "Still open."}]}
    c._run_lead(MARKET, at("09:27"), [])
    assert not [m for m in c.board.messages() if m["f"] == "lead" and m["k"] == "ASK"]
    assert "asked under 5 minutes ago" in c.board.rejects()[-1]["error"]


def test_no_agent_is_shown_the_numbers_about_holding_to_the_flat(tmp_path):
    c, d, snaps, day = make(tmp_path)
    d.ideas = [IDEA]
    minute(c, snaps, day, "09:20")
    minute(c, snaps, day, "09:21")                                    # built: the risk officer writes its card
    idea = c.ideas.live()[0]
    assert idea.cand["today"]["POP_PCT"]                              # Python keeps them
    c.ideas.arm(idea.id, at("09:21"))
    c.ensure_cards(MARKET, at("09:21"), [idea.id])                    # the risk officer's check
    c.board.post("price", "ASK", "Next?", at("09:22"), to="strategist")
    c._run_strategist({**MARKET, "MENU": []}, at("09:25"), ["ASK"])
    c.decide(Trigger("DECISION", ["TEST"]), MARKET, {idea.id: {"enterable": True}}, set(), at("09:31"))
    seats = {r for r, _ in d.calls}
    assert {"strategist", "risk", "devil", "opus"} <= seats
    for role, packet in d.calls:
        text = json.dumps(packet)
        for word in ("POP_PCT", "TARGET_MOVE_PTS", "PNL_SPOT_UNCHANGED", "PNL_UP_1SD"):
            assert word not in text, (role, word)
    rows = [p for r, p in d.calls if r == "opus"][-1]["IDEAS"]
    assert rows[0]["cand"]["today"] == {"FLAT_AT": "15:15", "PNL_PER_PT": 7.5}


def test_every_seat_reads_a_review_whole(tmp_path):
    c, d, snaps, day = make(tmp_path)
    review = ("Spot holds above VWAP. " + "The second point is the one that matters to the desk. " * 8).strip()
    d.extra["price"] = {"rationale": review}
    minute(c, snaps, day, "09:20")
    assert c.board.notebook("price")["view"] == review
    assert c.mesh.lens("chain", MARKET, [])["TAPE"]["price"][4] == review     # another seat
    assert c.mesh.lens("price", MARKET, [])["NOTEBOOK"]["view"] == review     # its own, back to it
    c._run_lead(MARKET, at("09:21"), ["after reviews"])
    assert [p for r, p in d.calls if r == "lead"][-1]["TAPE"]["price"][4] == review
    packet = c._desk_view(Trigger("DECISION", []), MARKET, [], set(), at("09:31"), None)
    assert packet["DESK"]["price"]["view"] == review                  # the head trader


def armed_idea_with_challenges(tmp_path):
    c, d, snaps, day = make(tmp_path)
    d.ideas = [IDEA]
    minute(c, snaps, day, "09:20")
    minute(c, snaps, day, "09:21")
    idea = c.ideas.live()[0]
    c.ideas.arm(idea.id, at("09:29"))
    ch = c.board.post("chain", "CHALLENGE", "The put wall is thinning.", at("09:29"), to="strategist", re=idea.thread)
    sup = c.board.post("vol", "SUPPORT", "Premium is fair for this.", at("09:29"), to="strategist", re=idea.thread)
    return c, d, idea, ch, sup


def test_the_head_trader_reads_the_arguments_and_their_answers_before_it_rules(tmp_path):
    c, d, idea, ch, sup = armed_idea_with_challenges(tmp_path)
    d.answers = "Writers added at the next strike: the floor moved, it did not go."
    c.decide(Trigger("DECISION", ["IDEA i1 ARMED"]), MARKET, offers(c.ideas), set(), at("09:31"))
    order = d.called()
    assert order.index("devil") < order.index("answers") < order.index("opus")
    row = next(r for r in [p for r, p in d.calls if r == "opus"][-1]["IDEAS"] if r["id"] == idea.id)
    talk = {t["from"]: t for t in row["discussion"]}
    assert talk["chain"]["say"] == "The put wall is thinning." and talk["vol"]["say"] == "Premium is fair for this."
    assert talk["chain"]["answer"]["say"] == d.answers and "answer" not in talk["vol"]
    assert not row.get("unanswered")
    packet = [p for r, p in d.calls if r == "opus"][-1]
    assert packet["DEVIL"]["answer"] == [d.answers]                   # the attack, with its reply
    assert c.ideas.get(idea.id).status == "ARMED"                     # answering cannot change the idea


def test_an_answered_objection_no_longer_wakes_the_author(tmp_path):
    c, d, idea, ch, sup = armed_idea_with_challenges(tmp_path)
    d.answers = "The floor moved, it did not go."
    c.decide(Trigger("DECISION", ["IDEA i1 ARMED"]), MARKET, offers(c.ideas), set(), at("09:31"))
    woken = c.observe(MARKET, at("09:32")).woken.get("strategist", [])
    assert not any("OBJECTION" in r or "CHALLENGE" in r for r in woken)


def test_a_failed_answer_leaves_the_objection_open_and_the_round_goes_on(tmp_path):
    c, d, idea, ch, sup = armed_idea_with_challenges(tmp_path)
    d.answers = None                                                  # the model's reply is unusable
    res = c.decide(Trigger("DECISION", ["IDEA i1 ARMED"]), MARKET, offers(c.ideas), set(), at("09:31"))
    row = next(r for r in [p for r, p in d.calls if r == "opus"][-1]["IDEAS"] if r["id"] == idea.id)
    assert res.decision.action.value == "NO_TRADE" and any(u.startswith(ch) for u in row["unanswered"])
    assert any("not answered" in r["error"] for r in c.board.rejects("strategist"))


def test_nothing_to_enter_means_no_answering_call(tmp_path):
    c, d, snaps, day = make(tmp_path)
    d.ideas = [IDEA]
    minute(c, snaps, day, "09:20")
    minute(c, snaps, day, "09:21")
    c.decide(Trigger("DECISION", ["HEARTBEAT"]), MARKET, {c.ideas.live()[0].id: {"enterable": "tracked"}}, set(), at("09:31"))
    assert "answers" not in d.called()


def test_a_trend_flip_with_a_trade_open_does_not_break_the_minute(tmp_path):
    """Replay of 30 Oct, 3 Nov: observe raised at 11:25 and 11:34 and that minute's wakes and orders were lost."""
    c, d, snaps, day = make(tmp_path)
    position = {"S6:X": {"IDEA": "i1", "LOTS": 1, "NET_MTM": 10.0, "PEAK": 12.0}}
    up = {**MARKET, "POSITIONS": position, "REGIME": {**MARKET["REGIME"], "TREND": "UP"}}
    down = {**up, "REGIME": {**MARKET["REGIME"], "TREND": "DOWN"}}
    c.board.put("opening_opus", at("09:25").isoformat())
    ans = c.board.post("chain", "ANSWER", "The wall holds.", at("09:30"), to="manager")
    c.observe(up, at("09:30"), {"S6:X"})
    for t in ("09:31", "09:32", "09:33"):
        woken = c.observe(down, at(t), {"S6:X"}).woken
    assert any(r.startswith("REGIME REGIME.TREND") for r in woken["manager"])
    assert f"ANSWER {ans} from chain" in woken["manager"]


def test_a_queued_reason_is_checked_again_just_before_the_call(tmp_path):
    """The specialists' run can take a minute; the strategist's last call may land during it, having read the message."""
    c, d, snaps, day = make(tmp_path)
    ch = c.board.post("vol", "CHALLENGE", "Short vol at a discount.", at("09:30"), to="strategist")
    c._strat_wake, c._wakes = [f"OBJECTION {ch} from vol on your idea: answer it (ANSWER, re {ch})"], {"price": ["HEARTBEAT"]}
    inner = c.analyst

    def landing(system, user, schema):
        c._mark_ids("strategist", {ch})
        return inner(system, user, schema)
    c.analyst = landing
    c.work(MARKET, at("09:31"), wait_lead=True)
    c.wait_strategist()
    assert "price" in d.called() and "strategist" not in d.called()


def inbox_of(packet):
    box = packet["DESK"]["INBOX"]
    return {m["id"]: m["say"] for th in (box if isinstance(box, list) else []) for m in th.get("msgs", [])}


def test_the_strategist_reads_a_challenge_on_its_idea_however_busy_the_desk(tmp_path):
    c, d, snaps, day = make(tmp_path)
    d.ideas = [IDEA]
    minute(c, snaps, day, "09:20")                                   # the strategist proposes, starting a thread
    idea = c.ideas.live()[0]
    ch = c.board.post("vol", "CHALLENGE", "Short vol at a discount.", at("09:21"), to="strategist", re=idea.thread)
    for i in range(8):                                               # the desk moves on; the challenge stays
        c.board.post("price", "OBS", f"Note {chr(65 + i)}.", at("09:22"))
    d.extra["strategist"] = {"post": [{"k": "ANSWER", "re": ch, "say": "The trade is mostly delta."}]}
    c._run_strategist(MARKET, at("09:23"), ["HEARTBEAT"])            # not named in the wake: its idea row owes it
    p = [p for r, p in d.calls if r == "strategist"][-1]
    assert inbox_of(p)[ch] == "Short vol at a discount."
    assert f"{ch} vol" in p["IDEAS"]["LIVE"][0]["unanswered"]
    assert [m for m in c.board.messages() if m["f"] == "strategist" and m["k"] == "ANSWER" and m["re"] == ch]


def test_a_wake_always_comes_with_the_text_of_the_message_it_names(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    ch = c.board.post("vol", "CHALLENGE", "Puts are not defended.", at("09:21"), to="chain")
    for i in range(8):
        c.board.post("price", "OBS", f"Note {chr(65 + i)}.", at("09:21"), to="chain")
    assert f"CHALLENGE {ch} from vol" in minute(c, snaps, day, "09:24").woken["chain"]
    assert inbox_of([p for r, p in d.calls if r == "chain"][-1])[ch] == "Puts are not defended."


def test_a_reply_to_a_message_the_agent_cannot_read_is_dropped_and_logged(tmp_path):
    c, d, snaps, day = make(tmp_path)
    other = c.board.post("vol", "ASK", "Is this yours to see?", at("09:21"), to="chain")
    d.extra["strategist"] = {"post": [{"k": "ANSWER", "re": other, "say": "A guess at what you said."}]}
    c._run_strategist(MARKET, at("09:23"), ["HEARTBEAT"])
    assert not [m for m in c.board.messages() if m["f"] == "strategist" and m["k"] == "ANSWER"]
    assert "unknown message" in c.board.rejects("strategist")[0]["error"]


def test_only_what_a_packet_showed_counts_as_read(tmp_path):
    c, d, snaps, day = make(tmp_path)
    notes = [c.board.post("vol", "OBS", f"Note {chr(65 + i)}.", at("09:21"), to="price") for i in range(8)]
    c._run({"price": ["HEARTBEAT"]}, MARKET, at("09:22"))
    first = set(inbox_of([p for r, p in d.calls if r == "price"][-1]))
    assert len(first) == 6 and c._read("price") == first
    c._run({"price": ["HEARTBEAT"]}, MARKET, at("09:23"))
    assert set(notes) - first <= set(inbox_of([p for r, p in d.calls if r == "price"][-1]))
    assert c._read("price") >= set(notes)
    c.board.post("vol", "ASK", "Still there?", at("09:24"), to="breadth")
    d.abstain = {"breadth"}
    c._run({"breadth": ["HEARTBEAT"]}, MARKET, at("09:25"))
    assert c._read("breadth") == set()                               # a failed reply reads nothing


def test_nobody_is_woken_to_answer_for_an_idea_that_has_ended(tmp_path):
    c, d, snaps, day = make(tmp_path)
    d.ideas = [IDEA]
    minute(c, snaps, day, "09:20")
    idea = c.ideas.live()[0]
    # Queued while the idea was alive, gone by the time the agents run.
    ch = c.board.post("vol", "CHALLENGE", "Short vol at a discount.", at("09:24"), to="strategist", re=idea.thread)
    ask = c.board.post("strategist", "ASK", "Does it still fit?", at("09:24"), to="chain", re=idea.thread)
    woken = c.observe(MARKET, at("09:24")).woken
    assert f"ASK {ask} from strategist" in woken["chain"] and any(ch in r for r in woken["strategist"])
    c.ideas.kill(idea.id, at("09:24"), "strategist")
    before = len(d.calls)
    c.work(MARKET, at("09:24"), wait_lead=True)
    c.wait_strategist()
    assert "chain" not in [r for r, _ in d.calls[before:]]
    packets = [p for r, p in d.calls[before:] if r == "strategist"]
    assert all(not any(ch in w for w in p["DESK"]["WAKE"]) for p in packets)
    # And a new message on its thread wakes nobody.
    late = c.board.post("vol", "CHALLENGE", "One more thing.", at("09:25"), to="strategist", re=idea.thread)
    assert not any(late in r for r in c.observe(MARKET, at("09:25")).woken.get("strategist", []))


def test_an_objection_to_the_strategists_idea_wakes_it_at_once(tmp_path):
    c, d, snaps, day = make(tmp_path)                                 # reply gap 3 minutes
    d.ideas = [IDEA]
    minute(c, snaps, day, "09:20")                                   # the strategist proposes i1
    thread = c.ideas.live()[0].thread
    ch = c.board.post("vol", "CHALLENGE", "Short vol at a discount.", at("09:21"), to="strategist", re=thread)
    woken = minute(c, snaps, day, "09:21").woken
    assert woken["strategist"] == [f"OBJECTION {ch} from vol on your idea: answer it (ANSWER, re {ch})"]
    c.board.post("price", "ASK", "Is the trigger still right?", at("09:22"), to="strategist")
    assert "strategist" not in minute(c, snaps, day, "09:22").woken  # a plain question waits for the gap


def test_the_strategist_keeps_a_notebook_sits_on_the_tape_and_is_woken_by_its_watch(tmp_path):
    """The strategist is an agent of the mesh like the specialists: its bias is its stance on the
    tape, its hypotheses come back to it, and its watch wakes it when its setup forms."""
    c, d, snaps, day = make(tmp_path)
    c.board.put("opening_opus", at("09:25").isoformat())                # watches go live at once
    hyp = [{"text": "A push through VWAP from below would start the up-leg.", "kill_ref": "PX.ADX_15M"}]
    d.extra["strategist"] = {"bias": "BEAR", "hypotheses": hyp,
                             "watches": [{"feature": "PX.SPOT", "op": "<", "threshold_ref": "PX.VWAP",
                                          "note": "my setup forms"}],
                             "post": [{"k": "OBS", "say": f"Note {n}."} for n in range(3)]}
    minute(c, snaps, day, "09:20")
    nb = c.board.notebook("strategist")
    assert nb["stance"] == "BEAR" and nb["hyp"] == [[hyp[0]["text"], "PX.ADX_15M"]]
    assert len([m for m in c.board.messages() if m["f"] == "strategist" and m["k"] == "OBS"]) == 3
    [w] = c.watches.all("LIVE", "strategist")
    # The specialists and the lead see its stance on the tape.
    assert c.mesh.lens("price", MARKET, ["PX"])["TAPE"]["strategist"][0] == "BEAR"
    c._run_lead(MARKET, at("09:20"), ["after the strategist"])          # it ran beside the lane at 09:20
    lead = [p for r, p in d.calls if r == "lead"][-1]
    assert lead["TAPE"]["strategist"][0] == "BEAR"
    # Spot drops under VWAP: its watch fires and wakes it, with its notebook in its packet.
    below = {**MARKET, "PX": {**MARKET["PX"], "SPOT": 25470.0}}
    woken = {}
    for t in ("09:21", "09:22", "09:23"):
        woken = minute(c, snaps, day, t, market=below).woken
        if "strategist" in woken:
            break
    wake = f"WATCH {w.describe()} fired. {w.note}" if w.note else f"WATCH {w.describe()} fired"
    assert woken["strategist"] == [wake]
    packet = [p for r, p in d.calls if r == "strategist"][-1]
    assert packet["DESK"]["NOTEBOOK"]["hyp"] == [[hyp[0]["text"], "PX.ADX_15M"]]
    assert packet["DESK"]["WAKE"] == [wake]
    # The board's "Watch ... fired" post is not repeated in its INBOX (WAKE already says it) ...
    inbox = packet["DESK"]["INBOX"]
    assert not any(m["say"].startswith("Watch ") for th in (inbox if isinstance(inbox, list) else [])
                   for m in th.get("msgs", []))
    # ... but it stays on the board for the head trader, the lead and the log.
    assert any(m["f"] == "python" and m["say"].startswith("Watch ") and m["to"] == "strategist"
               for m in c.board.messages())


def test_the_risk_officer_sits_on_the_tape_and_answers_a_challenge_on_its_card(tmp_path):
    c, d, snaps, day = make(tmp_path)
    d.ideas = [IDEA]
    minute(c, snaps, day, "09:20")                                   # the strategist proposes i1
    minute(c, snaps, day, "09:21")                                   # built
    minute(c, snaps, day, "09:22")                                   # armed; the risk officer checks its card
    card = c.ideas.get(IID).card_set
    assert card["verdict"] == "GO" and c.board.message(card["msg"])["f"] == "risk"
    assert c.mesh.lens("price", MARKET, ["PX"])["TAPE"]["risk"][0] == "ONE"     # its appetite
    ch = c.board.post("chain", "CHALLENGE", "The stop sits on the put wall.", at("09:23"), to="risk", re=card["msg"])
    woken = c.observe(MARKET, at("09:23")).woken
    assert woken["risk"] == [f"OBJECTION {ch} from chain on your card: answer it (ANSWER, re {ch})"]


def test_head_trader_is_told_why_the_devil_did_not_run():
    from desk.agents.conductor import _no_devil

    assert "opening" in _no_devil(Trigger("OPENING", []), None)
    assert "move's direction" in _no_devil(Trigger("DECISION", ["MOVE: spot"]), "MOVE: spot")
    assert _no_devil(Trigger("DECISION", ["HEARTBEAT"]), None) == "NOT RUN: no live idea to attack"
    assert Mesh.visible_ids({"INBOX": "none: no new messages for you", "TAPE": "none"}) == set()


def test_the_lead_runs_in_its_own_lane_and_its_escalation_counts_at_the_next_work(tmp_path):
    import threading

    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    c.decide(Trigger("OPENING", []), MARKET, {}, set(), at("09:25"))
    gate, inner = threading.Event(), d.analyst

    def slow_lead(system, user, schema):
        if "desk lead (chief of staff)" in system:
            gate.wait(5)
        return inner(system, user, schema)

    c.analyst = c.lead_llm = slow_lead                               # the lead has its own transport (its timeout)
    d.lead = {"escalate": "Price and chain split on the wall."}
    c.board.put("lead_due", True)
    r = c.work(MARKET, at("09:40"))                                  # returns with the lead still writing
    assert c.lead_busy and r.lead is None
    gate.set()
    c.wait_lead()
    r = c.work(MARKET, at("09:41"))
    assert r.lead["escalate"] and any(x.startswith("ESCALATE") for x in r.trigger.reasons)


def test_before_a_request_the_devil_runs_while_the_lead_writes(tmp_path):
    import threading

    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    c.decide(Trigger("OPENING", []), MARKET, {}, set(), at("09:25"))
    armed(c.ideas, at("09:30"))                                      # the devil's target
    both, inner = threading.Barrier(2, timeout=5), d.analyst

    def meet(system, user, schema):
        if "desk lead (chief of staff)" in system or "Role: devil's advocate" in system:
            both.wait()                                              # each waits for the other: only if parallel
        return inner(system, user, schema)

    c.analyst = c.lead_llm = meet                                      # the lead has its own transport (its timeout)
    c.board.put("lead_due", True)
    n = len(d.calls)
    c.decide(Trigger("DECISION", ["HEARTBEAT"]), MARKET, offers(c.ideas), set(), at("09:31"))
    assert {"lead", "devil"} <= set(d.called(n)) and not c.lead_busy and c._take_lead() is None


def test_the_lead_and_the_risk_officer_get_their_own_longer_timeout(tmp_path):
    """30 Oct: the lead timed out 4 times and the risk officer once at the analysts' 90 s. They now
    get their own budget like the strategist; the specialists keep the analysts' transport."""
    class Timed:
        def __init__(self, seconds=None):
            self.seconds = seconds

        def with_timeout(self, seconds):
            return Timed(seconds)

    analyst = Timed()
    cfg = MeshConfig(lead_timeout_s=180, risk_timeout_s=180, strategist_timeout_s=180)
    c = Conductor(Board(tmp_path / "desk.db", DAY.date()), Mesh(Board(tmp_path / "desk.db", DAY.date()), SnapshotLog()),
                  Watches(tmp_path / "desk.db", DAY.date()), analyst, Desk().trader, None, cfg)
    assert (c.lead_llm.seconds, c.risk_llm.seconds, c.strategist_llm.seconds) == (180, 180, 180)
    assert c.analyst is analyst and analyst.seconds is None
    assert (MeshConfig().lead_timeout_s, MeshConfig().risk_timeout_s) == (180.0, 180.0)
