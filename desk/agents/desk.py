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

# Where a reply that failed a check is kept whole, with the packet it answered (set_fault_log).
# 30 Oct: only the offending number reached the log, so a dropped post or a rejected head-trader
# reply could not be read afterwards, nor the packet it was written from.
_fault_log: Path | None = None


def set_fault_log(path: str | Path | None) -> None:
    """Keep every reply that failed a check (rejected, or kept with parts dropped or redacted),
    one JSON line each: time, schema, attempt, what failed, the raw reply and its packet. None
    turns it off (the default, so tests write nothing)."""
    global _fault_log
    _fault_log = Path(path) if path else None


def _keep_fault(schema: type[BaseModel], attempt: int, fault: str | list[str], reply: Any, packet: dict) -> None:
    if _fault_log is None:
        return
    try:
        _fault_log.parent.mkdir(parents=True, exist_ok=True)
        row = {"ts": datetime.now().isoformat(timespec="seconds"), "schema": schema.__name__, "attempt": attempt,
               "fault": fault, "reply": reply, "packet": packet}
        with _fault_log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
    except Exception as exc:  # a record for review: never let it cost the call
        log.warning("fault log not written: %s", exc)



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
    approved: list[dict] = field(default_factory=list)  # the trade manager's recs the head trader approved


def _ask(transport: Transport, system: str, packet: dict, schema: type[BaseModel],
         candidate_ids: set[str] | None, retries: int = 1, message_ids: set[str] | None = None,
         check: Callable[[BaseModel], None] | None = None, dropped: list[str] | None = None) -> BaseModel:
    """`check`: a further test of the validated reply (raises AgentOutputError), e.g. the idea caps.
    `dropped`: degrade instead of rejecting (desk.agents.validator); the parts dropped from the
    accepted reply are appended. Without it (the head trader) any fault rejects the reply."""
    user = json.dumps(packet, default=str)
    json_schema = schema.model_json_schema()
    err = None
    for n in range(retries + 1):
        prompt = user if err is None else f"{user}\n\nYour previous reply was rejected: {err}. Fix it."
        raw = None
        try:
            reply = transport(system, prompt, json_schema)
            _log_usage(transport, schema, system, prompt)
            attempt = [] if dropped is not None else None
            # validate() repairs in place: keep the reply as the model wrote it.
            raw = json.loads(json.dumps(reply)) if isinstance(reply, dict) else reply
            obj = validate(reply, schema, packet, candidate_ids, message_ids, dropped=attempt)
            if check:
                check(obj)
            if attempt:
                dropped.extend(attempt)
                log.info("llm %s kept, dropped: %s", schema.__name__, "; ".join(attempt))
                _keep_fault(schema, n + 1, attempt, raw, packet)
            return obj
        except AgentOutputError as exc:
            err = str(exc)
            log.info("llm %s reply rejected: %s", schema.__name__, err)
            _keep_fault(schema, n + 1, err, raw, packet)
        except Exception as exc:  # network/API failure: no retry storm, abstain
            raise AgentOutputError(f"transport: {exc}") from exc
    raise AgentOutputError(err or "unknown")


def _log_usage(transport: Transport, schema: type[BaseModel], system: str, prompt: str) -> None:
    """One line per model call, so the size of each agent's context can be followed through the day."""
    u = transport.usage() if hasattr(transport, "usage") else None
    if not u:
        log.info("llm %s chars=%d", schema.__name__, len(system) + len(prompt))
        return
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", u.get("prompt_cache_hit_tokens"))
    reasoning = (u.get("completion_tokens_details") or {}).get("reasoning_tokens")
    # OpenCode Go reports what the call took from the plan's allowance, in dollars.
    allowance = (u.get("opencode") or {}).get("allowance")
    log.info("llm %s chars=%d prompt=%s cached=%s completion=%s reasoning=%s allowance=%s", schema.__name__,
             len(system) + len(prompt), u.get("prompt_tokens"), cached, u.get("completion_tokens"), reasoning, allowance)


def guard(decision: TraderDecision, idea_ids: set[str], open_ids: set[str],
          overridden: str | None = None) -> tuple[TraderDecision, str | None]:
    """Turn a decision Python cannot carry out into NO_TRADE, with the reason. `idea_ids`: the
    ideas that can be entered now."""
    if decision.action == Action.ENTER and decision.idea_id not in idea_ids:
        overridden = "ENTER on an idea that cannot be entered"
    if decision.action == Action.EXIT_REQUEST and decision.candidate_id not in open_ids:
        overridden = "EXIT_REQUEST on a position that is not open"
    if decision.action == Action.ENTER and decision.size_choice == Size.NONE:
        overridden = "ENTER with size NONE"
    if overridden and decision.action != Action.NO_TRADE:
        # Approvals of the trade manager's recs stand: they only ever reduce risk.
        decision = TraderDecision(action=Action.NO_TRADE, candidate_id=None, size_choice=Size.NONE,
                                  thesis=decision.thesis, invalidation=decision.invalidation,
                                  approve=decision.approve)
    return decision, overridden


def _journal(result: CycleResult, trader_packet: dict, journal_dir: str | Path, market: dict | None = None) -> None:
    path = Path(journal_dir) / f"{result.ts:%Y-%m-%d}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": result.ts.isoformat(), "hashes": result.hashes, "views": result.views,
             "decision": result.decision.model_dump(mode="json"), "overridden": result.overridden,
             "trader_packet": trader_packet,
             # The full feature snapshot the analysts were given, so a round can be audited or replayed.
             "market": market}
    with open(path, "a") as fh:
        fh.write(json.dumps(entry, default=str) + "\n")
