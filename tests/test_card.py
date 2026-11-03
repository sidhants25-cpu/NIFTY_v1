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


def test_a_bull_card_takes_its_stop_from_the_ideas_invalidation_when_it_is_beyond_the_noise(costs):
    cand, s = built(costs, "S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)])
    far = {**VALUES, "PX.VWAP": 25440.0}
    card = draft(cand, s, far, ctx(), costs, per_lot_limit=3000)
    assert card.stop_below == 25440.0 and card.src["stop"] == "PX.VWAP" and card.time_limit_min == 30
    assert card.t1 > SPOT and card.t2 > card.t1 and 0 < card.loss_at_stop < card.gain_t1 < card.gain_t2
    assert card.win_rate_needed == round(100 * card.loss_at_stop / (card.loss_at_stop + card.gain_t1), 1)
    assert card.issues == []


def test_an_ideas_level_too_close_by_now_gives_way_to_the_normal_move(costs):
    cand, s = built(costs, "S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)],
                    target=[{"feature": "PX.SPOT", "op": ">", "threshold": "25510"}])
    card = draft(cand, s, VALUES, ctx(), costs, per_lot_limit=3000)       # VWAP 20 points under spot, target 10 over it
    assert card.src["stop"] == "noise" and card.stop_below == pytest.approx(SPOT - 1.5 * card.noise_pts, abs=0.01)
    assert card.src["t1"] == "normal move" and card.t1 - SPOT > card.noise_pts and card.issues == []


def test_a_stop_a_seat_chooses_inside_the_noise_still_fails_the_plan(costs):
    cand, _ = built(costs, "S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)])
    card = price(TradeCard(direction="BULL", stop_below=25480.0, t1=25560.0), cand, ctx(), costs, 3000)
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


# --- managing a live trade -----------------------------------------------------------------

BULL = {"direction": "BULL", "stop_below": 25440.0, "t1": 25560.0, "t2": 25620.0, "time_limit_min": 30,
        "loss_at_stop": 2000.0, "src": {"stop": "PX.OR_LOW"}}


def test_the_card_closes_at_the_thesis_stop_or_the_backstop():
    from desk.card import manage

    assert manage(dict(BULL), 2, -500.0, 25500.0, 5) is None
    assert manage(dict(BULL), 2, -3000.0, 25439.0, 5) == ("CLOSE", "stop: spot 25439 through 25440 (PX.OR_LOW)")
    # A fast market: the loss runs past 1.5 times the plan before spot prints the level.
    assert manage(dict(BULL), 2, -6001.0, 25470.0, 5) == ("CLOSE", "backstop: loss -6001 is over 1.5 times the planned 4000")


def test_t1_books_half_then_the_rest_trails_from_breakeven():
    from desk.card import manage

    card = dict(BULL)
    assert manage(card, 3, 4000.0, 25561.0, 10) == ("BOOK", "T1: book 2 of 3 lots, stop to breakeven")
    assert card["live"] == {"peak": None, "t1": True}
    assert manage(card, 1, 1500.0, 25580.0, 11) is None                     # the rest runs; its peak 1500
    assert manage(card, 1, 2500.0, 25600.0, 12) is None                     # peak 2500
    assert manage(card, 1, 1400.0, 25570.0, 13) == ("CLOSE", "trail: gave back 40% of the peak 2500")
    card = {**BULL, "live": {"peak": 900.0, "t1": True}}
    assert manage(card, 1, -10.0, 25520.0, 14) == ("CLOSE", "breakeven stop after T1")
    card = {**BULL, "live": {"peak": 900.0, "t1": True}}
    assert manage(card, 1, 3000.0, 25621.0, 14) == ("CLOSE", "T2")
    one = dict(BULL)
    assert manage(one, 1, 1200.0, 25561.0, 10) == ("T1", "T1: stop to breakeven")        # nothing to book


def test_the_time_limit_closes_a_trade_that_is_not_working():
    from desk.card import manage

    assert manage(dict(BULL), 1, -100.0, 25500.0, 29) is None
    assert manage(dict(BULL), 1, -100.0, 25500.0, 30) == ("CLOSE", "time limit: 30 min without a profit")
    assert manage(dict(BULL), 1, 50.0, 25500.0, 45) is None                  # in profit: it keeps its time
    bear = {"direction": "BEAR", "stop_above": 25560.0, "t1": 25440.0, "loss_at_stop": 2000.0}
    assert manage(dict(bear), 2, 3000.0, 25439.0, 5)[0] == "BOOK"
    neutral = {"direction": "NEUTRAL", "stop_below": 25300.0, "stop_above": 25700.0, "t1_pnl": 500.0,
               "t2_pnl": 1000.0, "time_limit_min": None, "loss_at_stop": 2500.0}
    assert manage(dict(neutral), 2, 900.0, 25500.0, 200) is None
    assert manage(dict(neutral), 2, 1000.0, 25500.0, 200)[0] == "BOOK"        # 500 a lot on 2 lots
    assert manage(dict(neutral), 2, -100.0, 25701.0, 20)[1].startswith("stop: spot 25701 through 25700")


def test_the_broker_books_part_of_a_position(costs):
    from datetime import datetime

    from desk.paper import PaperBroker

    cand, _ = built(costs, "S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)])
    cand = cand.resized(3, costs)
    chain = synthetic_chain()
    quotes = {r.instrument_key: (r.bid, r.ask) for r in chain.itertuples()}
    broker = PaperBroker(costs, lambda k: quotes[k])
    pos = broker.enter(cand, 3, datetime(2026, 10, 28, 11, 0))
    entry_costs = pos.entry_costs
    key = cand.legs[0].instrument_key
    quotes[key] = (quotes[key][0] * 1.5, quotes[key][1] * 1.5)
    part = broker.reduce(pos, 2, datetime(2026, 10, 28, 11, 20), "T1")
    assert (part.lots, pos.lots) == (2, 1) and broker.open == [pos] and broker.closed == [part]
    assert part.pnl > 0 and part.entry_costs == pytest.approx(entry_costs * 2 / 3)
    assert pos.entry_costs == pytest.approx(entry_costs / 3)
    with pytest.raises(ValueError):
        broker.reduce(pos, 1, datetime(2026, 10, 28, 11, 21), "all of it")    # that is an exit


def test_the_card_carries_its_distances_from_spot(costs):
    """30 Oct: the risk officer and the devil worked out "53.1 pts, 1.35 normal moves" themselves."""
    cand, s = built(costs, "S6", "BULL", [("BUY", "CE", "OC.ATM_STRIKE", 0)])
    card = draft(cand, s, VALUES, ctx(), costs)
    assert card.spot == SPOT and card.stop_pts == round(SPOT - card.stop_below, 2)
    assert card.stop_moves == round(card.stop_pts / card.noise_pts, 2)
    assert card.t1_pts == round(card.t1 - SPOT, 2) and card.t2_pts == round(card.t2 - SPOT, 2)
    assert {"stop_pts", "stop_moves", "t1_pts", "t2_pts"} <= set(card.row())
