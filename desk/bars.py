"""1-minute bars built from websocket ticks, so intraday candles and OI history no longer
wait on REST.

Ticks are bucketed by the feed's frame time (`recv_ts`, exchange ms), not the last-trade
time: an option that has not traded for ten minutes still gets fresh quotes and OI every
minute, and those belong to the current minute. Price fields (OHLC) move only on ticks that
carry `ltp`; OI, mid and cumulative volume move on any tick that carries them.

REST 1-minute candles can `seed` minutes the feed missed (desk started late, a disconnect),
but never overwrite a minute the feed built.
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
COLUMNS = ["ts", "open", "high", "low", "close", "volume", "oi", "mid"]


def _minute(ms: int | float) -> datetime:
    """Exchange epoch ms -> naive IST minute start (the desk works in naive IST)."""
    t = datetime.fromtimestamp(ms / 1000, IST).replace(tzinfo=None)
    return t.replace(second=0, microsecond=0)


class BarBuilder:
    def __init__(self) -> None:
        # key -> minute -> bar dict. Minutes arrive in order except seeded ones, so reads sort.
        self._bars: dict[str, dict[datetime, dict[str, Any]]] = {}
        self._vtt: dict[str, float] = {}          # last cumulative day volume seen per key
        # Ticks arrive on the event loop while snapshots read bars from worker threads.
        self._lock = threading.Lock()

    # --- ticks ---------------------------------------------------------------------

    def apply(self, tick: dict[str, Any]) -> None:
        ms = tick.get("recv_ts") or tick.get("ltt")
        if not ms:
            return
        key = tick["instrument_key"]
        minute = _minute(ms)
        with self._lock:
            bars = self._bars.setdefault(key, {})
            bar = bars.get(minute)
            if bar is None or bar.get("seeded"):
                prev_vtt = self._vtt.get(key)
                bar = bars[minute] = {"open": None, "high": None, "low": None, "close": None,
                                      "vtt_open": prev_vtt, "vtt_close": prev_vtt, "oi": None, "mid": None}
            ltp = tick.get("ltp")
            if ltp is not None:
                if bar["open"] is None:
                    bar["open"] = bar["high"] = bar["low"] = ltp
                bar["high"], bar["low"], bar["close"] = max(bar["high"], ltp), min(bar["low"], ltp), ltp
            if tick.get("oi") is not None:
                bar["oi"] = tick["oi"]
            bid, ask = tick.get("bid"), tick.get("ask")
            if bid and ask and bid > 0 and ask >= bid:
                bar["mid"] = (bid + ask) / 2
            vtt = tick.get("volume")
            if vtt is not None:
                if bar["vtt_open"] is None:
                    bar["vtt_open"] = vtt
                bar["vtt_close"] = self._vtt[key] = vtt

    # --- REST backfill ----------------------------------------------------------------

    def seed(self, key: str, candles: pd.DataFrame) -> int:
        """Add REST 1-minute candles (ts, open, high, low, close, volume[, oi]) for minutes the
        feed has not built. Returns how many minutes were added."""
        if candles is None or candles.empty:
            return 0
        added = 0
        with self._lock:
            bars = self._bars.setdefault(key, {})
            for r in candles.itertuples(index=False):
                ts = pd.Timestamp(r.ts)
                minute = (ts.tz_convert(IST).tz_localize(None) if ts.tzinfo else ts).to_pydatetime()
                minute = minute.replace(second=0, microsecond=0)
                if minute in bars and not bars[minute].get("seeded"):
                    continue
                bars[minute] = {"open": r.open, "high": r.high, "low": r.low, "close": r.close,
                                "volume": getattr(r, "volume", 0.0), "oi": getattr(r, "oi", None), "mid": None,
                                "seeded": True}
                added += 1
        return added

    # --- reads -----------------------------------------------------------------------

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._bars)

    def frame(self, key: str, day=None, before: datetime | None = None) -> pd.DataFrame:
        """1-minute bars for `key` (optionally one calendar day, optionally only minutes that
        started before `before`), with the price carried forward over minutes that only
        updated OI or quotes."""
        rows = []
        with self._lock:
            for minute, b in sorted(self._bars.get(key, {}).items()):
                if day is not None and minute.date() != day:
                    continue
                if before is not None and minute >= before:
                    continue
                if b.get("seeded"):
                    vol = b["volume"]
                elif b["vtt_open"] is not None and b["vtt_close"] is not None:
                    vol = b["vtt_close"] - b["vtt_open"]
                else:
                    vol = 0.0
                rows.append({"ts": minute, "open": b["open"], "high": b["high"], "low": b["low"],
                             "close": b["close"], "volume": float(vol or 0.0), "oi": b["oi"], "mid": b["mid"]})
        df = pd.DataFrame(rows, columns=COLUMNS)
        if df.empty:
            return df
        df["close"] = df["close"].ffill()
        for c in ("open", "high", "low"):
            df[c] = df[c].fillna(df["close"])
        df["oi"] = df["oi"].ffill()
        return df.dropna(subset=["close"]).reset_index(drop=True)

    def oi_at(self, key: str, at: datetime | None = None) -> float | None:
        """Latest OI known at or before `at` (now if None)."""
        best = None
        with self._lock:
            for minute, b in self._bars.get(key, {}).items():
                if b["oi"] is None or (at is not None and minute > at):
                    continue
                if best is None or minute > best[0]:
                    best = (minute, b["oi"])
        return None if best is None else float(best[1])

    def first_oi(self, key: str, day) -> float | None:
        """First OI of the day (the reference for 'since open' changes)."""
        with self._lock:
            for minute, b in sorted(self._bars.get(key, {}).items()):
                if minute.date() == day and b["oi"] is not None:
                    return float(b["oi"])
        return None

    def last_minute(self, key: str) -> datetime | None:
        with self._lock:
            bars = self._bars.get(key)
            return max(bars) if bars else None


def resample(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Bars of `minutes` length from 1-minute bars, labelled by their start (as Upstox does).
    The last bar may still be forming."""
    cols = ["ts", "open", "high", "low", "close", "volume", "oi"]
    if df.empty:
        return pd.DataFrame(columns=cols)
    d = df.set_index(pd.to_datetime(df["ts"]))
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum", "oi": "last"}
    out = d.resample(f"{minutes}min", label="left", closed="left").agg(agg).dropna(subset=["close"])
    return out.reset_index()[cols]
