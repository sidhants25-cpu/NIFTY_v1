import math

import numpy as np
import pandas as pd
import pytest

from desk.features import breadth, futures, indicators, options


# --- options pricing ------------------------------------------------------------

def test_black76_atm_matches_closed_form():
    # F=K, r=0: C = F * (2N(sigma*sqrt(t)/2) - 1) = 100 * (2N(0.1) - 1)
    assert options.black76(100, 100, 1.0, 0.2, 0.0, "CE") == pytest.approx(7.965567, abs=1e-5)


def test_put_call_parity():
    f, k, t, v, r = 25500, 25300, 7 / 365, 0.13, 0.065
    c = options.black76(f, k, t, v, r, "CE")
    p = options.black76(f, k, t, v, r, "PE")
    assert c - p == pytest.approx(math.exp(-r * t) * (f - k), abs=1e-8)


@pytest.mark.parametrize("side,k", [("CE", 25800), ("PE", 25200), ("CE", 25500)])
def test_implied_vol_round_trip(side, k):
    f, t, r = 25500, 5 / 365, 0.065
    price = options.black76(f, k, t, 0.142, r, side)
    assert options.implied_vol(price, f, k, t, r, side) == pytest.approx(0.142, abs=1e-5)


def test_implied_vol_rejects_below_intrinsic():
    assert options.implied_vol(10, 25500, 25000, 5 / 365, 0.0, "CE") is None


def test_greeks_signs_and_atm_delta():
    g_c = options.greeks(25500, 25500, 7 / 365, 0.13, 0.0, "CE")
    g_p = options.greeks(25500, 25500, 7 / 365, 0.13, 0.0, "PE")
    assert g_c["delta"] == pytest.approx(0.5, abs=0.01)
    assert g_c["delta"] - g_p["delta"] == pytest.approx(1.0)
    assert g_c["gamma"] > 0 and g_c["vega"] > 0 and g_c["theta"] < 0


# --- chain analytics ------------------------------------------------------------

@pytest.fixture
def chain():
    rows = []
    #            strike  ce_oi  pe_oi  ce_prev pe_prev  ce_delta pe_delta  ce_iv pe_iv
    data = [(25300, 100, 900, 100, 700, 0.75, -0.25, 12.0, 15.0),
            (25400, 300, 600, 250, 500, 0.62, -0.38, 12.5, 14.0),
            (25500, 800, 800, 600, 600, 0.50, -0.50, 13.0, 13.0),
            (25600, 900, 200, 700, 200, 0.38, -0.62, 13.5, 12.5),
            (25700, 1200, 100, 900, 100, 0.25, -0.75, 14.0, 12.0)]
    for k, coi, poi, cp, pp, cd, pd_, civ, piv in data:
        rows.append(dict(strike=k, side="CE", oi=coi, prev_oi=cp, delta=cd, iv=civ, ltp=0, bid=0, ask=0))
        rows.append(dict(strike=k, side="PE", oi=poi, prev_oi=pp, delta=pd_, iv=piv, ltp=0, bid=0, ask=0))
    df = pd.DataFrame(rows)
    # ATM straddle quotes
    df.loc[(df.strike == 25500) & (df.side == "CE"), ["bid", "ask", "ltp"]] = [119, 121, 120]
    df.loc[(df.strike == 25500) & (df.side == "PE"), ["bid", "ask", "ltp"]] = [109, 111, 110]
    return df


def test_pcr(chain):
    r = options.pcr(chain)
    assert r["pcr_oi"] == pytest.approx(2600 / 3300)
    assert r["pcr_oi_change"] == pytest.approx(500 / 750)


def test_max_pain_hand_checked(chain):
    # pain(25400)=3e5, pain(25500)=2.5e5, pain(25600)=3.6e5 ... minimum at 25500
    assert options.max_pain(chain) == 25500


def test_oi_walls(chain):
    w = options.oi_walls(chain, top=2)
    assert w["call_walls"] == [25700, 25600]
    assert w["put_walls"] == [25300, 25500]


def test_oi_walls_ignore_strikes_outside_window(chain):
    # Only 25400-25600 are ranked: the 25700 call and 25300 put walls drop out.
    w = options.oi_walls(chain, top=2, spot=25500, window=100)
    assert w["call_walls"] == [25600, 25500]
    assert w["put_walls"] == [25500, 25400]


def test_expected_move_uses_mid(chain):
    em = options.straddle_expected_move(chain, spot=25512)
    assert em["atm_strike"] == 25500 and em["expected_move"] == 230
    assert em["upper"] == 25742


def test_skew_25d(chain):
    assert options.skew_25d(chain) == pytest.approx(15.0 - 14.0)


# --- futures -----------------------------------------------------------------

