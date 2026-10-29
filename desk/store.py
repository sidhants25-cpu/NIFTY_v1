"""Latest-state cache plus append-only Parquet tick log."""
from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import pandas as pd

from desk.clock import now_ist



class MarketState:
    """Merges partial ticks into the latest known snapshot per instrument."""

    def __init__(self) -> None:
        self.latest: dict[str, dict[str, Any]] = {}
        self.updated_at: dict[str, float] = {}
        self.price_updated_at: dict[str, float] = {}
        self.oi_updated_at: dict[str, float] = {}
        self.quote_updated_at: dict[str, float] = {}

    def apply(self, tick: dict[str, Any]) -> None:
        key = tick["instrument_key"]
        snap = self.latest.setdefault(key, {})
        snap.update({k: v for k, v in tick.items() if v is not None})
        self.updated_at[key] = time.time()
        if tick.get("ltp") is not None:
            self.price_updated_at[key] = self.updated_at[key]
        if tick.get("oi") is not None:
            self.oi_updated_at[key] = self.updated_at[key]
        if tick.get("bid") is not None and tick.get("ask") is not None:
            self.quote_updated_at[key] = self.updated_at[key]

    def get(self, key: str) -> dict[str, Any] | None:
        return self.latest.get(key)

    def age_s(self, key: str) -> float:
        ts = self.updated_at.get(key)
        return float("inf") if ts is None else time.time() - ts

    def price_age_s(self, key: str) -> float:
        ts = self.price_updated_at.get(key)
        return float("inf") if ts is None else time.time() - ts

    def quote_age_s(self, key: str) -> float:
        ts = self.quote_updated_at.get(key)
        return float("inf") if ts is None else time.time() - ts

    def oi_age_s(self, key: str) -> float:
        ts = self.oi_updated_at.get(key)
        return float("inf") if ts is None else time.time() - ts

    def frame(self, keys: list[str] | None = None) -> pd.DataFrame:
        keys = keys if keys is not None else list(self.latest)
        return pd.DataFrame([self.latest[k] for k in keys if k in self.latest])


class TickLog:
    """Buffers ticks and appends them to data/ticks/YYYY-MM-DD/part-*.parquet."""

    def __init__(self, root: str | Path, flush_every_s: float = 10.0) -> None:
        self.root = Path(root) / "ticks"
        self.flush_every_s = flush_every_s
        self._buf: list[dict[str, Any]] = []
        self._last_flush = time.time()
        self._parts: defaultdict[str, int] = defaultdict(int)

    def append(self, tick: dict[str, Any]) -> None:
        self._buf.append(tick)
        if time.time() - self._last_flush >= self.flush_every_s:
            self.flush()

    def flush(self) -> None:
        self._last_flush = time.time()
        if not self._buf:
            return
        day = now_ist().strftime("%Y-%m-%d")
        out = self.root / day
        out.mkdir(parents=True, exist_ok=True)
        n = self._parts[day]
        while (out / f"part-{n:06d}.parquet").exists():
            n += 1
        pd.DataFrame(self._buf).to_parquet(out / f"part-{n:06d}.parquet", index=False)
        self._parts[day] = n + 1
        self._buf.clear()
