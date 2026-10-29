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


def condor(costs, limit=36000):
    chain = synthetic_chain(iv=0.2)  # richer premium so a 1-lot condor passes every engine filter
    for c in gen_iron_condor(chain, "e", 50):
        evaluate(c, ctx(max_loss_per_trade=limit, max_lots=1), costs)
        if not c.rejected:
            return c, chain
    raise AssertionError("no tradeable condor in synthetic chain")


def check(gate, c, st, now=NOON, expiry=False, ages=(0.5,), at_stop=2000.0):
    """`at_stop`: what a lot of `c` loses at its card's stop."""
    return gate.check(c, st, now, expiry, list(ages), at_stop)


def test_limits_derived_from_capital(gate):
    assert (gate.daily_limit, gate.per_lot_at_stop, gate.expiry_cap, gate.capital_cap, gate.max_lots) == \
        (20000, 3000, 36000, 120000, 3)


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


def test_losses_at_the_stops_must_fit_the_daily_stop(gate, costs):
    c, _ = condor(costs)
    st = RiskState(realized_today=-19000)
    d = check(gate, c, st)                                    # 19,000 lost + 2,000 at this stop
    assert not d.ok and any("daily stop" in r for r in d.reasons)
    # An open trade counts by its loss at its stop, not its expiry worst case.
    assert check(gate, c, RiskState(open=[OpenRisk("a", 30000, at_stop=9000)])).ok
    assert not check(gate, c, RiskState(open=[OpenRisk("a", 30000, at_stop=9000), OpenRisk("b", 30000, at_stop=9500)])).ok


def test_a_lot_may_lose_at_most_the_limit_at_its_stop_and_the_expiry_cap_holds(gate, costs):
    c, _ = condor(costs)
    assert check(gate, c, RiskState(), at_stop=3000).ok
    d = check(gate, c, RiskState(), at_stop=3100)
    assert not d.ok and d.reasons == ["a lot loses 3100 at the stop (max 3000)"]
    assert check(gate, c, RiskState(), at_stop=None).reasons == ["no trade card: no stop"]
    big = c.resized(3, costs)
    big.max_loss = 36500.0
    assert check(gate, big, RiskState()).reasons == ["expiry worst case 36500 > cap 36000"]


def test_capital_in_use_counts_margin_for_short_structures_and_premium_for_long_ones(gate, costs):
    from desk.risk import capital_in_use

    c, _ = condor(costs)
    assert capital_in_use(c, 2, 32000) == 64000                                 # a condor sells options
    long_call = Candidate("l", "S6", "x", "BULL", "e", [Leg("K", 25500, "CE", "BUY", 150.0, 0.5, 13, 1e6, 0.5, 0.4)],
                          lots=1, lot_size=65, net_premium=150.0)
    assert capital_in_use(long_call, 3, 32000) == 150.0 * 65 * 3
    full = RiskState(open=[OpenRisk("a", 30000, at_stop=3000, capital=100000)])
    d = check(gate, c, full)
    assert not d.ok and d.reasons == ["capital in use 132000 would exceed 120000"]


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


def test_sizes_are_one_two_or_three_lots_and_one_after_a_losing_streak(gate, costs):
    c, _ = condor(costs)
    assert [gate.lots_allowed(RiskState(), n) for n in (1, 2, 3, 4)] == [1, 2, 3, 3]
    assert gate.lots_allowed(RiskState(consecutive_losses=2), 3) == 1
    two = c.resized(2, costs)
    assert check(gate, two, RiskState()).ok
    d = check(gate, two, RiskState(consecutive_losses=2))
    assert not d.ok and d.reasons == ["2 lots: at most 1 now"]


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


def test_the_profit_lock_halts_the_desk_when_a_good_day_falls_back(gate, costs):
    c, _ = condor(costs)
    st = RiskState(realized_today=9000, unrealized=2000)
    assert gate.update_kill_switch(st) is None and st.day_peak == 11000
    assert check(gate, c, st).ok                              # a good day keeps trading
    st.unrealized = -4000                                      # back to +5,000
    assert gate.update_kill_switch(st).startswith("profit lock: the day reached 11000 and fell back to 5000")
    assert not check(gate, c, st).ok
    off = RiskGate({**load_settings()["risk"], "profit_lock_after": None})
    st = RiskState(realized_today=9000, unrealized=2000)
    off.update_kill_switch(st)
    st.unrealized = -4000
    assert off.update_kill_switch(st) is None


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
    assert not gate.done_for_the_day(RiskState(realized_today=10000), NOON, False)  # a good day keeps going
    assert gate.done_for_the_day(RiskState(halted_reason="profit lock"), NOON, False)
    assert gate.done_for_the_day(RiskState(halted_reason="daily loss limit hit"), NOON, False)
