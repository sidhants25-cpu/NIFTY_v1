"""Trade ideas (desk.ideas): building from anchors, rejections, the lifecycle and caps, the
strategist's seat in the conductor, and the exits of a position entered from one."""
import json
from dataclasses import asdict
from datetime import datetime

import pytest

from desk.agents.conductor import Conductor, MeshConfig
from desk.agents.mesh import Mesh
from desk.agents.schemas import StrategistReply
from desk.agents.validator import AgentOutputError, flatten, validate
from desk.board import Board
from desk.ideas import MENU_SHAPES, IdeaBook, build, conditions, menu, own_target, spec_error
from desk.paper import Position, exit_signal
from desk.strategies import Context, candidate_from_dict, load_costs, make_leg
from desk.watches import Watches
from tests.test_agents import CAND, IDEA, MARKET, armed
from tests.test_snapshot import inputs  # noqa: F401  (fixture)
from tests.test_strategies import SPOT, T, synthetic_chain

NOW = datetime(2026, 10, 28, 11, 0)
VALUES = {"OC.ATM_STRIKE": 25500.0, "OC.CALL_WALLS.CALL_WALL_1": 25700.0, "OC.PUT_WALLS.PUT_WALL_1": 25300.0,
          "OC.MAX_PAIN": 25500.0, "PX.SPOT": SPOT, "PX.VWAP": 25480.0, "PX.OR_HIGH": 25540.0,
          "PLAN_LEVELS.LEVELS": [["R1", 25640.0], ["S1", 25360.0]]}


