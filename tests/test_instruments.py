from datetime import date

import pytest

from desk.upstox.instruments import resolve_universe
from tests.conftest import TODAY


def test_resolves_live_futures_and_expiries(master, cfg):
    u = resolve_universe(master, cfg, today=TODAY)
    # 27 Oct has expired; next two monthly futures and next two weekly expiries remain
    assert list(u.futures["instrument_key"]) == ["NSE_FO|FUT1", "NSE_FO|FUT2"]
    assert u.option_expiries == [date(2026, 11, 3), date(2026, 11, 10)]
    assert u.lot_size == 75
    assert u.strike_step == 50
    assert len(u.constituents) == len(cfg["universe"]["constituents"])


def test_strike_window_around_atm(master, cfg):
    u = resolve_universe(master, cfg, today=TODAY)
    assert u.atm_strike(25512.3) == 25500
    near = u.strikes_near(25512.3, each_side=2)
    assert sorted(near["strike_price"].unique()) == [25400, 25450, 25500, 25550, 25600]
    assert len(near) == 5 * 2 * 2  # strikes x sides x expiries


def test_missing_constituent_is_an_error(master, cfg):
    cfg["universe"]["constituents"] = cfg["universe"]["constituents"] + ["NOTASTOCK"]
    with pytest.raises(LookupError, match="NOTASTOCK"):
        resolve_universe(master, cfg, today=TODAY)
