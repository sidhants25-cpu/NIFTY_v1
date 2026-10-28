import pytest

from desk.upstox.decoder import normalise


def test_full_feed_option_tick():
    frame = {
        "type": "live_feed",
        "currentTs": "1761638400000",
        "feeds": {
            "NSE_FO|X": {
                "fullFeed": {
                    "marketFF": {
                        "ltpc": {"ltp": 120.5, "ltt": "1761638399000", "ltq": "75", "cp": 110.0},
                        "marketLevel": {"bidAskQuote": [{"bidQ": "750", "bidP": 120.4, "askQ": "300", "askP": 120.6}]},
                        "optionGreeks": {"delta": 0.52, "theta": -9.1, "gamma": 0.0011, "vega": 12.3, "rho": 1.1},
                        "marketOHLC": {"ohlc": [{"interval": "1d", "open": 100, "high": 130, "low": 95, "close": 120.5}]},
                        "atp": 115.2, "vtt": "1500000", "oi": 4200000, "iv": 0.135, "tbq": 1e5, "tsq": 2e5,
                    }
                }
            }
        },
    }
    [t] = list(normalise(frame))
    assert t["ltp"] == 120.5 and t["prev_close"] == 110.0
    assert (t["bid"], t["ask"], t["bid_qty"]) == (120.4, 120.6, 750.0)
    assert t["greek_delta"] == 0.52 and t["oi"] == 4200000 and t["iv"] == pytest.approx(13.5)
    assert (t["day_open"], t["day_high"], t["day_low"]) == (100, 130, 95)


def test_index_and_ltpc_ticks():
    frame = {
        "feeds": {
            "NSE_INDEX|Nifty 50": {"fullFeed": {"indexFF": {"ltpc": {"ltp": 25500.1, "cp": 25400.0}}}},
            "NSE_EQ|INFY": {"ltpc": {"ltp": 1500.0, "ltt": "1", "cp": 1490.0}},
        }
    }
    ticks = {t["instrument_key"]: t for t in normalise(frame)}
    assert ticks["NSE_INDEX|Nifty 50"]["ltp"] == 25500.1
    assert ticks["NSE_EQ|INFY"]["prev_close"] == 1490.0
    assert "bid" not in ticks["NSE_EQ|INFY"]


def test_real_protobuf_round_trip():
    pb = pytest.importorskip("desk.upstox.proto.MarketDataFeed_pb2")
    from desk.upstox.decoder import decode_frame

    msg = pb.FeedResponse()
    msg.currentTs = 1761638400000
    feed = msg.feeds["NSE_FO|X"]
    ff = feed.fullFeed.marketFF
    ff.ltpc.ltp, ff.ltpc.cp = 120.5, 110.0
    q = ff.marketLevel.bidAskQuote.add()
    q.bidP, q.bidQ, q.askP, q.askQ = 120.4, 750, 120.6, 300
    ff.optionGreeks.delta = 0.52
    ff.oi, ff.iv = 4200000, 0.135
    [t] = list(normalise(decode_frame(msg.SerializeToString())))
    assert (t["ltp"], t["bid"], t["ask"], t["greek_delta"]) == (120.5, 120.4, 120.6, 0.52)
    assert t["iv"] == pytest.approx(13.5) and t["oi"] == 4200000
