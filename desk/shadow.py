"""The shadow book: virtual trades that measure whether the mesh's ideas beat the grid.

Every idea that arms gets a virtual entry at the prices the paper broker would have filled
(asks for buys, bids for sells, plus slippage), at its full lots, whether or not the head
trader takes it. The grid's top tradeable candidate gets the same at every head-trader
request. Each one is then followed every minute (desk.runner.Desk.track_ideas) until the
idea's invalidation or target holds, its exits fire (an idea's by its Trade Card, as a real
position: the thesis stop, T1 and the trail, the time limit; the grid's by the playbook), or the flat.
P&L is net of round-trip charges, like everything else on the desk.

Trades live in the desk database (table shadow), so a restart resumes them.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from desk.card import target_as_t1
from desk.clock import hhmm
from desk.db import DeskDB, open_db
from desk.ideas import conditions
from desk.paper import PaperBroker, Position, Quote
from desk.strategies import Candidate, candidate_from_dict

SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow (day TEXT, id TEXT, data TEXT, PRIMARY KEY (day, id));
"""


@dataclass
class ShadowTrade:
    id: str                               # v1, v2, ...
    src: str                              # IDEA | GRID
    ref: str                              # the idea id, or the grid's candidate id
    cand: dict                            # asdict(Candidate) as entered
    lots: int
    opened: str                           # ISO time
    entry: dict[str, float]               # instrument_key -> fill
    entry_costs: float
    own_target: bool = False
    target_pnl: float | None = None
    inval: list[dict] = field(default_factory=list)          # the idea's conditions, checked every minute
    target: list[dict] = field(default_factory=list)
    hold: dict[str, int] = field(default_factory=lambda: {"inval": 0, "target": 0})
    mtm: float | None = None              # latest net MTM while open
    closed: str | None = None
    reason: str | None = None
    exit: dict[str, float] = field(default_factory=dict)
    gross: float | None = None
    pnl: float | None = None              # net of every charge, once closed (booked part included)
    card: dict | None = None              # an idea's Trade Card, with its live state
    booked: float = 0.0                   # net P&L of the part booked at T1

    def summary(self) -> dict:
        out = {"id": self.id, "opened": self.opened[11:16], "lots": self.lots}
        if self.closed:
            out.update({"closed": self.closed[11:16], "reason": self.reason, "pnl": self.pnl})
        else:
            out["mtm"] = self.mtm
        return out


