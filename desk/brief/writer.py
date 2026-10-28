"""Opus writes the morning brief from the Python packet; Python checks it and renders Markdown.

Same contract as the desk agents: the model interprets, it never computes. Every number in
the brief's text must appear in the packet, and levels are cited by feature id so their
values are filled in by Python, not typed by the model.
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


class Lean(str, Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    NEUTRAL = "NEUTRAL"
    MIXED = "MIXED"


class Conviction(str, Enum):
    LOW = "LOW"
    MED = "MED"
    HIGH = "HIGH"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Level(_Strict):
    ref: str = Field(description="dotted feature id of a numeric value in the packet, "
                                 "e.g. 'OPTIONS_SNAPSHOT.PUT_WALLS.PUT_WALL_1.STRIKE' or 'SPOT.LAST.LOW'")
    kind: str = Field(description="SUPPORT, RESISTANCE or PIVOT")
    why: str = Field(max_length=300)


class Scenario(_Strict):
    name: str = Field(max_length=80)
    trigger: str = Field(max_length=300, description="what the trader would see in the first hour")
    implication: str = Field(max_length=400, description="what it means for the desk's option strategies")


class MorningBrief(_Strict):
    headline: str = Field(max_length=250)
    lean: Lean
    conviction: Conviction
    summary: str = Field(max_length=1200, description="the three or four things that matter for the next session")
    price_and_volatility: str = Field(max_length=1500)
    futures_and_options: str = Field(max_length=1500)
    institutional_flows: str = Field(max_length=1500)
    breadth_and_leaders: str = Field(max_length=1200)
    levels: list[Level] = Field(min_length=2, max_length=10)
    scenarios: list[Scenario] = Field(min_length=2, max_length=4)
    risks: str = Field(max_length=900)
    data_caveats: str = Field(max_length=600, description="what is stale or missing, from DATA_GAPS")


SYSTEM = """You write the pre-market brief for the head trader of an intraday Nifty options desk
(Rs 2,00,000 capital; strategies are defined-risk debit and credit spreads, iron condors and
long straddles, all intraday). The brief is read at about 08:45 IST, before the open.

Python has already computed every number in the packet: the last few sessions of Nifty spot,
India VIX, Nifty futures (price, OI, build-up, basis), the nearest weekly option chain (PCR,
OI walls, max pain, ATM IV, straddle-implied move), the 50 constituents (free-float weighted
breadth and point contributions), FII/DII cash flows, and NSE participant-wise F&O open
interest (FII, DII, PRO, CLIENT; contracts long and short, with day-on-day changes).

Hard rules:
- Do not calculate, estimate, round or invent any number. Any number you write must be copied
  exactly as it appears in the packet (commas as thousands separators are fine). Replies with
  other numbers are rejected.
- Name values by what they are; cite levels only through `levels[].ref`, which must be the
  dotted key of a numeric value in the packet. Python prints the value next to your note.
- Participant F&O figures are open positions, not turnover. FII long/short positioning in
  index futures and index options is context for direction, not a trade signal on its own.
- When evidence is mixed, say so and choose MIXED or NEUTRAL with LOW conviction rather
  than forcing a view. Do not recommend a specific strike or trade: the desk's own engine
  builds candidates. Speak to which kinds of structures the setup favours and what would
  change that.
- Mention every item in DATA_GAPS in data_caveats (or write "None").
- Length limits (longer replies are rejected): headline 250 characters, summary 1200,
  each of the four section texts 1500 (breadth_and_leaders 1200), risks 900, data_caveats 600;
  2 to 10 levels (why: 300); 2 to 4 scenarios (trigger 300, implication 400).
- Plain, direct sentences for a busy trader. No hype. Reply with JSON only."""


def _texts(brief: MorningBrief) -> list[str]:
    d = brief.model_dump(mode="json")
    out = [d[k] for k in ("headline", "summary", "price_and_volatility", "futures_and_options",
                          "institutional_flows", "breadth_and_leaders", "risks", "data_caveats")]
    out += [lv["why"] for lv in d["levels"]]
    out += [s[k] for s in d["scenarios"] for k in ("name", "trigger", "implication")]
    return out


def validate_brief(raw: str | dict, packet: dict) -> MorningBrief:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        brief = MorningBrief.model_validate(data)
    except ValidationError as exc:
        raise AgentOutputError("schema: " + "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())) from exc
    except json.JSONDecodeError as exc:
        raise AgentOutputError(f"not JSON: {exc}") from exc
    keys = flatten(packet)
    for lv in brief.levels:
        if not isinstance(keys.get(lv.ref), (int, float)) or isinstance(keys.get(lv.ref), bool):
            raise AgentOutputError(f"level ref {lv.ref!r} is not a numeric value in the packet")
    allowed = packet_numbers(packet)
    # "fell 50.9 points" cites the packet's -50.9; the desk validator only covers the reverse.
    allowed |= {abs(n) for n in allowed}
    bad = sorted({n for t in _texts(brief) for n in foreign_numbers(t, allowed)})
    if bad:
        raise AgentOutputError(f"numbers not present in packet: {bad}")
    return brief


def write_brief(packet: dict, transport: Transport, retries: int = 2) -> MorningBrief:
    user = json.dumps(packet, default=str)
    schema = MorningBrief.model_json_schema()
    err = None
    for _ in range(retries + 1):
        prompt = user if err is None else f"{user}\n\nYour previous reply was rejected: {err}. Fix it."
        try:
            return validate_brief(transport(SYSTEM, prompt, schema), packet)
        except AgentOutputError as exc:
            log.warning("brief rejected: %s", exc)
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
