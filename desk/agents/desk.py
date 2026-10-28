"""What every agent call shares: packet sections, rounding, the validated ask with one retry,
the guard that turns an impossible decision into NO_TRADE, and the journal.
The desk itself (who is called when) is desk.agents.conductor."""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from desk.agents.llm import Transport
from desk.agents.roles import SECTIONS
from desk.agents.schemas import Action, Size, TraderDecision
from desk.agents.validator import AgentOutputError, validate

log = logging.getLogger(__name__)



def round_floats(x: Any, nd: int = 2) -> Any:
    """Python fixes the precision of every number before any agent sees it."""
    if isinstance(x, float):
        return round(x, nd)
    if isinstance(x, dict):
        return {k: round_floats(v, nd) for k, v in x.items()}
    if isinstance(x, list):
        return [round_floats(v, nd) for v in x]
    return x


def section_packet(market: dict, role: str) -> dict:
    return {k: market[k] for k in SECTIONS[role] if k in market}


def packet_hash(packet: dict) -> str:
    return hashlib.sha256(json.dumps(packet, sort_keys=True, default=str).encode()).hexdigest()[:16]


@dataclass
class CycleResult:
    ts: datetime
    views: dict[str, dict | str]                 # role -> view dict, or "ABSTAIN: reason"
    decision: TraderDecision
    overridden: str | None = None                # why the decision was forced to NO_TRADE
    hashes: dict[str, str] = field(default_factory=dict)
    package: Any = None                          # ENTER: the trade Python built from the ticket (Candidate)


def _ask(transport: Transport, system: str, packet: dict, schema: type[BaseModel],
         candidate_ids: set[str] | None, retries: int = 1, message_ids: set[str] | None = None,
         context: dict | None = None, check: Callable[[BaseModel], None] | None = None) -> BaseModel:
    """Ask and validate, with one retry that is told what was wrong. `context`: more of the
    snapshot that ids and numbers in the reply may come from (the reader drills into it, it is
    not sent); `check`: a further test that raises AgentOutputError (e.g. the ticket builds)."""
    user = json.dumps(packet, default=str, separators=(",", ":"))
    json_schema = schema.model_json_schema()
    against = {**context, **packet} if context else packet
    err = None
    for _ in range(retries + 1):
        prompt = user if err is None else f"{user}\n\nYour previous reply was rejected: {err}. Fix it."
        try:
            reply = validate(transport(system, prompt, json_schema), schema, against, candidate_ids, message_ids)
            if check:
                check(reply)
            return reply
        except AgentOutputError as exc:
            err = str(exc)
        except Exception as exc:  # network/API failure: no retry storm, abstain
            raise AgentOutputError(f"transport: {exc}") from exc
    raise AgentOutputError(err or "unknown")


def guard(decision: TraderDecision, trade: Any, open_ids: set[str],
          overridden: str | None = None) -> tuple[TraderDecision, str | None]:
    """Turn a decision Python cannot carry out into NO_TRADE, with the reason. `trade`: the
    package built from an ENTER's ticket (None if there was none or it could not be built)."""
    if decision.action == Action.ENTER and trade is None:
        overridden = overridden or "ENTER without a trade Python could build"
    if decision.action == Action.EXIT_REQUEST and decision.candidate_id not in open_ids:
        overridden = "EXIT_REQUEST on a position that is not open"
    if decision.action == Action.ENTER and decision.size_choice == Size.NONE:
        overridden = "ENTER with size NONE"
    if overridden and decision.action != Action.NO_TRADE:
        decision = TraderDecision(action=Action.NO_TRADE, size_choice=Size.NONE,
                                  thesis=decision.thesis, invalidation=decision.invalidation)
    return decision, overridden


def _journal(result: CycleResult, trader_packet: dict, journal_dir: str | Path, market: dict | None = None) -> None:
    path = Path(journal_dir) / f"{result.ts:%Y-%m-%d}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": result.ts.isoformat(), "hashes": result.hashes, "views": result.views,
             "decision": result.decision.model_dump(mode="json"), "overridden": result.overridden,
             "package": result.package.table_row() if result.package is not None else None,
             "trader_packet": trader_packet,
             # The full feature snapshot the analysts were given, so a round can be audited or replayed.
             "market": market}
    with open(path, "a") as fh:
        fh.write(json.dumps(entry, default=str) + "\n")
