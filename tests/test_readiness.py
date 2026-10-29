from datetime import date, datetime

import pytest

from desk import persist
from desk.marketdata import QuoteBook
from desk.paper import PaperBroker, valid_quote
from desk.risk import RiskState, RiskGate
from desk.store import MarketState
from desk.strategies import load_costs
from tests.test_risk_and_paper import condor


def test_oi_and_ltp_do_not_refresh_depth(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr('desk.store.time.time', lambda: clock[0])
    state = MarketState()
    state.apply({'instrument_key': 'L', 'bid': 10, 'ask': 11})
    clock[0] += 40
    state.apply({'instrument_key': 'L', 'oi': 123, 'ltp': 10.5})
    assert state.age_s('L') == 0 and state.quote_age_s('L') == 40
    quotes = QuoteBook(state, lambda: True, clock=lambda: clock[0])
    assert quotes('L') == (0, 0)
    quotes.refresh(lambda keys: {'L': {'bid': 12, 'ask': 13}}, ['L'])
    assert quotes('L') == (12, 13)
    clock[0] += 31
    assert quotes('L') == (0, 0)


@pytest.mark.parametrize('q', [(0, 0), (12, 11), (1, float('inf')), (float('nan'), 1)])
def test_invalid_quotes_never_fill(q):
    assert not valid_quote(*q)
    costs = load_costs()
    cand, _ = condor(costs)
    broker = PaperBroker(costs, lambda k: q)
    with pytest.raises(ValueError):
        broker.enter(cand, 1, datetime(2026, 10, 29, 12))
    assert broker.open == []


def test_unresolved_positions_cannot_disappear_on_date_roll(tmp_path):
    costs = load_costs()
    cand, _ = condor(costs)
    broker = PaperBroker(costs, lambda k: (10, 11))
    broker.enter(cand, 1, datetime(2026, 10, 29, 12))
    path = tmp_path / 'state.json'
    persist.save(path, date(2026, 10, 29), RiskState(), broker.open, [])
    for day in [date(2026, 10, 30), date(2026, 11, 2)]:
        with pytest.raises(RuntimeError, match='Unresolved'):
            persist.load(path, day, costs)


def test_entry_reserves_weekly_risk(cfg):
    cand, _ = condor(load_costs())
    gate = RiskGate(cfg['risk'])
    result = gate.check(cand, RiskState(realized_week=-39999), datetime(2026, 10, 29, 12),
                        False, [0.5] * len(cand.legs), 10000, 0)
    assert not result.ok and any('weekly stop' in r for r in result.reasons)
