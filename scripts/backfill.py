"""Download historical candles for spot, VIX, futures and constituents into data/candles.

Usage:  UPSTOX_ACCESS_TOKEN=... python -m scripts.backfill --days 365 --unit minutes --interval 5
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from desk.config import access_token, load_settings
from desk.upstox.client import UpstoxClient
from desk.upstox.instruments import IST, download_master, resolve_universe


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--unit", default="days", choices=["minutes", "hours", "days", "weeks", "months"])
    ap.add_argument("--interval", type=int, default=1)
    args = ap.parse_args()

    cfg = load_settings()
    client = UpstoxClient(access_token())
    universe = resolve_universe(download_master(cfg["storage"]["dir"]), cfg)
    end = datetime.now(IST).date()
    start = end - timedelta(days=args.days)

    targets = {"NIFTY_SPOT": universe.index_key, "INDIA_VIX": universe.vix_key}
    targets.update(dict(zip(universe.futures["trading_symbol"], universe.futures["instrument_key"])))
    targets.update(dict(zip(universe.constituents["trading_symbol"], universe.constituents["instrument_key"])))

    out = Path(cfg["storage"]["dir"]) / "candles" / f"{args.unit}_{args.interval}"
    out.mkdir(parents=True, exist_ok=True)
    for name, key in targets.items():
        df = client.historical_range(key, args.unit, args.interval, start, end)
        if args.unit in ("minutes", "hours"):
            # The historical endpoint stops at yesterday; today's bars come from the intraday one.
            today = client.intraday_candles(key, args.unit, args.interval)
            df = pd.concat([df, today]).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
        safe = name.replace(" ", "_").replace("&", "and")
        df.to_parquet(out / f"{safe}.parquet", index=False)
        print(f"{name:<28} {len(df):>7} candles")


if __name__ == "__main__":
    main()
