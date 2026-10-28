import json
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.mesh import Mesh
from desk.board import Board
from desk.config import load_settings
from desk.regime import load_regime_config
from desk.runner import Desk
from desk.strategies import load_costs
from desk.watches import Watches
from tests.test_agents import ROLE_MARKERS, fake_analyst
from tests.test_snapshot import inputs  # noqa: F401  (fixture)


BULL_SPREAD = {"structure": "S3", "direction": "BULL", "legs": []}     # the playbook's default construction


def picking_trader(action="ENTER", ticket=BULL_SPREAD):
    """ENTERs `ticket` whenever entries are open; otherwise passes."""
    def t(system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        if action == "ENTER" and packet["HEADER"]["ENTRIES"] == "OPEN" and packet["HEADER"]["KIND"] == "DECISION":
            return json.dumps({"action": "ENTER", "trade": ticket, "size_choice": "FULL",
                               "thesis": "Analysts aligned with the regime.", "invalidation": "Regime flips."})
        return json.dumps({"action": "NO_TRADE", "size_choice": "NONE",
                           "thesis": "Nothing compelling.", "invalidation": "n/a"})
    return t


def lenient_analyst():
    """Abstains on everything: the desk must still work with no analyst views."""
    return lambda s, u, schema: "{}"


ROLE_FIELDS = {"price": {"bias": "NEUTRAL"},
               "chain": {"bias": "NEUTRAL", "positioning": "DISAGREE"},
               "vol": {"vol_view": "NEUTRAL", "event_flags": [], "recommend_size": "HALF"},
               "breadth": {"confirms_trend": "MIXED", "leaders": []}}


def reading_analyst():
    """A plain valid read from every analyst, citing the regime."""
    def t(system, user, schema):
        packet = json.loads(user.split("\n\nYour previous reply")[0])
        role = next(r for r, m in ROLE_MARKERS.items() if f"Role: {m}" in system)
        base = {"conviction": "LOW", "evidence": ["REGIME.TREND"], "headline": "Mixed picture.",
                "rationale": "Mixed picture."}
        if role == "devil":
            return json.dumps({**base, "target": packet["TARGET"]["ID"], "strongest_objection_ref": "PX.VWAP"})
        return json.dumps({**base, **ROLE_FIELDS[role]})
    return t


def make_desk(inp, trader, analyst=None):
    book = {r.instrument_key: (r.bid, r.ask) for r in inp.chain.itertuples()}
    deltas = {r.instrument_key: r.delta for r in inp.chain.itertuples()}
    desk = Desk(load_settings(), load_regime_config(), load_costs(), analyst or reading_analyst(), trader,
                quote=lambda k: book[k], tick_age=lambda k: 0.5, delta=deltas.get)
    return desk, book


def ask(desk, inp, streamable, kind="DECISION", lot_size=65):
    """One head-trader request on the desk's own transports (a fresh board on the first call)."""
    if not hasattr(desk, "conductor"):
        d = Path(tempfile.mkdtemp())
        b = Board(d / "desk.db", inp.now.date())
        b.put("opening_opus", inp.now.isoformat())
        desk.mesh = Mesh(b)
        desk.conductor = Conductor(b, desk.mesh, Watches(d / "desk.db", inp.now.date()), desk.analyst, desk.trader,
                                   desk.day, MeshConfig())
    built = desk.prepare(inp)
    return desk.request(desk.conductor, Trigger(kind, ["TEST"]), built, inp, lot_size, streamable)


def test_cycle_enters_through_risk_gate_and_exits_at_close(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader())
    out = ask(desk, inputs, set(book))
    assert out.agents.decision.action.value == "ENTER", out.agents.overridden
    assert out.gate.ok and out.entered is not None
    assert out.entered.lots >= 1 and desk.state.open[0].max_loss <= 10000
    closed = desk.manage_exits(datetime(2026, 10, 28, 15, 16), spot=out.built.spot)
    assert closed and closed[0].exit_reason == "time: forced flat"
    assert not desk.broker.open and not desk.state.open


def test_legs_off_feed_cannot_be_entered(inputs):
    inputs.events = []
    desk, book = make_desk(inputs, picking_trader())
    out = ask(desk, inputs, set())
    assert "leg not on live feed" in out.agents.overridden
    assert out.entered is None and out.agents.decision.action.value == "NO_TRADE"


def test_head_trader_places_the_strikes_and_python_builds_the_trade(inputs):
    inputs.events = []
    put_spread = {"structure": "S4", "direction": "BULL",
                  "legs": [{"action": "SELL", "side": "PE", "at": "OC.PUT_WALLS.PUT_WALL_1-1"},
                           {"action": "BUY", "side": "PE", "at": "W2"}]}
    desk, book = make_desk(inputs, picking_trader(ticket=put_spread))
    built = desk.prepare(inputs)
    wall = built.market["OC"]["PUT_WALLS"]["PUT_WALL_1"]
    out = ask(desk, inputs, set(book))
    legs = {(l.action, l.strike) for l in out.package.legs}
    step = built.strike_step
    assert legs == {("SELL", wall - step), ("BUY", wall - 3 * step)}, out.agents.overridden
    assert out.package.candidate_id == out.agents.decision.candidate_id
    assert out.package.lots >= 1 and out.package.max_loss <= 10000 and not out.package.rejected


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
    assert fresh.broker.open[0].mtm(fresh.quote) == pytest.approx(desk.broker.open[0].mtm(desk.quote))
    # The resumed position still exits and books into the resumed P&L.
    closed = fresh.manage_exits(datetime(2026, 10, 28, 15, 16), spot=out.built.spot)
    assert closed and fresh.state.realized_today == pytest.approx(-228.0 + closed[0].pnl)
    assert json.loads(state.read_text())["open_positions"] == []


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
    # Forced flat still happens without quotes.
    closed = desk.manage_exits(datetime(2026, 10, 28, 15, 16), spot=out.built.spot)
    assert closed and closed[0].exit_reason == "time: forced flat"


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
    desk, book = make_desk(inputs, picking_trader(), analyst=lenient_analyst())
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
    pos = SimpleNamespace(cand=SimpleNamespace(strategy="S3", direction="BULL", candidate_id="bull"))
    desk.broker.open.append(pos)
    desk.observe_regime(Trend.RANGE)
    desk.observe_regime(Trend.RANGE)
    assert not desk._trend_invalidated(pos)            # entered ahead of the label: a range is not against it
    desk.observe_regime(Trend.DOWN)
    assert not desk._trend_invalidated(pos)            # one minute against it
    desk.observe_regime(Trend.DOWN)
    assert desk._trend_invalidated(pos)
    desk.observe_regime(Trend.UP)                      # the trend it rode ...
    desk.observe_regime(Trend.RANGE)
    desk.observe_regime(Trend.RANGE)
    assert desk._trend_invalidated(pos)                # ... is gone
    desk.broker.open.clear()
    ask(desk, inputs, set())
    assert len(desk.trends) == 2 and desk.trends[-1] == Trend.RANGE   # requests do not touch the per-minute view


def recording(trader):
    """Wraps a trader transport and keeps every packet it was shown."""
    seen = []

    def t(system, user, schema):
        seen.append(json.loads(user.split("\n\nYour previous reply")[0]))
        return trader(system, user, schema)
    return t, seen


def test_an_open_structure_is_not_entered_again(inputs):
    inputs.events = []
    first_leg = {"structure": "S3", "direction": "BULL", "legs": [{"action": "BUY", "side": "CE", "at": "ATM"},
                                                                  {"action": "SELL", "side": "CE", "at": "ATM+4"}]}
    desk, book = make_desk(inputs, picking_trader(ticket=first_leg))
    first = ask(desk, inputs, set(book))
    assert first.entered, first.agents.overridden
    second = ask(desk, inputs, set(book))
    assert second.entered is None and "already open" in second.agents.overridden
    held = first.entered.cand.candidate_id
    assert [p.cand.candidate_id for p in desk.broker.open].count(held) == 1
    assert [o.candidate_id for o in desk.state.open].count(held) == 1


def test_half_size_rescales_the_trade_it_enters(inputs):
    inputs.events = []

    def half(system, user, schema):
        out = json.loads(picking_trader()(system, user, schema))
        return json.dumps({**out, "size_choice": "HALF"} if out["action"] == "ENTER" else out)

    desk, book = make_desk(inputs, half)
    desk.gate.trade_limit = 20000                           # room for a multi-lot candidate
    out = ask(desk, inputs, set(book))
    offered = out.package
    assert offered.lots == 3 and out.entered.lots == 1
    one = out.entered.cand
    assert one.lots == 1 and one.max_profit < offered.max_profit / 2 and one.max_loss < offered.max_loss / 2
    # The S3 target (a share of max profit) is now reachable: it is computed for the 1 lot held.
    assert one.max_profit / one.lots * out.entered.lots == pytest.approx(one.max_profit)
    assert desk.state.open[0].max_loss == one.max_loss


def test_half_of_one_lot_is_refused(inputs):
    inputs.events = []

    def half(system, user, schema):
        out = json.loads(picking_trader()(system, user, schema))
        return json.dumps({**out, "size_choice": "HALF"} if out["action"] == "ENTER" else out)

    desk, book = make_desk(inputs, half)
    out = ask(desk, inputs, set(book))
    assert out.entered is None and out.blocked == "HALF of 1 lot rounds to zero lots"


def test_no_entry_when_none_is_possible_but_the_book_is_shown(inputs):
    inputs.events = []
    trader, seen = recording(picking_trader())
    desk, book = make_desk(inputs, trader)
    desk.state.halted_reason = "daily loss limit hit"
    out = ask(desk, inputs, set(book))
    assert out.entries.startswith("desk halted") and out.package is None and out.entered is None
    packet = seen[-1]
    assert "IDEA" not in packet and "DEVIL" not in packet and packet["HEADER"]["ENTRIES"].startswith("desk halted")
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
    b, pos = seen[-1]["BOOK"], seen[-1]["POSITIONS"][held]
    assert b["REALISED_TODAY"] == -1500.0 and pos["LOTS"] == out.entered.lots and "OPEN" not in b
    assert b["DAY_PNL"] == pytest.approx(-1500.0 + b["UNREALISED"], abs=0.01)
    assert b["ROOM_TO_STOP"] == pytest.approx(20000 + b["DAY_PNL"], abs=0.01)
    assert b["TO_TARGET"] == 11500.0 and pos["WORST_CASE"] == desk.state.open[0].max_loss
    assert seen[-1]["HEADER"]["ENTRIES"] == "OPEN"


def test_prepare_flattens_the_finished_packet_once(inputs, tmp_path):
    from desk.agents.validator import flatten
    from tests.test_daycontext import PLAN, _ctx

    desk, _ = make_desk(inputs, picking_trader("NO_TRADE"))
    desk.day = _ctx(tmp_path, {**PLAN, "for": inputs.now.date().isoformat()})
    built = desk.prepare(inputs)
    assert built.flat == flatten(built.market) and "PLAN_LEVELS.LEVELS" in built.flat
