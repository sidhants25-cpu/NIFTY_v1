import pytest

from desk.regime import Positioning, Snapshot, Trend, Vol, allowed_strategies, classify, load_regime_config


@pytest.fixture
def rcfg():
    return load_regime_config()


def snap(**kw):
    base = dict(spot=25500, adx=15, ema_fast=25500, ema_mid=25500, ema_slow=25500, vwap=25500,
                or_high=25550, or_low=25450, fut_buildup="NEUTRAL", pct_advancing=50, vix_chg_pct=0,
                iv_pctl=50, vrp=1.0, max_pain=25300, pcr_oi=1.0, call_walls=[26000], put_walls=[25000],
                expected_move=150, strike_step=50)
    base.update(kw)
    return Snapshot(**base)


def test_quiet_market_is_range_fair_unanchored(rcfg):
    r = classify(snap(), rcfg)
    assert (r.trend, r.vol, r.positioning) == (Trend.RANGE, Vol.FAIR, Positioning.UNANCHORED)
    assert allowed_strategies(r, rcfg) == (["S1"], False)


def test_strong_up_needs_votes_and_adx(rcfg):
    bull = dict(spot=25600, ema_fast=25580, ema_mid=25550, ema_slow=25500, vwap=25540,
                fut_buildup="LONG_BUILDUP", pct_advancing=73)
    assert classify(snap(adx=35, **bull), rcfg).trend == Trend.STRONG_UP
    assert classify(snap(adx=24, **bull), rcfg).trend == Trend.UP
    r = classify(snap(adx=35, **bull), rcfg)
    assert r.trend_score == 5


def test_weak_adx_with_mixed_votes_is_range(rcfg):
    r = classify(snap(adx=12, spot=25520, vwap=25510, fut_buildup="LONG_BUILDUP"), rcfg)
    assert r.trend == Trend.RANGE


def test_vol_labels(rcfg):
    assert classify(snap(vix_chg_pct=6), rcfg).vol == Vol.EXPANDING
    assert classify(snap(iv_pctl=10), rcfg).vol == Vol.CHEAP
    assert classify(snap(iv_pctl=80, vrp=2), rcfg).vol == Vol.RICH
    assert classify(snap(iv_pctl=80, vrp=-1), rcfg).vol == Vol.FAIR  # rich IV but below realised


def test_positioning(rcfg):
    assert classify(snap(max_pain=25500, call_walls=[25550], put_walls=[25450]), rcfg).positioning == Positioning.PINNED
    assert classify(snap(pcr_oi=1.4, put_walls=[25400]), rcfg).positioning == Positioning.PUT_SUPPORTED
    assert classify(snap(pcr_oi=0.7, call_walls=[25600]), rcfg).positioning == Positioning.CALL_CAPPED


def test_event_risk_blocks_short_premium(rcfg):
    r = classify(snap(iv_pctl=80, vrp=2, event_risk=True), rcfg)
    allowed, _ = allowed_strategies(r, rcfg)
    assert "S1" not in allowed and "S2" not in allowed and "S5" in allowed
