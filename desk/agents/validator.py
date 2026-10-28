"""Enforces 'Python computes, agents interpret' on every agent reply.

A reply is rejected if it fails its schema, cites a feature id or candidate id
that is not in the packet, or contains a number in free text that does not
appear in the packet it was given. A feature id given in short form (its tail, or
under a section's short name: BR.PCT_ADVANCING for BR_SUMMARY.PCT_ADVANCING) is
resolved to its full path rather than rejected.
"""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

from desk.agents.roles import AGENTS
from desk.agents.schemas import ANALYST_KINDS, Kind, OnFire

NUM = re.compile(r"(?<![A-Za-z_])[-+]?\d[\d,]*(?:\.\d+)?")
# Small integers are allowed as ordinary words ("two analysts", "top 3 walls").
FREE_INTEGERS = set(range(0, 11))
# Sections a watch cannot use: they are not in the per-minute snapshot Python checks.
NOT_WATCHABLE = ("HIST_", "DESK", "PLAN", "TARGET", "THRESHOLDS", "IDEA", "ME", "POSITIONS", "BOOK", "HEADER", "LEVELS", "TALLY")
# Strike references a ticket may use besides a feature id (desk.ticket).
TICKET_REF = re.compile(r"^(ATM([+-]\d{1,2})?|D\d{1,2}|W\d{1,2})$", re.I)
TICKET_OFFSET = re.compile(r"^(.*?)([+-]\d{1,2})?$")


class AgentOutputError(ValueError):
    pass


