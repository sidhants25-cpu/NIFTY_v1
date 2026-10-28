"""Download near-ATM expired option candles for the six-month volatility study."""
from datetime import date, timedelta
from pathlib import Path
import time
from urllib.parse import quote

import pandas as pd

from desk.config import access_token
from desk.upstox.client import UpstoxClient, UpstoxError, _candles_df
from scripts.calibrate_trend import read


def main():
    start, end = date(2026, 4, 28), date(2026, 10, 27)
    underlying = 'NSE_INDEX|Nifty 50'
    output = Path('data/vix_six_month/options')
    output.mkdir(parents=True, exist_ok=True)
    spot = read(Path('data/vix_six_month/NIFTY_SPOT.parquet'))
    client = UpstoxClient(access_token(), timeout=30)
    try:
        expiries = sorted(date.fromisoformat(x) for x in client._get(
            '/v2/expired-instruments/expiries', {'instrument_key': underlying}))
        previous = start - timedelta(days=1)
        for expiry in (e for e in expiries if start <= e <= end):
            begin = max(start, previous + timedelta(days=1))
            previous = expiry
            selected = spot[(spot.index.date >= begin) & (spot.index.date <= expiry)]
            if selected.empty:
                continue
            contracts = client._get('/v2/expired-instruments/option/contract',
                                    {'instrument_key': underlying, 'expiry_date': expiry.isoformat()})
            strikes = sorted(set(float(x['strike_price']) for x in contracts))
            # Five nearest strikes at every observed spot preserve the parity-forward calculation.
            needed = set()
            for value in selected.close:
                nearest = min(range(len(strikes)), key=lambda i: abs(strikes[i] - value))
                needed.update(strikes[max(0, nearest - 3):nearest + 4])
            subset = [x for x in contracts if float(x['strike_price']) in needed and x['instrument_type'] in ('CE', 'PE')]
            folder = output / expiry.isoformat()
            folder.mkdir(exist_ok=True)
            for item in subset:
                dest = folder / f"{int(item['strike_price'])}_{item['instrument_type']}.parquet"
                if dest.exists():
                    continue
                key = quote(item['instrument_key'], safe='')
                path = f'/v2/expired-instruments/historical-candle/{key}/5minute/{expiry}/{begin}'
                for attempt in range(4):
                    try:
                        candles = client._get(path)['candles']
                        break
                    except UpstoxError as exc:
                        if '429' not in str(exc) or attempt == 3:
                            raise
                        print('Rate limit; waiting before retry', flush=True)
                        time.sleep(30)
                _candles_df(candles).to_parquet(dest, index=False)
                time.sleep(.2)
            print(expiry, len(subset), 'contracts', flush=True)
    finally:
        client.close()


if __name__ == '__main__':
    main()
