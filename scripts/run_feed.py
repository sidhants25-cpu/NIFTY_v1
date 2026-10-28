"""Stream live Nifty spot, VIX, futures, near-ATM options and constituents to data/ticks.

Usage:  UPSTOX_ACCESS_TOKEN=... python -m scripts.run_feed
"""
from __future__ import annotations

import asyncio
import logging

from desk.config import access_token, load_settings
from desk.store import MarketState, TickLog
from desk.upstox.client import UpstoxClient
from desk.upstox.feed import MarketFeed
from desk.upstox.instruments import download_master, resolve_universe


async def main() -> None:
    cfg = load_settings()
    client = UpstoxClient(access_token())
    master = download_master(cfg["storage"]["dir"])
    universe = resolve_universe(master, cfg)
    spot = client.ltp([universe.index_key])[universe.index_key]
    logging.info("spot %.2f, lot size %d, expiries %s", spot, universe.lot_size, universe.option_expiries)

    state = MarketState()
    ticks = TickLog(cfg["storage"]["dir"], cfg["storage"]["flush_every_s"])

    def on_tick(tick: dict) -> None:
        state.apply(tick)
        ticks.append(tick)

    try:
        await MarketFeed(client, universe, cfg, on_tick).run(spot)
    finally:
        ticks.flush()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