class ShadowBook:
    def __init__(self, db: str | Path | DeskDB, day: date, costs: dict, quote: Quote, arm_min: int = 2):
        self._dbh, self._owned = open_db(db)
        self.day = day.isoformat()
        self._db, self._lock = self._dbh.conn, self._dbh.lock
        self.costs, self.quote, self.arm_min = costs, quote, arm_min
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        if self._owned:
            self._dbh.close()

    def all(self) -> list[ShadowTrade]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM shadow WHERE day=?", (self.day,)).fetchall()
        return sorted((ShadowTrade(**json.loads(r[0])) for r in rows), key=lambda t: int(t.id[1:]))

    def open_trades(self) -> list[ShadowTrade]:
        return [t for t in self.all() if not t.closed]

    def _save(self, t: ShadowTrade) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO shadow VALUES (?,?,?)",
                             (self.day, t.id, json.dumps(asdict(t), default=str)))

    def _broker(self) -> PaperBroker:
        return PaperBroker(self.costs, self.quote)

    def position(self, t: ShadowTrade) -> Position:
        pos = Position(candidate_from_dict(t.cand), t.lots, datetime.fromisoformat(t.opened), t.entry,
                       t.entry_costs, self.costs, own_target=t.own_target, target_pnl=t.target_pnl, card=t.card)
        if t.mtm is not None:
            pos.last_mtm = t.mtm
        return pos

    def open(self, src: str, ref: str, cand: Candidate, now: datetime, *, inval: list[dict] = (),
             target: list[dict] = (), own_target: bool = False, target_pnl: float | None = None,
             card: dict | None = None) -> ShadowTrade | None:
        """A virtual entry at the live quotes; None if the same ref is already open or a leg has
        no two-sided quote."""
        if cand.lots < 1 or any(t.ref == ref for t in self.open_trades()):
            return None
        if not all(b > 0 and a > 0 for b, a in (self.quote(l.instrument_key) for l in cand.legs)):
            return None
        pos = self._broker().enter(cand, cand.lots, now)
        with self._lock:
            t = ShadowTrade(f"v{len(self.all()) + 1}", src, ref, asdict(cand), cand.lots,
                            now.isoformat(timespec="seconds"), pos.entry, round(pos.entry_costs, 2),
                            own_target, target_pnl, list(inval), list(target), card=dict(card) if card else None)
            self._save(t)
        return t

    def update(self, now: datetime, values: dict, exit_action: Callable[[Position], tuple[str, str] | None],
               flat: bool) -> list[ShadowTrade]:
        """Advance every open trade by one snapshot; return the ones closed. `exit_action` is the
        desk's exit check for a position (desk.runner.Desk.exit_action)."""
        closed = []
        for t in self.open_trades():
            pos = self.position(t)
            quoted = pos.quoted(self.quote)
            if quoted:
                t.mtm = round(pos.mtm(self.quote) + t.booked, 2)
            reason = None
            for part in ("inval", "target"):
                holds, rows = conditions(getattr(t, part), values)
                if getattr(t, part) and holds is not None:
                    t.hold[part] = t.hold[part] + 1 if holds else 0
                if t.hold[part] >= self.arm_min and reason is None:
                    reason = "idea invalidation holds" if part == "inval" else "idea target holds"
            action = ("CLOSE", reason) if reason else None
            if reason == "idea target holds" and pos.card:
                # As on a real position: the target counts as T1 when in profit, else nothing.
                action = target_as_t1(pos.card, pos.lots, pos.mtm(self.quote), "idea target holds") if quoted else None
            if quoted or flat:
                action = exit_action(pos) if flat else action or exit_action(pos)
            if action and quoted:
                kind, why = action
                b = self._broker()
                b.open.append(pos)
                if kind == "BOOK":
                    part = b.reduce(pos, -(-pos.lots // 2), now, why)
                    t.booked = round(t.booked + part.pnl, 2)
                    t.lots, t.entry_costs = pos.lots, round(pos.entry_costs, 2)
                elif kind == "CLOSE":
                    b.exit(pos, now, why)
                    t.closed, t.reason, t.exit = now.isoformat(timespec="seconds"), why, pos.exit
                    t.gross, t.pnl, t.mtm = round(pos.gross_pnl, 2), round(pos.pnl + t.booked, 2), None
                    closed.append(t)
            t.card = pos.card
            self._save(t)
        return closed

    def summary(self, ideas: dict[str, dict] | None = None) -> list[str]:
        """Lines for the end-of-day record and the morning brief: each trade, then the totals.
        `ideas`: id -> {thesis, armed}, to name each idea's trade by its thesis."""
        lines, totals = [], {"IDEA": 0.0, "GRID": 0.0}
        for t in self.all():
            res = f"shadow {t.pnl:+.0f}" if t.pnl is not None else f"shadow open {t.mtm if t.mtm is not None else 0:+.0f}"
            value = t.pnl if t.pnl is not None else (t.mtm or 0.0)
            totals[t.src] += value
            if t.src == "IDEA":
                info = (ideas or {}).get(t.ref, {})
                lines.append(f"{info.get('thesis', 'IDEA')} {t.ref} armed {hhmm(datetime.fromisoformat(t.opened))}, {res}")
            else:
                lines.append(f"grid {t.cand['strategy']} {hhmm(datetime.fromisoformat(t.opened))} {t.ref}, {res}")
        if lines:
            lines.append(f"ideas net {totals['IDEA']:+.0f}, grid net {totals['GRID']:+.0f}")
        return lines
