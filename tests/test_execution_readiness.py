from datetime import timedelta

import pytest

from desk.ideas import IdeaBook
from tests.test_runner import S3_IDEA, ask, make_desk, picking_trader
from tests.test_snapshot import inputs  # noqa: F401


def test_enter_requires_armed_idea(tmp_path, inputs):
    book = IdeaBook(tmp_path / 'ideas.db', inputs.now.date())
    idea = book.propose('strategist', S3_IDEA, inputs.now)
    with pytest.raises(ValueError, match='not armed'):
        book.enter(idea.id, 'position', inputs.now)
    assert book.get(idea.id).status == 'PROPOSED'


def test_execution_rechecks_idea_after_decision(inputs):
    inputs.events = []
    desk, quotes = make_desk(inputs, picking_trader())
    original = desk.execute
    def lapse(out, offered, now, built, *args):
        if offered:
            desk.ideas.kill(next(iter(offered)), now, 'test')
        return original(out, offered, now, built, *args)
    desk.execute = lapse
    out = ask(desk, inputs, set(quotes))
    assert out.entered is None and 'no longer armed' in out.blocked
    assert not desk.broker.open and not desk.state.open


def test_execution_rejects_snapshot_aging_during_decision(inputs):
    inputs.events = []
    inputs.health = {k: 0 for k in ('SPOT_AGE_S', 'FUT_AGE_S', 'VIX_AGE_S', 'CHAIN_REST_AGE_S',
                                      'OPTION_OI_AGE_S', 'STOCKS_MAX_AGE_S', 'BARS_AGE_S')}
    inputs.health['STATUS'] = dict.fromkeys(('PX', 'OC', 'VOL', 'BR'), 'OK')
    desk, quotes = make_desk(inputs, picking_trader())
    original = desk.execute
    def delayed(out, offered, now, built, *args):
        return original(out, offered, now + timedelta(seconds=11), built, *args)
    desk.execute = delayed
    out = ask(desk, inputs, set(quotes))
    assert out.entered is None and 'stale' in out.blocked


def test_execution_uses_same_quotes_for_check_and_fill(inputs):
    inputs.events = []
    desk, quotes = make_desk(inputs, picking_trader())
    original = desk.execute
    def changing(out, offered, now, built, *args):
        calls = {}
        def quote(key):
            calls[key] = calls.get(key, 0) + 1
            bid, ask = quotes[key]
            return (bid, ask) if calls[key] == 1 else (bid * 2, ask * 2)
        desk.quote = quote
        return original(out, offered, now, built, *args)
    desk.execute = changing
    out = ask(desk, inputs, set(quotes))
    assert out.entered is not None
    for leg in out.entered.cand.legs:
        assert out.entered.entry[leg.instrument_key] == leg.price
    assert desk.state.open[0].max_loss == out.entered.cand.max_loss


def test_risk_gate_uses_repriced_loss_within_tolerance(inputs):
    inputs.events = []
    desk, quotes = make_desk(inputs, picking_trader())
    original = desk.execute
    def worsen(out, offered, now, built, *args):
        cand = next(iter(offered.values()))
        desk.gate.per_lot_at_stop = cand.card['loss_at_stop'] + 1       # the offered price just fits
        buy = next(leg for leg in cand.legs if leg.action == 'BUY')
        bid, ask = quotes[buy.instrument_key]
        quotes[buy.instrument_key] = (bid, ask + 0.4)                 # a worse fill loses more at the stop
        return original(out, offered, now, built, *args)
    desk.execute = worsen
    out = ask(desk, inputs, set(quotes))
    assert out.entered is None and out.gate is not None
    assert any('at the stop' in reason for reason in out.gate.reasons)


def test_refreshed_same_structure_remains_eligible(inputs):
    inputs.events = []
    desk, quotes = make_desk(inputs, picking_trader())
    original = desk.execute
    def refreshed(out, offered, now, built, *args):
        idea = desk.ideas.get('i1')
        idea.cand['legs'][0]['price'] += 0.1
        idea.cand['legs'][0]['oi'] += 1
        desk.ideas.save(idea)
        return original(out, offered, now, built, *args)
    desk.execute = refreshed
    assert ask(desk, inputs, set(quotes)).entered is not None


def test_fresh_live_health_allows_older_snapshot(inputs):
    inputs.events = []
    health = {k: 0 for k in ('SPOT_AGE_S', 'FUT_AGE_S', 'VIX_AGE_S', 'CHAIN_REST_AGE_S',
                              'OPTION_OI_AGE_S', 'STOCKS_MAX_AGE_S', 'BARS_AGE_S')}
    health['STATUS'] = dict.fromkeys(('PX', 'OC', 'VOL', 'BR'), 'OK')
    inputs.health = health
    desk, quotes = make_desk(inputs, picking_trader())
    desk.execution_health = lambda now: health
    original = desk.execute
    desk.execute = lambda out, offered, now, built, *args: original(
        out, offered, now + timedelta(seconds=30), built, *args)
    assert ask(desk, inputs, set(quotes)).entered is not None


def test_india_vix_between_updates_does_not_block_an_entry(inputs):
    # VIX is disseminated in steps and prices nothing in the fill; a stale chain still blocks.
    inputs.events = []
    health = {k: 0 for k in ('SPOT_AGE_S', 'FUT_AGE_S', 'CHAIN_REST_AGE_S',
                              'OPTION_OI_AGE_S', 'STOCKS_MAX_AGE_S', 'BARS_AGE_S')}
    health.update(VIX_AGE_S=45, STATUS={'PX': 'OK', 'OC': 'OK', 'VOL': 'STALE', 'BR': 'OK'})
    inputs.health = health
    desk, quotes = make_desk(inputs, picking_trader())
    desk.execution_health = lambda now: health
    assert ask(desk, inputs, set(quotes)).entered is not None

    stale_chain = {**health, 'CHAIN_REST_AGE_S': 999, 'STATUS': {**health['STATUS'], 'OC': 'STALE'}}
    desk, quotes = make_desk(inputs, picking_trader())
    desk.execution_health = lambda now: stale_chain
    out = ask(desk, inputs, set(quotes))
    assert out.entered is None and 'stale' in out.blocked


def test_profit_and_loss_match_resized_fill_economics(inputs):
    inputs.events = []
    from tests.test_runner import sized

    desk, quotes = make_desk(inputs, sized('TWO'))
    out = ask(desk, inputs, set(quotes))
    pos = out.entered
    assert pos is not None
    offered = out.offered['i1']
    unit_profit = (offered.max_profit + offered.costs) / (offered.lots * offered.lot_size)
    old_net = sum(l.sign * l.price for l in offered.legs)
    expected = (unit_profit - (pos.entry_net - old_net)) * pos.qty - pos.cand.costs
    assert pos.cand.max_profit == pytest.approx(expected, abs=0.03)
    assert pos.cand.reward_risk == pytest.approx(pos.cand.max_profit / pos.cand.max_loss, abs=0.001)
