"""Read-only live data rehearsal; never creates a broker or submits a decision.

Run with the desk virtualenv: python -m scripts.check_paper --seconds 20
Writes a market packet and a concise report under data/readiness/.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, time
from pathlib import Path

from desk.bars import BarBuilder
from desk.clock import now_ist
from desk.config import access_token, load_events, load_free_float_shares, load_groups, load_settings
from desk.features.baseline import daily_baseline
from desk.marketdata import candles, previous_5m, seed_today, overlay_live, data_health, stale_limits, intraday_5m
from desk.regime import load_regime_config
from desk.snapshot import Inputs, build
from desk.store import MarketState
from desk.upstox.client import UpstoxClient
from desk.upstox.feed import MarketFeed
from desk.upstox.instruments import download_master, resolve_universe
from scripts.run_desk import stocks_frame


async def check(seconds: int) -> dict:
    cfg = load_settings()
    if cfg.get('mode') != 'paper':
        raise RuntimeError('This rehearsal requires mode: paper')
    client = UpstoxClient(access_token())
    task = None
    try:
        u = await asyncio.to_thread(lambda: resolve_universe(download_master(cfg['storage']['dir']), cfg))
        spot = (await asyncio.to_thread(client.ltp, [u.index_key]))[u.index_key]
        state, bars, count = MarketState(), BarBuilder(), [0]
        def tick(t):
            state.apply(t)
            bars.apply(t)
            count[0] += 1
        feed = MarketFeed(client, u, cfg, tick)
        task = asyncio.create_task(feed.run(spot))
        await asyncio.wait_for(feed.connected.wait(), 30)
        now = now_ist()
        fut, expiry = u.futures.iloc[0], u.option_expiries[0]
        sd, vd, ps, pf, chain = await asyncio.gather(
            asyncio.to_thread(candles, client, u.index_key, 'days', 1, now, 400, False),
            asyncio.to_thread(candles, client, u.vix_key, 'days', 1, now, 400, False),
            asyncio.to_thread(previous_5m, client, u.index_key, now),
            asyncio.to_thread(previous_5m, client, fut.instrument_key, now),
            asyncio.to_thread(client.option_chain, u.index_key, str(expiry)),
        )
        chain_at = now_ist()
        await asyncio.to_thread(seed_today, client, bars, [u.index_key, u.vix_key, fut.instrument_key])
        await asyncio.sleep(seconds)
        now = now_ist()
        stocks, source = stocks_frame(state, u, cfg, load_free_float_shares())
        health = data_health(state, bars, (now-chain_at).total_seconds(), now, u.index_key,
                             u.vix_key, fut.instrument_key,
                             [k for k in chain.instrument_key if k in feed.subs.all_keys()],
                             list(u.constituents.instrument_key), stale_limits(cfg))
        x = Inputs(now=now, spot_5m=intraday_5m(ps, bars, u.index_key, now),
                   fut_5m=intraday_5m(pf, bars, fut.instrument_key, now), spot_daily=sd, vix_daily=vd,
                   vix_now=state.get(u.vix_key)['ltp'], chain=overlay_live(chain, state),
                   expiry=datetime.combine(expiry, time()), fut_expiry=datetime.combine(fut.expiry_date, time()),
                   stocks=stocks, weights_source=source, events=load_events(now.date()), groups=load_groups(),
                   health=health, baseline=daily_baseline(sd, vd, pf))
        built = build(x, load_regime_config())
        report = {'time': now.isoformat(), 'mode': cfg['mode'], 'ticks': count[0],
                  'subscribed': len(feed.subs.all_keys()), 'received': len(state.latest),
                  'constituents': len(stocks), 'lot_size': u.lot_size, 'expiry': str(expiry),
                  'spot': built.spot, 'health': health, 'regime': built.market.get('REGIME'),
                  'capital': cfg['risk']['capital'], 'risk': cfg['risk']}
        out = Path(cfg['storage']['dir']) / 'readiness'
        out.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime('%Y%m%d-%H%M%S')
        for name, data in [('report', report), ('packet', built.market)]:
            (out / f'{stamp}-{name}.json').write_text(json.dumps(data, indent=2, default=str), encoding='utf-8')
        return report
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        client.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=20, choices=range(5, 61), metavar='5..60')
    args = parser.parse_args()
    print(json.dumps(asyncio.run(check(args.seconds)), indent=2, default=str))
