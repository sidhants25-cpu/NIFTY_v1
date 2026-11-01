"""Opus turns the morning packet into the desk's day context: guidance, not rules.

The context orients the agents at the open, since they carry nothing over from earlier
sessions: what happened over the last sessions, who is positioned how, the levels that matter
and why, the desk's own recent days (DESK_HISTORY, with its lessons) and a few things to watch
today. Nothing in it is a threshold Python enforces; the desk lead keeps the working plan
through the day (DESK_PLAN) and the agents judge today's data themselves.

Same contract as the desk agents: the model interprets, it never computes. Levels are cited by
feature id and Python fills in the values; any number in free text must appear in the packet.
Python adds the FII/DII positioning, the scale of day-cumulative features (LIVE_SCALE) and the
desk's recent days verbatim. It is kept short: every round re-sends it.
"""
from __future__ import annotations

import json
import logging
import os
from enum import Enum
from typing import Any

from pydantic import Field, ValidationError

from desk.agents.llm import ClaudeCodeTransport, ClaudeTransport, Transport
from desk.agents.schemas import Conviction, Strict
from desk.agents.validator import NUM, AgentOutputError, flatten, foreign_numbers, packet_numbers
from desk.strategies import STRATEGY_NAMES

log = logging.getLogger(__name__)

# Numeric features of the live round packet (desk.snapshot.build) a thing to watch may name.
LIVE_FEATURES = {
    "PX.SPOT": "Nifty spot", "PX.FUT": "near-month future", "PX.VWAP": "session VWAP (spot terms)",
    "PX.FUT_PRICE_CHG_PCT": "future % change on the day", "PX.FUT_OI_CHG_PCT": "future OI % change on the day",
    "PX.ADX_15M": "ADX on 15-min bars", "OC.PCR_OI": "weekly PCR (OI)", "OC.ATM_IV": "weekly ATM IV %",
    "OC.MAX_PAIN_DIST_PCT": "spot vs max pain %", "VOL.VIX": "India VIX", "VOL.VIX_CHG_PCT": "VIX % change on the day",
    "BR_SUMMARY.PCT_ADVANCING": "weighted % of constituents up",
    "BR_SUMMARY.PCT_ABOVE_VWAP": "weighted % of constituents above VWAP",
}
STRATEGIES = {k: v.lower() for k, v in STRATEGY_NAMES.items()}
LEVEL_BAND = 0.1


class Lean(str, Enum):
    BULL = "BULL"
    BEAR = "BEAR"
    NEUTRAL = "NEUTRAL"
    MIXED = "MIXED"


class Kind(str, Enum):
    S = "S"   # support
    R = "R"   # resistance
    P = "P"   # pivot


# The strategy codes the engine builds (desk.strategies), as an enum for the plan's schema.
Strategy = Enum("Strategy", {k: k for k in STRATEGY_NAMES}, type=str)


class Level(Strict):
    ref: str = Field(description="dotted id of a numeric value in the packet, e.g. 'SPOT.LAST.LOW'")
    kind: Kind
    note: str = Field(max_length=80, description="why the level matters: where it comes from")


class Watch(Strict):
    """Something to look for today: a guide for the agents, never a trigger."""
    id: str = Field(max_length=12, description="short upper-case id, e.g. 'UP_BREAK'")
    look_for: str = Field(max_length=160, description="what to look for today")
    why: str = Field(max_length=160, description="the reason, from the packet")
    support: list[str] = Field(max_length=3, description="live features whose behaviour today would support it")
    against: list[str] = Field(max_length=3, description="live features whose behaviour today would count against it")
    suits: list[Strategy] = Field(max_length=3, description="strategy families that would express it if it plays out")


class DayPlan(Strict):
    lean: Lean
    conviction: Conviction
    thesis: str = Field(max_length=300)
    recap: list[str] = Field(min_length=1, max_length=4, description="what happened over the last sessions, "
                                                                      "each under 160 characters")
    positioning: str = Field(max_length=240, description="who is positioned how: FII/DII cash, index futures, "
                                                         "participant options, futures build-up")
    levels: list[Level] = Field(min_length=2, max_length=8)
    watch: list[Watch] = Field(min_length=2, max_length=4)
    risks: list[str] = Field(max_length=4, description="each under 100 characters")
    caveats: list[str] = Field(max_length=3, description="each under 100 characters; from DATA_GAPS")


