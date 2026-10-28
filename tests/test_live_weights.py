from types import SimpleNamespace

import pandas as pd
import pytest

from desk.config import load_free_float_shares, load_settings
from desk.features.breadth import breadth
from desk.store import MarketState
from scripts.run_desk import stocks_frame


def test_live_weights_and_previous_close_contribution():
    shares = load_free_float_shares()
    assert len(shares) == 50 and "BAJAJ-AUTO" in shares
    universe = SimpleNamespace(constituents=pd.DataFrame(
        [{"trading_symbol": s, "instrument_key": s} for s in shares]))
    state = MarketState()
    for symbol in shares:
        state.apply({"instrument_key": symbol, "ltp": 200 if symbol == "HDFCBANK" else 100,
                     "prev_close": 100})
    stocks, source = stocks_frame(state, universe, load_settings(), shares)
    row = stocks.set_index("symbol").loc["HDFCBANK"]
    assert source == "LIVE_FREE_FLOAT"
    assert stocks.weight.sum() == pytest.approx(100)
    assert row.weight == pytest.approx(100 * shares["HDFCBANK"] * 200 / sum(
        shares[s] * (200 if s == "HDFCBANK" else 100) for s in shares))
    assert breadth(stocks, 25000)["weighted_contribution_pts"] == pytest.approx(
        25000 * shares["HDFCBANK"] / sum(shares.values()))
    assert breadth(stocks, 25000)["pct_advancing"] == pytest.approx(row.weight)
    state.price_updated_at["HDFCBANK"] = 0
    with pytest.raises(ValueError, match="HDFCBANK"):
        stocks_frame(state, universe, load_settings(), shares)
