"""Opus turns the morning packet into a compact day plan for the desk's agents.

Same contract as the desk agents: the model interprets, it never computes. Levels and
scenario thresholds are cited by feature id and Python fills in the values; any number in
free text must appear in the packet. The resolved plan is what the head trader and the
analysts see every round, so it is kept short (agent-to-agent, no prose for people).
"""
from __future__ import annotations

import json
import logging
import os
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from desk.agents.llm import ClaudeCodeTransport, ClaudeTransport, Transport
from desk.agents.validator import AgentOutputError, flatten, foreign_numbers, packet_numbers

log = logging.getLogger(__name__)

# Numeric features of the live round packet (desk.snapshot.build) a scenario trigger may watch.
LIVE_FEATURES = {
    "PX.SPOT": "Nifty spot", "PX.FUT": "near-month future", "PX.VWAP": "session VWAP (spot terms)",
    "PX.FUT_PRICE_CHG_PCT": "future % change on the day", "PX.FUT_OI_CHG_PCT": "future OI % change on the day",
    "PX.ADX_15M": "ADX on 15-min bars", "OC.PCR_OI": "weekly PCR (OI)", "OC.ATM_IV": "weekly ATM IV %",
    "OC.MAX_PAIN_DIST_PCT": "spot vs max pain %", "VOL.VIX": "India VIX", "VOL.VIX_CHG_PCT": "VIX % change on the day",
    "BR_SUMMARY.PCT_ADVANCING": "weighted % of constituents up",
    "BR_SUMMARY.PCT_ABOVE_VWAP": "weighted % of constituents above VWAP",
}
STRATEGIES = {"S1": "iron condor", "S2": "iron butterfly", "S3": "debit spread", "S4": "credit spread",
              "S5": "long straddle/strangle", "S7": "opening-range breakout debit spread"}


class Lean(str, Enum):
    BULL = "BULL"
    BEAR = "BEAR"
    NEUTRAL = "NEUTRAL"
    MIXED = "MIXED"


class Conviction(str, Enum):
    LOW = "LOW"
    MED = "MED"
    HIGH = "HIGH"


class Kind(str, Enum):
    S = "S"   # support
    R = "R"   # resistance
    P = "P"   # pivot


class Op(str, Enum):
    LT = "<"
    GT = ">"


class Strategy(str, Enum):
    S1 = "S1"
    S2 = "S2"
    S3 = "S3"
    S4 = "S4"
    S5 = "S5"
    S7 = "S7"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Level(_Strict):
    ref: str = Field(description="dotted id of a numeric value in the packet, e.g. 'SPOT.LAST.LOW'")
    kind: Kind
    note: str = Field(max_length=80)


class Condition(_Strict):
    feature: str = Field(description="one of the live round features listed in the instructions")
    op: Op
    ref: str = Field(description="dotted id of the numeric packet value used as the threshold")


class Scenario(_Strict):
    id: str = Field(max_length=12, description="short upper-case id, e.g. 'DOWN_BREAK'")
    when: list[Condition] = Field(min_length=1, max_length=3, description="all must hold")
    favour: list[Strategy] = Field(max_length=4)
    avoid: list[Strategy] = Field(max_length=6)
    note: str = Field(max_length=160)


class DayPlan(_Strict):
    lean: Lean
    conviction: Conviction
    thesis: str = Field(max_length=300)
    levels: list[Level] = Field(min_length=2, max_length=8)
    scenarios: list[Scenario] = Field(min_length=2, max_length=4)
    risks: list[str] = Field(max_length=4, description="each under 100 characters")
    caveats: list[str] = Field(max_length=3, description="each under 100 characters; from DATA_GAPS")


SYSTEM = f"""You write the day plan for an intraday Nifty options desk. Your reader is not a person:
it is the desk's head-trader agent and its analyst agents, who will see your plan in every
15-minute decision round from 09:30 to 14:30. Be terse; every token is re-read many times.

Python computed every number in the packet: the last sessions of Nifty spot, India VIX,
futures (front-month price vs all-month OI build-up, basis), the weekly option chain (PCR,
OI walls, max pain, ATM IV, straddle move), the 50 constituents (weighted breadth, point
contributions), FII/DII cash, NSE participant-wise F&O open interest (positions, not
turnover), and DESK_YESTERDAY (what the desk did and thought in the previous session).

Rules:
- Never calculate, estimate, round or invent a number. Levels and scenario thresholds are
  cited only by `ref` (dotted id of a numeric packet value); Python fills in the value.
  Any number in free text must be copied exactly from the packet. Otherwise the plan is rejected.
- Scenario conditions watch live round features; `feature` must be one of:
  {", ".join(f"{k} ({v})" for k, v in LIVE_FEATURES.items())}.
  A scenario is active when all its conditions hold. Make scenarios distinct (e.g. range
  holds, downside break, upside break, vol expansion); 2 to 4 of them.
- favour/avoid use strategy codes: {", ".join(f"{k} {v}" for k, v in STRATEGIES.items())}.
  Do not name strikes or trades; the desk's engine builds candidates.
- Participant OI is context for direction, not a signal alone. Mixed evidence -> MIXED or
  NEUTRAL with LOW conviction.
- Limits: thesis 300 chars; 2-8 levels (note 80); scenario note 160; up to 4 risks and 3
  caveats, each under 100 chars. Put every DATA_GAPS item that matters into caveats.
- Telegraphic style, no filler. Reply with JSON only."""


