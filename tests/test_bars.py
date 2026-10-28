from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from desk.bars import BarBuilder, resample

IST = ZoneInfo("Asia/Kolkata")


def ms(h, m, s=0):
    return int(datetime(2026, 10, 28, h, m, s, tzinfo=IST).timestamp() * 1000)


def test_ticks_fold_into_minute_bars():
    b = BarBuilder()
    for t, px, vtt, oi in [(ms(10, 0, 5), 100.0, 1000, 50), (ms(10, 0, 30), 103.0, 1200, None),
                           (ms(10, 0, 50), 99.0, 1500, 55), (ms(10, 1, 10), 101.0, 1600, None)]:
        b.apply({"instrument_key": "K", "recv_ts": t, "ltp": px, "volume": vtt, "oi": oi, "bid": px - 1, "ask": px + 1})
    f = b.frame("K")
    first, second = f.iloc[0], f.iloc[1]
    assert (first.open, first.high, first.low, first.close) == (100.0, 103.0, 99.0, 99.0)
    assert first.volume == 500 and first.oi == 55 and first.mid == 99.0
    assert second.volume == 100 and second.oi == 55        # OI carried forward, volume from the cumulative count
    assert second.ts == datetime(2026, 10, 28, 10, 1)


def test_quote_and_oi_only_ticks_land_in_the_current_minute():
    # An option that has not traded since 09:50 still updates OI at 10:02; the bar is 10:02, not 09:50.
    b = BarBuilder()
    b.apply({"instrument_key": "O", "recv_ts": ms(10, 1), "ltt": ms(9, 50), "ltp": 40.0, "oi": 100})
    b.apply({"instrument_key": "O", "recv_ts": ms(10, 2, 40), "ltt": ms(9, 50), "oi": 130})
    assert b.oi_at("O", datetime(2026, 10, 28, 10, 1)) == 100
    assert b.oi_at("O") == 130 and b.first_oi("O", date(2026, 10, 28)) == 100
    assert list(b.frame("O")["close"]) == [40.0, 40.0]     # price carried over the quote-only minute


def test_seed_fills_gaps_but_never_overwrites_feed_minutes():
    b = BarBuilder()
    b.apply({"instrument_key": "K", "recv_ts": ms(9, 16), "ltp": 200.0})
    rest = pd.DataFrame({"ts": pd.to_datetime(["2026-10-28T09:15:00+05:30", "2026-10-28T09:16:00+05:30"]),
                         "open": [1.0, 1.0], "high": [1.0, 1.0], "low": [1.0, 1.0], "close": [190.0, 1.0],
                         "volume": [5.0, 5.0], "oi": [0.0, 0.0]})
    assert b.seed("K", rest) == 1
    f = b.frame("K")
    assert list(f["close"]) == [190.0, 200.0]
    b.apply({"instrument_key": "K", "recv_ts": ms(9, 15, 30), "ltp": 195.0})   # the feed replaces a seeded minute
    assert b.frame("K")["close"].iloc[0] == 195.0


def test_resample_to_five_minutes():
    b = BarBuilder()
    for i in range(10):
        b.apply({"instrument_key": "K", "recv_ts": ms(9, 15 + i), "ltp": 100.0 + i, "volume": 10 * (i + 1)})
    f5 = resample(b.frame("K"), 5)
    assert list(f5["ts"]) == [datetime(2026, 10, 28, 9, 15), datetime(2026, 10, 28, 9, 20)]
    assert list(f5["open"]) == [100.0, 105.0] and list(f5["close"]) == [104.0, 109.0]
    assert list(f5["high"]) == [104.0, 109.0]