SYSTEM = f"""You write the day context for an intraday Nifty options desk. Your readers are the
desk's agents (head trader, strategist, desk lead and analysts), who carry nothing over from
earlier sessions: your context is how they start the day oriented instead of blind. It is
guidance, not rules. Nothing you write is enforced; the agents weigh it against today's data,
and the desk lead keeps the working plan through the day. It is re-read often: be terse.

Python computed every number in the packet: the last sessions of Nifty spot, India VIX,
futures (front-month price vs all-month OI build-up, basis), the weekly option chain (PCR,
OI walls, max pain, ATM IV, straddle move), the 50 constituents (weighted breadth, point
contributions), FII/DII cash, NSE participant-wise F&O open interest (positions, not
turnover), LIVE_SCALE (how large the day-cumulative live features usually get) and
DESK_HISTORY (the desk's last sessions: what it did, its ideas and how they would have done,
what each agent called, and the lessons its lead wrote). Lessons are context from earlier
days, not rules for today.

Rules:
- Never calculate, estimate, round or invent a number. Levels are cited only by `ref` (dotted
  id of a numeric packet value); Python fills in the value. Any number in free text must be
  copied exactly from the packet. Otherwise the context is rejected.
- recap: what happened over the last sessions and who drove it. positioning: who is
  positioned how. A level's note says where it comes from and why it matters.
- watch: 2 to 4 distinct things to look for today (e.g. range holds, downside break, upside
  break, vol expansion), each with its reason and the live features that would support it or
  count against it today. Name features only, never thresholds: the agents read the live
  values against the levels and LIVE_SCALE. Features must be among:
  {", ".join(f"{k} ({v})" for k, v in LIVE_FEATURES.items())}.
  Features marked "on the day" start near zero at the open and grow through the day; a
  previous session's full-day value is not a level for them to reach.
- suits uses strategy codes: {", ".join(f"{k} {v}" for k, v in STRATEGIES.items())}.
  Do not name strikes or trades; the desk builds them.
- Participant OI is context for direction, not a signal alone: short covering into a heavy
  FII short can fuel a rally. Mixed evidence -> MIXED or NEUTRAL with LOW conviction.
- Limits: thesis 300 chars; recap up to 4 lines (160 each); positioning 240; 2-8 levels (note
  80); watch look_for and why 160 each; up to 4 risks and 3 caveats, each under 100 chars. Put
  every DATA_GAPS item that matters into caveats.
- Telegraphic style, no filler. Reply with JSON only."""


def _texts(plan: DayPlan) -> list[str]:
    return [plan.thesis, *plan.recap, plan.positioning, *plan.risks, *plan.caveats,
            *(lv.note for lv in plan.levels), *(w.look_for for w in plan.watch), *(w.why for w in plan.watch)]


def _numeric(keys: dict, ref: str) -> bool:
    v = keys.get(ref)
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# Text and list limits, for the lenient pass (`validate_plan(..., dropped=[])`).
TEXT_LIMITS = {"thesis": 300, "positioning": 240}
ITEM_LIMITS = {"recap": 160, "risks": 100, "caveats": 100}
LIST_LIMITS = {"recap": 4, "levels": 8, "watch": 4, "risks": 4, "caveats": 3}
WATCH_LIMITS = {"id": 12, "look_for": 160, "why": 160}


