"""Desk state on disk, so a restart mid-session keeps the daily stop and open positions.

data/desk/state.json is rewritten (atomically) after every entry, exit and kill-switch
change. At startup it is reloaded in full if it is from today; from earlier in the
same ISO week only the weekly P&L and a weekly halt carry over.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

from desk.files import atomic_write
from desk.paper import Position
from desk.risk import OpenRisk, RiskState
from desk.strategies import candidate_from_dict

log = logging.getLogger(__name__)

_DT_FIELDS = ("opened_at", "closed_at")


def _position_to_dict(p: Position) -> dict:
    d = {k: v for k, v in asdict(p).items() if k != "costs"}
    for k in _DT_FIELDS:
        d[k] = d[k].isoformat() if d[k] else None
    return d


def _position_from_dict(d: dict, costs: dict) -> Position:
    p = Position(cand=candidate_from_dict(d["cand"]), lots=d["lots"], opened_at=datetime.fromisoformat(d["opened_at"]),
                 entry=d["entry"], entry_costs=d["entry_costs"], costs=costs, charges=d["charges"])
    p.closed_at = datetime.fromisoformat(d["closed_at"]) if d["closed_at"] else None
    p.exit, p.exit_costs, p.exit_reason = d["exit"], d["exit_costs"], d["exit_reason"]
    p.gross_pnl, p.pnl = d["gross_pnl"], d["pnl"]
    p.idea, p.own_target, p.target_pnl = d.get("idea"), d.get("own_target", False), d.get("target_pnl")
    p.card = d.get("card")
    return p


def save(path: str | Path, day: date, state: RiskState, open_pos: list[Position],
         closed_pos: list[Position]) -> None:
    data = {
        "date": day.isoformat(),
        "risk": {"realized_today": state.realized_today, "realized_week": state.realized_week,
                 "consecutive_losses": state.consecutive_losses, "halted_reason": state.halted_reason,
                 "day_peak": state.day_peak, "open": [asdict(o) for o in state.open]},
        "open_positions": [_position_to_dict(p) for p in open_pos],
        "closed_positions": [_position_to_dict(p) for p in closed_pos],
    }
    atomic_write(path, json.dumps(data, indent=2))


def load(path: str | Path, today: date, costs: dict) -> tuple[RiskState, list[Position], list[Position]] | None:
    """(risk state, open positions, closed positions) to resume with, or None to start fresh."""
    path = Path(path)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    saved = date.fromisoformat(data["date"])
    r = data["risk"]
    if saved != today and data["open_positions"]:
        raise RuntimeError(f"Unresolved paper positions from {saved}; reconcile before starting a new session")
    if saved == today:
        st = RiskState(realized_today=r["realized_today"], realized_week=r["realized_week"],
                       consecutive_losses=r["consecutive_losses"], halted_reason=r["halted_reason"],
                       day_peak=r.get("day_peak", 0.0), open=[OpenRisk(**o) for o in r["open"]])
        return (st, [_position_from_dict(d, costs) for d in data["open_positions"]],
                [_position_from_dict(d, costs) for d in data["closed_positions"]])
    if saved.isocalendar()[:2] == today.isocalendar()[:2]:
        halted = r["halted_reason"] if r["halted_reason"] and "weekly" in r["halted_reason"] else None
        return RiskState(realized_week=r["realized_week"], halted_reason=halted), [], []
    return None
