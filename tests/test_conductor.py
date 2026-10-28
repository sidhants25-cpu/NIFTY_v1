import json
from datetime import datetime

from desk.agents.conductor import Conductor, MeshConfig
from desk.agents.daycontext import DayContext
from desk.agents.mesh import Mesh
from desk.agents.schemas import TraderDecision
from desk.board import Board
from desk.history import SnapshotLog
from desk.watches import Watches
from tests.test_agents import CID, MARKET, TICKET, fake_builder

DAY = datetime(2026, 10, 28)
PLAN = {"for": "2026-10-28", "lean": "UP", "lv": [["S1", 25400.0, "support"]],
        "sc": [{"id": "UP_TREND", "if": [["PX.ADX_15M", ">", 30.0]], "fav": ["S4"], "avoid": [], "note": ""}]}
MARKERS = {"price": "price and futures analyst", "chain": "options-chain analyst",
           "vol": "volatility and event analyst", "breadth": "breadth analyst", "devil": "devil's advocate"}
FIELDS = {"price": {"bias": "BULL"},
          "chain": {"bias": "BULL", "support_ref": "PUT_WALL_1", "positioning": "PUT_SUPPORTED", "favour": ["S4"]},
          "vol": {"vol_view": "SELL_PREMIUM", "event_flags": [], "recommend_size": "FULL"},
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
        self.decision: dict = {"action": "NO_TRADE", "candidate_id": None, "size_choice": "NONE",
                               "thesis": "Waiting for the range.", "invalidation": "n/a"}

    def analyst(self, system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        if "desk lead (chief of staff)" in system:
            self.calls.append(("lead", packet))
            return json.dumps({"desk_so_far": "Quiet open.", "threads": [], "agree": "Desk leans bullish.",
                               "escalate": None, "chase": [], **self.lead})
        role = next(r for r, m in MARKERS.items() if f"Role: {m}" in system)
        self.calls.append((role, packet))
        if role in self.abstain:
            return "{}"
        base = {"conviction": "MED", "evidence": ["REGIME.TREND"], "headline": f"{role} headline.",
                "rationale": f"{role} read."}
        if role == "devil":
            target = packet["TARGET"]["ID"]
            return json.dumps({**base, "target": target,
                               "strongest_objection_ref": "PX.VWAP" if target == "VIEW" else "TARGET.max_loss"})
        return json.dumps({**base, **FIELDS[role], **self.extra.pop(role, {})})

    def trader(self, system, user, schema):
        self.calls.append(("opus", json.loads(user.split("\n\nYour previous reply")[0])))
        return json.dumps(self.decision)

    def called(self, since=0):
        return [r for r, _ in self.calls[since:]]


def make(tmp_path):
    board = Board(tmp_path / "desk.db", DAY.date())
    snaps = SnapshotLog()
    day = DayContext(tmp_path / "state.json", DAY.date(), PLAN)
    d = Desk()
    c = Conductor(board, Mesh(board, snaps), Watches(tmp_path / "desk.db", DAY.date()), d.analyst, d.trader,
                  day, MeshConfig())
    return c, d, snaps, day


def minute(c, snaps, day, t, market=MARKET, open_ids=frozenset()):
    snaps.append(at(t), market)
    day.update_scenarios(market, at(t))
    return c.tick(market, at(t), set(open_ids))


def test_opening_sequence_watches_and_first_decision(tmp_path):
    c, d, snaps, day = make(tmp_path)
    assert minute(c, snaps, day, "09:19").woken == {}
    d.extra["chain"] = {"watches": [{"feature": "PX.SPOT", "op": "<", "threshold_ref": "OC.PUT_WALLS.PUT_WALL_1",
                                     "note": "puts give way"}]}
    r = minute(c, snaps, day, "09:20")
    assert sorted(r.woken) == ["breadth", "chain", "price", "vol"] and r.woken["price"][0].startswith("OPENING")
    assert d.called()[-1] == "lead" and c.board.desk_so_far() == "Quiet open."
    assert [w.status for w in c.watches.all()] == ["PROPOSED"]                    # live once the head trader approves
    assert minute(c, snaps, day, "09:21").woken == {}                             # nobody has a reason

    r = minute(c, snaps, day, "09:25")
    assert r.trigger.kind == "OPENING"
    d.decision = {**d.decision, "working_view": "Lean up while PUT_WALL_1 holds."}
    res = c.decide(r.trigger, MARKET, set(), at("09:25"), builder=fake_builder())
    opus = d.calls[-1][1]
    assert opus["HEADER"]["KIND"] == "OPENING" and "IDEA" not in opus and "DEVIL" not in opus
    assert opus["DESK"]["COVERAGE"] == 4 and opus["WATCHES"][0][0] == "w1"         # proposed, for approval
    assert res.decision.action.value == "NO_TRADE"
    c.board.post("opus", "ORDER", "APPROVE: all", at("09:26"))
    c.board.post("opus", "ORDER", "MANDATE: Watch the put writers at PUT_WALL_1.", at("09:26"), to="chain")

    n = len(d.calls)
    d.lead = {"idea": TICKET, "idea_why": "chain and vol back it."}
    r = minute(c, snaps, day, "09:30")
    assert c.watches.get("w1").status == "LIVE" and c.board.notebook("chain")["mandate"].startswith("Watch")
    assert r.trigger.kind == "DECISION" and "FIRST: opening range complete" in r.trigger.reasons
    d.decision = {"action": "ENTER", "trade": TICKET, "size_choice": "FULL", "thesis": "Puts defended.",
                  "invalidation": "Spot below PUT_WALL_1.", "scenario_id": "UP_TREND",
                  "inval": [{"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}]}
    res = c.decide(r.trigger, MARKET, set(), at("09:30"), builder=fake_builder())
    called = d.called(n)
    assert {"price", "chain", "vol", "breadth"} <= set(called) and "devil" in called   # refreshed, then attacked
    devil_packet = next(p for r_, p in reversed(d.calls) if r_ == "devil")
    assert devil_packet["TARGET"]["ID"] == CID and devil_packet["TARGET"]["TICKET"].startswith("S4 BULL")
    opus = d.calls[-1][1]
    # The head trader reads the desk's work: whole reads, the tally, the levels, the priced idea, the devil.
    chain = opus["DESK"]["chain"]
    assert chain["stance"] == "BULL" and chain["headline"] == "chain headline." and chain["why"] == "chain read."
    assert chain["sup"] == ["OC.PUT_WALLS.PUT_WALL_1", 25400.0] and chain["evidence"] == {"REGIME.TREND": ["UP", "UP"]}
    assert opus["DESK"]["TALLY"] == {"S4": "+chain"} and opus["DESK"]["LEVELS"]["S"] == [["OC.PUT_WALLS.PUT_WALL_1", 25400.0, "chain"]]
    assert opus["IDEA"]["id"] == CID and opus["IDEA"]["ticket"].startswith("S4 BULL") and opus["IDEA"]["lots"] == 1
    assert opus["DEVIL"]["on"] == CID and opus["DEVIL"]["says"] == "devil headline."
    assert opus["TAPE"]["PX.SPOT"] == 25512.35 and opus["BRIEF"]["agree"] == "Desk leans bullish."
    assert "MARKET" not in opus and "CANDIDATES" not in opus
    assert res.decision.action.value == "ENTER" and res.decision.candidate_id == CID and res.package.lots == 1
    assert res.decision.inval[0].threshold == "OC.PUT_WALLS.PUT_WALL_1"
    assert c.coverage(at("09:31")) == 4 and c.fits_off(res.decision) is None

    # The trade's invalidation becomes a POSITION watch owned by price, checked every minute.
    [pw] = c.position_watches(res.decision, CID, MARKET, at("09:31"))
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
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    r = minute(c, snaps, day, "09:25")
    c.decide(r.trigger, MARKET, set(), at("09:25"), builder=fake_builder())
    r = minute(c, snaps, day, "09:30")
    c.decide(r.trigger, MARKET, set(), at("09:30"), builder=fake_builder())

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
    assert set(r.woken) == {"price", "chain"} and r.trigger is None               # held: last request 09:30
    r = minute(c, snaps, day, "09:35", turned)
    assert r.trigger and "REGIME.TREND UP -> RANGE" in r.trigger.reasons and r.woken == {}

    d.abstain.add("vol")
    n = len(d.calls)
    r = minute(c, snaps, day, "09:45", turned)
    assert r.woken == {"vol": ["HEARTBEAT"]}                                    # 15 minutes after the 09:30 refresh
    minute(c, snaps, day, "09:46", turned)
    assert d.called(n).count("vol") == 2      # one wake and its one bounce; an abstainer is not re-called each minute
    assert c.coverage(at("09:59")) == 4 and c.coverage(at("10:01")) == 3       # vol's read is from 09:30


def test_trader_cannot_trade_at_the_opening_and_held_requests_return(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    r = minute(c, snaps, day, "09:25")
    d.decision = {"action": "ENTER", "trade": TICKET, "size_choice": "FULL", "thesis": "Early.", "invalidation": "n/a"}
    res = c.decide(r.trigger, MARKET, set(), at("09:25"), builder=fake_builder())
    assert res.decision.action.value == "NO_TRADE"
    r = minute(c, snaps, day, "09:30")
    c.hold(r.trigger)                                                             # a request was still open
    r = minute(c, snaps, day, "09:31")
    assert r.trigger and "FIRST: opening range complete" in r.trigger.reasons


def test_fits_off_when_the_scenario_turns_off(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    c.decide(minute(c, snaps, day, "09:25").trigger, MARKET, set(), at("09:25"))
    c.decide(minute(c, snaps, day, "09:30").trigger, MARKET, set(), at("09:30"), builder=fake_builder())
    enter = TraderDecision(action="ENTER", trade=TICKET, size_choice="FULL", thesis="t", invalidation="i",
                           scenario_id="UP_TREND")
    assert c.fits_off(enter) is None                                    # ACTIVE when asked, and still
    flat = json.loads(json.dumps(MARKET))
    flat["PX"]["ADX_15M"] = 18.0
    day.update_scenarios(flat, at("09:31"))
    assert c.fits_off(enter) == "UP_TREND"
    assert c.fits_off(enter.model_copy(update={"scenario_id": None})) is None


def test_position_invalidation_reaches_the_head_trader_without_waiting_for_the_models(tmp_path):
    c, d, snaps, day = make(tmp_path)
    minute(c, snaps, day, "09:20")
    c.decide(minute(c, snaps, day, "09:25").trigger, MARKET, set(), at("09:25"))
    enter = TraderDecision(action="ENTER", trade=TICKET, candidate_id=CID, size_choice="FULL", thesis="t",
                           invalidation="i", inval=[{"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}])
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
    c.decide(minute(c, snaps, day, "09:25").trigger, MARKET, set(), at("09:25"))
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
