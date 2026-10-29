from datetime import datetime

import pytest

from desk.config import load_settings
from desk.paper import PaperBroker, exit_signal
from desk.risk import OpenRisk, RiskGate, RiskState
from desk.strategies import Candidate, Leg, evaluate, gen_iron_condor, load_costs
from tests.test_strategies import SPOT, ctx, synthetic_chain

NOON = datetime(2026, 10, 28, 12, 0)


@pytest.fixture
def gate():
    return RiskGate(load_settings()["risk"])


@pytest.fixture
def costs():
    return load_costs()


def condor(costs, limit=10000):
    chain = synthetic_chain(iv=0.2)  # richer premium so a 1-lot condor passes every engine filter
    for c in gen_iron_condor(chain, "e", 50):
        evaluate(c, ctx(max_loss_per_trade=limit), costs)
        if not c.rejected:
            return c, chain
    raise AssertionError("no tradeable condor in synthetic chain")


def check(gate, c, st, now=NOON, expiry=False, ages=(0.5,), margin=30000, used=0):
    return gate.check(c, st, now, expiry, list(ages), margin, used)


def test_limits_derived_from_capital(gate):
    assert (gate.daily_limit, gate.trade_limit) == (20000, 10000)


def test_accepts_clean_trade(gate, costs):
    c, _ = condor(costs)
    d = check(gate, c, RiskState())
    assert d.ok and d.lots == c.lots


@pytest.mark.parametrize("now,expiry,ok", [
    (datetime(2026, 10, 28, 9, 20), False, False),
    (datetime(2026, 10, 28, 14, 0), False, True),
    (datetime(2026, 10, 28, 14, 0), True, False),   # expiry day cutoff 13:30
    (datetime(2026, 10, 28, 14, 45), False, False),
])
def test_entry_window(gate, costs, now, expiry, ok):
    c, _ = condor(costs)
    assert check(gate, c, RiskState(), now=now, expiry=expiry).ok is ok


def test_worst_case_of_all_positions_must_fit_daily_stop(gate, costs):
    c, _ = condor(costs)
    st = RiskState(realized_today=-19000)
    d = check(gate, c, st)
    assert not d.ok and any("daily stop" in r for r in d.reasons)
    st = RiskState(open=[OpenRisk("a", 10000)])
    assert check(gate, c, st).ok


def test_naked_short_blocked(gate, costs):
    leg = Leg("K", 25500, "CE", "SELL", 80, 0.5, 13, 1e6, 0.5, 0.4)
    naked = Candidate("n", "S4", "x", "BEAR", "e", [leg], lots=1, lot_size=75, max_loss=100)
    d = check(gate, naked, RiskState())
    assert "naked short option leg" in d.reasons


def test_stale_quotes_and_halt(gate, costs):
    c, _ = condor(costs)
    assert not check(gate, c, RiskState(), ages=(0.5, 9.0)).ok
    st = RiskState(realized_today=-12000, unrealized=-8500)
    assert gate.update_kill_switch(st)
    assert not check(gate, c, st).ok


def test_consecutive_losses_halve_size(costs):
    cfg = {**load_settings()["risk"], "capital": 10_000_000}   # big book so only lots matter
    big = RiskGate(cfg)
    c, _ = condor(costs, limit=1e9)
    c.max_loss = c.max_loss / c.lots * 4
    c.lots = 4
    assert big.check(c, RiskState(), NOON, False, [0.1], 0, 0).lots == 4
    d = big.check(c, RiskState(consecutive_losses=3), NOON, False, [0.1], 0, 0)
    assert d.ok and d.lots == 2
    c.max_loss, c.lots = c.max_loss / 4, 1                     # never below 1 lot
    d = big.check(c, RiskState(consecutive_losses=3), NOON, False, [0.1], 0, 0)
    assert d.ok and d.lots == 1