@pytest.mark.parametrize("p,oi,expected", [
    (0.4, 2.0, futures.Buildup.LONG_BUILDUP),
    (-0.4, 2.0, futures.Buildup.SHORT_BUILDUP),
    (0.4, -2.0, futures.Buildup.SHORT_COVERING),
    (-0.4, -2.0, futures.Buildup.LONG_UNWINDING),
    (0.01, 5.0, futures.Buildup.NEUTRAL),
])
def test_buildup(p, oi, expected):
    assert futures.classify_buildup(p, oi) == expected


def test_basis():
    b = futures.basis(25600, 25500, days_to_expiry=30)
    assert b["basis_pts"] == 100
    assert b["basis_annualised_pct"] == pytest.approx(100 / 25500 * 365 / 30 * 100)


# --- indicators ----------------------------------------------------------------

def _ohlc(closes):
    c = pd.Series(closes, dtype=float)
    return pd.DataFrame({"ts": pd.date_range("2026-10-28 09:15", periods=len(c), freq="5min"),
                         "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 100.0})


def test_atr_constant_range():
    assert indicators.atr(_ohlc([100] * 30)).iloc[-1] == pytest.approx(2.0)


def test_adx_high_in_trend_low_in_chop():
    trend = indicators.adx(_ohlc(np.arange(100, 160, 1.0))).iloc[-1]
    chop = indicators.adx(_ohlc([100, 103] * 30)).iloc[-1]
    assert trend > 40 and chop < 20


def test_realized_vol_zero_for_flat_and_scales():
    assert indicators.realized_vol_cc(pd.Series([100.0] * 25)).iloc[-1] == 0
    alt = pd.Series([100 * math.exp(0.01 * (i % 2)) for i in range(41)])
    # alternating +/-1% log returns: sample sd = 0.01*sqrt(40/39), annualised by sqrt(252)
    assert indicators.realized_vol_cc(alt, 40).iloc[-1] == pytest.approx(0.01 * math.sqrt(252 * 40 / 39), rel=1e-9)


def test_opening_range_and_vwap():
    df = _ohlc([100, 102, 101, 105, 104])
    hi, lo = indicators.opening_range(df, minutes=15)
    assert (hi, lo) == (103, 99)
    assert indicators.session_vwap(df).iloc[1] == pytest.approx(101)


def test_cpr():
    c = indicators.cpr(110, 90, 105)
    assert c["pivot"] == pytest.approx(305 / 3)
    assert c["bc"] == 100 and c["tc"] == pytest.approx(2 * 305 / 3 - 100)


# --- breadth -------------------------------------------------------------------

def test_breadth():
    s = pd.DataFrame({"symbol": ["A", "B", "C"], "ltp": [101, 99, 100], "prev_close": [100, 100, 100],
                      "vwap": [100, 100, 101], "weight": [10, 5, 5]})
    b = breadth.breadth(s, index_prev_close=25000)
    assert (b["advances"], b["declines"]) == (1, 1)
    assert b["pct_advancing"] == pytest.approx(50)
    assert b["pct_above_vwap"] == pytest.approx(50)
    assert b["weighted_contribution_pts"] == pytest.approx(25000 * (0.10 * 0.01 - 0.05 * 0.01))


def test_breadth_rejects_invalid_weights():
    s = pd.DataFrame({'ltp': [100, 101], 'prev_close': [100, 100],
                      'vwap': [99, 100], 'weight': [0, 0]})
    with pytest.raises(ValueError, match='weights'):
        breadth.breadth(s, 25000)


def test_local_greeks_ignore_vendor_values():
    from tests.test_strategies import SPOT, synthetic_chain

    t, r = 5 / 365, 0.065
    ch = synthetic_chain(iv=0.14, t=t, r=r)
    ch["iv"], ch["delta"] = 99.0, 0.99            # junk vendor numbers must not leak through
    ch.loc[0, ["bid", "ask", "ltp"]] = [0.0, 0.0, 0.0]   # unpriced row
    out, fwd = options.with_local_greeks(ch, SPOT, t, r)
    assert fwd == pytest.approx(SPOT, abs=0.5)
    priced = out.iloc[1:]
    atm = priced[priced["strike"] == SPOT]
    assert atm["iv"].tolist() == pytest.approx([14.0, 14.0], abs=0.05)
    ce = atm[atm["side"] == "CE"].iloc[0]
    assert ce["delta"] == pytest.approx(options.greeks(SPOT, SPOT, t, 0.14, r, "CE")["delta"], abs=0.01)
    assert (out["iv_vendor"] == 99.0).all() and (out["delta_vendor"] == 0.99).all()
    assert np.isnan(out.loc[0, "iv"]) and np.isnan(out.loc[0, "delta"])


def test_option_price_prefers_mid_then_ltp():
    assert options.option_price(10.0, 11.0, 50.0) == 10.5
    assert options.option_price(0.0, 11.0, 9.0) == 9.0
    assert options.option_price(None, None, None) is None
