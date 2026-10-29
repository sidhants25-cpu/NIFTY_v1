"""Watches (tripwires): conditions on live features that Python checks every minute.

A watch compares one numeric feature of the per-minute snapshot with a threshold. The
threshold is either another feature (`thr_ref`, read live each minute, e.g. PX.VWAP) or a
number that Python or the head trader supplied (`threshold`); a DeepSeek agent never types
one. Ops:

  <, >       the feature is below / above the threshold
  crosses    the feature is now on the other side of the threshold than when the watch was set
  moves_by   the feature has moved at least `threshold` (absolute) from its value when set

The condition must hold for `persist` consecutive snapshots (default 2, so one noisy minute
does not fire it). After firing, a watch with rearm=once is done; rearm=each waits for the
condition to clear and for `cooldown` minutes before it can fire again.

Specialists hold at most MAX_LIVE_PER_AGENT live watches. POSITION watches (a trade's
invalidation, set by the head trader) are never capped and are dropped when the position
closes. Watches live in the desk database (data/desk/desk.db), so a restart resumes them.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from desk.db import DeskDB, open_db

OPS = ("<", ">", "crosses", "moves_by")
STATUS = ("PROPOSED", "LIVE", "FIRED", "EXPIRED", "DROPPED")
MAX_LIVE_PER_AGENT = 3
DEFAULT_PERSIST = 2
DEFAULT_COOLDOWN_MIN = 15
DEFAULT_LIFETIME_MIN = 90

SCHEMA = """
CREATE TABLE IF NOT EXISTS watch (day TEXT, id TEXT, data TEXT, PRIMARY KEY (day, id));
"""


@dataclass
class Watch:
    id: str
    owner: str
    feature: str
    op: str
    threshold: float | None = None      # a number Python or the head trader supplied
    thr_ref: str | None = None          # or a feature, read live
    persist: int = DEFAULT_PERSIST
    expires: str | None = None          # ISO time; None = end of day
    cooldown_min: int = DEFAULT_COOLDOWN_MIN
    rearm: str = "once"                 # once | each
    on_fire: str = "owner"              # owner | owner+lead | ask:<agent>
    priority: str = "NORMAL"            # NORMAL | POSITION
    position: str | None = None         # candidate id, for POSITION watches
    note: str = ""
    status: str = "LIVE"
    created: str = ""
    base: float | None = None           # side at creation (crosses) or value at creation (moves_by)
    hold: int = 0                       # consecutive snapshots the condition has held
    armed: bool = True
    fired: list[str] = field(default_factory=list)   # times it fired

    def describe(self) -> str:
        thr = self.thr_ref if self.thr_ref else self.threshold
        return f"{self.id} {self.feature} {self.op} {thr}"


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _side(v: float, thr: float) -> float:
    return 1.0 if v > thr else -1.0 if v < thr else 0.0


class Watches:
    def __init__(self, db: str | Path | DeskDB, day: date):
        """db: the desk database (shared with the board), or its path."""
        self._dbh, self._owned = open_db(db)
        self.path, self.day = self._dbh.path, day.isoformat()
        self._db, self._lock = self._dbh.conn, self._dbh.lock
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        if self._owned:
            self._dbh.close()

    # --- storage -----------------------------------------------------------------------

    def all(self, status: str | None = None, owner: str | None = None) -> list[Watch]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM watch WHERE day=?", (self.day,)).fetchall()
        ws = sorted((Watch(**json.loads(r[0])) for r in rows), key=lambda w: int(w.id[1:]))
        return [w for w in ws if (status is None or w.status == status) and (owner is None or w.owner == owner)]

    def get(self, wid: str) -> Watch | None:
        return next((w for w in self.all() if w.id == wid), None)

    def _save(self, w: Watch) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO watch VALUES (?,?,?)", (self.day, w.id, json.dumps(asdict(w))))

    # --- setting ----------------------------------------------------------------------

    def add(self, owner: str, feature: str, op: str, values: dict[str, Any], now: datetime, *,
            threshold: float | None = None, thr_ref: str | None = None, status: str = "LIVE",
            priority: str = "NORMAL", position: str | None = None, on_fire: str = "owner",
            rearm: str = "once", note: str = "", lifetime_min: int | None = DEFAULT_LIFETIME_MIN) -> Watch:
        """Validate against the current snapshot values and store. Raises ValueError."""
        if op not in OPS:
            raise ValueError(f"unknown op {op!r}")
        if (threshold is None) == (thr_ref is None):
            raise ValueError("give exactly one of threshold or thr_ref")
        v = _num(values.get(feature))
        if v is None:
            raise ValueError(f"{feature} is not a numeric feature in the snapshot")
        thr = threshold if thr_ref is None else _num(values.get(thr_ref))
        if thr is None:
            raise ValueError(f"{thr_ref} is not a numeric feature in the snapshot")
        if op == "moves_by" and thr <= 0:
            raise ValueError("moves_by needs a positive size")
        base = _side(v, thr) if op == "crosses" else v if op == "moves_by" else None
        expires = (now + timedelta(minutes=lifetime_min)).isoformat(timespec="seconds") if lifetime_min else None
        with self._lock:
            same = next((x for x in self.all() if x.status in ("LIVE", "PROPOSED") and x.position == position
                         and (x.feature, x.op, x.threshold, x.thr_ref) == (feature, op, threshold, thr_ref)), None)
            if same:
                raise ValueError(f"same as {same.owner}'s {same.id}")
            if priority == "NORMAL" and status == "LIVE" and len(self.all("LIVE", owner)) >= MAX_LIVE_PER_AGENT:
                raise ValueError(f"{owner} already has {MAX_LIVE_PER_AGENT} live watches")
            w = Watch(f"w{len(self.all()) + 1}", owner, feature, op, threshold, thr_ref, expires=expires, rearm=rearm,
                      on_fire=on_fire, priority=priority, position=position, note=note, status=status,
                      created=now.isoformat(timespec="seconds"), base=base)
            self._save(w)
        return w

    def set_status(self, wid: str, status: str) -> None:
        if status not in STATUS:
            raise ValueError(f"watch status {status!r} not in {STATUS}")
        w = self.get(wid)
        if w is None:
            raise KeyError(wid)
        w.status, w.hold = status, 0
        self._save(w)

    def drop_positions(self, open_ids: set[str]) -> list[Watch]:
        """Drop invalidation watches of positions that are no longer open."""
        out = []
        for w in self.all("LIVE"):
            if w.priority == "POSITION" and w.position not in open_ids:
                self.set_status(w.id, "DROPPED")
                out.append(w)
        return out

    # --- every minute -------------------------------------------------------------------

    def evaluate(self, values: dict[str, Any], now: datetime) -> list[Watch]:
        """Advance every live watch by one snapshot; return the ones that fired."""
        fired = []
        for w in self.all("LIVE"):
            if w.expires and now >= datetime.fromisoformat(w.expires):
                w.status = "EXPIRED"
                self._save(w)
                continue
            v = _num(values.get(w.feature))
            thr = w.threshold if w.thr_ref is None else _num(values.get(w.thr_ref))
            if v is None or thr is None:          # missing this minute: no change
                continue
            if w.op == "<":
                cond = v < thr
            elif w.op == ">":
                cond = v > thr
            elif w.op == "crosses":
                side = _side(v, thr)
                cond = side != 0 and w.base not in (None, 0.0) and side != w.base
            else:
                cond = abs(v - w.base) >= thr
            if not cond:
                w.hold, w.armed = 0, True
                if w.op == "crosses" and w.base in (None, 0.0) and _side(v, thr):
                    w.base = _side(v, thr)
                self._save(w)
                continue
            w.hold += 1
            cooling = w.fired and now < datetime.fromisoformat(w.fired[-1]) + timedelta(minutes=w.cooldown_min)
            if w.hold >= w.persist and w.armed and not cooling:
                w.fired.append(now.isoformat(timespec="seconds"))
                w.hold, w.armed = 0, False
                if w.rearm == "once":
                    w.status = "FIRED"
                elif w.op == "crosses":
                    w.base, w.armed = _side(v, thr), True     # the new side is the reference now
                elif w.op == "moves_by":
                    w.base, w.armed = v, True
                fired.append(w)
            self._save(w)
        return fired
