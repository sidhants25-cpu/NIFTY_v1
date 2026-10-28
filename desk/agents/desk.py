"""One decision cycle: analysts in parallel -> head trader -> validated decision + journal."""
from __future__ import annotations

import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from desk.agents.prompts import HEAD_TRADER, ROLES, RULES
from desk.agents.schemas import ANALYST_SCHEMAS, Action, Size, TraderDecision
from desk.agents.validator import AgentOutputError, validate
from desk.agents.llm import Transport

if TYPE_CHECKING:
    from desk.agents.mesh import Mesh

log = logging.getLogger(__name__)

# Which packet sections each analyst sees.
# HIST_* (the day's series, desk.history) and DATA (input ages, desk.marketdata) are added
# by the live desk; sections missing from a packet are simply left out.
SECTIONS = {
    "price": ["PX", "BR_SUMMARY", "REGIME", "PLAN_LEVELS", "HIST_PX", "DATA"],
    "chain": ["OC", "SPOT", "REGIME", "PLAN_LEVELS", "HIST_OC", "DATA"],
    "vol": ["VOL", "OC_EXPECTED", "EV", "REGIME", "HIST_VOL", "DATA"],
    "breadth": ["BR", "SPOT", "REGIME", "HIST_BR", "DATA"],
    "event": ["EV", "VOL", "REGIME", "DATA"],
    "devil": ["PX", "OC", "VOL", "BR_SUMMARY", "EV", "REGIME", "TOP_CANDIDATE", "DATA"],
}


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


def _ask(transport: Transport, system: str, packet: dict, schema: type[BaseModel],
         candidate_ids: set[str] | None, retries: int = 1, message_ids: set[str] | None = None) -> BaseModel:
    user = json.dumps(packet, default=str)
    json_schema = schema.model_json_schema()
    err = None
    for _ in range(retries + 1):
        prompt = user if err is None else f"{user}\n\nYour previous reply was rejected: {err}. Fix it."
        try:
            return validate(transport(system, prompt, json_schema), schema, packet, candidate_ids, message_ids)
        except AgentOutputError as exc:
            err = str(exc)
        except Exception as exc:  # network/API failure: no retry storm, abstain
            raise AgentOutputError(f"transport: {exc}") from exc
    raise AgentOutputError(err or "unknown")


def guard(decision: TraderDecision, cand_ids: set[str], open_ids: set[str],
          overridden: str | None = None) -> tuple[TraderDecision, str | None]:
    """Turn a decision Python cannot carry out into NO_TRADE, with the reason."""
    if decision.action == Action.ENTER and decision.candidate_id not in cand_ids:
        overridden = "ENTER on a non-tradeable candidate"
    if decision.action == Action.EXIT_REQUEST and decision.candidate_id not in open_ids:
        overridden = "EXIT_REQUEST on a position that is not open"
    if decision.action == Action.ENTER and decision.size_choice == Size.NONE:
        overridden = "ENTER with size NONE"
    if overridden and decision.action != Action.NO_TRADE:
        decision = TraderDecision(action=Action.NO_TRADE, candidate_id=None, size_choice=Size.NONE,
                                  thesis=decision.thesis, invalidation=decision.invalidation)
    return decision, overridden


def run_cycle(market: dict, candidates: list[dict], analyst: Transport, trader: Transport,
              now: datetime, open_position_ids: set[str] = frozenset(),
              journal_dir: str | Path | None = None, context: dict | None = None,
              mesh: Mesh | None = None) -> CycleResult:
    """market: sectioned feature dict built by Python. candidates: tradeable rows (table_row()).
    context: extra trader-packet sections (DAY_PLAN, TRADER_STATE from desk.agents.daycontext).
    mesh: the desk board (desk.agents.mesh); each analyst then also gets its DESK section, and
    its review, posts and notebook are kept."""
    market = round_floats(market)
    candidates = round_floats(candidates)
    cand_ids = {c["candidate_id"] for c in candidates}
    if candidates:
        market = {**market, "TOP_CANDIDATE": candidates[0]}

    roles = [r for r in ROLES if r != "devil" or candidates]
    packets = {r: section_packet(market, r) for r in roles}
    replies: dict[str, set[str]] = {}
    if mesh:
        for r in roles:
            packets[r]["DESK"] = round_floats(mesh.lens(r, market, SECTIONS[r]))
            replies[r] = mesh.visible_ids(packets[r]["DESK"])

    def run(role: str):
        try:
            view = _ask(analyst, f"{RULES}\n\n{ROLES[role]}", packets[role], ANALYST_SCHEMAS[role], cand_ids,
                        message_ids=replies.get(role))
            return role, view.model_dump(mode="json")
        except AgentOutputError as exc:
            log.warning("analyst %s abstained: %s", role, exc)
            return role, f"ABSTAIN: {exc}"

    with ThreadPoolExecutor(max_workers=len(roles)) as pool:
        views = dict(pool.map(run, roles))
    if mesh:
        for r in roles:  # in role order, so board ids do not depend on which call finished first
            if isinstance(views[r], dict):
                mesh.record_view(r, views[r], packets[r], now)
            else:
                mesh.record_abstain(r, views[r], now)

    trader_packet = {"REGIME": market.get("REGIME"), "ANALYSTS": views, "CANDIDATES": candidates,
                     "OPEN_POSITIONS": sorted(open_position_ids), "TIME": now.strftime("%H:%M"),
                     **({"DATA": market["DATA"]} if "DATA" in market else {}), **(context or {})}
    overridden = None
    try:
        decision = _ask(trader, HEAD_TRADER, trader_packet, TraderDecision, cand_ids | set(open_position_ids))
    except AgentOutputError as exc:
        decision = TraderDecision(action=Action.NO_TRADE, candidate_id=None, size_choice=Size.NONE,
                                  thesis="Head trader reply failed validation.", invalidation="n/a")
        overridden = f"trader reply invalid: {exc}"

    decision, overridden = guard(decision, cand_ids, set(open_position_ids), overridden)

    if mesh:
        mesh.record_decision(decision.model_dump(mode="json"), now)
    result = CycleResult(now, views, decision, overridden,
                         {r: packet_hash(p) for r, p in packets.items()} | {"trader": packet_hash(trader_packet)})
    if journal_dir:
        _journal(result, trader_packet, journal_dir, market)
    return result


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