def at(hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return NOW.replace(hour=h, minute=m)


@pytest.fixture
def costs():
    return load_costs()


def ctx(**kw) -> Context:
    """The desk's pricing context at 11:00 with four hours to the flat (today's numbers included)."""
    base = dict(spot=SPOT, t_years=T, atm_iv=0.13, lot_size=75, max_loss_per_trade=10000, max_lots=4,
                forward=SPOT, rate=0.0, t_at_flat=T - 4.25 / 24 / 365, session_left=255 / (375 * 252), flat_at="15:15")
    return Context(**{**base, **kw})


def spec(family="S3", direction="BULL", legs=None, **kw):
    legs = legs or [("BUY", "CE", "OC.ATM_STRIKE", 0), ("SELL", "CE", "OC.CALL_WALLS.CALL_WALL_1", 0)]
    out = {"thesis": "BREAKOUT_UP", "family": family, "direction": direction,
           "legs": [{"action": a, "side": s, "at": f, "steps": n} for a, s, f, n in legs],
           "trigger": [], "invalidation": [{"feature": "PX.SPOT", "op": "<", "threshold": "PX.VWAP"}],
           "target": [], "why": "w", "refs": [], "revises": None, "replaces": None}
    return {**out, **kw}


# --- building ---------------------------------------------------------------------------

def test_build_snaps_anchors_to_listed_strikes_and_prices_like_the_grid(costs):
    chain = synthetic_chain()
    cand, why = build(spec(), chain, VALUES, ctx(), costs, "2026-11-03")
    assert why is None and cand.candidate_id == "S3:2026-11-03:B25500CE/S25700CE"
    assert cand.lots >= 1 and cand.today["FLAT_AT"] == "15:15" and cand.max_loss <= 10000
    # Priced from the same quotes the grid uses: asks for buys, bids for sells.
    assert [l.price for l in cand.legs] == [make_leg(chain, 25500, "CE", "BUY").price,
                                            make_leg(chain, 25700, "CE", "SELL").price]
    # steps move along the listed strikes; a plan level is an anchor too; legs come in the grid's order.
    moved, _ = build(spec(legs=[("SELL", "CE", "PLAN_LEVELS.LEVELS[0]", 1), ("BUY", "CE", "OC.ATM_STRIKE", -1)]),
                     chain, VALUES, ctx(), costs, "2026-11-03")
    assert moved.candidate_id == "S3:2026-11-03:B25450CE/S25700CE"


def test_build_rejections_carry_the_reason_and_pythons_numbers(costs):
    chain = synthetic_chain()
    c = ctx()

    def why(s, **kw):
        cand, reason = build(s, kw.pop("chain", chain), kw.pop("values", VALUES), kw.pop("ctx", c), costs,
                             "2026-11-03", **kw)
        assert cand is None
        return reason
    assert why(spec(legs=[("BUY", "CE", "PX.PREV_HIGH", 0), ("SELL", "CE", "OC.ATM_STRIKE", 4)])) \
        == "anchor PX.PREV_HIGH has no value now"
    assert "off the quoted chain" in why(spec(legs=[("BUY", "CE", "OC.ATM_STRIKE", 0),
                                                    ("SELL", "CE", "OC.CALL_WALLS.CALL_WALL_1", 5)]),
                                         values={**VALUES, "OC.CALL_WALLS.CALL_WALL_1": 26500.0})
    assert why(spec(), streamable={"K25500CE"}) == "25700CE is not on the live feed"
    assert why(spec(legs=[("BUY", "CE", "OC.CALL_WALLS.CALL_WALL_1", 0), ("SELL", "CE", "OC.ATM_STRIKE", 0)])) \
        .startswith("a BULL debit spread buys below the strike it sells (BUY 25700 SELL 25500)")
    assert why(spec(legs=[("BUY", "CE", "OC.ATM_STRIKE", 0), ("SELL", "CE", "OC.MAX_PAIN", 0)])) \
        .startswith("a BULL debit spread")                                       # one strike: no spread
    assert why(spec(), ctx=ctx(max_loss_per_trade=500)).startswith("1 lot's expiry worst case exceeds the per-trade cap")
    assert "expiry worst case" in why(spec(), ctx=ctx(max_loss_per_trade=500))  # with Python's numbers
    # No more fixed filters: a narrow debit spread (reward:risk under 1.5) and a far credit spread
    # build; their Trade Card says what each risks at its stop and the win rate it needs.
    narrow, ok = build(spec(legs=[("BUY", "CE", "OC.ATM_STRIKE", 0), ("SELL", "CE", "OC.ATM_STRIKE", 1)]),
                       chain, VALUES, c, costs, "2026-11-03", per_lot_limit=3000)
    assert ok is None and narrow.reward_risk < 1.5 and narrow.card["win_rate_needed"] > 0
    far = spec("S4", "BULL", [("SELL", "PE", "OC.PUT_WALLS.PUT_WALL_1", -4), ("BUY", "PE", "OC.PUT_WALLS.PUT_WALL_1", -6)])
    cand, ok = build(far, chain, VALUES, c, costs, "2026-11-03")
    assert ok is None and cand.strategy == "S4" and cand.lots == 1
    # The VWAP invalidation (20 points away) is inside the noise: the card's stop comes from the normal move.
    assert narrow.card["src"]["stop"] == "noise" and not narrow.card.get("issues")


def test_the_menu_prices_each_standard_shape_as_its_idea_would_be_built(costs):
    chain = synthetic_chain()
    rows = menu(chain, VALUES, ctx(), costs, "2026-11-03")
    assert [(r["family"], r["direction"]) for r in rows] == [(f, d) for f, d, _ in MENU_SHAPES]
    call = rows[0]
    assert call["legs"] == [{"action": "BUY", "side": "CE", "at": "OC.ATM_STRIKE", "steps": 0}]
    # A row that passes is exactly the idea built from its legs; one that fails says why.
    cand, why = build(spec("S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)]), chain, VALUES, ctx(), costs, "2026-11-03")
    assert call["passes"] is True and call["max_loss"] == cand.max_loss and call["PNL_PER_PT"] == cand.today["PNL_PER_PT"]
    assert not {"POP_PCT", "TARGET", "TARGET_MOVE_PTS", "PNL_UP_1SD"} & set(call)     # not how a trade is managed
    assert call["card"]["loss_at_stop"] > 0 and call["card"]["win_rate_needed"] > 0     # its stop at the normal move
    strict = menu(chain, VALUES, ctx(), costs, "2026-11-03", per_lot_limit=500)
    assert strict[0]["passes"].startswith("card: a lot loses") and "net_premium" in strict[0]
    tiny = menu(chain, VALUES, ctx(max_loss_per_trade=500), costs, "2026-11-03")
    assert tiny[0]["passes"].startswith("1 lot's expiry worst case exceeds the per-trade cap")


def test_spec_shape_is_checked_before_any_strike(costs):
    assert spec_error(spec()) is None
    assert spec_error(spec(direction="NEUTRAL")) == "S3 takes direction BULL or BEAR, not NEUTRAL"
    assert "both PE" in spec_error(spec(direction="BEAR"))                       # a bear debit spread is puts
    condor = spec("S1", "NEUTRAL", [("BUY", "PE", "OC.PUT_WALLS.PUT_WALL_1", -2), ("SELL", "PE", "OC.PUT_WALLS.PUT_WALL_1", 0),
                                    ("SELL", "CE", "OC.CALL_WALLS.CALL_WALL_1", 0), ("BUY", "CE", "OC.CALL_WALLS.CALL_WALL_1", 2)])
    assert spec_error(condor) is None
    assert spec_error({**condor, "legs": condor["legs"][:3]}).startswith("S1 is a bought and a sold put")
    assert spec_error(spec("S5", "LONG_VOL", [("BUY", "CE", "OC.ATM_STRIKE", 0), ("SELL", "PE", "OC.ATM_STRIKE", 0)])) \
        == "S5 buys one call and one put"


def test_s6_buys_one_call_or_one_put_on_the_ideas_side(costs):
    call = spec("S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)])
    assert spec_error(call) is None
    assert spec_error(spec("S6", "BEAR", [("BUY", "PE", "OC.ATM_STRIKE", 0)])) is None
    assert spec_error({**call, "direction": "BEAR"}) == "a BEAR S6 buys one PE and nothing else"
    assert spec_error(spec("S6", "BULL", [("SELL", "CE", "OC.ATM_STRIKE", 0)])) == "a BULL S6 buys one CE and nothing else"
    assert spec_error(spec("S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0), ("BUY", "CE", "OC.ATM_STRIKE", 1)])) \
        == "a BULL S6 buys one CE and nothing else"                             # one leg only: S5 is the straddle
    assert spec_error({**call, "direction": "LONG_VOL"}) == "S6 takes direction BULL or BEAR, not LONG_VOL"


def test_s6_builds_within_two_strikes_of_atm_with_its_premium_exits(costs):
    chain = synthetic_chain()
    cand, why = build(spec("S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 2)]), chain, VALUES, ctx(), costs, "2026-11-03")
    assert why is None and cand.candidate_id == "S6:2026-11-03:B25600CE" and cand.name == "Long call/put"
    assert cand.max_profit is None and cand.max_loss <= 10000                    # risk is the premium; upside open
    t = cand.today
    premium = cand.legs[0].price * cand.lots * cand.lot_size
    assert t["TARGET"] == round(0.5 * premium, 2) and t["STOP"] == round(-0.35 * premium, 2)
    put, why = build(spec("S6", "BEAR", [("BUY", "PE", "PX.VWAP", 0)]), chain, VALUES, ctx(), costs, "2026-11-03")
    assert why is None and put.candidate_id == "S6:2026-11-03:B25500PE" and put.direction == "BEAR"
    far, why = build(spec("S6", "BULL", [("BUY", "CE", "OC.CALL_WALLS.CALL_WALL_1", 0)]), chain, VALUES, ctx(), costs,
                     "2026-11-03")
    assert far is None and why == "S6 buys within 2 strikes of OC.ATM_STRIKE (25500); 25700CE is 4 away"


def test_s6_exits_premium_stop_target_and_time_stop(costs):
    chain = synthetic_chain()
    cand, _ = build(spec("S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)]), chain, VALUES, ctx(), costs, "2026-11-03")
    key = cand.legs[0].instrument_key
    pos = Position(cand, cand.lots, NOW, {key: cand.legs[0].price}, 0.0)
    paid = cand.legs[0].price

    def at_price(px):
        return lambda k: (px, px)
    assert exit_signal(pos, at_price(paid * 1.2), at("11:10"), False) is None
    assert exit_signal(pos, at_price(paid * 1.51), at("11:10"), False) == "target"
    assert exit_signal(pos, at_price(paid * 0.64), at("11:10"), False) == "stop: loss vs debit"
    assert exit_signal(pos, at_price(paid * 0.9), at("11:29"), False) is None
    assert exit_signal(pos, at_price(paid * 0.9), at("11:30"), False) == "time stop: 30 min without progress"
    assert exit_signal(pos, at_price(paid * 1.1), at("11:45"), False) is None   # in profit: no time stop
    # With target conditions of its own the idea's target replaces the +50% (the desk checks them).
    assert not own_target("S6", spec("S6")) and own_target("S6", spec("S6", target=[{"x": 1}]))
    assert own_target("S3", spec()) and not own_target("S5", spec("S5", target=[{"x": 1}]))
    pos.own_target = True
    assert exit_signal(pos, at_price(paid * 1.51), at("11:10"), False) is None
    assert exit_signal(pos, at_price(paid * 0.64), at("11:10"), False) == "stop: loss vs debit"


def test_the_strategists_reply_is_validated_like_every_reply():
    packet = {**MARKET, "PLAN_LEVELS": {"LEVELS": [["S1", 25400.0]]}}
    reply = {"conviction": "MED", "evidence": ["OC.PCR_OI"], "rationale": "Writers defend PUT_WALL_1.", "bias": "BULL",
             "idea": {**IDEA, "legs": [{**IDEA["legs"][0], "at": "PUT_WALL_1"}, {**IDEA["legs"][1], "at": "PLAN_LEVELS.LEVELS[0]"}]}}
    out = validate(reply, StrategistReply, packet)
    assert out.idea.legs[0].at == "OC.PUT_WALLS.PUT_WALL_1"                     # short form resolved
    leg = {**IDEA["legs"][0], "at": "OC.PCR_OI"}
    for bad, err in (({"legs": [leg, IDEA["legs"][1]]}, "not a price level"),
                     ({"legs": [{**leg, "at": "PLAN_LEVELS.LEVELS[3]"}, IDEA["legs"][1]]}, "no such plan level"),
                     ({"direction": "BEAR"}, "both CE"),
                     ({"why": "Spot to 25800 by the close."}, "numbers not present"),
                     ({"trigger": [{"feature": "OC.PCR_OI", "op": ">", "threshold": "VOL.VIX"}]}, "same scale"),
                     ({"trigger": [{"feature": "OC.PCR_OI", "op": ">", "threshold": "1.31"}]}, "not a number in the packet"),
                     ({"invalidation": []}, "schema")):
        with pytest.raises(AgentOutputError, match=err):
            validate({**reply, "idea": {**reply["idea"], **bad}}, StrategistReply, packet)


def test_a_one_leg_s6_idea_passes_the_schema():
    packet = {**MARKET, "PLAN_LEVELS": {"LEVELS": [["S1", 25400.0]]}}
    idea = {**IDEA, "family": "S6", "direction": "BULL", "legs": [{**IDEA["legs"][0], "action": "BUY", "side": "CE"}]}
    out = validate({"conviction": "MED", "evidence": ["OC.PCR_OI"], "rationale": "r", "bias": "BULL", "idea": idea},
                   StrategistReply, packet)
    assert out.idea.family.value == "S6" and len(out.idea.legs) == 1


def test_conditions_and_missing_values():
    conds = [{"feature": "PX.SPOT", "op": ">", "threshold": "PX.VWAP"}, {"feature": "VOL.VIX", "op": "<", "threshold": "14.5"}]
    holds, rows = conditions(conds, {"PX.SPOT": 25512.35, "PX.VWAP": 25480.1, "VOL.VIX": 13.2})
    assert holds is True and rows[0] == ["PX.SPOT", ">", "PX.VWAP", 25512.35, True]
    assert conditions(conds, {"PX.SPOT": 25400.0, "PX.VWAP": 25480.1})[0] is False   # one false is enough
    assert conditions(conds, {"PX.SPOT": 25512.35, "PX.VWAP": 25480.1})[0] is None   # VIX missing: no change
    assert conditions([], {})[0] is True                                             # no trigger: arms at once


# --- the lifecycle and the caps ------------------------------------------------------------

def book_with_board(tmp_path, **kw):
    b = Board(tmp_path / "desk.db", NOW.date())
    return IdeaBook(tmp_path / "desk.db", NOW.date(), board=b, **kw), b


def test_lifecycle_arms_lapses_dies_and_posts_on_its_thread(tmp_path):
    book, b = book_with_board(tmp_path)
    idea = book.propose("strategist", IDEA, at("10:00"))
    book.update(idea.id, thread=b.post("strategist", "IDEA", "i1 ...", at("10:00")))
    book.built(idea.id, candidate_from_dict(CAND), None, at("10:01"))
    assert book.get("i1").status == "TRACKED" and "built: S4:2026-11-03" in b.messages()[-1]["say"]
    up, down = flatten(MARKET), {**flatten(MARKET), "PX.SPOT": 25450.0}
    assert book.evaluate(up, at("10:01")) == []                                  # one snapshot is not enough
    [(i, ev)] = book.evaluate(up, at("10:02"))
    assert ev == "ARMED" and i.trig[0] == ["PX.SPOT", ">", "PX.VWAP", 25512.35, True]
    book.evaluate(down, at("10:03"))
    [(i, ev)] = book.evaluate(down, at("10:04"))                                 # the trigger failed twice
    assert ev == "LAPSED" and i.status == "TRACKED"
    broken = {**flatten(MARKET), "PX.SPOT": 25390.0}                             # below PUT_WALL_1
    book.evaluate(broken, at("10:05"))
    [(i, ev)] = book.evaluate(broken, at("10:06"))
    assert ev == "DEAD" and i.history[-1][2].startswith("invalidation holds: PX.SPOT < OC.PUT_WALLS.PUT_WALL_1")
    assert b.threads()[0]["status"] == "SETTLED"                                 # leaves the inboxes
    assert [x.id for x in book.untold("strategist")] == ["i1"] and book.untold("strategist") == []


def test_a_rejected_idea_may_be_revised_once_and_caps_hold(tmp_path):
    book, _ = book_with_board(tmp_path, max_live=2, max_per_day=4)
    book.propose("strategist", IDEA, at("10:00"))
    book.built("i1", None, "today.POP_PCT 28.1 is under the floor 30.0", at("10:01"))
    assert book.get("i1").status == "REJECTED" and book.get("i1").reject.startswith("today.POP_PCT")
    assert book.check_new({**IDEA, "revises": "i9"}, "strategist") == "revises i9: not a rejected idea of yours"
    book.propose("strategist", {**IDEA, "revises": "i1"}, at("10:02"))
    book.built("i2", None, "still too thin", at("10:03"))
    assert book.untold("strategist") == [book.get("i1")]                          # a failed revision does not wake it again
    assert "revised once" in book.check_new({**IDEA, "revises": "i1"}, "strategist")
    book.propose("strategist", IDEA, at("10:04"))
    assert book.check_new(IDEA, "strategist") is None
    book.propose("strategist", IDEA, at("10:05"))
    assert book.check_new(IDEA, "strategist").startswith("4 ideas proposed today")
    book.max_per_day = None                                                      # no daily cap
    assert book.check_new(IDEA, "strategist").startswith("2 ideas are live (max 2): name the one")
    assert book.check_new(IDEA, "strategist", kills=["i3"]) is None             # a kill in the same reply frees a slot
    new = book.propose("strategist", {**IDEA, "replaces": "i3"}, at("10:06"))
    assert book.get("i3").status == "DEAD" and book.get("i3").history[-1][2] == f"replaced by {new.id}"


def test_slips_in_the_strategists_idea_cost_no_second_call(tmp_path):
    """run5/run6: a second revision and one bad condition each rejected a whole reply. Now the
    slip is dropped and said; only what cannot be fixed bounces."""
    c, o = office(tmp_path)
    bad = {"feature": "OC.PCR_OI", "op": ">", "threshold": "VOL.VIX"}             # not the same scale
    o.replies = [{"idea": IDEA}]
    c._run_strategist(MARKET, at("10:00"), ["TASK m1 from opus"])
    c.ideas.built("i1", None, "today.POP_PCT 21.4 is under the floor 30.0", at("10:01"))
    o.replies = [{"idea": {**IDEA, "revises": "i1", "invalidation": [*IDEA["invalidation"], bad], "target": [bad]}}]
    c._run_strategist(MARKET, at("10:02"), ["IDEA_REJECTED i1"])
    assert len(o.called("strategist")) == 2                                         # no retry
    i2 = c.ideas.get("i2")
    assert i2.spec["revises"] == "i1" and len(i2.spec["invalidation"]) == 1 and i2.spec["target"] == []
    c.ideas.built("i2", None, "still thin", at("10:03"))
    o.replies = [{"idea": {**IDEA, "revises": "i1"}}]                               # i1 was revised already
    c._run_strategist(MARKET, at("10:04"), ["IDEA_REJECTED i2"])
    assert len(o.called("strategist")) == 3 and c.ideas.get("i3").spec["revises"] is None
    done = {r["id"]: r for r in o.called("strategist")[-1]["IDEAS"]["DONE"]}
    assert done["i1"]["revisable"] is False and done["i2"]["revisable"] is False
    told = " ".join(e for _, e in o.called("strategist")[-1]["DESK"]["DROPPED"])     # told once, next call
    assert "taken as a new idea" not in told and "idea invalidation" in told and "idea target" in told
    assert "taken as a new idea" in c.board.rejects("strategist")[-1]["error"]
    # A trigger left with nothing would arm at once: that still bounces, and the retry fixes it.
    o.replies = [{"idea": {**IDEA, "trigger": [bad]}}, {"idea": IDEA}]
    c._run_strategist(MARKET, at("10:06"), ["HEARTBEAT"])
    assert len(o.called("strategist")) == 5 and c.ideas.get("i4").spec["trigger"] == IDEA["trigger"]


def test_head_trader_arm_lasts_one_decision_and_the_window_closes(tmp_path):
    book, _ = book_with_board(tmp_path)
    book.propose("strategist", {**IDEA, "trigger": [{"feature": "PX.SPOT", "op": ">", "threshold": "PX.OR_HIGH"}]}, at("10:00"))
    with pytest.raises(ValueError, match="not tracked or armed"):
        book.arm("i1", at("10:00"))                                              # not built yet
    book.built("i1", candidate_from_dict(CAND), None, at("10:01"))
    book.built("i1", None, "no two-sided quote at 25350PE", at("10:01"))
    with pytest.raises(ValueError, match="no candidate now: no two-sided quote"):
        book.arm("i1", at("10:01"))
    book.built("i1", candidate_from_dict(CAND), None, at("10:02"))
    book.arm("i1", at("10:02"))
    assert book.get("i1").status == "ARMED" and book.get("i1").manual
    book.evaluate({**flatten(MARKET), "PX.OR_HIGH": 25600.0}, at("10:03"))
    book.evaluate({**flatten(MARKET), "PX.OR_HIGH": 25600.0}, at("10:04"))
    assert book.get("i1").status == "ARMED"                                      # a manual arm does not lapse
    book.after_decision(at("10:05"))
    assert book.get("i1").status == "TRACKED"
    book.close_window(at("14:31"))
    assert book.get("i1").status == "DEAD" and book.get("i1").told


def test_an_entered_ideas_target_is_an_event(tmp_path):
    book, _ = book_with_board(tmp_path)
    tgt = [{"feature": "PX.SPOT", "op": ">", "threshold": "OC.CALL_WALLS.CALL_WALL_1"}]
    i = armed(book, at("10:00"), spec={**IDEA, "target": tgt})
    book.enter(i.id, CAND["candidate_id"], at("10:01"))
    hit = {**flatten(MARKET), "PX.SPOT": 25720.0}
    book.evaluate(hit, at("10:02"))
    [(idea, ev)] = book.evaluate(hit, at("10:03"))
    assert ev == "TARGET" and idea.target_hit and book.evaluate(hit, at("10:04")) == []   # once


# --- the strategist and the head trader ------------------------------------------------------

class Office:
    """Scripted strategist, specialists, lead and head trader."""

    def __init__(self):
        self.replies: list[dict] = []
        self.calls: list[tuple[str, dict]] = []
        self.decision = {"action": "NO_TRADE", "size_choice": "NONE", "thesis": "Wait.", "invalidation": "n/a"}

    def analyst(self, system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        if "desk lead (chief of staff)" in system:
            self.calls.append(("lead", packet))
            return json.dumps({"desk_plan": {"story": "Quiet.", "items": []}, "threads": [], "brief": "Nothing new.", "escalate": None,
                               "chase": []})
        if "Role: strategist" in system:
            self.calls.append(("strategist", packet))
            reply = self.replies.pop(0) if self.replies else {}
            return json.dumps({"conviction": "MED", "evidence": ["PX.SPOT"], "rationale": "Read.", "bias": "BULL",
                               "idea": None, **reply})
        if "devil's advocate" in system:
            self.calls.append(("devil", packet))
            return json.dumps({"conviction": "HIGH", "evidence": ["PX.VWAP"], "rationale": "Thin.",
                               "target_candidate_id": packet["TOP_CANDIDATE"]["id"],
                               "strongest_objection_ref": "TOP_CANDIDATE.cand.max_loss"})
        role = next(r for r in ("price", "chain", "vol", "breadth") if f"Role: {r}" in system.replace("options-chain", "chain")
                    .replace("volatility and event", "vol").replace("price and futures", "price"))
        self.calls.append((role, packet))
        fields = {"price": {"bias": "BULL"}, "vol": {"vol_view": "NEUTRAL", "event_flags": [], "recommend_size": "ONE"},
                  "chain": {"bias": "BULL", "support_strike_ref": None, "resistance_strike_ref": None, "positioning": "DISAGREE"},
                  "breadth": {"confirms_trend": "YES", "leaders": []}}[role]
        return json.dumps({"conviction": "LOW", "evidence": ["PX.SPOT"], "rationale": "Same.", **fields})

    def trader(self, system, user, schema):
        self.calls.append(("opus", json.loads(user.split("\n\nYour previous reply")[0])))
        return json.dumps(self.decision)

    def called(self, who):
        return [p for r, p in self.calls if r == who]


def office(tmp_path):
    b = Board(tmp_path / "desk.db", NOW.date())
    book = IdeaBook(tmp_path / "desk.db", NOW.date(), board=b)
    o = Office()
    c = Conductor(b, Mesh(b), Watches(tmp_path / "desk.db", NOW.date()), o.analyst, o.trader, None, MeshConfig(),
                  ideas=book)
    return c, o


def test_the_strategist_proposes_is_bounced_over_the_cap_and_is_woken_by_a_rejection(tmp_path):
    c, o = office(tmp_path)
    o.replies = [{"idea": IDEA}]
    rep = c._run_strategist(MARKET, at("10:00"), ["TASK m1 from opus"])
    [idea] = c.ideas.all()
    msg = c.board.message(idea.thread)
    assert rep["idea"]["legs"][0]["at"] == "OC.PUT_WALLS.PUT_WALL_1" and msg["k"] == "IDEA" and msg["to"] is None
    assert msg["say"].startswith("i1 FADE_DOWN S4 BULL: SELL PE @OC.PUT_WALLS.PUT_WALL_1 -1")
    assert msg["refs"]["OC.PUT_WALLS.PUT_WALL_1"] == 25400.0
    packet = o.called("strategist")[0]
    assert packet["IDEAS"] == {"LIVE": [], "DONE": [], "SLOTS": 3} and packet["DESK"]["WAKE"] == ["TASK m1 from opus"]
    # Its idea reaches every specialist's inbox.
    assert c.board.inbox("chain")[0]["thread"] == idea.thread

    c.ideas.max_live = 1
    o.replies = [{"idea": IDEA}, {"idea": {**IDEA, "replaces": "i1"}}]          # bounced once, then fixed
    c._run_strategist(MARKET, at("10:05"), ["STANCE price BULL -> NEUTRAL"])
    assert len(o.called("strategist")) == 3 and c.ideas.get("i2").spec["replaces"] == "i1"
    assert c.ideas.get("i1").status == "DEAD" and c.ideas.get("i2").status == "PROPOSED"

    c.ideas.built("i2", None, "today.POP_PCT 21.4 is under the floor 30.0", at("10:06"))
    c.board.put("opening_reads", at("09:20").isoformat())
    obs = c.observe(MARKET, at("10:07"))
    assert obs.woken["strategist"] == ["IDEA_REJECTED i2: today.POP_PCT 21.4 is under the floor 30.0"]
    assert c.ideas.untold("strategist") == []                                    # told once
    c.ideas.built("i2", None, "x", at("10:08"))
    assert c._strategist_wakes(at("14:31"), True, {"SC.UP": ("ARMED", "ACTIVE")}, [], False) == []   # never after the cutoff


def test_an_armed_idea_goes_first_and_names_an_unanswered_challenge(tmp_path):
    c, o = office(tmp_path)
    for k in ("opening_opus", "first_decision", "last_opus"):
        c.board.put(k, at("10:00").isoformat())
    c.board.put("pending", ["HEARTBEAT: 30 minutes without a request"])
    i = c.ideas.propose("strategist", IDEA, at("10:01"))
    c.ideas.update(i.id, thread=c.board.post("strategist", "IDEA", "i1 ...", at("10:01")))
    c.board.post("price", "CHALLENGE", "Spot is only just above VWAP.", at("10:02"), re=c.ideas.get("i1").thread)
    c.ideas.built("i1", candidate_from_dict(CAND), None, at("10:02"))
    c.ideas.evaluate(flatten(MARKET), at("10:02"))
    c.ideas.evaluate(flatten(MARKET), at("10:03"))
    trig = c._trigger(at("10:06"), {}, None)
    assert trig.reasons == ["IDEA i1 ARMED: FADE_DOWN S4 (unanswered CHALLENGE m2 from price)",
                            "HEARTBEAT: 30 minutes without a request"]
    assert c._trigger(at("10:07"), {}, None) is None                             # announced once
    c.ideas.kill("i1", at("10:08"), "opus")
    c.board.put("pending", ["IDEA i1 ARMED: FADE_DOWN S4"])
    assert c._trigger(at("10:09"), {}, None) is None                             # a stale idea reason is dropped


def test_orders_kill_and_arm_reach_the_ideas(tmp_path):
    c, o = office(tmp_path)
    armed(c.ideas, at("10:00"))
    c.ideas.propose("strategist", {**IDEA, "why": "Second."}, at("10:00"))
    c.ideas.built("i2", candidate_from_dict(CAND), None, at("10:01"))
    c.board.post("opus", "ORDER", "KILL: i1", at("10:02"))
    c.board.post("opus", "ORDER", "ARM: i2 i9", at("10:02"))
    c._apply_orders(at("10:03"))
    assert c.ideas.get("i1").status == "DEAD" and c.ideas.get("i2").status == "ARMED" and c.ideas.get("i2").manual
    assert "i9 is not tracked or armed" in c.board.rejects()[0]["error"]


def test_the_lead_sees_ideas_and_who_backs_them(tmp_path):
    c, o = office(tmp_path)
    i = armed(c.ideas, at("10:00"))
    c.ideas.update(i.id, thread=c.board.post("strategist", "IDEA", "i1 ...", at("10:00")))
    c.board.post("chain", "SUPPORT", "Writers add at the wall.", at("10:01"), re=c.ideas.get("i1").thread)
    c.board.post("breadth", "CHALLENGE", "Banks lag.", at("10:02"), re=c.ideas.get("i1").thread)
    c._run_lead(MARKET, at("10:03"), ["after reviews"])
    [row] = o.called("lead")[0]["IDEAS"]
    trigger = row.pop("trigger")                     # its conditions with the values now (H1)
    assert trigger and all(len(c) == 5 for c in trigger)
    assert row == {"id": "i1", "thesis": "FADE_DOWN", "family": "S4", "status": "ARMED", "thread": "m1",
                   "support": ["chain"], "challenge": ["breadth"], "unanswered": ["m3 breadth"]}
    assert o.called("lead")[0]["POSITIONS"] == "none: no open trade"



def test_the_lead_is_told_every_idea_that_ended_today(tmp_path):
    c, o = office(tmp_path)
    c._run_lead(MARKET, at("09:28"), ["after reviews"])
    i = c.ideas.propose("strategist", IDEA, at("09:29"))
    c.ideas.built(i.id, None, "today.POP_PCT 0.0 is under the floor 30.0", at("09:29"))
    c._run_lead(MARKET, at("09:30"), ["after reviews"])
    assert o.called("lead")[-1]["IDEAS_ENDED"] == [["i1", "REJECTED", "09:29", "today.POP_PCT 0.0 is under the floor 30.0"]]
    c._run_lead(MARKET, at("09:36"), ["after reviews"])
    # Every run, not once: the lead's packet is its only memory of the day's ideas (H1).
    assert o.called("lead")[-1]["IDEAS_ENDED"] == o.called("lead")[-2]["IDEAS_ENDED"]


def test_an_armed_reason_says_when_its_idea_has_since_ended(tmp_path):
    """Replay 30 Oct (2 Nov): i4 armed 10:26; the strategist's kill landed while the 10:28 request
    was being prepared, and the head trader was still told "IDEA i4 ARMED"."""
    c, o = office(tmp_path)
    armed(c.ideas, at("10:00"))
    reason = "IDEA i1 ARMED: FADE_DOWN S4"
    assert c._as_of_now(reason) == reason
    c.ideas.kill("i1", at("10:01"), "strategist")
    assert c._as_of_now(reason) == reason + " [since then DEAD: killed by strategist]"
    assert c._as_of_now("REGIME.TREND UP -> RANGE") == "REGIME.TREND UP -> RANGE"


def test_a_dead_idea_leaves_the_leads_ideas_and_no_row_carries_a_paper_trade(tmp_path):
    """30 Oct: i4 died at 10:44 but stayed in the lead's IDEAS all day through its shadow trade,
    with chain's m314 listed as unanswered in 33 briefs. Shadow trades are gone (2 Nov)."""
    c, o = office(tmp_path)
    armed(c.ideas, at("10:00"))
    c.ideas.kill("i1", at("10:05"), "strategist")
    c._run_lead(MARKET, at("10:06"), ["after reviews"])
    assert o.called("lead")[-1]["IDEAS"] == "none: no live ideas"
    i = c.ideas.get("i1")
    assert "shadow" not in c._idea_row(i)


def test_an_idea_stored_with_a_shadow_trade_still_loads(tmp_path):
    book, _ = book_with_board(tmp_path)
    i = book.propose("strategist", IDEA, at("10:00"))
    row = {**asdict(i), "shadow": {"id": "v1", "mtm": -10.0}}            # as an older desk saved it
    with book._lock, book._db:
        book._db.execute("UPDATE idea SET data=? WHERE day=? AND id=?", (json.dumps(row, default=str), book.day, i.id))
    assert book.get(i.id).id == "i1" and [x.id for x in book.all()] == ["i1"]

# --- a real position's idea exits ------------------------------------------------------------

def test_own_target_replaces_the_out_of_reach_expiry_target(costs):
    chain = synthetic_chain()
    cand, _ = build(spec(), chain, VALUES, ctx(), costs, "2026-11-03")
    quotes = {r.instrument_key: (r.bid, r.ask) for r in chain.itertuples()}
    pos = Position(cand, cand.lots, NOW, {l.instrument_key: l.price for l in cand.legs}, 0.0)
    up = {k: (b * 2, a * 2) if k == cand.legs[0].instrument_key else (b, a) for k, (b, a) in quotes.items()}
    pnl = pos.mtm(lambda k: up[k])
    assert pnl > 0 and exit_signal(pos, lambda k: up[k], NOW, False) is None    # far from 65% of the expiry max
    pos.own_target, pos.target_pnl = True, pnl - 1
    assert exit_signal(pos, lambda k: up[k], NOW, False) == "target: idea profit level"
    pos.target_pnl = None                                                         # the idea's conditions take it instead
    assert exit_signal(pos, lambda k: up[k], NOW, False) is None


def test_an_ideas_target_counts_as_t1_when_in_profit_and_writes_the_day(inputs, tmp_path):
    from tests.test_runner import S3_IDEA, ask, make_desk, sized

    inputs.events = []
    desk, book = make_desk(inputs, sized("TWO"))
    target = [{"feature": "PX.SPOT", "op": ">", "threshold": "PX.VWAP"}]          # holds on the synthetic tape
    out = ask(desk, inputs, set(book), idea={**S3_IDEA, "target": target})
    pos = out.entered
    assert pos and pos.lots == 2 and pos.own_target and pos.target_pnl is None
    built = desk.prepare(inputs)
    desk.track_ideas(built, inputs, 65, set(book))
    assert desk.broker.open and not desk.broker.closed                            # one snapshot is not enough
    for l in pos.cand.legs:                                                        # the spread gains
        bid, ask_ = book[l.instrument_key]
        book[l.instrument_key] = (bid + 20, ask_ + 20) if l.action == "BUY" else (bid, ask_)
    desk.track_ideas(built, inputs, 65, set(book))
    # Not a full close: T1, so half is booked, the stop goes to breakeven and the rest runs.
    [booked] = desk.broker.closed
    assert booked.lots == 1 and booked.exit_reason.startswith("T1 (idea i1 target holds): book 1 of 2 lots")
    assert desk.broker.open == [pos] and pos.lots == 1 and pos.card["live"]["t1"]
    assert desk.state.open[0].at_stop == 0.0 and desk.ideas.get("i1").status == "ENTERED"
    summary = desk.ideas_day(tmp_path / "ideas", inputs.now)
    saved = json.loads((tmp_path / "ideas" / "2026-10-28.json").read_text())
    assert saved["summary"] == summary and saved["ideas"][0]["id"] == "i1" and "shadow" not in saved
    assert summary[0].startswith("BREAKOUT_UP i1 S3: armed 11:00, entered; ENTERED ")


def test_an_ideas_target_not_in_profit_closes_nothing_and_tells_the_trade_manager(inputs):
    from tests.test_runner import S3_IDEA, ask, make_desk, sized

    inputs.events = []
    desk, book = make_desk(inputs, sized("THREE"))
    target = [{"feature": "PX.SPOT", "op": ">", "threshold": "PX.OR_LOW"}]         # holds at once
    out = ask(desk, inputs, set(book), idea={**S3_IDEA, "target": target})
    cid = out.entered.cand.candidate_id
    built = desk.prepare(inputs)
    desk.track_ideas(built, inputs, 65, set(book))
    desk.track_ideas(built, inputs, 65, set(book))                                # unchanged quotes: a small loss
    assert not desk.broker.closed and out.entered.lots == 3 and not out.entered.card["live"]["t1"]
    assert built.market["POSITIONS"][cid]["TARGET_HELD"]
    assert any("not taken as T1" in h[2] for h in desk.ideas.get("i1").history)
    wakes = desk.conductor._manager_wakes(built.market, inputs.now, [], {})
    assert any(w.startswith(f"TARGET {cid}") for w in wakes)


def test_the_regime_matrix_is_shown_and_event_risk_blocks_short_premium(inputs):
    from tests.test_runner import ask, make_desk, picking_trader

    desk, book = make_desk(inputs, picking_trader("NO_TRADE"))
    credit = {"thesis": "FADE_DOWN", "family": "S4", "direction": "BULL",
              "legs": [{"action": "SELL", "side": "PE", "at": "PX.VWAP", "steps": -2},
                       {"action": "BUY", "side": "PE", "at": "PX.VWAP", "steps": -4}],
              "trigger": [], "invalidation": [{"feature": "PX.SPOT", "op": "<", "threshold": "PX.VWAP"}],
              "target": [{"feature": "PX.SPOT", "op": ">", "threshold": "PX.OR_HIGH"}], "why": "Puts hold.",
              "refs": [], "revises": None, "replaces": None}
    ask(desk, inputs, set(book), idea=credit)                                      # the fixture has an RBI event at 14:00
    row = desk.conductor.offered[0]
    assert row["enterable"] == "EVENT_RISK: no short-premium entry (playbook)" and row["matrix"] == "OUT"


def test_a_session_from_the_strategists_reply_to_an_entry(inputs):
    """The real packet end to end: the strategist's reply is validated against the built market,
    Python builds and arms the idea, the conductor asks the head trader, who enters it."""
    from datetime import timedelta

    from tests.test_runner import S3_IDEA, ask, make_desk, picking_trader, reading_analyst

    inputs.events = []
    base = reading_analyst()

    def analyst(system, user, schema):
        if "Role: strategist" in system:
            reply = {"conviction": "MED", "evidence": ["PX.FUT_BUILDUP"], "rationale": "Trend up with fresh longs.", "bias": "BULL",
                     "idea": {**S3_IDEA, "legs": [{**S3_IDEA["legs"][0], "at": "ATM_STRIKE"}, S3_IDEA["legs"][1]],
                              "trigger": [{"feature": "PX.SPOT", "op": ">", "threshold": "PX.VWAP"}]}}
            return json.dumps(reply)
        if "desk lead (chief of staff)" in system:
            return json.dumps({"desk_plan": {"story": "Up day.", "items": []}, "threads": [], "brief": "Desk leans up.", "escalate": None,
                               "chase": []})
        return base(system, user, schema)

    desk, quotes = make_desk(inputs, picking_trader(), analyst=analyst)
    ask(desk, inputs, set(quotes), kind="OPENING", idea=None)    # the books, and the opening request: no trade
    c = desk.conductor
    outcome = None
    for minute in range(6):
        inputs.now = datetime(2026, 10, 28, 11, 1) + timedelta(minutes=minute)
        built = desk.prepare(inputs)
        desk.track_ideas(built, inputs, 65, set(quotes))
        c.observe(built.market, inputs.now, desk.open_ids(), values=built.flat)
        assert built.market["MENU"][0]["family"] == "S6"                      # priced with the ideas
        res = c.work(built.market, inputs.now)
        c.wait_strategist()                      # its idea is built at the next minute's snapshot
        if res.trigger:
            outcome = desk.request(c, res.trigger, built, inputs, 65, set(quotes))
            if outcome.entered:
                break
    idea = desk.ideas.get("i1")
    assert idea.spec["legs"][0]["at"] == "OC.ATM_STRIKE" and idea.status == "ENTERED"
    assert outcome.agents.decision.idea_id == "i1" and outcome.entered.idea == "i1"
    assert any(r.startswith("IDEA i1 ARMED: BREAKOUT_UP S3") for r in res.trigger.reasons)
    # The idea's invalidation is now the position's POSITION watch.
    [w] = [w for w in c.watches.all() if w.priority == "POSITION"]
    assert (w.feature, w.op, w.position) == ("PX.SPOT", "<", outcome.entered.cand.candidate_id)
    assert outcome.entered.card["stop_below"] == w.threshold                   # the card's stop is the wall it froze


def test_wall_anchors_are_fixed_at_their_strikes_from_the_first_build(tmp_path):
    """run5: i2's target "spot > CALL_WALL_3" fired 3 minutes after arming when OI reshuffled the
    walls, not on price; the spread was worth +2,515 by the flat."""
    from desk.ideas import freeze, frozen_conditions
    book, _ = book_with_board(tmp_path)
    tgt = [{"feature": "PX.SPOT", "op": ">", "threshold": "OC.CALL_WALLS.CALL_WALL_1"}]
    i = book.propose("strategist", {**IDEA, "target": tgt}, at("10:00"))
    values = flatten(MARKET)                                    # CALL_WALL_1 25700, PUT_WALL_1 25400
    frozen = freeze(i.spec, values)
    assert frozen == {"OC.PUT_WALLS.PUT_WALL_1": 25400.0, "OC.CALL_WALLS.CALL_WALL_1": 25700.0}
    book.built(i.id, candidate_from_dict(CAND), None, at("10:00"), frozen=frozen)
    book.evaluate(values, at("10:01"))
    book.evaluate(values, at("10:02"))
    assert book.get(i.id).status == "ARMED"
    book.enter(i.id, CAND["candidate_id"], at("10:03"))
    reshuffled = {**values, "OC.CALL_WALLS.CALL_WALL_1": 25500.0, "OC.PUT_WALLS.PUT_WALL_1": 25600.0}
    for m in ("10:04", "10:05", "10:06"):
        assert book.evaluate(reshuffled, at(m)) == []          # spot 25512 is under the frozen 25700
    idea = book.get(i.id)
    assert idea.target_now[0][3] == 25512.35 and not idea.target_hit
    assert frozen_conditions(idea.spec["invalidation"], idea.frozen)[0]["threshold"] == "25400"
    assert frozen_conditions(idea.spec["target"], idea.frozen)[0]["threshold"] == "25700"
    assert any("walls fixed at" in m["say"] for m in book.board.messages(thread=idea.thread)) or idea.thread is None


def test_arming_fixes_the_trade_and_a_lapse_lets_it_go():
    import tempfile
    from pathlib import Path

    from desk.agents.validator import flatten
    from tests.test_agents import IDEA, MARKET, NOW, armed

    book = IdeaBook(Path(tempfile.mkdtemp()) / "desk.db", NOW.date())
    waiting = book.propose("strategist", IDEA, NOW)
    with pytest.raises(ValueError, match="not armed"):
        book.set_card(waiting.id, {"verdict": "GO"}, NOW)           # no card is written while it waits
    book.kill(waiting.id, NOW, "strategist")
    idea = armed(book, NOW)
    locked = book.lock_at_arming(idea.id, flatten(MARKET), NOW)
    wall = flatten(MARKET)["OC.PUT_WALLS.PUT_WALL_1"]
    assert locked.armed_at["anchors"] == {"OC.PUT_WALLS.PUT_WALL_1": wall}
    assert book.lock_at_arming(idea.id, {**flatten(MARKET), "OC.PUT_WALLS.PUT_WALL_1": 1.0}, NOW) is None   # once
    assert book.get(idea.id).armed_at == locked.armed_at
    book.set_card(idea.id, {"verdict": "GO", "lots": "ONE"}, NOW)
    below = flatten({**MARKET, "PX": {**MARKET["PX"], "SPOT": MARKET["PX"]["VWAP"] - 1}})
    for _ in range(book.arm_min):
        book.evaluate(below, NOW)
    gone = book.get(idea.id)
    assert gone.status == "TRACKED" and gone.armed_at is None and gone.card_set is None
