"""The Trade Card (desk.card): drafted from an idea, priced per lot, checked."""
import pytest

from desk.card import TradeCard, card_from_dict, draft, move_pts, pnl_at, price
from desk.ideas import build
from desk.strategies import _cand, evaluate, load_costs, make_leg
from tests.test_ideas import VALUES, ctx, spec
from tests.test_strategies import SPOT, synthetic_chain

EXPIRY = "2026-11-03"
VWAP_STOP = [{"feature": "PX.SPOT", "op": "<", "threshold": "PX.VWAP"}]


@pytest.fixture
def costs():
    return load_costs()


def built(costs, family, direction, legs, **kw):
    s = spec(family, direction, legs, **kw)
    cand, why = build(s, synthetic_chain(), VALUES, ctx(), costs, EXPIRY)
    assert why is None, why
    return cand, s


def test_the_pricer_values_a_trade_at_any_spot_level(costs):
    cand, _ = built(costs, "S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)])
    c = ctx()
    up, flat, down = (pnl_at(cand, SPOT + d, c, costs) for d in (50, 0, -50))
    assert down < flat < 0 < up                          # a call: costs make standing still a small loss
    assert pnl_at(cand, SPOT, c, costs, minutes=120) < flat                 # time decay
    assert 40 < move_pts(c, 15) < 45 and move_pts(c, 60) == pytest.approx(2 * move_pts(c, 15))


def test_a_bull_card_takes_its_stop_from_the_ideas_invalidation_and_flags_noise(costs):
    cand, s = built(costs, "S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)])
    card = draft(cand, s, VALUES, ctx(), costs, per_lot_limit=3000)
    assert card.stop_below == VALUES["PX.VWAP"] and card.src["stop"] == "PX.VWAP" and card.time_limit_min == 30
    assert card.t1 > SPOT and card.t2 > card.t1 and 0 < card.loss_at_stop < card.gain_t1 < card.gain_t2
    assert card.win_rate_needed == round(100 * card.loss_at_stop / (card.loss_at_stop + card.gain_t1), 1)
    # VWAP is 20 points under spot: inside the normal 15-minute move, so the plan fails.
    assert card.issues == [f"stop 25480 is 20.00 points away, inside the normal 15-minute move of {card.noise_pts:g}"]


def test_without_spot_levels_the_card_uses_the_normal_move_and_the_limit_applies(costs):
    cand, s = built(costs, "S6", "BEAR", [("BUY", "PE", "OC.ATM_STRIKE", 0)],
                    invalidation=[{"feature": "OC.PCR_OI", "op": ">", "threshold": "1.2"}])
    card = draft(cand, s, VALUES, ctx(), costs, per_lot_limit=3000)
    assert card.src["stop"] == "noise" and card.stop_above == pytest.approx(SPOT + 1.5 * card.noise_pts, abs=0.01)
    assert card.t1 < SPOT and card.issues == [] and 1500 < card.loss_at_stop < 3000
    tight = draft(cand, s, VALUES, ctx(), costs, per_lot_limit=1000)
    assert tight.issues == [f"a lot loses {tight.loss_at_stop:g} at the stop, over the 1000 a lot allows"]


def test_the_ideas_spot_target_is_t1(costs):
    target = [{"feature": "PX.SPOT", "op": ">", "threshold": "OC.CALL_WALLS.CALL_WALL_1"}]
    cand, s = built(costs, "S3", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0), ("SELL", "CE", "OC.ATM_STRIKE", 4)],
                    invalidation=[{"feature": "PX.SPOT", "op": "<", "threshold": "PLAN_LEVELS.LEVELS[1]"}], target=target)
    values = {**VALUES, "PLAN_LEVELS.LEVELS[1]": 25360.0}
    card = draft(cand, s, values, ctx(), costs)
    assert (card.stop_below, card.t1, card.t2) == (25360.0, 25700.0, 25900.0)
    assert card.src == {"stop": "PLAN_LEVELS.LEVELS[1]", "t1": "OC.CALL_WALLS.CALL_WALL_1", "t2": "T1 again"}


def raw(costs, family, direction, legs):
    """A candidate priced without the idea filters (a condor or straddle the old filters reject)."""
    chain = synthetic_chain()
    cand = _cand(family, direction, EXPIRY, [make_leg(chain, k, side, a) for k, side, a in legs])
    return evaluate(cand, ctx(max_loss_per_trade=10 ** 6), costs)


def test_neutral_and_long_vol_cards(costs):
    condor = raw(costs, "S1", "NEUTRAL", [(25200, "PE", "BUY"), (25350, "PE", "SELL"),
                                          (25650, "CE", "SELL"), (25800, "CE", "BUY")])
    card = draft(condor, spec("S1", "NEUTRAL"), VALUES, ctx(), costs)
    assert card.stop_below < SPOT < card.stop_above and card.time_limit_min is None
    assert card.t2_pnl > card.t1_pnl > 0 and card.loss_at_stop > 0             # it earns decay; a break costs
    straddle = raw(costs, "S5", "LONG_VOL", [(25500, "CE", "BUY"), (25500, "PE", "BUY")])
    card = draft(straddle, spec("S5", "LONG_VOL"), VALUES, ctx(), costs)
    assert card.stop_below is None and card.stop_above is None and card.time_limit_min == 45
    assert card.loss_at_stop > 0 and card.t1_pnl > 0                              # it bleeds unless spot moves


def test_a_card_round_trips_and_shows_only_what_is_set(costs):
    cand, s = built(costs, "S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)])
    card = draft(cand, s, VALUES, ctx(), costs)
    assert card_from_dict(card.row()) == card and "stop_above" not in card.row()
    moved = price(TradeCard("BULL", stop_below=25400.0, t1=25600.0), cand, ctx(), costs)
    assert moved.issues == [] and moved.win_rate_needed is not None
    assert price(TradeCard("BULL"), cand, ctx(), costs).issues == ["no stop level"]
