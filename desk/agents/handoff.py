"""File handoff between the Python desk and an interactive Claude Code session.

The desk writes one request per decision round; the head trader (a normal Claude
Code session, driven by /desk-round) reads it and writes a decision file back via
`python -m scripts.trader decide`, which validates before writing. If no decision
arrives before the deadline the round is NO_TRADE.

    data/desk/requests/<request_id>.json    written by the desk
    data/desk/decisions/<request_id>.json   written by scripts.trader

A request holds the packet the head trader reads (`scripts.trader pending` prints it) and a
`context` it does not: the whole snapshot (`show market`), the option chain and the build
context, so `scripts.trader build` and `decide --trade` price a ticket exactly as the desk will.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from desk.config import ROOT
from desk.files import atomic_write

DESK_DIR = ROOT / "data" / "desk"


def _atomic_write(path: Path, data: dict) -> None:
    atomic_write(path, json.dumps(data, indent=2, default=str))


class InteractiveTraderTransport:
    """Transport whose 'model' is the interactive Claude Code session."""

    def __init__(self, root: str | Path = DESK_DIR, deadline_s: float = 300.0, poll_s: float = 1.0,
                 clock: Callable[[], datetime] = datetime.now, sleep: Callable[[float], None] = time.sleep):
        self.root = Path(root)
        self.deadline_s, self.poll_s, self.clock, self.sleep = deadline_s, poll_s, clock, sleep
        self._seq = 0
        self._context: dict | None = None

    def attach(self, context: dict | None) -> None:
        """Drill-down data for the next request (desk.agents.conductor calls this before asking)."""
        self._context = context

    def __call__(self, system: str, user: str, schema: dict) -> str:
        now = self.clock()
        self._seq += 1
        request_id = f"{now:%Y%m%d-%H%M%S}-{self._seq}"
        packet, _, feedback = user.partition("\n\nYour previous reply was rejected: ")
        req = {
            "request_id": request_id,
            "created": now.isoformat(timespec="seconds"),
            "deadline": (now + timedelta(seconds=self.deadline_s)).isoformat(timespec="seconds"),
            "rejected_previous_reply": feedback or None,
            "instructions": system,
            "packet": json.loads(packet),
            "schema": schema,
            "context": self._context,
        }
        _atomic_write(self.root / "requests" / f"{request_id}.json", req)
        decision = self.root / "decisions" / f"{request_id}.json"
        waited = 0.0
        while waited < self.deadline_s:
            if decision.exists():
                return decision.read_text(encoding="utf-8")
            self.sleep(self.poll_s)
            waited += self.poll_s
        raise TimeoutError(f"no head-trader decision for {request_id} within {self.deadline_s:.0f}s")


def pending_requests(root: str | Path = DESK_DIR, now: datetime | None = None) -> list[dict]:
    """Unanswered requests whose deadline has not passed, oldest first."""
    root, now = Path(root), now or datetime.now()
    out = []
    for p in sorted((root / "requests").glob("*.json")):
        req = json.loads(p.read_text(encoding="utf-8"))
        if (root / "decisions" / p.name).exists():
            continue
        if datetime.fromisoformat(req["deadline"]) < now:
            continue
        out.append(req)
    return out


def write_decision(request_id: str, decision: dict, root: str | Path = DESK_DIR) -> Path:
    path = Path(root) / "decisions" / f"{request_id}.json"
    if path.exists():
        raise FileExistsError(f"decision for {request_id} already written")
    _atomic_write(path, decision)
    return path


def write_status(status: dict, root: str | Path = DESK_DIR) -> None:
    _atomic_write(Path(root) / "status.json", status)
