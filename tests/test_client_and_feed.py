from datetime import date

import pytest

from desk.store import MarketState
from desk.upstox.client import UpstoxClient, _candles_df, _month_chunks, option_chain_df
from desk.upstox.feed import Subscriptions, build_subscriptions
from desk.upstox.instruments import resolve_universe
from tests.conftest import TODAY


def test_month_chunks_cover_range_without_overlap():
    chunks = list(_month_chunks(date(2026, 1, 15), date(2026, 4, 2)))
    assert chunks[0] == (date(2026, 1, 15), date(2026, 2, 14))
    assert chunks[-1][1] == date(2026, 4, 2)
    for (_, a_end), (b_start, _) in zip(chunks, chunks[1:]):
        assert (b_start - a_end).days == 1


def test_option_chain_rows_split_by_side():
    rows = [{"expiry": "2026-11-03", "strike_price": 25500, "underlying_spot_price": 25510,
             "call_options": {"instrument_key": "C", "market_data": {"ltp": 120, "oi": 10}, "option_greeks": {"delta": 0.5}},
             "put_options": {"instrument_key": "P", "market_data": {"ltp": 110, "oi": 12}, "option_greeks": {"delta": -0.5}}}]
    df = option_chain_df(rows)
    assert list(df["side"]) == ["CE", "PE"]
    assert list(df["oi"]) == [10, 12]


def test_subscriptions_cover_every_instrument_group(master, cfg):
    u = resolve_universe(master, cfg, today=TODAY)
    subs = build_subscriptions(u, 25500, cfg)
    keys = subs.all_keys()
    assert {"NSE_INDEX|Nifty 50", "NSE_INDEX|India VIX", "NSE_FO|FUT1", "NSE_EQ|INFY"} <= keys
    n_strikes = 2 * cfg["universe"]["strikes_each_side"] + 1
    assert len(keys) == 2 + 2 + len(cfg["universe"]["constituents"]) + n_strikes * 2 * 2


def test_market_state_merges_partial_ticks():
    s = MarketState()
    s.apply({"instrument_key": "K", "ltp": 1.0, "oi": 5})
    s.apply({"instrument_key": "K", "ltp": 2.0, "oi": None})
    assert s.get("K") == {"instrument_key": "K", "ltp": 2.0, "oi": 5}
    assert s.age_s("K") < 1 and s.age_s("missing") == float("inf")


def test_option_chain_rejects_expiry_keywords():
    # Upstox answers "current_week" with an empty chain instead of an error.
    with pytest.raises(ValueError):
        UpstoxClient("t").option_chain("NSE_INDEX|Nifty 50", "current_week")


def test_candles_are_float_even_when_prices_are_whole():
    df = _candles_df([["2026-10-28T09:15:00+05:30", 22700, 22710, 22690, 22705, 0, 0]])
    assert (df.drop(columns="ts").dtypes == float).all()


def test_subscription_limits_follow_upstox_docs():
    subs = Subscriptions()
    subs.set("full", {f"K{i}" for i in range(1600)})
    subs.check_limits()                      # 1600 <= 2000 when full is the only mode
    subs.set("ltpc", {"X"})
    with pytest.raises(ValueError):
        subs.check_limits()                  # combined cap for full is 1500


def test_open_position_legs_stay_subscribed_after_recentre(master, cfg):
    from desk.upstox.feed import MarketFeed

    u = resolve_universe(master, cfg, today=TODAY)
    held = "NSE_FO|110324000PE"                      # far below a 25500 window
    assert held not in build_subscriptions(u, 25500, cfg).all_keys()
    assert held in build_subscriptions(u, 25500, cfg, {held}).all_keys()

    feed = MarketFeed(None, u, cfg, on_tick=lambda t: None, pinned=lambda: {held})
    feed.subs, feed._centre = build_subscriptions(u, 25500, cfg, {held}), 25500
    feed._maybe_recentre(26500)                      # spot moves 20 strikes up
    assert feed._centre == 26500 and held in feed.subs.all_keys()


def test_rest_quotes_parse_best_bid_and_ask():
    import httpx

    body = {"status": "success", "data": {"NSE_FO:NIFTY25500CE": {
        "instrument_token": "NSE_FO|111", "last_price": 120.5, "oi": 900,
        "depth": {"buy": [{"price": 120.0, "quantity": 75}, {"price": 119.95, "quantity": 75}],
                  "sell": [{"price": 121.0, "quantity": 75}]}}}}
    c = UpstoxClient("t")
    c._http = httpx.Client(base_url="https://x", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)))
    assert c.quotes(["NSE_FO|111"]) == {"NSE_FO|111": {"bid": 120.0, "ask": 121.0, "ltp": 120.5, "oi": 900}}


def test_feed_retries_upstox_errors_but_not_a_refused_token(master, cfg):
    import asyncio

    from desk.upstox.client import UpstoxError
    from desk.upstox.feed import MarketFeed

    u = resolve_universe(master, cfg, today=TODAY)
    cfg = {**cfg, "feed": {**cfg["feed"], "max_reconnect_backoff_s": 0}}
    errors = [UpstoxError("GET -> 503", 503), UpstoxError("GET -> 500", 500), UpstoxError("GET -> 401", 401)]

    class Client:
        calls = 0

        def feed_authorize_url(self):
            Client.calls += 1
            raise errors.pop(0)

    async def run():
        feed = MarketFeed(Client(), u, cfg, on_tick=lambda t: None)
        orig = asyncio.sleep
        asyncio.sleep = lambda s: orig(0)           # no real backoff in the test
        try:
            with pytest.raises(UpstoxError) as e:
                await feed.run(25500)
        finally:
            asyncio.sleep = orig
        return e.value

    err = asyncio.run(run())
    assert err.auth and Client.calls == 3            # two temporary failures retried, the 401 stops it