def flatten(packet: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested dicts to dotted keys: {'OC': {'PCR_OI': 1.1}} -> {'OC.PCR_OI': 1.1}."""
    out: dict[str, Any] = {}
    if isinstance(packet, dict):
        for k, v in packet.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            out[key] = v
            out.update(flatten(v, key))
    elif isinstance(packet, list):
        for i, v in enumerate(packet):
            out.update(flatten(v, f"{prefix}[{i}]"))
    return out


def packet_numbers(packet: Any) -> set[float]:
    """Every number that appears anywhere in the packet (values and inside strings)."""
    nums: set[float] = set()
    text = json.dumps(packet, default=str)
    for m in NUM.findall(text):
        try:
            nums.add(round(float(m.replace(",", "")), 6))
        except ValueError:
            pass
    return nums


def foreign_numbers(text: str, allowed: set[float]) -> list[str]:
    bad = []
    for m in NUM.findall(text):
        v = float(m.replace(",", ""))
        if v.is_integer() and int(v) in FREE_INTEGERS:
            continue
        if round(v, 6) not in allowed and round(abs(v), 6) not in allowed:
            bad.append(m)
    return bad


def _free_text_fields(obj: BaseModel) -> list[str]:
    d = obj.model_dump()
    texts = [v for k, v in d.items() if k in ("rationale", "headline", "thesis", "invalidation", "working_view",
                                              "watch", "desk_so_far", "agree", "idea_why", "escalate")
             and isinstance(v, str)]
    texts += [x["topic"] for x in d.get("splits") or []]
    texts += [n["say"] for n in (d.get("post") or []) + (d.get("chase") or [])]
    texts += [h["text"] for h in d.get("hypotheses") or []]
    texts += [w["note"] for w in d.get("watches") or [] if isinstance(w, dict)]
    texts += [t["state"] for t in d.get("threads") or []]
    return texts


def resolve(fid: str, keys: set[str]) -> str | None:
    """The full packet path for a feature id, or None. Exact match first; then a section cited
    by a short name (BR.PCT_ADVANCING for BR_SUMMARY.PCT_ADVANCING); then a nested key cited by
    its tail (BR.PCT_ADVANCING inside REGIME.TREND_VOTES). Among several, the shallowest."""
    if fid in keys:
        return fid
    hits = []
    if "." in fid:
        head, rest = fid.split(".", 1)
        hits = [k for k in keys if "." in k and k.split(".", 1)[0].startswith(head) and k.split(".", 1)[1] == rest]
    hits = hits or [k for k in keys if k.endswith("." + fid)]
    return min(hits, key=lambda k: (k.count("."), k)) if hits else None


def _resolve_all(fids: list[str], keys: set[str], what: str) -> list[str]:
    out = []
    for fid in fids:
        full = resolve(fid, keys)
        if full is None:
            raise AgentOutputError(f"unknown {what} {fid!r}")
        out.append(full)
    return out


def validate(raw: str | dict, schema: type[BaseModel], packet: dict,
             candidate_ids: set[str] | None = None, message_ids: set[str] | None = None) -> BaseModel:
    """message_ids: board messages the author was shown (a post may only reply to those)."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        obj = schema.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise AgentOutputError(f"schema: {exc}") from exc

    values = flatten(packet)
    keys = set(values)
    dumped = obj.model_dump()
    update: dict[str, Any] = {}
    if "evidence" in dumped:
        update["evidence"] = _resolve_all(dumped["evidence"], keys, "feature id")
    if getattr(obj, "hypotheses", None):
        update["hypotheses"] = [h.model_copy(update={"kill_ref": _resolve_all([h.kill_ref], keys, "feature id")[0]})
                                for h in obj.hypotheses]
    if getattr(obj, "post", None):
        update["post"] = [_check_note(n, keys, message_ids) for n in obj.post]
    if getattr(obj, "chase", None):
        if any(n.k != Kind.ASK for n in obj.chase):
            raise AgentOutputError("the lead may only chase with ASK")
        update["chase"] = [_check_note(n, keys, message_ids) for n in obj.chase]
    for t in getattr(obj, "threads", None) or []:
        if t.thread not in (message_ids or set()):
            raise AgentOutputError(f"unknown thread {t.thread!r}")
    if isinstance(getattr(obj, "watches", None), list) and obj.watches:
        update["watches"] = [_check_watch(w, keys, values) for w in obj.watches]
    if getattr(obj, "inval", None):
        update["inval"] = [_check_inval(c, keys, values, packet_numbers(packet)) for c in obj.inval]
    for ref_field in ("support_ref", "resistance_ref"):
        if dumped.get(ref_field):
            update[ref_field] = _level(dumped[ref_field], keys, values, ref_field)
    ref = dumped.get("strongest_objection_ref")
    if ref and resolve(ref, keys) is None and ref not in (candidate_ids or set()):
        raise AgentOutputError(f"unknown reference {ref!r} in strongest_objection_ref")
    for t_field in ("trade", "idea"):
        if getattr(obj, t_field, None):
            update[t_field] = check_ticket(getattr(obj, t_field), keys, values)
    for sp in getattr(obj, "splits", None) or []:
        if any(a not in AGENTS for a in sp.yes + sp.no):
            raise AgentOutputError(f"unknown agent in split {sp.topic!r}")
    for mid in [m for sp in getattr(obj, "splits", None) or [] for m in sp.msgs] + list(getattr(obj, "open_asks", None) or []):
        if mid not in (message_ids or set()):
            raise AgentOutputError(f"unknown message id {mid!r}")
    for cid_field in ("candidate_id", "target"):
        cid = dumped.get(cid_field)
        if cid and candidate_ids is not None and cid not in candidate_ids:
            raise AgentOutputError(f"unknown candidate id {cid!r}")

    allowed = packet_numbers(packet)
    for text in _free_text_fields(obj):
        bad = foreign_numbers(text, allowed)
        if bad:
            raise AgentOutputError(f"numbers not present in packet: {bad}")
    return obj.model_copy(update=update) if update else obj


def _level(ref: str, keys: set[str], values: dict[str, Any], what: str) -> str:
    """A level named by feature id: resolved to its full id, and it must be a number."""
    full = resolve(ref, keys)
    v = values.get(full) if full else None
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise AgentOutputError(f"{what} {ref!r} is not a numeric feature id")
    return full


def check_ticket(t, keys: set[str], values: dict[str, Any]):
    """Every leg's strike reference is ATM[+/-n], D<delta>, W<n> or a numeric feature id
    (resolved to its full id here). Whether the legs make the structure is desk.ticket's call."""
    legs = []
    for leg in t.legs:
        at = leg.at.strip()
        if not TICKET_REF.match(at):
            ref, off = TICKET_OFFSET.match(at).groups()
            at = _level(ref, keys, values, "strike reference") + (off or "")
        legs.append(leg.model_copy(update={"at": at}))
    return t.model_copy(update={"legs": legs})


def _check_note(n, keys: set[str], message_ids: set[str] | None):
    if n.k not in ANALYST_KINDS:
        raise AgentOutputError(f"post kind {n.k.value} is not allowed for an analyst")
    if n.to is not None and n.to not in AGENTS:
        raise AgentOutputError(f"unknown recipient {n.to!r}")
    if n.k in (Kind.SUPPORT, Kind.CHALLENGE, Kind.ANSWER) and not n.re:
        raise AgentOutputError(f"{n.k.value} needs re (the message it answers)")
    if n.k == Kind.ASK and not n.to:
        raise AgentOutputError("ASK needs to (the agent asked)")
    if n.re and n.re not in (message_ids or set()):
        raise AgentOutputError(f"unknown message id {n.re!r}")
    return n.model_copy(update={"refs": _resolve_all(n.refs, keys, "ref")})


def _numeric_feature(fid: str, keys: set[str], values: dict[str, Any], what: str) -> str:
    """The snapshot id of a numeric feature (the head trader's packet nests the market under MARKET)."""
    full = resolve(fid, keys)
    if full is None:
        raise AgentOutputError(f"unknown {what} {fid!r}")
    sid = full.removeprefix("MARKET.")
    if sid.startswith(NOT_WATCHABLE):
        raise AgentOutputError(f"{sid} cannot be watched (not in the per-minute snapshot)")
    v = values.get(full)
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise AgentOutputError(f"{sid} is not numeric")
    return sid


def _check_watch(w, keys: set[str], values: dict[str, Any]):
    if w.on_fire == OnFire.ASK and w.ask not in AGENTS:
        raise AgentOutputError(f"watch on_fire ASK needs a known agent in ask, got {w.ask!r}")
    return w.model_copy(update={"feature": _numeric_feature(w.feature, keys, values, "watch feature"),
                                "threshold_ref": _numeric_feature(w.threshold_ref, keys, values, "watch threshold")})


def _check_inval(c, keys: set[str], values: dict[str, Any], allowed: set[float]):
    feature = _numeric_feature(c.feature, keys, values, "invalidation feature")
    try:
        num = float(c.threshold.replace(",", ""))
    except ValueError:
        return c.model_copy(update={"feature": feature,
                                    "threshold": _numeric_feature(c.threshold, keys, values, "invalidation threshold")})
    if round(num, 6) not in allowed and round(abs(num), 6) not in allowed:
        raise AgentOutputError(f"invalidation threshold {c.threshold} is not a number in the packet")
    return c.model_copy(update={"feature": feature, "threshold": c.threshold.replace(",", "")})
