"""The day's market snapshots, one per minute, and the history sections built from them.

`SnapshotLog` keeps every per-minute packet for the session (in memory, and one JSON line
per minute in data/desk/snapshots/<date>.jsonl so a restart resumes it). Snapshot ids are
the minute they describe, e.g. "S0945".

`history_sections` turns the log plus 1-minute option/futures bars into the compact
HIST_* sections the analysts read: a shared time axis with a few series per role, OI
change at each wall, wall migrations, intraday realised vol. Every number is Python's.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from desk.agents.validator import flatten
from desk.bars import BarBuilder

SERIES_STEP_MIN = 5
SERIES_POINTS = 12          # one hour at 5-minute spacing
WALL_MOVES_KEPT = 6
BARS_PER_SESSION_5M = 75


def snapshot_id(t: datetime) -> str:
    return f"S{t:%H%M}"


def _leaves(market: dict, values: dict | None = None) -> dict[str, Any]:
    """Scalar leaves only, keyed by dotted id; HIST_* sections are not logged (they are derived).
    `values`: the market already flattened (Built.flat), if the caller has it."""
    flat = values if values is not None else flatten(market)
    return {k: v for k, v in flat.items()
            if not k.startswith("HIST_") and (isinstance(v, (int, float, str, bool)) or v is None)}


class SnapshotLog:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.items: list[dict[str, Any]] = []     # {"id", "t" (datetime), "v" (flat values)}
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = json.loads(line)
                    self.items.append({"id": rec["id"], "t": datetime.fromisoformat(rec["t"]), "v": rec["v"]})

    def append(self, t: datetime, market: dict, values: dict | None = None) -> str:
        t = t.replace(second=0, microsecond=0)
        sid = snapshot_id(t)
        rec = {"id": sid, "t": t, "v": _leaves(market, values)}
        if self.items and self.items[-1]["id"] == sid:
            self.items[-1] = rec           # a second build in the same minute replaces the first
        else:
            self.items.append(rec)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"id": sid, "t": t.isoformat(), "v": rec["v"]}, default=str) + "\n")
        return sid

    @property
    def latest(self) -> dict[str, Any] | None:
        return self.items[-1] if self.items else None

    def get(self, sid: str) -> dict[str, Any] | None:
        return next((r for r in reversed(self.items) if r["id"] == sid), None)

    def value_at(self, fid: str, t: datetime) -> Any:
        """The feature's value in the latest snapshot at or before t."""
        for r in reversed(self.items):
            if r["t"] <= t:
                return r["v"].get(fid)
        return None

    def series(self, fids: list[str], now: datetime, step_min: int = SERIES_STEP_MIN,
               n: int = SERIES_POINTS) -> dict[str, list]:
        """{"T": [...HH:MM], fid_tail: [...]} sampled every step_min back from now, oldest first,
        only at times the log covers."""
        if not self.items:
            return {}
        first = self.items[0]["t"]
        end = now.replace(second=0, microsecond=0)
        times = [end - timedelta(minutes=step_min * i) for i in range(n)][::-1]
        times = [t for t in times if t >= first]
        out: dict[str, list] = {"T": [t.strftime("%H:%M") for t in times]}
        for fid in fids:
            out[fid.split(".", 1)[-1].replace(".", "_")] = [self.value_at(fid, t) for t in times]
        return out

    def changes(self, since_id: str, until_id: str | None = None) -> dict[str, list]:
        """{fid: [old, new]} for every logged value that differs between two snapshots."""
        a = self.get(since_id)
        b = self.get(until_id) if until_id else self.latest
        if not a or not b:
            return {}
        keys = set(a["v"]) | set(b["v"])
        return {k: [a["v"].get(k), b["v"].get(k)] for k in sorted(keys) if a["v"].get(k) != b["v"].get(k)}

    def moves(self, fids: list[str], keep: int = WALL_MOVES_KEPT) -> list[list]:
        """[[HH:MM, tail, from, to], ...] each time a strike left one of fids' groups (e.g. the
        three call walls) and another took its place, newest last. A swap of rank is no move."""
        out = []
        prev: dict[str, Any] = {}
        groups: dict[str, list[str]] = {}
        for fid in fids:
            groups.setdefault(fid.rsplit(".", 1)[0], []).append(fid)
        for r in self.items:
            for fid in fids:
                v = r["v"].get(fid)
                if fid in prev and v != prev[fid] and v is not None and prev[fid] is not None:
                    peers = groups[fid.rsplit(".", 1)[0]]
                    then = {prev.get(f) for f in peers}
                    now = {r["v"].get(f) for f in peers}
                    if prev[fid] not in now and v not in then:
                        out.append([r["t"].strftime("%H:%M"), fid.split(".")[-1], prev[fid], v])
            for fid in fids:
                prev[fid] = r["v"].get(fid)
        return out[-keep:]


