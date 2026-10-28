"""Rebuild a day's 1-minute bars from the tick log and write them to data/bars/<date>.parquet.

Usage:  python -m scripts.replay_bars --date 2026-10-28
Prints how many instruments and minutes were rebuilt, and how often option OI updated.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from desk.config import load_settings
from desk.replay import replay


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="YYYY-MM-DD, a folder under data/ticks")
    args = ap.parse_args(argv)
    store = Path(load_settings()["storage"]["dir"])
    bars = replay(store / "ticks" / args.date)
    frames = [bars.frame(k).assign(instrument_key=k) for k in bars.keys()]
    df = pd.concat([f for f in frames if not f.empty], ignore_index=True)
    out = store / "bars" / f"{args.date}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    fo = df[df["instrument_key"].str.startswith("NSE_FO")]
    oi_moves = fo.groupby("instrument_key")["oi"].apply(lambda s: int((s.diff().fillna(0) != 0).sum()))
    print(f"{out}: {df['instrument_key'].nunique()} instruments, {len(df)} one-minute bars, "
          f"{df['ts'].min()} to {df['ts'].max()}")
    if not fo.empty:
        print(f"F&O OI changed in {oi_moves.sum()} of {len(fo)} bars ({len(oi_moves)} instruments)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
