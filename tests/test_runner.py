import json
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.mesh import Mesh
from desk.board import Board
from desk.config import load_settings
from desk.ideas import IdeaBook
from desk.regime import load_regime_config
from desk.runner import Desk
from desk.strategies import load_costs
from desk.watches import Watches
from tests.test_agents import ROLE_MARKERS, fake_analyst, risk_go
from tests.test_snapshot import inputs  # noqa: F401  (fixture)


# The strategist's idea the runner tests trade: a bull call spread from the ATM strike, three
# strikes wide, armed at once (no trigger). On the synthetic chain it builds to an S3 that passes
# the filters (its expiry target is out of reach today, so its profit level is PNL_UP_1SD).
S3_IDEA = {"thesis": "BREAKOUT_UP", "family": "S3", "direction": "BULL",
           "legs": [{"action": "BUY", "side": "CE", "at": "OC.ATM_STRIKE", "steps": 0},
                    {"action": "SELL", "side": "CE", "at": "OC.ATM_STRIKE", "steps": 3}],
           "trigger": [], "invalidation": [{"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}],
           "target": [], "why": "Trend up with fresh longs.", "refs": ["PX.FUT_BUILDUP"],
           "revises": None, "replaces": None}


def picking_trader(action="ENTER"):
    def t(system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        ideas = [i for i in packet["IDEAS"] if i.get("enterable") is True]
        if action == "ENTER" and ideas:
            return json.dumps({"action": "ENTER", "idea_id": ideas[0]["id"], "size_choice": "ONE",
                               "thesis": "Analysts aligned with the regime.", "invalidation": "Regime flips."})
        return json.dumps({"action": "NO_TRADE", "candidate_id": None, "size_choice": "NONE",
                           "thesis": "Nothing compelling.", "invalidation": "n/a"})
    return t


def lenient_analyst():
    """Abstains on everything: the desk must still work with no analyst views."""
    return lambda s, u, schema: "{}"


ROLE_FIELDS = {"price": {"bias": "NEUTRAL"},
               "chain": {"bias": "NEUTRAL", "support_strike_ref": None, "resistance_strike_ref": None,
                         "positioning": "DISAGREE"},
               "vol": {"vol_view": "NEUTRAL", "event_flags": [], "recommend_size": "TWO"},
               "breadth": {"confirms_trend": "MIXED", "leaders": []}}


def reading_analyst():
    """A plain valid read from every analyst, citing the regime."""
    def t(system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        if "Role: risk officer" in system:
            return risk_go(packet)
        role = next(r for r, m in ROLE_MARKERS.items() if f"Role: {m}" in system)
        base = {"conviction": "LOW", "evidence": ["REGIME.TREND"], "rationale": "Mixed picture."}
        if role == "devil":
            return json.dumps({**base, "target_candidate_id": packet["TOP_CANDIDATE"]["id"],
                               "strongest_objection_ref": "TOP_CANDIDATE.cand.max_loss"})
        return json.dumps({**base, **ROLE_FIELDS[role]})
    return t


def make_desk(inp, trader, analyst=None):
    book = {r.instrument_key: (r.bid, r.ask) for r in inp.chain.itertuples()}
    deltas = {r.instrument_key: r.delta for r in inp.chain.itertuples()}
    desk = Desk(load_settings(), load_regime_config(), load_costs(), analyst or reading_analyst(), trader,
                quote=lambda k: book[k], tick_age=lambda k: 0.5, delta=deltas.get)
    return desk, book


def ask(desk, inp, streamable, kind="DECISION", lot_size=65, idea=S3_IDEA):
    """One head-trader request on the desk's own transports. The first call sets up a fresh board,
    idea book, with `idea` proposed by the strategist; every call runs the minute's
    idea tracking (build, re-price, arm) before the request, as scripts.run_desk does."""
    if not hasattr(desk, "conductor"):
        d = Path(tempfile.mkdtemp())
        b = Board(d / "desk.db", inp.now.date())
        b.put("opening_opus", inp.now.isoformat())
        desk.mesh = Mesh(b)
        desk.ideas = IdeaBook(d / "desk.db", inp.now.date(), board=b)
        desk.conductor = Conductor(b, desk.mesh, Watches(d / "desk.db", inp.now.date()), desk.analyst, desk.trader,
                                   desk.day, MeshConfig(), ideas=desk.ideas)
        if idea:
            desk.ideas.propose("strategist", idea, inp.now)
    built = desk.prepare(inp)
    desk.track_ideas(built, inp, lot_size, streamable)
    return desk.request(desk.conductor, Trigger(kind, ["TEST"]), built, inp, lot_size, streamable)


def test_cycle_enters_through_risk_gate_and_exits_at_close(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader())
    out = ask(desk, inputs, set(book))
    assert out.agents.decision.action.value == "ENTER", out.agents.overridden
    assert out.gate.ok and out.entered is not None
    assert out.entered.lots >= 1 and desk.state.open[0].max_loss <= 10000
    # Entered from idea i1: the expiry target (out of reach today) gives way to the one-SD level.
    pos = out.entered
    idea = desk.ideas.get("i1")
    assert pos.idea == "i1" and pos.own_target and idea.status == "ENTERED" and idea.position == pos.cand.candidate_id
    assert pos.target_pnl == pytest.approx(idea.cand["today"]["PNL_UP_1SD"] / idea.cand["lots"] * pos.lots, abs=0.01)
    closed = desk.manage_exits(datetime(2026, 10, 28, 15, 16), spot=out.built.spot)
    assert closed and closed[0].exit_reason == "time: forced flat"
    assert not desk.broker.open and not desk.state.open
    assert desk.ideas.get("i1").status == "CLOSED" and desk.ideas.get("i1").pnl == pytest.approx(closed[0].pnl, abs=0.01)


def test_legs_off_feed_are_not_offered(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader())
    out = ask(desk, inputs, set())
    assert desk.ideas.get("i1").status == "REJECTED" and "not on the live feed" in desk.ideas.get("i1").reject
    assert out.entered is None and out.agents.decision.action.value == "NO_TRADE"


def test_no_trade_leaves_book_flat(inputs):
    desk, book = make_desk(inputs, picking_trader("NO_TRADE"))
    out = ask(desk, inputs, set(book))
    assert out.entered is None and not desk.broker.open


def test_kill_switch_flattens(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader())
    out = ask(desk, inputs, set(book))
    assert out.entered
    desk.state.realized_today = -19950
    assert out.entered.cand.strategy == "S3"   # long debit spread in the UP regime
    for k in book:  # premiums collapse: the debit is lost
        book[k] = (0.05, 0.10)
    closed = desk.manage_exits(datetime(2026, 10, 28, 12, 0), spot=out.built.spot)
    assert closed and desk.state.halted_reason


def test_restart_resumes_pnl_stop_and_open_positions(inputs, tmp_path):
    inputs.events = []
    state = tmp_path / "state.json"
    desk, book = make_desk(inputs, picking_trader())
    desk.state_path = str(state)
    out = ask(desk, inputs, set(book))
    assert out.entered and state.exists()
    desk.state.realized_today, desk.state.consecutive_losses = -228.0, 1   # an earlier losing trade
    desk._save(inputs.now)

    fresh, _ = make_desk(inputs, picking_trader())
    fresh.state_path = str(state)
    assert fresh.restore(inputs.now.date())
    assert fresh.state.realized_today == -228.0 and fresh.state.consecutive_losses == 1
    assert [p.cand.candidate_id for p in fresh.broker.open] == [out.entered.cand.candidate_id]
    assert fresh.state.open[0].max_loss == desk.state.open[0].max_loss
    assert (fresh.broker.open[0].idea, fresh.broker.open[0].target_pnl) == ("i1", out.entered.target_pnl)
    assert fresh.broker.open[0].mtm(fresh.quote) == pytest.approx(desk.broker.open[0].mtm(desk.quote))
    # The resumed position still exits and books into the resumed P&L.
    closed = fresh.manage_exits(datetime(2026, 10, 28, 15, 16), spot=out.built.spot)
    assert closed and fresh.state.realized_today == pytest.approx(-228.0 + closed[0].pnl)
    assert json.loads(state.read_text())["open_positions"] == []


def test_a_restart_keeps_an_approved_stop_and_the_trails_peak(inputs, tmp_path):
    inputs.events = []
    state = tmp_path / "state.json"
    desk, book = make_desk(inputs, sized("TWO"))
    desk.state_path = str(state)
    out = ask(desk, inputs, set(book))
    pos, spot = out.entered, out.built.spot
    stop = pos.card["stop_below"]
    t = datetime(2026, 10, 28, 11, 2)
    rec = {"id": "r1", "position": pos.cand.candidate_id, "why": "w", "action": "TIGHTEN", "value": stop + 10}
    assert desk.apply_rec(rec, t, spot) == f"stop moved to {stop + 10:g}"
    for l in pos.cand.legs:                                                        # a new peak, below T1
        bid, ask_ = book[l.instrument_key]
        book[l.instrument_key] = (bid + 2, ask_ + 2) if l.action == "BUY" else (bid, ask_)
    desk.manage_exits(t, spot=spot)
    peak = pos.card["live"]["peak"]

    fresh, _ = make_desk(inputs, sized("TWO"))
    fresh.state_path = str(state)
    assert fresh.restore(inputs.now.date())
    card = fresh.broker.open[0].card
    assert card["stop_below"] == stop + 10 and card["live"]["peak"] == pytest.approx(peak)


def test_state_from_another_day_keeps_only_the_week(inputs, tmp_path):
    from datetime import date

    from desk import persist
    from desk.risk import RiskState

    path = tmp_path / "state.json"
    persist.save(path, date(2026, 10, 27), RiskState(realized_today=-5000, realized_week=-5000,
                                                     consecutive_losses=2), [], [])
    st, open_pos, closed = persist.load(path, date(2026, 10, 28), {})
    assert st.realized_today == 0 and st.realized_week == -5000 and st.consecutive_losses == 0
    assert persist.load(path, date(2026, 11, 2), {}) is None   # next week starts fresh


def test_condor_exit_uses_local_delta_not_vendor():
    from desk.features.options import greeks, year_fraction
    from desk.paper import Position
    from desk.strategies import gen_iron_condor
    from tests.test_strategies import SPOT, synthetic_chain

    now, r = datetime(2026, 10, 28, 11, 0), 0.065
    t = year_fraction(now, datetime(2026, 11, 3, 15, 30))
    chain = synthetic_chain(iv=0.13, t=t, r=r)
    book = {k: (b, a) for k, b, a in zip(chain["instrument_key"], chain["bid"], chain["ask"])}
    desk = Desk(load_settings(), load_regime_config(), load_costs(), lenient_analyst(), picking_trader(),
                quote=lambda k: book[k], tick_age=lambda k: 0.5, delta=lambda k: 0.95)  # vendor: junk
    cand = gen_iron_condor(chain, "2026-11-03", 50)[0]
    pos = Position(cand, 1, now, {l.instrument_key: l.price for l in cand.legs}, 0.0)
    expected = max(abs(greeks(SPOT, l.strike, t, 0.13, r, l.side)["delta"]) for l in cand.legs if l.action == "SELL")
    assert desk._short_delta(pos, now, SPOT) == pytest.approx(expected, abs=0.01)
    assert expected < 0.30


def test_missing_quote_does_not_fire_stops_or_kill_switch(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader())
    out = ask(desk, inputs, set(book))
    assert out.entered
    desk.manage_exits(datetime(2026, 10, 28, 11, 5), spot=out.built.spot)
    good_mtm = out.entered.last_mtm
    desk.state.realized_today = -19000   # with zero quotes read as prices, this would breach the stop
    for l in out.entered.cand.legs:   # e.g. just after a restart, before the feed has ticked
        book[l.instrument_key] = (0.0, 0.0)
    assert desk.manage_exits(datetime(2026, 10, 28, 12, 0), spot=out.built.spot) == []
    assert desk.broker.open and not desk.state.halted_reason
    assert desk.state.unrealized == pytest.approx(good_mtm)
    assert desk.status(datetime(2026, 10, 28, 12, 0))["open"][0]["quoted"] is False
    # A forced exit stays pending until real quotes return; no fabricated fills.
    closed = desk.manage_exits(datetime(2026, 10, 28, 15, 16), spot=out.built.spot)
    assert not closed and desk.broker.open
    for l in out.entered.cand.legs:
        book[l.instrument_key] = (l.price, l.price + 0.05)
    closed = desk.manage_exits(datetime(2026, 10, 28, 15, 17), spot=out.built.spot)
    assert closed and not desk.broker.open
    assert desk.state.unrealized == 0


def test_extra_sections_reach_the_analysts(inputs):
    seen = {}

    def analyst(system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        seen.setdefault("keys", set()).update(packet)
        return "{}"

    desk, book = make_desk(inputs, picking_trader("NO_TRADE"))
    desk.analyst = analyst
    desk.extra_sections = lambda built, x: {"HIST_OC": {"T": ["10:55"], "PCR_OI": [1.1]}}
    ask(desk, inputs, set(book))
    assert "HIST_OC" in seen["keys"]


def test_enter_needs_three_fresh_specialist_reads(inputs):
    inputs.events = []
    def abstaining_specialists(system, user, schema):          # only the risk officer answers
        return risk_go(json.loads(user)) if "Role: risk officer" in system else "{}"
    desk, book = make_desk(inputs, picking_trader(), analyst=abstaining_specialists)
    out = ask(desk, inputs, set(book))
    assert out.agents.decision.action.value == "ENTER" and out.entered is None
    assert out.blocked.startswith("only 0 of 4 specialists") and not desk.broker.open


def test_enter_refused_when_the_premium_moved(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader())
    desk.quote = lambda k: (book[k][0] * 1.5, book[k][1] * 1.5)
    out = ask(desk, inputs, set(book))
    assert out.entered is None and out.blocked.startswith("re-price: net premium")


def test_trend_exit_needs_two_consecutive_minutes(inputs):
    from types import SimpleNamespace
    from desk.regime import Trend

    desk, _ = make_desk(inputs, picking_trader("NO_TRADE"))
    pos = SimpleNamespace(cand=SimpleNamespace(strategy="S3", direction="BULL"))
    desk.observe_regime(Trend.UP)
    desk.observe_regime(Trend.RANGE)
    assert not desk._trend_invalidated(pos)            # one minute against it
    desk.observe_regime(Trend.DOWN)
    assert desk._trend_invalidated(pos)
    assert desk._trend_invalidated(SimpleNamespace(cand=SimpleNamespace(strategy="S6", direction="BULL")))
    assert not desk._trend_invalidated(SimpleNamespace(cand=SimpleNamespace(strategy="S6", direction="BEAR")))
    ask(desk, inputs, set())
    assert len(desk.trends) == 2 and desk.trends[-1] == Trend.DOWN   # requests do not touch the per-minute view


def recording(trader):
    """Wraps a trader transport and keeps every packet it was shown."""
    seen = []

    def t(system, user, schema):
        seen.append(json.loads(user.split("\n\nYour previous reply")[0]))
        return trader(system, user, schema)
    return t, seen


def test_an_open_structure_is_not_offered_again(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader())
    first = ask(desk, inputs, set(book))
    assert first.entered
    desk.ideas.propose("strategist", {**S3_IDEA, "why": "Same spread again."}, inputs.now)   # the same structure
    second = ask(desk, inputs, set(book))
    held = first.entered.cand.candidate_id
    assert desk.ideas.get("i2").cand["candidate_id"] == held and desk.ideas.get("i2").status == "ARMED"
    assert desk.conductor.offered[0]["enterable"] == "this structure is already open" and second.entered is None
    assert [p.cand.candidate_id for p in desk.broker.open].count(held) == 1
    assert [o.candidate_id for o in desk.state.open].count(held) == 1


def sized(size):
    def trader(system, user, schema):
        out = json.loads(picking_trader()(system, user, schema))
        return json.dumps({**out, "size_choice": size} if out["action"] == "ENTER" else out)
    return trader


def test_the_head_trader_sizes_by_conviction_and_the_card_scales(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, sized("THREE"))
    out = ask(desk, inputs, set(book))
    offered = out.offered["i1"]
    assert offered.lots == 1 and out.entered.lots == 3                 # ideas are priced per lot
    three = out.entered.cand
    assert three.max_profit > 2.5 * offered.max_profit and three.max_loss > 2.5 * offered.max_loss
    # The idea's one-SD profit level is scaled to the 3 lots held.
    assert out.entered.target_pnl == pytest.approx(offered.today["PNL_UP_1SD"] * 3, abs=0.01)
    risk = desk.state.open[0]
    assert risk.max_loss == three.max_loss and risk.at_stop == pytest.approx(3 * out.entered.card["loss_at_stop"])
    assert out.entered.card["lots"] == 3 and risk.capital > 0                # a spread blocks margin


def test_after_a_losing_streak_the_desk_enters_one_lot(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, sized("THREE"))
    desk.state.consecutive_losses = desk.gate.streak_one_lot
    out = ask(desk, inputs, set(book))
    assert out.blocked is None and out.entered is not None and out.entered.lots == 1


def test_no_entry_when_none_is_possible_but_the_book_is_shown(inputs):
    inputs.events = []
    trader, seen = recording(picking_trader())
    desk, book = make_desk(inputs, trader)
    desk.state.halted_reason = "daily loss limit hit"
    out = ask(desk, inputs, set(book))
    assert out.entries.startswith("desk halted") and out.entered is None
    packet = seen[-1]
    assert packet["IDEAS"][0]["enterable"].startswith("no entry now: desk halted")
    assert packet["HEADER"]["ENTRIES"].startswith("desk halted")
    assert packet["BOOK"]["HALTED"] == "daily loss limit hit" and packet["BOOK"]["DAILY_STOP"] == 20000
    assert desk.done_for_the_day(inputs.now)


def test_head_trader_sees_the_book(inputs):
    inputs.events = []
    trader, seen = recording(picking_trader())
    desk, book = make_desk(inputs, trader)
    out = ask(desk, inputs, set(book))
    held = out.entered.cand.candidate_id
    desk.state.realized_today = -1500.0
    desk.manage_exits(datetime(2026, 10, 28, 11, 1), spot=out.built.spot)
    ask(desk, inputs, set(book))
    b = seen[-1]["BOOK"]
    assert b["REALISED_TODAY"] == -1500.0 and b["OPEN"][held]["LOTS"] == out.entered.lots
    assert b["DAY_PNL"] == pytest.approx(-1500.0 + b["UNREALISED"], abs=0.01)
    assert b["ROOM_TO_STOP"] == pytest.approx(20000 + b["DAY_PNL"], abs=0.01)
    assert b["OPEN"][held]["WORST_CASE"] == desk.state.open[0].max_loss
    assert b["OPEN"][held]["AT_STOP"] == desk.state.open[0].at_stop
    assert b["RISK_ROOM"] == pytest.approx(20000 - 1500 - desk.state.open[0].at_stop, abs=0.01)
    assert b["MAX_LOTS_NOW"] == 3 and b["PROFIT_LOCK"]["AFTER"] == 10000
    assert seen[-1]["HEADER"]["ENTRIES"] == "OPEN"


def test_prepare_flattens_the_finished_packet_once(inputs, tmp_path):
    from desk.agents.validator import flatten
    from tests.test_daycontext import PLAN, _ctx

    desk, _ = make_desk(inputs, picking_trader("NO_TRADE"))
    desk.day = _ctx(tmp_path, {**PLAN, "for": inputs.now.date().isoformat()})
    built = desk.prepare(inputs)
    assert built.flat == flatten(built.market) and "PLAN_LEVELS.LEVELS" in built.flat


def test_t1_books_part_of_the_trade_and_the_rest_runs_from_breakeven(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, sized("THREE"))
    out = ask(desk, inputs, set(book))
    pos = out.entered
    card, cid = pos.card, pos.cand.candidate_id
    assert pos.lots == 3 and card["lots"] == 3 and desk.state.open[0].at_stop > 0
    t = datetime(2026, 10, 28, 11, 5)
    assert desk.manage_exits(t, spot=out.built.spot) == []                    # between the stop and T1
    # Spot reaches T1: Python books 2 of the 3 lots at once and the stop moves to breakeven.
    assert desk.manage_exits(t, spot=card["t1"] + 1) == []
    assert pos.lots == 1 and pos.card["lots"] == 1 and len(desk.broker.closed) == 1
    booked = desk.broker.closed[0]
    assert booked.lots == 2 and booked.exit_reason == "T1: book 2 of 3 lots, stop to breakeven"
    risk = desk.state.open[0]
    assert risk.at_stop == 0.0 and desk.state.realized_today == pytest.approx(booked.pnl)
    assert any("booked 2 lots" in h[2] for h in desk.ideas.get("i1").history)
    # The rest is at breakeven: unchanged quotes leave it under water (the spread), so it closes.
    [rest] = desk.manage_exits(t + timedelta(seconds=10), spot=card["t1"] + 1)
    assert rest.exit_reason == "breakeven stop after T1" and not desk.broker.open
    assert desk.ideas.get("i1").status == "CLOSED"


def test_the_thesis_stop_closes_the_whole_trade(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, sized("TWO"))
    out = ask(desk, inputs, set(book))
    stop = out.entered.card["stop_below"]
    [closed] = desk.manage_exits(datetime(2026, 10, 28, 11, 5), spot=stop - 1)
    assert closed.lots == 2 and closed.exit_reason.startswith(f"stop: spot {stop - 1:g} through {stop:g}")


def officer(card_for_row, appetite="TWO"):
    """An analyst that reads plainly and answers as the risk officer with `card_for_row(idea row)`."""
    base = reading_analyst()

    def t(system, user, schema):
        if "Role: risk officer" not in system:
            return base(system, user, schema)
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        return json.dumps({"conviction": "MED", "evidence": ["PX.SPOT"], "rationale": "Cards from the levels.",
                           "appetite": appetite, "cards": [card_for_row(r) for r in packet["IDEAS"]]})
    return t


def from_levels(row, verdict="GO"):
    """The first level at least 1.2 normal moves below spot as the stop, the first one a normal move
    above as T1 (none in this market: Python's drafted T1 stays)."""
    stop = next(fid for fid, v, pts, moves, pnl in reversed(row["levels"]) if moves <= -1.2)
    t1 = next((fid for fid, v, pts, moves, pnl in row["levels"] if moves >= 1), None)
    return {"idea": row["id"], "verdict": verdict, "stop": stop, "t1": t1, "time_limit_min": 40, "lots": "TWO",
            "why": "The level below holds the breakout."}


def test_the_risk_officer_writes_the_card_from_the_priced_levels(inputs):
    inputs.events = []
    trader, seen = recording(sized("TWO"))
    desk, book = make_desk(inputs, trader, analyst=officer(from_levels))
    out = ask(desk, inputs, set(book))
    idea = desk.ideas.get("i1")
    assert idea.levels and all(len(r) == 5 for r in idea.levels)                 # [id, value, pts, moves, pnl]
    card = out.entered.card
    stop_id = idea.card_set["src"]["stop"]
    assert card["by"] == "risk" and card["verdict"] == "GO" and card["time_limit_min"] == 40
    assert card["src"]["stop"] == stop_id and card["stop_below"] == next(r[1] for r in idea.levels if r[0] == stop_id)
    assert seen[-1]["IDEAS"][0]["cand"]["card"]["by"] == "risk"                  # the head trader saw it
    msg = desk.ideas.board.message(idea.card_set["msg"])
    assert msg["f"] == "risk" and msg["k"] == "CLAIM" and msg["say"].startswith("i1 card GO TWO:")


def test_no_go_keeps_an_idea_out_of_reach(inputs):
    inputs.events = []
    trader, seen = recording(picking_trader())
    desk, book = make_desk(inputs, trader, analyst=officer(lambda r: {**from_levels(r, "NO_GO"), "lots": "NONE",
                                                                      "why": "No stop fits the limit."}))
    out = ask(desk, inputs, set(book))
    assert out.entered is None
    assert seen[-1]["IDEAS"][0]["enterable"] == "trade card: risk officer: NO_GO: No stop fits the limit."


def test_a_card_level_that_is_not_a_price_level_is_dropped_and_told(inputs):
    inputs.events = []
    trader, seen = recording(picking_trader())
    desk, book = make_desk(inputs, trader, analyst=officer(lambda r: {**from_levels(r), "stop": "OC.PCR_OI"}))
    out = ask(desk, inputs, set(book))
    assert out.entered is None and desk.ideas.get("i1").card_set is None
    assert seen[-1]["IDEAS"][0]["enterable"] == "waiting for the risk officer's card"
    assert "card i1: OC.PCR_OI is not a price level in LEVELS" in desk.ideas.board.rejects("risk")[-1]["error"]


def test_a_stop_on_the_wrong_side_of_spot_fails_the_card(inputs):
    inputs.events = []
    trader, seen = recording(picking_trader())

    def above(row):                         # the drafted T2, a number in the packet, above spot
        return {**from_levels(row), "stop": str(row["cand"]["card"]["t2"])}
    desk, book = make_desk(inputs, trader, analyst=officer(above))
    out = ask(desk, inputs, set(book))
    assert out.entered is None
    assert "is not below spot" in seen[-1]["IDEAS"][0]["enterable"]


def managed(recs_for):
    """Plain reads, the risk officer's GO, and the trade manager answering with `recs_for(POSITIONS)`."""
    base = reading_analyst()

    def t(system, user, schema):
        if "Role: trade manager" not in system:
            return base(system, user, schema)
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        return json.dumps({"conviction": "MED", "evidence": ["PX.SPOT"], "rationale": "The trade.",
                           "health": "AMBER", "recs": recs_for(packet["POSITIONS"])})
    return t


def approving(trader_first):
    """Enters with `trader_first` on the first request; afterwards approves every pending rec."""
    calls = []

    def t(system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        calls.append(packet)
        if len(calls) == 1:
            return trader_first(system, user, schema)
        return json.dumps({"action": "NO_TRADE", "size_choice": "NONE", "thesis": "Approving the manager.",
                           "invalidation": "n/a", "approve": [r["id"] for r in packet["RECS"]]})
    return t, calls


def manager_minute(desk, inputs, book, t):
    """One minute after the entry: Python's tracking, then the mesh (the trade manager wakes)."""
    inputs.now = t
    built = desk.prepare(inputs)
    desk.track_ideas(built, inputs, 65, set(book))
    c = desk.conductor
    c.observe(built.market, t, desk.open_ids(), values=built.flat)
    res = c.work(built.market, t)
    c.wait_manager()
    return res, built


def test_the_trade_manager_recommends_and_the_head_trader_approves(inputs):
    inputs.events = []
    trader, seen = approving(sized("TWO"))
    exit_rec = lambda pos: [{"position": cid, "action": "EXIT", "why": "Breadth has rolled over."} for cid in pos]
    desk, book = make_desk(inputs, trader, analyst=managed(exit_rec))
    out = ask(desk, inputs, set(book))
    cid = out.entered.cand.candidate_id
    res, built = manager_minute(desk, inputs, book, datetime(2026, 10, 28, 11, 1))
    assert res.woken["manager"][0] == f"ENTERED {cid}: a new trade; read its thesis and card"
    assert built.market["POSITIONS"][cid]["LOTS"] == 2
    [rec] = desk.conductor.recs()
    assert rec["status"] == "PENDING" and rec["action"] == "EXIT" and rec["id"] == "r1"
    trig = desk.conductor.position_trigger()
    assert trig.position and trig.reasons == [f"MANAGER r1: EXIT {cid}: Breadth has rolled over."]
    # The head trader sees it in RECS, approves it, and Python closes the trade.
    ask(desk, inputs, set(book))
    assert seen[-1]["RECS"][0]["id"] == "r1" and seen[-1]["POSITIONS"][cid]["LOTS"] == 2
    assert not desk.broker.open and desk.broker.closed[-1].exit_reason.startswith("trade manager r1 (approved)")
    assert desk.conductor.recs()[0]["status"] == "APPROVED" and desk.conductor.recs()[0]["done"] == "closed"


def test_the_managers_numbers_are_pythons_and_a_closed_trade_ends_its_story(inputs):
    """H3: Python's position line beside the manager's words. H2: once the last trade closes, the
    manager's view says so, its threads are settled, a rec already ruled on raises no new request,
    and the head trader's DESK_FACTS lists the close."""
    inputs.events = []
    trader, seen = approving(sized("TWO"))
    exit_rec = lambda pos: [{"position": cid, "action": "EXIT", "why": "Breadth has rolled over."} for cid in pos]
    desk, book = make_desk(inputs, trader, analyst=managed(exit_rec))
    cid = ask(desk, inputs, set(book)).entered.cand.candidate_id
    manager_minute(desk, inputs, book, datetime(2026, 10, 28, 11, 1))
    board = desk.mesh.board
    review, rec = [m for m in board.messages() if m["f"] == "manager" and m["k"] == "CLAIM"]
    assert review["say"].startswith("The trade. [i1 2 lot | net ") and "T1 done: no]" in review["say"]
    assert rec["say"].startswith(f"r1 EXIT {cid}: Breadth has rolled over. [i1 2 lot | net ")
    board.post("manager", "OBS", "Tighten?", datetime(2026, 10, 28, 11, 1))      # a thread it started
    ask(desk, inputs, set(book))                   # r1 shown, approved and carried out: the trade closes
    assert not desk.broker.open
    assert desk.conductor.position_trigger() is None              # r1 was ruled on: no second request
    nb = board.notebook("manager")
    assert nb["stance"] == "FLAT" and nb["view"].startswith("no open trade: i1 closed 11:01 (trade manager r1")
    assert not [t for t in board.threads(status="OPEN") if board.messages(thread=t["id"])[0]["f"] == "manager"]
    built = desk.prepare(inputs)
    desk.track_ideas(built, inputs, 65, set(book))
    [row] = built.market["CLOSED_TODAY"]
    assert row[:4] == [cid, "i1", "11:01", 2] and row[4].startswith("trade manager r1")
    ask(desk, inputs, set(book))
    facts = seen[-1]["DESK_FACTS"]
    assert facts["CLOSED_TODAY"][0][0] == cid and facts["IDEAS_ENDED_TODAY"][0][:2] == ["i1", "CLOSED"]
    assert "CLOSED_TODAY" not in seen[-1]["MARKET"]


def test_a_one_lot_trade_is_told_to_exit_not_book(inputs):
    inputs.events = []
    trader, seen = recording(sized("ONE"))
    desk, book = make_desk(inputs, trader, analyst=managed(
        lambda pos: [{"position": cid, "action": "BOOK", "lots": 1, "why": "The move stalls."} for cid in pos]))
    ask(desk, inputs, set(book))
    manager_minute(desk, inputs, book, datetime(2026, 10, 28, 11, 1))
    assert not desk.conductor.recs()
    assert any("on a 1-lot trade, use EXIT" in r["error"] for r in desk.mesh.board.rejects("manager"))


def test_a_rec_shown_and_not_approved_is_rejected(inputs):
    inputs.events = []
    trader, seen = recording(sized("TWO"))
    desk, book = make_desk(inputs, trader, analyst=managed(
        lambda pos: [{"position": cid, "action": "BOOK", "lots": 1, "why": "The move stalls."} for cid in pos]))
    ask(desk, inputs, set(book))
    manager_minute(desk, inputs, book, datetime(2026, 10, 28, 11, 1))
    ask(desk, inputs, set(book))                                  # the head trader does not approve it
    assert desk.conductor.recs()[0]["status"] == "REJECTED" and desk.broker.open[0].lots == 2


def test_approved_recs_only_ever_reduce_risk(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, sized("THREE"))
    out = ask(desk, inputs, set(book))
    pos, spot = out.entered, out.built.spot
    stop, t1 = pos.card["stop_below"], pos.card["t1"]
    t = datetime(2026, 10, 28, 11, 2)
    rec = {"id": "r9", "position": pos.cand.candidate_id, "why": "w"}
    assert desk.apply_rec({**rec, "action": "TIGHTEN", "value": stop - 10}, t, spot).startswith("stop")  # wider: no
    assert pos.card["stop_below"] == stop
    assert desk.apply_rec({**rec, "action": "TIGHTEN", "value": spot + 5}, t, spot).startswith("stop")  # past spot: no
    assert desk.apply_rec({**rec, "action": "TIGHTEN", "value": stop + 10}, t, spot) == f"stop moved to {stop + 10:g}"
    assert desk.apply_rec({**rec, "action": "RAISE_TARGET", "value": t1 - 5}, t, spot).startswith("target")  # closer: no
    assert desk.apply_rec({**rec, "action": "RAISE_TARGET", "value": t1 + 20}, t, spot) == f"T1 moved to {t1 + 20:g}"
    assert desk.apply_rec({**rec, "action": "BOOK", "lots": 1}, t, spot) == "booked 1 lots" and pos.lots == 2
    assert desk.apply_rec({**rec, "action": "EXIT"}, t, spot) == "closed" and not desk.broker.open
    assert desk.apply_rec({**rec, "action": "EXIT"}, t, spot) == "not open any more"


def test_the_book_view_adds_up_the_open_trades(inputs):
    inputs.events = []
    trader, seen = recording(sized("TWO"))
    desk, book = make_desk(inputs, trader)
    flat = desk.exposure(desk.context(desk.prepare(inputs), inputs, 65))
    assert flat == {"OPEN": 0, "DIRECTION": "FLAT"}
    out = ask(desk, inputs, set(book))                               # a bull call spread, 2 lots
    built = desk.prepare(inputs)
    desk.track_ideas(built, inputs, 65, set(book))
    e = built.market["RISK"]["EXPOSURE"]
    assert e["OPEN"] == 1 and e["DIRECTION"] == "LONG" and e["PNL_PER_PT"] > 0 and e["BY_DIRECTION"] == {"BULL": 1}
    p = e["PNL_IF"]
    assert p["DOWN_TO_FLAT"] < p["DOWN_30M"] < p["NOW"] < p["UP_30M"] < p["UP_TO_FLAT"]
    assert e["DECAY_PER_HOUR"] < 0                                     # a long spread near the money pays decay
    assert e["MOVE_TO_FLAT_PTS"] > e["MOVE_30M_PTS"] > 0
    # The view is the trades as held: one lot of the same trade moves half as much.
    out.entered.lots = 1
    one = desk.exposure(desk.context(built, inputs, 65))
    assert one["PNL_PER_PT"] == pytest.approx(e["PNL_PER_PT"] / 2, abs=0.01)
    out.entered.lots = 2
    ask(desk, inputs, set(book))
    assert seen[-1]["BOOK"]["EXPOSURE"]["DIRECTION"] == "LONG"


def test_after_arming_the_strikes_and_levels_stay_and_only_the_rupees_move(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader("NO_TRADE"))
    ask(desk, inputs, set(book))
    idea = desk.ideas.get("i1")
    assert idea.status == "ARMED" and idea.armed_at
    legs, card = idea.cand["legs"], idea.cand["card"]
    # The market moves on: ATM steps up, spot rises. Waiting, the idea would have followed it.
    built = desk.prepare(inputs)
    built.flat = {**built.flat, "OC.ATM_STRIKE": built.flat["OC.ATM_STRIKE"] + 2 * built.strike_step}
    built.spot += 30
    desk.track_ideas(built, inputs, 65, set(book))
    now = desk.ideas.get("i1")
    assert [(l["strike"], l["side"]) for l in now.cand["legs"]] == [(l["strike"], l["side"]) for l in legs]
    for k in ("stop_below", "t1", "t2"):
        assert now.cand["card"][k] == card[k]
    assert now.cand["card"]["t1_pts"] == pytest.approx(card["t1_pts"] - 30, abs=0.02)   # the distances are live
    assert now.cand["card"]["gain_t1"] != card["gain_t1"]