# --- history sections ---------------------------------------------------------------

def _chg_pct(new: float | None, old: float | None) -> float | None:
    if new is None or old is None or not old:
        return None
    return (new / old - 1) * 100


def _wall_oi(market: dict, chain: pd.DataFrame, bars: BarBuilder, now: datetime) -> dict[str, dict]:
    """OI change at each current wall strike: last 15 and 30 minutes, and on the day (against the
    previous session's OI from the chain, so it holds however late the desk started)."""
    keys = {(float(r.strike), r.side): r.instrument_key for r in chain.itertuples()
            if isinstance(r.instrument_key, str)}
    prev = ({(float(r.strike), r.side): r.prev_oi for r in chain.itertuples()} if "prev_oi" in chain else {})
    out = {}
    for group, side in (("CALL_WALLS", "CE"), ("PUT_WALLS", "PE")):
        for name, strike in (market.get("OC", {}).get(group) or {}).items():
            key = keys.get((float(strike), side))
            now_oi = bars.oi_at(key, now) if key else None
            out[name] = {
                "STRIKE": strike, "OI": now_oi,
                "OI_CHG_15M": None if now_oi is None else _diff(now_oi, bars.oi_at(key, now - timedelta(minutes=15))),
                "OI_CHG_30M": None if now_oi is None else _diff(now_oi, bars.oi_at(key, now - timedelta(minutes=30))),
                "OI_CHG_DAY": None if now_oi is None else _diff(now_oi, _num(prev.get((float(strike), side)))),
            }
    return out


def _num(x: Any) -> float | None:
    return None if x is None or pd.isna(x) else float(x)


def _diff(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def intraday_rv_pct(spot_5m_today: pd.DataFrame) -> float | None:
    """Annualised close-to-close vol of today's 5-minute bars, in percent."""
    closes = spot_5m_today["close"].astype(float)
    if len(closes) < 4:
        return None
    r = np.log(closes / closes.shift()).dropna()
    return float(r.std() * math.sqrt(BARS_PER_SESSION_5M * 252) * 100)


def history_sections(log: SnapshotLog, market: dict, chain: pd.DataFrame, bars: BarBuilder,
                     fut_key: str, spot_5m_today: pd.DataFrame, now: datetime) -> dict[str, dict]:
    """HIST_PX, HIST_OC, HIST_VOL, HIST_BR for the analysts. Empty dicts early in the day."""
    fut_oi = bars.oi_at(fut_key, now)
    walls = [f"OC.{g}.{n}_{i}" for g, n in (("CALL_WALLS", "CALL_WALL"), ("PUT_WALLS", "PUT_WALL")) for i in (1, 2, 3)]
    px = log.series(["PX.SPOT", "PX.VWAP", "PX.ADX_15M", "PX.FUT_OI_CHG_PCT"], now)
    return {
        "HIST_PX": {**px,
                    "FUT_OI_CHG_15M_PCT": _chg_pct(fut_oi, bars.oi_at(fut_key, now - timedelta(minutes=15))),
                    "FUT_OI_CHG_30M_PCT": _chg_pct(fut_oi, bars.oi_at(fut_key, now - timedelta(minutes=30)))},
        "HIST_OC": {**log.series(["OC.PCR_OI", "OC.ATM_IV", "OC.EXPECTED_MOVE", "OC.MAX_PAIN"], now),
                    "WALL_OI": _wall_oi(market, chain, bars, now),
                    "WALL_MOVES": log.moves(walls)},
        "HIST_VOL": {**log.series(["VOL.VIX", "OC.ATM_IV", "VOL.SKEW_25D"], now),
                     "RV_INTRADAY_PCT": intraday_rv_pct(spot_5m_today)},
        "HIST_BR": log.series(["BR.PCT_ADVANCING", "BR.PCT_ABOVE_VWAP", "BR.WEIGHTED_CONTRIBUTION_PTS",
                               "BR.BANKS.CONTRIBUTION_PTS", "BR.REST.CONTRIBUTION_PTS"], now),
    }
