from datetime import datetime, timedelta

import pytest

from desk.watches import MAX_LIVE_PER_AGENT, Watches

T0 = datetime(2026, 10, 28, 10, 0)


def minutes(n):
    return T0 + timedelta(minutes=n)


def ws(tmp_path):
    return Watches(tmp_path / "desk.db", T0.date())


def test_below_must_hold_two_snapshots_and_fires_once(tmp_path):
    w = ws(tmp_path)
    w.add("price", "PX.SPOT", "<", {"PX.SPOT": 25500.0, "PX.VWAP": 25480.0}, T0, thr_ref="PX.VWAP")
    assert w.evaluate({"PX.SPOT": 25470.0, "PX.VWAP": 25480.0}, minutes(1)) == []        # one noisy minute
    assert w.evaluate({"PX.SPOT": 25490.0, "PX.VWAP": 25480.0}, minutes(2)) == []        # cleared
    assert w.evaluate({"PX.SPOT": 25470.0, "PX.VWAP": 25480.0}, minutes(3)) == []
    fired = w.evaluate({"PX.SPOT": 25470.0, "PX.VWAP": 25485.0}, minutes(4))              # threshold read live
    assert [x.id for x in fired] == ["w1"] and w.get("w1").status == "FIRED"
    assert w.evaluate({"PX.SPOT": 25400.0, "PX.VWAP": 25485.0}, minutes(5)) == []


def test_each_rearms_after_clearing_and_cooldown(tmp_path):
    w = ws(tmp_path)
    w.add("vol", "VOL.VIX", ">", {"VOL.VIX": 13.0}, T0, threshold=14.0, rearm="each")
    hot, cold = {"VOL.VIX": 14.5}, {"VOL.VIX": 13.5}
    w.evaluate(hot, minutes(1))
    assert w.evaluate(hot, minutes(2))                          # fires
    assert not w.evaluate(hot, minutes(3)) and not w.evaluate(hot, minutes(4))   # still above: not again
    w.evaluate(cold, minutes(5))
    w.evaluate(hot, minutes(6))
    assert not w.evaluate(hot, minutes(7))                      # cleared, but inside the 15-minute cooldown
    w.evaluate(cold, minutes(16))
    w.evaluate(hot, minutes(18))
    assert w.evaluate(hot, minutes(19))


def test_crosses_and_moves_by(tmp_path):
    w = ws(tmp_path)
    w.add("chain", "OC.PCR_OI", "crosses", {"OC.PCR_OI": 1.2, "X.ONE": 1.0}, T0, thr_ref="X.ONE")
    w.add("price", "PX.SPOT", "moves_by", {"PX.SPOT": 25500.0, "OC.EM": 50.0}, T0, thr_ref="OC.EM")
    below = {"OC.PCR_OI": 0.95, "X.ONE": 1.0, "PX.SPOT": 25460.0, "OC.EM": 50.0}
    assert w.evaluate(below, minutes(1)) == []
    assert [x.id for x in w.evaluate(below, minutes(2))] == ["w1"]          # PCR crossed under 1.0
    far = {**below, "PX.SPOT": 25440.0}
    w.evaluate(far, minutes(3))
    assert [x.id for x in w.evaluate(far, minutes(4))] == ["w2"]            # moved 60 >= 50 from 25500


def test_caps_positions_expiry_and_restart(tmp_path):
    w = ws(tmp_path)
    values = {"PX.SPOT": 25500.0, "PX.VWAP": 25480.0}
    for i in range(MAX_LIVE_PER_AGENT):
        w.add("price", "PX.SPOT", "<", values, T0, threshold=25400.0 + i)
    with pytest.raises(ValueError, match="live watches"):
        w.add("price", "PX.SPOT", "<", values, T0, thr_ref="PX.VWAP")
    with pytest.raises(ValueError, match="same as price's w1"):          # one tripwire per condition
        w.add("vol", "PX.SPOT", "<", values, T0, threshold=25400.0)
    w.add("price", "PX.SPOT", "<", values, T0, threshold=25400.0, priority="POSITION", position="S3:x",
          lifetime_min=None)
    w.add("chain", "PX.SPOT", ">", values, T0, thr_ref="PX.VWAP", status="PROPOSED")
    with pytest.raises(ValueError, match="not a numeric"):
        w.add("chain", "OC.MISSING", ">", values, T0, threshold=1.0)
    w.close()
    w = ws(tmp_path)                                            # a restart keeps them
    assert len(w.all("LIVE")) == 4 and w.all("PROPOSED")[0].id == "w5"
    assert [x.id for x in w.drop_positions(set())] == ["w4"]
    w.evaluate(values, minutes(91))                             # agent watches last 90 minutes
    assert {x.status for x in w.all() if x.priority == "NORMAL" and x.owner == "price"} == {"EXPIRED"}