def test_paper_round_trip_and_exits(costs):
    c, chain = condor(costs)
    book = {r.instrument_key: (r.bid, r.ask) for r in chain.itertuples()}
    broker = PaperBroker(costs, lambda k: book[k])
    pos = broker.enter(c, c.lots, NOON)
    # Immediately closing loses the spread twice plus costs.
    assert pos.mtm(lambda k: book[k]) < 0
    assert exit_signal(pos, lambda k: book[k], NOON, force_flat=False, spot=SPOT) is None
    assert exit_signal(pos, lambda k: book[k], NOON, force_flat=True) == "time: forced flat"

    # Options decay to near zero: condor hits its profit target.
    decayed = {k: (0.05, 0.10) for k in book}
    assert exit_signal(pos, lambda k: decayed[k], NOON, force_flat=False, spot=SPOT) == "target"
    broker.quote = lambda k: decayed[k]
    closed = broker.exit(pos, NOON, "target")
    assert closed.pnl > 0 and not broker.open and broker.closed == [closed]


def test_condor_stops_when_spot_touches_short_strike(costs):
    c, chain = condor(costs)
    book = {r.instrument_key: (r.bid, r.ask) for r in chain.itertuples()}
    pos = PaperBroker(costs, lambda k: book[k]).enter(c, c.lots, NOON)
    short_put = min(l.strike for l in c.legs if l.action == "SELL")
    assert exit_signal(pos, lambda k: book[k], NOON, False, spot=short_put) == "stop: spot touched short strike"


def test_paper_pnl_is_net_of_every_charge(costs):
    from desk.costs import order_charges

    c, chain = condor(costs)
    book = {r.instrument_key: (r.bid, r.ask) for r in chain.itertuples()}
    broker = PaperBroker(costs, lambda k: book[k])
    pos = broker.enter(c, c.lots, NOON)
    expected_entry = sum(order_charges(pos.entry[l.instrument_key] * pos.qty, l.action == "BUY", costs)["total"]
                         for l in c.legs)
    assert pos.entry_costs == pytest.approx(expected_entry)
    # Net MTM right after entry: lose the spread + slippage + entry charges + estimated exit charges.
    assert pos.mtm(lambda k: book[k]) < -pos.entry_costs
    closed = broker.exit(pos, NOON, "test")
    assert closed.pnl == pytest.approx(closed.gross_pnl - closed.entry_costs - closed.exit_costs)
    assert closed.charges["stt"] > 0 and closed.charges["gst"] > 0 and closed.charges["brokerage"] == 20 * 8


def test_daily_profit_target_stops_new_entries(gate, costs):
    c, _ = condor(costs)
    assert gate.profit_target == 10000
    assert check(gate, c, RiskState(realized_today=9999)).ok
    d = check(gate, c, RiskState(realized_today=10000))
    assert not d.ok and any("profit target" in r for r in d.reasons)


def test_profit_target_can_be_disabled(costs):
    risk = {**load_settings()["risk"], "daily_profit_target_pct": None}
    c, _ = condor(costs)
    assert check(RiskGate(risk), c, RiskState(realized_today=50000)).ok


def test_an_open_structure_cannot_be_entered_again(gate, costs):
    c, _ = condor(costs)
    st = RiskState(open=[OpenRisk(c.candidate_id, c.max_loss)])
    d = check(gate, c, st)
    assert not d.ok and "this structure is already open" in d.reasons


def test_closing_one_position_releases_only_its_own_risk():
    st = RiskState(open=[OpenRisk("A", 5000), OpenRisk("A", 4000), OpenRisk("B", 3000)])
    st.record_close("A", -100)
    assert [(o.candidate_id, o.max_loss) for o in st.open] == [("A", 4000), ("B", 3000)]


def test_entry_window_leaves_room_for_the_decision(gate):
    # A request at 14:26 whose answer may take 5 minutes would land after the 14:30 cutoff.
    st = RiskState()
    assert gate.account_blocks(st, datetime(2026, 10, 28, 14, 24), False, 300) == []
    assert gate.account_blocks(st, datetime(2026, 10, 28, 14, 26), False, 300)[0].startswith("outside entry window")
    assert gate.account_blocks(st, datetime(2026, 10, 28, 13, 26), True, 300)      # expiry day: 13:30
    assert not gate.done_for_the_day(st, datetime(2026, 10, 28, 14, 26), False)    # exits still matter
    assert gate.done_for_the_day(st, datetime(2026, 10, 28, 14, 31), False)
    assert gate.done_for_the_day(RiskState(realized_today=10000), NOON, False)     # profit target
    assert gate.done_for_the_day(RiskState(halted_reason="daily loss limit hit"), NOON, False)
