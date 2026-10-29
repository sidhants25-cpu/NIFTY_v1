"""Enforces 'Python computes, agents interpret' on every agent reply.

A reply is rejected if it fails its schema, cites a feature id or candidate id
that is not in the packet, or contains a number in free text that does not
appear in the packet it was given. A trade idea (the strategist's) is also
rejected if a leg is anchored to something that is not a price level, its legs
do not have its family's shape, or a condition compares features that are not
on the same scale. A feature id given in short form (its tail, or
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
from desk.ideas import ANCHORS, PLAN_LEVEL, anchor_value, is_anchor, spec_error

NUM = re.compile(r"(?<![A-Za-z_])[-+]?\d[\d,]*(?:\.\d+)?")
# Small integers are allowed as ordinary words ("two analysts", "top 3 walls").
FREE_INTEGERS = set(range(0, 11))
# Sections a watch cannot use: they are not in the per-minute snapshot Python checks.
NOT_WATCHABLE = ("HIST_", "DESK", "PLAN_LEVELS", "TOP_CANDIDATE", "CANDIDATES", "IDEAS", "TRADER_STATE", "DAY_PLAN",
                 "VIEW", "HEAD_TRADER")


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
    texts = [v for k, v in d.items() if k in ("rationale", "thesis", "invalidation", "working_view", "watch",
                                              "desk_so_far", "brief", "escalate") and isinstance(v, str)]
    texts += [n["say"] for n in (d.get("post") or []) + (d.get("chase") or [])]
    texts += [h["text"] for h in d.get("hypotheses") or []]
    texts += [w["note"] for w in d.get("watches") or [] if isinstance(w, dict)]
    texts += [t["state"] for t in d.get("threads") or []]
    if d.get("idea"):
        texts.append(d["idea"]["why"])
    return texts


def resolve(fid: str, keys: set[str]) -> str | None:
    """The full packet path for a feature id, or None. Exact match first; then a section cited
    by a short name (BR.PCT_ADVANCING for BR_SUMMARY.PCT_ADVANCING); then a nested key cited by
    its tail (BR.PCT_ADVANCING inside REGIME.TREND_VOTES). Among several, the shallowest."""
    # A ref copied out of the DESK view keeps its path (DESK.INBOX[2].msgs[0].refs.OC.PCR_OI): cite the feature.
    if ".refs." in fid:
        fid = fid.rsplit(".refs.", 1)[1]
    if fid in keys:
        return fid
    hits = []
    if "." in fid:
        head, rest = fid.split(".", 1)
        # BR.X for BR_SUMMARY.X, OC.X for HIST_OC.X
        hits = [k for k in keys if "." in k and k.split(".", 1)[1] == rest
                and (k.split(".", 1)[0].startswith(head) or k.split(".", 1)[0].endswith("_" + head))]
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


def _trim(text: str, limit: int) -> str:
    """Cut to `limit` characters at the last sentence end, else the last space."""
    cut = text[:limit]
    end = cut.rfind(". ")
    if end >= limit // 2:
        return cut[:end + 1]
    return cut[:cut.rfind(" ")] if " " in cut else cut


def _repair(data: Any, exc: ValidationError) -> bool:
    """Fix in place what costs a whole read for nothing: an over-long string (trimmed at a
    sentence end), an extra key set to null, and an extra key inside a post, watch or
    hypothesis (dropped). A top-level extra with a value is still an error (it may carry an
    invented number). True only if every error was one of those."""
    fixes = []
    for err in exc.errors():
        *path, last = err["loc"]
        parent = data
        try:
            for k in path:
                parent = parent[k]
        except (KeyError, IndexError, TypeError):
            return False
        if err["type"] == "string_too_long" and isinstance(parent[last], str):
            limit = err["ctx"]["max_length"]
            fixes.append(lambda p=parent, k=last, n=limit: p.__setitem__(k, _trim(p[k], n)))
        elif err["type"] == "extra_forbidden" and (err["input"] is None or path):
            # Agents copy fields they see on the board (a post's "c"); nothing reads them.
            fixes.append(lambda p=parent, k=last: p.pop(k))
        else:
            return False
    for fix in fixes:
        fix()
    return bool(fixes)


def validate(raw: str | dict, schema: type[BaseModel], packet: dict,
             candidate_ids: set[str] | None = None, message_ids: set[str] | None = None) -> BaseModel:
    """message_ids: board messages the author was shown (a post may only reply to those)."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        try:
            obj = schema.model_validate(data)
        except ValidationError as exc:
            if not _repair(data, exc):
                raise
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
        update["watches"] = [_check_watch(w, keys, values, packet_numbers(packet)) for w in obj.watches]
    if getattr(obj, "inval", None):
        update["inval"] = [_check_inval(c, keys, values, packet_numbers(packet)) for c in obj.inval]
    if getattr(obj, "idea", None):
        update["idea"] = _check_idea(obj.idea, keys, values, packet_numbers(packet))
    for ref_field in ("support_strike_ref", "resistance_strike_ref", "strongest_objection_ref"):
        ref = dumped.get(ref_field)
        if ref and resolve(ref, keys) is None and ref not in (candidate_ids or set()):
            raise AgentOutputError(f"unknown reference {ref!r} in {ref_field}")
    for cid_field in ("candidate_id", "idea_id", "target_candidate_id"):
        cid = dumped.get(cid_field)
        if cid and candidate_ids is not None and cid not in candidate_ids:
            raise AgentOutputError(f"unknown candidate id {cid!r}")

    allowed = packet_numbers(packet)
    for text in _free_text_fields(obj):
        bad = foreign_numbers(text, allowed)
        if bad:
            raise AgentOutputError(f"numbers not present in packet: {bad}")
    return obj.model_copy(update=update) if update else obj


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


