"""Replay a day's tick log (data/ticks/<date>/part-*.parquet) through the same code the live
desk uses, so the bars, OI history and later the whole mesh can be tested on saved sessions."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Iterator

import pandas as pd

from desk.bars import BarBuilder
from desk.store import MarketState


def iter_ticks(day_dir: str | Path) -> Iterator[dict]:
    """Ticks in the order they were received, NaN fields dropped (the feed sends partial ticks)."""
    for part in sorted(Path(day_dir).glob("part-*.parquet")):
        df = pd.read_parquet(part).sort_values("recv_ts", kind="stable")
        for rec in df.to_dict("records"):
            yield {k: v for k, v in rec.items() if not (isinstance(v, float) and math.isnan(v))}


def replay(day_dir: str | Path, bars: BarBuilder | None = None, state: MarketState | None = None) -> BarBuilder:
    bars = bars or BarBuilder()
    for tick in iter_ticks(day_dir):
        bars.apply(tick)
        if state is not None:
            state.apply(tick)
    return bars
