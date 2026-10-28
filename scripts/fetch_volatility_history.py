"""Fetch the fixed historical inputs for the April–October 2026 vol study."""
from datetime import date
from pathlib import Path

from desk.config import access_token
from desk.upstox.client import UpstoxClient


def main():
    out = Path('data/vix_six_month')
    out.mkdir(parents=True, exist_ok=True)
    client = UpstoxClient(access_token())
    try:
        end = date(2026, 10, 27)
        for name, key in [('NIFTY_SPOT', 'NSE_INDEX|Nifty 50'), ('INDIA_VIX', 'NSE_INDEX|India VIX')]:
            intraday = client.historical_range(key, 'minutes', 5, date(2026, 4, 1), end)
            intraday.to_parquet(out / f'{name}.parquet', index=False)
            daily = client.historical_range(key, 'days', 1, date(2025, 1, 1), end)
            daily.to_parquet(out / f'{name}_daily_long.parquet', index=False)
            print(f'{name}: {len(intraday)} intraday, {len(daily)} daily candles')
    finally:
        client.close()


if __name__ == '__main__':
    main()
