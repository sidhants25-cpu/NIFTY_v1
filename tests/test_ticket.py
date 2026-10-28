import pytest

from desk.strategies import load_costs
from desk.ticket import BuildContext, TicketError, build, chain_from_records, chain_records, describe, parse
from tests.test_strategies import SPOT, T, synthetic_chain

VALUES = {"OC.ATM_STRIKE": 25500.0, "OC.PUT_WALLS.PUT_WALL_1": 25300.0, "OC.CALL_WALLS.CALL_WALL_1": 25700.0,
          "PX.OR_LOW": 25412.0, "REGIME.TREND": "UP"}


@pytest.fixture(scope="module")
def chain():
    return synthetic_chain()


@pytest.fixture(scope="module")
def costs():
    return load_costs()


def bc(**kw):
    base = dict(expiry="2026-11-03", spot=SPOT, t_years=T, atm_iv=0.13, forecast_vol=0.10, expected_move=150.0,
                strike_step=50.0, lot_size=65, max_loss_per_trade=10000.0, max_lots=4)
    return BuildContext(**{**base, **kw})


def make(text, chain, costs, **kw):
    live, open_ids = kw.pop("live", None), kw.pop("open_ids", ())
    return build(parse(text), chain, VALUES, bc(**kw), costs, live=live, open_ids=open_ids)


def strikes(c):
    return [(l.action, l.side, l.strike) for l in c.legs]


def test_parse_and_describe_round_trip():
    t = parse("s4 bull: sell PE OC.PUT_WALLS.PUT_WALL_1-1; buy pe W2")
    assert t.structure.value == "S4" and t.direction.value == "BULL" and t.legs[1].at == "W2"
    assert describe(t) == "S4 BULL: SELL PE OC.PUT_WALLS.PUT_WALL_1-1; BUY PE W2"
    assert describe(parse("S1")) == "S1" and parse("S1").legs == []
    for bad in ("iron condor", "S4 BULL: SELL PE", "S9", "S3 BULL: HOLD CE ATM"):
        with pytest.raises(TicketError):
            parse(bad)


def test_strike_references(chain, costs):
    c = make("S3 BULL: BUY CE ATM; SELL CE ATM+4", chain, costs)
    assert strikes(c) == [("BUY", "CE", 25500.0), ("SELL", "CE", 25700.0)]
    c = make("S4 BULL: SELL PE OC.PUT_WALLS.PUT_WALL_1-1; BUY PE W2", chain, costs)
    assert strikes(c) == [("BUY", "PE", 25150.0), ("SELL", "PE", 25250.0)]          # behind the wall, wing beyond
    c = make("S4 BULL: SELL PE PX.OR_LOW; BUY PE W3", chain, costs)
    assert strikes(c) == [("BUY", "PE", 25250.0), ("SELL", "PE", 25400.0)]          # nearest listed strike
    c = make("S1: BUY PE W2; SELL PE D20; SELL CE D20; BUY CE W2", chain, costs)
    sp, sc = c.legs[1], c.legs[2]
    assert abs(abs(sp.delta) - 0.20) < 0.05 and abs(abs(sc.delta) - 0.20) < 0.05
    assert c.legs[0].strike == sp.strike - 100 and c.legs[3].strike == sc.strike + 100


def test_unknown_references_and_wrong_shapes_cannot_be_built(chain, costs):
    for text, why in [("S3 BULL: BUY CE PX.RSI; SELL CE ATM+2", "numeric feature"),
                      ("S3 BULL: BUY CE ATM; SELL CE REGIME.TREND", "numeric feature"),
                      ("S3 BULL: BUY CE ATM; SELL CE ATM+40", "limited"),
                      ("S3 BULL: BUY PE ATM; SELL PE ATM-2", "one BUY CE and one SELL CE"),
                      ("S3 BULL: BUY CE ATM+2; SELL CE ATM", "nearer the money"),
                      ("S4 BULL: SELL PE ATM-4; BUY PE ATM-2", "nearer the money"),
                      ("S4: SELL PE ATM-2; BUY PE W2", "BULL or BEAR"),
                      ("S1: BUY PE W2; SELL PE ATM+2; SELL CE ATM-2; BUY CE W2", "strikes must run"),
                      ("S2: BUY PE W2; SELL PE ATM; SELL CE ATM+1; BUY CE W2", "one strike"),
                      ("S5: SELL CE ATM; BUY PE ATM", "BUY CE and BUY PE"),
                      ("S3 BULL: BUY CE ATM; SELL CE W2", "a wing is a BUY")]:
        with pytest.raises(TicketError, match=why):
            make(text, chain, costs)


def test_the_desks_rules_reject_but_the_playbook_only_notes(chain, costs):
    put_spread = "S4 BULL: SELL PE OC.PUT_WALLS.PUT_WALL_1; BUY PE W2"
    ok = make(put_spread, chain, costs, playbook=["S4"])
    assert not ok.rejected and not ok.notes and ok.lots >= 1 and ok.ev_after_costs > 0
    assert "event before the close" in make(put_spread, chain, costs, event_risk=True, short_premium=["S1", "S2", "S4"]).rejected[0]
    straddle = make("S5: BUY CE ATM; BUY PE ATM", chain, costs, event_risk=True, short_premium=["S1", "S2", "S4"])
    assert not any("event" in r for r in straddle.rejected)                 # long premium is not blocked by events
    assert "leg not on live feed" in make(put_spread, chain, costs, live=set()).rejected
    assert "already open" in make(put_spread, chain, costs, open_ids={ok.candidate_id}).rejected
    off = make(put_spread, chain, costs, playbook=["S1"], regime="RANGE/RICH")
    assert not off.rejected and off.notes == ["outside the playbook matrix for RANGE/RICH (matrix: S1)"]
    assert "expected value not positive after costs" in make(put_spread, chain, costs, forecast_vol=0.2).rejected


def test_same_trade_same_id_and_s7_trades_half_risk(chain, costs):
    a = make("S3 BULL: BUY CE ATM; SELL CE ATM+4", chain, costs)
    b = make("S3 BULL: SELL CE ATM+4; BUY CE ATM", chain, costs)
    assert a.candidate_id == b.candidate_id == "S3:2026-11-03:B25500CE/S25700CE"
    big = bc(max_loss_per_trade=40000.0)
    s3 = build(parse("S3 BULL: BUY CE ATM; SELL CE ATM+4"), chain, VALUES, big, costs)
    s7 = build(parse("S7 BULL: BUY CE ATM; SELL CE ATM+4"), chain, VALUES, big, costs)
    assert s3.lots == 4 and s7.lots == 2


def test_default_construction_picks_the_best_buildable(chain, costs):
    c = make("S4 BULL", chain, costs)
    assert c.strategy == "S4" and [l.side for l in c.legs] == ["PE", "PE"] and not c.rejected
    c = make("S1", chain, costs)                         # nothing clears the credit floor on this chain: says so
    assert c.strategy == "S1" and len(c.legs) == 4 and c.rejected == ["credit below 25% of wing width"]
    with pytest.raises(TicketError, match="BULL or BEAR"):
        make("S4", chain, costs)
    c = make("S4 BEAR", chain, costs, live=set())
    assert "leg not on live feed" in c.rejected           # nothing buildable: shows why


def test_chain_survives_the_request_file(chain):
    rows = chain_records(chain, {chain["instrument_key"].iloc[0]})
    back, live = chain_from_records(rows)
    assert back.equals(chain[back.columns.tolist()]) and live == {chain["instrument_key"].iloc[0]}