def _cut(text: Any, n: int) -> Any:
    if not isinstance(text, str) or len(text) <= n:
        return text
    cut = text[:n]
    return cut[:cut.rfind(" ")] if " " in cut[n // 2:] else cut


def _trim(data: dict) -> dict:
    """Over-long text and lists cut to the schema's limits (the lenient pass)."""
    d = {**data}
    for k, n in TEXT_LIMITS.items():
        d[k] = _cut(d.get(k), n)
    for k, n in ITEM_LIMITS.items():
        if isinstance(d.get(k), list):
            d[k] = [_cut(x, n) for x in d[k]]
    for k, n in LIST_LIMITS.items():
        if isinstance(d.get(k), list):
            d[k] = d[k][:n]
    if isinstance(d.get("levels"), list):
        d["levels"] = [{**lv, "note": _cut(lv.get("note"), 80)} if isinstance(lv, dict) else lv for lv in d["levels"]]
    if isinstance(d.get("watch"), list):
        d["watch"] = [{**w, **{k: _cut(w.get(k), n) for k, n in WATCH_LIMITS.items()},
                       **{k: (w.get(k) or [])[:3] for k in ("support", "against", "suits")}}
                      if isinstance(w, dict) else w for w in d["watch"]]
    return d


def validate_plan(raw: str | dict, packet: dict, dropped: list[str] | None = None) -> DayPlan:
    """Strict by default. With `dropped` (the last attempt), the parts that cannot stand are cut
    or dropped instead of failing the context, and listed in `dropped`: over-long text, a level
    whose ref is not a Nifty price, an unknown live feature, a repeated watch id, and (as "?") a
    number in the text that is not in the packet. Missing fields still fail, as do fewer than 2
    levels or things to watch after the drops."""
    lenient = dropped is not None
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        plan = DayPlan.model_validate(_trim(data) if lenient and isinstance(data, dict) else data)
    except ValidationError as exc:
        raise AgentOutputError("schema: " + "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())) from exc
    except json.JSONDecodeError as exc:
        raise AgentOutputError(f"not JSON: {exc}") from exc
    keys = flatten(packet)
    close = keys.get("SPOT.LAST.CLOSE")

    def bad_level(lv: Level) -> str | None:
        if not _numeric(keys, lv.ref):
            return "not a numeric packet value"
        # A level is a Nifty price: within LEVEL_BAND of the last close (not an OI % or a ratio).
        if isinstance(close, (int, float)) and abs(keys[lv.ref] / close - 1) > LEVEL_BAND:
            return "not a Nifty price near the last close"
        return None
    bad = {lv.ref: why for lv in plan.levels if (why := bad_level(lv))}
    if bad and not lenient:
        refs = [r for r, why in bad.items() if why.startswith("not a numeric")]
        if refs:
            raise AgentOutputError(f"refs that are not numeric packet values: {refs}")
        raise AgentOutputError(f"levels must be Nifty prices near the last close: {list(bad)}")
    if bad:
        dropped.append(f"levels {list(bad)}")
        plan.levels = [lv for lv in plan.levels if lv.ref not in bad]
        if len(plan.levels) < 2:
            raise AgentOutputError(f"fewer than 2 usable levels: {bad}")
    bad_feat = sorted({f for w in plan.watch for f in (*w.support, *w.against)} - set(LIVE_FEATURES))
    if bad_feat and not lenient:
        raise AgentOutputError(f"unknown live features: {bad_feat}")
    if bad_feat:
        dropped.append(f"features {bad_feat}")
        for w in plan.watch:
            w.support = [f for f in w.support if f in LIVE_FEATURES]
            w.against = [f for f in w.against if f in LIVE_FEATURES]
    if len({w.id for w in plan.watch}) != len(plan.watch):
        if not lenient:
            raise AgentOutputError("watch ids must be unique")
        seen: set[str] = set()
        plan.watch = [w for w in plan.watch if not (w.id in seen or seen.add(w.id))]
        dropped.append("repeated watch ids")
        if len(plan.watch) < 2:
            raise AgentOutputError("fewer than 2 distinct things to watch")
    long_lines = [t for t in (*plan.risks, *plan.caveats) if len(t) > 100] + [t for t in plan.recap if len(t) > 160]
    if long_lines:
        raise AgentOutputError(f"recap lines over 160 or risk/caveat lines over 100 characters: {len(long_lines)}")
    allowed = packet_numbers(packet)
    # "fell 50.9 points" cites the packet's -50.9; the desk validator only covers the reverse.
    allowed |= {abs(n) for n in allowed}
    foreign = sorted({n for t in _texts(plan) for n in foreign_numbers(t, allowed)})
    if foreign and not lenient:
        raise AgentOutputError(f"numbers not present in packet: {foreign}")
    if foreign:
        dropped.append(f"numbers redacted {foreign}")

        def red(text: str) -> str:
            bad_n = set(foreign_numbers(text, allowed))
            return NUM.sub(lambda m: "?" if m.group(0) in bad_n else m.group(0), text) if bad_n else text
        plan.thesis, plan.positioning = red(plan.thesis), red(plan.positioning)
        plan.recap, plan.risks, plan.caveats = ([red(x) for x in xs] for xs in (plan.recap, plan.risks, plan.caveats))
        for lv in plan.levels:
            lv.note = red(lv.note)
        for w in plan.watch:
            w.look_for, w.why = red(w.look_for), red(w.why)
    return plan


def positioning(packet: dict) -> dict | None:
    """FII/DII positioning copied from the packet: the latest FII index-futures position and the
    latest cash flows."""
    out: dict = {}
    fut = ((packet.get("FLOWS_FNO") or {}).get("INDEX_FUTURES") or {}).get("FII") or {}
    if fut:
        d = max(fut)
        out.update({"FII_IDX_FUT_ASOF": d, "FII_IDX_FUT_NET": fut[d].get("NET"),
                    "FII_IDX_FUT_NET_CHG": fut[d].get("NET_CHG"), "FII_IDX_FUT_LONG_PCT": fut[d].get("LONG_PCT")})
    cash = (packet.get("FLOWS_CASH") or {}).get("DAYS") or {}
    if cash:
        d = max(cash)
        out.update({"CASH_ASOF": d, "FII_CASH_NET": cash[d].get("FII_NET"), "DII_CASH_NET": cash[d].get("DII_NET")})
    return out or None


def resolve(plan: DayPlan, packet: dict) -> dict:
    """The compact day context the agents read: refs replaced by Python's values (with the ref,
    so a level's source shows), short keys, and Python's own sections copied in."""
    keys = flatten(packet)
    out = {
        "for": packet["CALENDAR"]["BRIEF_FOR"], "asof": packet["META"]["LAST_SESSION"],
        "lean": plan.lean.value, "conv": plan.conviction.value, "thesis": plan.thesis,
        "recap": plan.recap, "pos": plan.positioning, "flows": positioning(packet),
        "lv": [[lv.kind.value, keys[lv.ref], lv.note, lv.ref] for lv in plan.levels],
        "watch": [{"id": w.id, "look": w.look_for, "why": w.why, "support": w.support, "against": w.against,
                   "suits": [x.value for x in w.suits]} for w in plan.watch],
        "risk": plan.risks, "cav": plan.caveats,
        "scale": packet.get("LIVE_SCALE"), "recent": packet.get("DESK_HISTORY"),
    }
    return {k: v for k, v in out.items() if v not in (None, [], {})}


def compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str)


def write_plan(packet: dict, transport: Transport, retries: int = 2) -> DayPlan:
    user = compact(packet)
    schema = DayPlan.model_json_schema()
    err = None
    for attempt in range(retries + 1):
        prompt = user if err is None else f"{user}\n\nYour previous reply was rejected: {err}. Fix it."
        # The last attempt keeps what can stand: a context with a trimmed line beats none.
        dropped: list[str] | None = [] if attempt == retries else None
        try:
            plan = validate_plan(transport(SYSTEM, prompt, schema), packet, dropped)
            if dropped:
                log.warning("day context kept; dropped %s", "; ".join(dropped))
            return plan
        except AgentOutputError as exc:
            log.warning("day context rejected: %s", exc)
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
    if backend == "deepseek":  # same gateway and model as the analysts
        from desk.agents.llm import analyst_transport_from_env

        return analyst_transport_from_env()
    if backend == "claude_code":
        return ClaudeCodeTransport(model, effort, timeout_s=float(os.environ.get("BRIEF_TIMEOUT_S", "900")))
    if backend == "anthropic_api":
        return ClaudeTransport(model, effort)
    raise RuntimeError(f"Unknown BRIEF_BACKEND {backend!r} (use claude_code or anthropic_api)")
