"""Fetch expired monthly NIFTY futures for historical regime research."""
from pathlib import Path
from urllib.parse import quote

from desk.config import access_token
from desk.upstox.client import UpstoxClient, _candles_df


def main():
    client = UpstoxClient(access_token())
    output = Path('data/regime_futures')
    output.mkdir(parents=True, exist_ok=True)
    try:
        for expiry, start in [('2026-07-28', '2026-06-25'), ('2026-08-25', '2026-07-01'),
                              ('2026-09-29', '2026-08-01'), ('2026-10-27', '2026-09-01')]:
            contracts = client._get('/v2/expired-instruments/future/contract',
                                    {'instrument_key': 'NSE_INDEX|Nifty 50', 'expiry_date': expiry})
            if len(contracts) != 1:
                raise RuntimeError(f'Expected one futures contract for {expiry}: {len(contracts)}')
            key = quote(contracts[0]['instrument_key'], safe='')
            path = f'/v2/expired-instruments/historical-candle/{key}/5minute/{expiry}/{start}'
            data = _candles_df(client._get(path)['candles'])
            data.to_parquet(output / f'{expiry}.parquet', index=False)
            print(expiry, len(data), flush=True)
    finally:
        client.close()


if __name__ == '__main__':
    main()
