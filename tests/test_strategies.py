import math

import numpy as np
import pandas as pd
import pytest

from desk.features.options import black76, greeks
from desk.strategies import (Context, evaluate, gen_debit_spreads, gen_iron_condor, gen_long_vol,
                             generate, load_costs, make_leg, round_trip_costs, tradeable, Candidate)

SPOT, T, IV = 25500.0, 1.5 / 365, 0.13


def synthetic_chain(iv=IV, half_spread_pct=0.4, t=T, r=0.0):
    rows = []
    for k in np.arange(24500, 26550, 50.0):
        for side in ("CE", "PE"):
            px = black76(SPOT, k, t, iv, r, side)
            hs = max(px * half_spread_pct / 100, 0.05)
            rows.append(dict(strike=k, side=side, instrument_key=f"K{k:.0f}{side}", ltp=px,
                             bid=round(max(px - hs, 0.05), 2), ask=round(px + hs, 2), oi=1e6,
                             delta=greeks(SPOT, k, t, iv, r, side)["delta"], iv=iv * 100))
    return pd.DataFrame(rows)


@pytest.fixture
def costs():
    return load_costs()


def ctx(**kw):
    base = dict(spot=SPOT, t_years=T, atm_iv=IV, forecast_vol=IV, lot_size=75,
                max_loss_per_trade=6000, max_lots=4)
    base.update(kw)
    return Context(**base)


def test_iron_condor_payoff_hand_check(costs):
    chain = synthetic_chain()
    legs = [make_leg(chain, 25150, "PE", "BUY"), make_leg(chain, 25300, "PE", "SELL"),
            make_leg(chain, 25700, "CE", "SELL"), make_leg(chain, 25850, "CE", "BUY")]
    c = evaluate(Candidate("x", "S1", "IC", "NEUTRAL", "e", legs), ctx(max_loss_per_trade=1e9), costs)
    credit = legs[1].price + legs[2].price - legs[0].price - legs[3].price
    qty = 75 * c.lots
    assert c.net_premium == pytest.approx(-credit, abs=0.01)
    assert c.max_loss == pytest.approx((150 - credit) * qty + c.costs, abs=1)
    assert c.max_profit == pytest.approx(credit * qty - c.costs, abs=1)
    net_credit = credit - c.costs / qty   # breakevens are net of round-trip charges
    assert c.breakevens == pytest.approx([25300 - net_credit, 25700 + net_credit], abs=0.2)


def test_sizing_respects_max_loss_per_trade(costs):
    chain = synthetic_chain()
    for c in gen_iron_condor(chain, "e", 50):
        evaluate(c, ctx(), costs)
        if c.lots >= 1:
            assert c.max_loss <= 6000
        else:
            assert "1 lot exceeds max loss per trade" in c.rejected


def test_ev_sign_follows_vol_edge(costs):
    chain = synthetic_chain()
    straddle = gen_long_vol(chain, "e", 50, SPOT)[0]
    condor = gen_iron_condor(chain, "e", 50)[0]
    # Realised vol forecast well below implied: selling premium has edge, buying doesn't.
    calm = ctx(forecast_vol=0.07, max_loss_per_trade=1e9)
    assert evaluate(condor, calm, costs).ev_after_costs > 0
    assert evaluate(straddle, calm, costs).ev_after_costs < 0
    straddle2 = gen_long_vol(chain, "e", 50, SPOT)[0]
    wild = ctx(forecast_vol=0.25, max_loss_per_trade=1e9)
    assert evaluate(straddle2, wild, costs).ev_after_costs > 0


def test_debit_spread_bounds(costs):
    chain = synthetic_chain()
    c = gen_debit_spreads(chain, "e", 50, "BULL")[0]
    evaluate(c, ctx(max_loss_per_trade=1e9), costs)
    debit = c.legs[0].price - c.legs[1].price
    width = c.legs[1].strike - c.legs[0].strike
    qty = 75 * c.lots
    assert c.max_profit == pytest.approx((width - debit) * qty - c.costs, abs=1)
    assert c.net_delta > 0


def test_round_trip_costs_symmetric(costs):
    chain = synthetic_chain()
    leg = make_leg(chain, 25500, "CE", "BUY")
    # Opening buy + closing sell costs the same as opening sell + closing buy at one price.
    short = make_leg(chain, 25500, "CE", "SELL")
    short.price = leg.price
    assert round_trip_costs([leg], 75, costs) == pytest.approx(round_trip_costs([short], 75, costs))
    assert round_trip_costs([leg], 75, costs) > 2 * costs["brokerage_flat"]


def test_illiquid_legs_rejected(costs):
    chain = synthetic_chain(half_spread_pct=3.0)
    c = evaluate(gen_iron_condor(chain, "e", 50)[0], ctx(max_loss_per_trade=1e9), costs)
    assert not c.liquidity_ok and any("illiquid" in r for r in c.rejected)


def test_generate_ranks_and_filters(costs):
    chain = synthetic_chain()
    cands = generate(["S1", "S5"], chain, "e", ctx(forecast_vol=0.08), costs,
                     trend_direction=None, expected_move=150, step=50)
    assert {c.strategy for c in cands} == {"S1", "S5"}
    assert len(cands) <= 8
    ok = tradeable(cands)
    assert all(not c.rejected for c in ok)
    assert [c.score for c in ok] == sorted((c.score for c in ok), reverse=True)
    assert all(c.candidate_id.startswith(c.strategy + ":") for c in cands)


def test_long_options_have_unbounded_profit(costs):
    c = evaluate(gen_long_vol(synthetic_chain(), "e", 50, SPOT)[0], ctx(max_loss_per_trade=1e9), costs)
    assert c.max_profit is None and c.reward_risk == float("inf")
    assert c.max_loss == pytest.approx((c.legs[0].price + c.legs[1].price) * 75 * c.lots + c.costs, abs=1)


def test_non_positive_ev_rejected(costs):
    # Forecast vol far above implied: a short-premium condor loses on expectation.
    c = evaluate(gen_iron_condor(synthetic_chain(), "e", 50)[0], ctx(forecast_vol=0.6, max_loss_per_trade=1e9), costs)
    assert c.ev_after_costs <= 0 and "expected value not positive after costs" in c.rejected
    assert c not in tradeable([c])


def test_resized_matches_a_fresh_evaluation_at_that_size(costs):
    # Resizing (HALF, the lot cap, halving after losses) must rescale every rupee figure, or a
    # target expressed as a share of max profit is computed against the wrong size.
    chain = synthetic_chain()
    legs = gen_debit_spreads(chain, "e", 50, "BULL")[0].legs
    big = evaluate(Candidate("x", "S3", "DS", "BULL", "e", legs), ctx(max_loss_per_trade=1e9, max_lots=4), costs)
    two = evaluate(Candidate("x", "S3", "DS", "BULL", "e", legs), ctx(max_loss_per_trade=1e9, max_lots=2), costs)
    assert big.lots == 4 and two.lots == 2
    half = big.resized(2, costs)
    assert half.lots == 2 and big.lots == 4                         # a copy; the offered row is unchanged
    for f in ("max_loss", "max_profit", "costs", "ev_after_costs", "reward_risk"):
        assert getattr(half, f) == pytest.approx(getattr(two, f), abs=0.02), f
    assert big.resized(4, costs) is big