def _check_watch(w, keys: set[str], values: dict[str, Any], allowed: set[float]):
    """The threshold is a number copied from the packet, or a feature on the same scale as the
    watched one: first live runs produced OC.MAX_PAIN_DIST_PCT > OC.SKEW_25D and OC.PCR_OI
    moves_by OC.MAX_PAIN_DIST_PCT, which can fire but mean nothing."""
    if w.on_fire == OnFire.ASK and w.ask not in AGENTS:
        raise AgentOutputError(f"watch on_fire ASK needs a known agent in ask, got {w.ask!r}")
    feature = _numeric_feature(w.feature, keys, values, "watch feature")
    try:
        num = float(w.threshold_ref.replace(",", ""))
    except ValueError:
        num = None
    if num is not None:
        if round(num, 6) not in allowed and round(abs(num), 6) not in allowed:
            raise AgentOutputError(f"watch threshold {w.threshold_ref} is not a number in the packet")
        return w.model_copy(update={"feature": feature, "threshold_ref": w.threshold_ref.replace(",", "")})
    if w.op.value == "moves_by":
        raise AgentOutputError("moves_by needs a number from the packet as the size of the move, not a feature id")
    thr = _numeric_feature(w.threshold_ref, keys, values, "watch threshold")
    a, b = values.get(resolve(w.feature, keys)), values.get(resolve(w.threshold_ref, keys))
    if a and b and not (1 / 3 <= abs(a / b) <= 3):
        raise AgentOutputError(f"watch compares {feature} with {thr}, which are not on the same scale; "
                               f"use a number from the packet as the threshold")
    return w.model_copy(update={"feature": feature, "threshold_ref": thr})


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


def _check_condition(c, keys: set[str], values: dict[str, Any], allowed: set[float], what: str):
    """An idea's condition: a numeric feature against a number copied from the packet, or against a
    feature on the same scale (the watches' rule: a % against a ratio fires but means nothing)."""
    c = _check_inval(c, keys, values, allowed)
    try:
        float(c.threshold)
        return c
    except ValueError:
        pass
    a, b = values.get(resolve(c.feature, keys)), values.get(resolve(c.threshold, keys))
    if a and b and not (1 / 3 <= abs(a / b) <= 3):
        raise AgentOutputError(f"{what} compares {c.feature} with {c.threshold}, which are not on the same scale; "
                               f"use a number from the packet as the threshold")
    return c


def _anchor(fid: str, keys: set[str], values: dict[str, Any]) -> str:
    """The full id of a leg's anchor, which must be a price level (desk.ideas.ANCHORS)."""
    m = PLAN_LEVEL.match(fid)
    if m:
        if anchor_value(fid, {k: values[k] for k in ("PLAN_LEVELS.LEVELS",) if k in values}) is None:
            raise AgentOutputError(f"anchor {fid}: no such plan level in PLAN_LEVELS.LEVELS")
        return fid
    full = resolve(fid, {k for k in keys if is_anchor(k)})
    if full is None or not isinstance(values.get(full), (int, float)) or isinstance(values.get(full), bool):
        raise AgentOutputError(f"anchor {fid} is not a price level; use one of {', '.join(ANCHORS)}, "
                               f"OC.CALL_WALLS.*, OC.PUT_WALLS.* or PLAN_LEVELS.LEVELS[i]")
    return full


def _check_idea(idea, keys: set[str], values: dict[str, Any], allowed: set[float]):
    legs = [l.model_copy(update={"at": _anchor(l.at, keys, values)}) for l in idea.legs]
    update = {"legs": legs, "refs": _resolve_all(idea.refs, keys, "ref")}
    for part in ("trigger", "invalidation", "target"):
        update[part] = [_check_condition(c, keys, values, allowed, part) for c in getattr(idea, part)]
    checked = idea.model_copy(update=update)
    err = spec_error(checked.model_dump(mode="json"))
    if err:
        raise AgentOutputError(f"idea: {err}")
    return checked
