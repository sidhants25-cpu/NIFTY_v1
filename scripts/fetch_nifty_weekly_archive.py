"""Resumable NIFTY first/second expiry option archive; run as a module."""
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote
import json
import time

import pandas as pd

from desk.clock import now_ist
from desk.config import access_token
from desk.upstox.client import UpstoxClient, UpstoxError, _candles_df

ROOT = Path('data/nifty_options_2026')
START = date(2026, 1, 1)
KEY = 'NSE_INDEX|Nifty 50'


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    client = UpstoxClient(access_token(), timeout=45, max_retries=0)
    last_call = 0.0

    def get(path, params=None):
        nonlocal last_call
        for attempt in range(8):
            time.sleep(max(0, 1.2 - (time.monotonic() - last_call)))
            last_call = time.monotonic()
            try:
                return client._get(path, params)
            except UpstoxError as exc:
                if exc.status != 429 or attempt == 7:
                    raise
                print('Rate limited; pausing 120 seconds', flush=True)
                time.sleep(120)

    try:
        expired = sorted(date.fromisoformat(x) for x in get('/v2/expired-instruments/expiries', {'instrument_key': KEY}))
        active = get('/v2/option/contract', {'instrument_key': KEY})
        active_expiries = sorted({date.fromisoformat(x['expiry']) for x in active})
        expiries = sorted(set(expired + active_expiries))
        today = now_ist().date()
        for i, expiry in enumerate(expiries):
            if expiry < START or i < 2:
                continue
            begin = max(START, expiries[i - 2] + timedelta(days=1))
            if begin > today:
                continue
            end = min(expiry, today)
            folder = ROOT / 'one_minute' / expiry.isoformat()
            folder.mkdir(parents=True, exist_ok=True)
            metadata = folder / 'contracts.json'
            if metadata.exists():
                contracts = json.loads(metadata.read_text(encoding='utf-8'))
            elif expiry in expired:
                contracts = get('/v2/expired-instruments/option/contract', {'instrument_key': KEY, 'expiry_date': expiry.isoformat()})
                metadata.write_text(json.dumps(contracts, indent=2), encoding='utf-8')
            else:
                contracts = [x for x in active if x['expiry'] == expiry.isoformat()]
                metadata.write_text(json.dumps(contracts, indent=2), encoding='utf-8')
            contracts = [x for x in contracts if x.get('instrument_type') in ('CE', 'PE')]
            print(f'{expiry}: {len(contracts)} contracts, {begin} to {end}', flush=True)
            for n, item in enumerate(contracts, 1):
                dest = folder / f"{item['instrument_key'].split('|')[1]}_{item['strike_price']}_{item['instrument_type']}.parquet"
                if dest.exists() and expiry in expired:
                    continue
                key = quote(item['instrument_key'], safe='')
                if expiry in expired:
                    rows = get(f'/v2/expired-instruments/historical-candle/{key}/1minute/{end}/{begin}')['candles']
                    df = _candles_df(rows)
                else:
                    # Historical excludes today's intraday bars; refresh active files on rerun.
                    frames = []
                    if begin < today:
                        frames.append(_candles_df(get(f'/v3/historical-candle/{key}/minutes/1/{today - timedelta(days=1)}/{begin}')['candles']))
                    frames.append(_candles_df(get(f'/v3/historical-candle/intraday/{key}/minutes/1')['candles']))
                    df = pd.concat(frames, ignore_index=True).drop_duplicates('ts').sort_values('ts')
                temp = dest.with_suffix('.tmp.parquet')
                df.to_parquet(temp, index=False)
                temp.replace(dest)
                if n % 50 == 0:
                    print(f'{expiry}: {n}/{len(contracts)}', flush=True)
            print(f'{expiry}: complete', flush=True)
    finally:
        client.close()


if __name__ == '__main__':
    main()
