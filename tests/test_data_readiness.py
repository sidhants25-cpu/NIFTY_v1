from datetime import datetime

from desk.bars import BarBuilder
from desk.marketdata import data_health, STALE_AFTER_S, overlay_live
from desk.store import MarketState
import pandas as pd


def test_one_fresh_option_does_not_hide_missing_oi():
    state = MarketState()
    state.apply({'instrument_key': 'fresh', 'oi': 1})
    health = data_health(state, BarBuilder(), 0, datetime(2026, 10, 29, 12),
                         'spot', 'vix', 'fut', ['fresh', 'missing'], [], STALE_AFTER_S)
    assert health['STATUS']['OC'] == 'STALE'


def test_stale_feed_does_not_overwrite_rest_chain(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr('desk.store.time.time', lambda: clock[0])
    state = MarketState()
    state.apply({'instrument_key': 'leg', 'bid': 100, 'ask': 101, 'ltp': 100.5})
    clock[0] += 20
    chain = pd.DataFrame([{'instrument_key': 'leg', 'bid': 110, 'ask': 111, 'ltp': 110.5}])
    assert overlay_live(chain, state).iloc[0]['bid'] == 110
    state.apply({'instrument_key': 'leg', 'bid': 0, 'ask': 0})
    assert overlay_live(chain, state).iloc[0]['bid'] == 0
