from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from desk.bars import BarBuilder
from desk.marketdata import STALE_AFTER_S, ChainCache, data_health, intraday_5m, overlay_live, stale_limits
from desk.store import MarketState

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 10, 28, 10, 7)


def test_chain_cache_reports_age():
    clock = [100.0]
    cache = ChainCache(lambda: pd.DataFrame({"strike": [1.0]}), clock=lambda: clock[0])
    assert cache.get() == (None, float("inf"))
    cache.refresh()
    clock[0] = 130.0
    chain, age = cache.get()
    assert age == 30.0 and list(chain["strike"]) == [1.0]


def test_overlay_takes_fresh_feed_quotes_and_oi():
    chain = pd.DataFrame({"instrument_key": ["A", "B"], "bid": [1.0, 1.0], "ask": [2.0, 2.0], "ltp": [1.5, 1.5],
                          "oi": [100.0, 100.0]})
    s = MarketState()
    s.apply({"instrument_key": "A", "bid": 1.2, "ask": 1.4, "oi": 150.0})
    s.apply({"instrument_key": "B", "ltp": 1.6})
    out = overlay_live(chain, s)
    assert list(out["bid"]) == [1.2, 1.0] and list(out["oi"]) == [150.0, 100.0]
    assert list(out["oi_src"]) == ["WS", "REST"]
    assert list(chain["oi"]) == [100.0, 100.0]                  # the cached chain is not modified


def test_intraday_5m_joins_rest_history_and_feed_bars():
    prev = pd.DataFrame({"ts": pd.to_datetime(["2026-10-27T15:25:00+05:30", "2026-10-28T09:15:00+05:30"]),
                         "open": [1.0, 9.0], "high": [1.0, 9.0], "low": [1.0, 9.0], "close": [1.0, 9.0],
                         "volume": [1.0, 1.0], "oi": [0.0, 0.0]})
    bars = BarBuilder()
    for i in range(7):
        ms = int(datetime(2026, 10, 28, 9, 15 + i, tzinfo=IST).timestamp() * 1000)
        bars.apply({"instrument_key": "K", "recv_ts": ms, "ltp": 100.0 + i})
    df = intraday_5m(prev, bars, "K", NOW)
    assert list(df["ts"]) == [datetime(2026, 10, 27, 15, 25), datetime(2026, 10, 28, 9, 15),
                              datetime(2026, 10, 28, 9, 20)]
    assert df["close"].iloc[1] == 104.0                         # today's bar is the feed's, not REST's


def test_intraday_5m_drops_pre_open_bars_so_the_opening_range_is_09_15_to_09_30():
    """30 Oct (L2): the desk started at 09:12 and the pre-open bars shifted the opening range
    to about 09:10-09:25. A pre-open extreme must not count, and the 09:25 bar must."""
    from desk.features import indicators as ind
    bars = BarBuilder()

    def tick(h, m, ltp):
        ms = int(datetime(2026, 10, 30, h, m, tzinfo=IST).timestamp() * 1000)
        bars.apply({"instrument_key": "K", "recv_ts": ms, "ltp": ltp})
    for m in (12, 13, 14):
        tick(9, m, 200.0)                                       # pre-open, far above the session
    for m in range(15, 35):
        tick(9, m, 100.0 + (10.0 if m == 27 else 0.0))          # the session high is at 09:27
    df = intraday_5m(pd.DataFrame(), bars, "K", datetime(2026, 10, 30, 9, 35))
    assert df["ts"].iloc[0] == datetime(2026, 10, 30, 9, 15)
    assert ind.opening_range(df, minutes=15) == (110.0, 100.0)


def test_data_health_marks_stale_sections(monkeypatch):
    s, bars = MarketState(), BarBuilder()
    for k in ("SPOT", "VIX", "FUT", "O1", "EQ1"):
        s.apply({"instrument_key": k, "ltp": 1.0, "oi": 5.0})
    bars.apply({"instrument_key": "SPOT", "recv_ts": int(datetime(2026, 10, 28, 10, 6, tzinfo=IST).timestamp() * 1000),
                "ltp": 1.0})
    h = data_health(s, bars, 400.0, NOW, "SPOT", "VIX", "FUT", ["O1"], ["EQ1", "EQ2"], STALE_AFTER_S)
    assert h["STATUS"] == {"PX": "OK", "OC": "STALE", "VOL": "OK", "BR": "STALE"}
    assert h["CHAIN_REST_AGE_S"] == 400.0 and h["STOCKS_MAX_AGE_S"] is None     # EQ2 never quoted
    assert h["BARS_AGE_S"] == 60.0


def test_stale_limits_overridable_from_settings():
    assert stale_limits({"feed": {"stale_after_s": {"spot": 3}}})["spot"] == 3
    assert stale_limits({"feed": {}})["option_oi"] == STALE_AFTER_S["option_oi"]


def test_quote_book_falls_back_to_rest_while_the_feed_is_down():
    from desk.marketdata import QuoteBook

    state, live, clock = MarketState(), [True], [1000.0]
    state.apply({"instrument_key": "L", "bid": 10.0, "ask": 11.0, "ltp": 10.5})
    q = QuoteBook(state, lambda: live[0], rest_max_age_s=30, clock=lambda: clock[0])
    assert q("L") == (10.0, 11.0) and q.source() == "FEED"
    live[0] = False                                    # feed dies; its last quote is frozen
    assert q("L") == (0.0, 0.0) and q.source() == "STALE"
    assert q.refresh(lambda keys: {"L": {"bid": 14.0, "ask": 15.0}}, ["L"]) == 1
    assert q("L") == (14.0, 15.0) and q.source() == "REST"
    clock[0] += 31                                     # REST quote too old: back to the last known
    assert q("L") == (0.0, 0.0) and q.source() == "STALE"
    live[0] = True
    assert q("L") == (10.0, 11.0) and q.source() == "FEED"


def test_candles_add_today_and_tolerate_no_bar_before_the_open():
    from desk.marketdata import candles

    hist = pd.DataFrame({"ts": pd.to_datetime(["2026-10-27 09:15", "2026-10-27 09:20"]), "close": [1.0, 2.0]})
    today = pd.DataFrame({"ts": pd.to_datetime(["2026-10-28 09:15"]), "close": [3.0]})

    class Client:
        def __init__(self, today):
            self.today = today

        def historical_candles(self, key, unit, interval, to, frm):
            assert (to, frm) == (date(2026, 10, 27), date(2026, 10, 21))
            return hist

        def intraday_candles(self, key, unit, interval):
            if self.today is None:
                raise RuntimeError("no intraday bar yet")
            return self.today

    assert list(candles(Client(today), "K", "minutes", 5, NOW, 7)["close"]) == [1.0, 2.0, 3.0]
    assert list(candles(Client(today), "K", "minutes", 5, NOW, 7, include_today=False)["close"]) == [1.0, 2.0]
    assert list(candles(Client(None), "K", "minutes", 5, NOW, 7)["close"]) == [1.0, 2.0]


def test_clock_helpers():
    from datetime import time

    from desk.clock import hhmm, naive_ist, parse_hhmm

    aware = pd.Series(pd.to_datetime(["2026-10-28T09:15:00+05:30"]))
    assert naive_ist(aware).iloc[0] == pd.Timestamp("2026-10-28 09:15")
    assert naive_ist(pd.Timestamp("2026-10-28T03:45:00Z")) == pd.Timestamp("2026-10-28 09:15")
    assert parse_hhmm("14:30") == time(14, 30) and hhmm(time(9, 5)) == "09:05"