def _texts(plan: DayPlan) -> list[str]:
    return [plan.thesis, *plan.risks, *plan.caveats, *(lv.note for lv in plan.levels),
            *(s.note for s in plan.scenarios)]


def _numeric(keys: dict, ref: str) -> bool:
    v = keys.get(ref)
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_plan(raw: str | dict, packet: dict) -> DayPlan:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        plan = DayPlan.model_validate(data)
    except ValidationError as exc:
        raise AgentOutputError("schema: " + "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())) from exc
    except json.JSONDecodeError as exc:
        raise AgentOutputError(f"not JSON: {exc}") from exc
    keys = flatten(packet)
    refs = [lv.ref for lv in plan.levels] + [c.ref for s in plan.scenarios for c in s.when]
    bad_refs = [r for r in refs if not _numeric(keys, r)]
    if bad_refs:
        raise AgentOutputError(f"refs that are not numeric packet values: {bad_refs}")
    bad_feat = sorted({c.feature for s in plan.scenarios for c in s.when} - set(LIVE_FEATURES))
    if bad_feat:
        raise AgentOutputError(f"unknown live features: {bad_feat}")
    if len({s.id for s in plan.scenarios}) != len(plan.scenarios):
        raise AgentOutputError("scenario ids must be unique")
    long_lines = [t for t in (*plan.risks, *plan.caveats) if len(t) > 100]
    if long_lines:
        raise AgentOutputError(f"risk/caveat lines over 100 characters: {len(long_lines)}")
    allowed = packet_numbers(packet)
    # "fell 50.9 points" cites the packet's -50.9; the desk validator only covers the reverse.
    allowed |= {abs(n) for n in allowed}
    bad = sorted({n for t in _texts(plan) for n in foreign_numbers(t, allowed)})
    if bad:
        raise AgentOutputError(f"numbers not present in packet: {bad}")
    return plan


def resolve(plan: DayPlan, packet: dict) -> dict:
    """The compact plan the agents read: refs replaced by Python's values, short keys."""
    keys = flatten(packet)
    return {
        "for": packet["CALENDAR"]["BRIEF_FOR"], "asof": packet["META"]["LAST_SESSION"],
        "lean": plan.lean.value, "conv": plan.conviction.value, "thesis": plan.thesis,
        "lv": [[lv.kind.value, keys[lv.ref], lv.note] for lv in plan.levels],
        "sc": [{"id": s.id, "if": [[c.feature, c.op.value, keys[c.ref]] for c in s.when],
                "fav": [x.value for x in s.favour], "avoid": [x.value for x in s.avoid], "note": s.note}
               for s in plan.scenarios],
        "risk": plan.risks, "cav": plan.caveats,
    }


def compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str)


def write_plan(packet: dict, transport: Transport, retries: int = 2) -> DayPlan:
    user = compact(packet)
    schema = DayPlan.model_json_schema()
    err = None
    for _ in range(retries + 1):
        prompt = user if err is None else f"{user}\n\nYour previous reply was rejected: {err}. Fix it."
        try:
            return validate_plan(transport(SYSTEM, prompt, schema), packet)
        except AgentOutputError as exc:
            log.warning("day plan rejected: %s", exc)
            err = str(exc)
    raise AgentOutputError(err or "unknown")


def brief_transport_from_env() -> Transport:
    """BRIEF_BACKEND: claude_code (default, headless `claude -p` on the Claude subscription)
    or anthropic_api (needs ANTHROPIC_API_KEY). BRIEF_MODEL, BRIEF_EFFORT."""
    from desk.config import load_dotenv

    load_dotenv()
    backend = os.environ.get("BRIEF_BACKEND", "claude_code").lower()
    model = os.environ.get("BRIEF_MODEL", "claude-opus-5-5")
    effort = os.environ.get("BRIEF_EFFORT", "high")
    if backend == "claude_code":
        return ClaudeCodeTransport(model, effort, timeout_s=float(os.environ.get("BRIEF_TIMEOUT_S", "900")))
    if backend == "anthropic_api":
        return ClaudeTransport(model, effort)
    raise RuntimeError(f"Unknown BRIEF_BACKEND {backend!r} (use claude_code or anthropic_api)")
