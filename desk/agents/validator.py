"""Enforces 'Python computes, agents interpret' on every agent reply.

A reply is rejected if it fails its schema, cites a feature id or candidate id
that is not in the packet, or contains a number in free text that does not
appear in the packet it was given. A trade idea (the strategist's) is also
rejected if a leg is anchored to something that is not a price level, its legs
do not have its family's shape, or a condition compares features that are not
on the same scale. A feature id given in short form (its tail, or
under a section's short name: BR.PCT_ADVANCING for BR_SUMMARY.PCT_ADVANCING) is
resolved to its full path rather than rejected.

Degrade, don't reject: given a `dropped` list, validate() keeps an analyst's read and drops
only the faulty optional part (a post, watch, hypothesis, ref or thread update), redacts a
number that is not in the packet from its core text, and says what it did in `dropped`. The
strategist's idea still bounces (it is its product, and the error says how to fix it).
Without the list (the head trader) any fault rejects the reply.
"""
from __future__ import annotations

import bisect
import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

from desk.agents.roles import AGENTS
from desk.agents.schemas import ANALYST_KINDS, Kind, OnFire
from desk.ideas import ANCHORS, PLAN_LEVEL, anchor_value, is_anchor, spec_error

NUM = re.compile(r"(?<![A-Za-z_])[-+]?\d[\d,]*(?:\.\d+)?")
# Clock times (09:30, 14:05) are not market numbers.
CLOCK = re.compile(r"\b\d{1,2}:\d{2}\b")
# Small integers are allowed as ordinary words ("two analysts", "top 3 walls").
FREE_INTEGERS = set(range(0, 11))
# Optional parts of a reply: a fault in one drops that item, not the reply (`dropped` mode).
OPTIONAL_LISTS = ("post", "watches", "hypotheses", "chase", "threads", "kill", "cards", "recs")
# Sections a watch cannot use: they are not in the per-minute snapshot Python checks.
NOT_WATCHABLE = ("HIST_", "DESK", "PLAN_LEVELS", "TOP_CANDIDATE", "CANDIDATES", "IDEAS", "TRADER_STATE", "DAY_CONTEXT", "DESK_PLAN", "MOVE",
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
    """Every number that appears anywhere in the packet (values and inside strings), and the
    digits of its feature names (EMA21_5M, ADX_15M: "the 21 EMA", "15-minute ADX")."""
    nums: set[float] = set()
    text = json.dumps(packet, default=str)
    for m in NUM.findall(text) + re.findall(r"\d+", " ".join(flatten(packet))):
        try:
            nums.add(round(float(m.replace(",", "")), 6))
        except ValueError:
            pass
    return nums


# A number written with this many significant digits or more may be a shortened copy of a packet
# value (23107 for 23107.3, 22809 for 22809.35). 30 Oct: 19 of the 47 numbers redacted or rejected
# were such copies of spot levels. Shorter numbers (55, 1.35) must match exactly: too many packet
# values sit near them for a match to show the number was copied (with 3 digits the risk
# officer's own 53.1 / 39.43 = 1.35 passed against an unrelated 1.34).
SHORTENED_MIN_DIGITS = 4


def _sig_digits(s: str) -> int:
    return len(s.replace(",", "").replace("+", "").replace("-", "").replace(".", "").lstrip("0"))


def _decimals(s: str) -> int:
    return len(s.split(".", 1)[1]) if "." in s else 0


def _shortened_copy(s: str, v: float, values: list[float]) -> bool:
    """True if `v` (as written in `s`) is a packet value cut or rounded to the digits written:
    within one unit of its last digit."""
    if _sig_digits(s) < SHORTENED_MIN_DIGITS:
        return False
    unit = 10.0 ** -_decimals(s)
    for x in {v, abs(v)}:
        i = bisect.bisect_left(values, x - unit + 1e-9)
        if i < len(values) and values[i] < x + unit - 1e-9:
            return True
    return False


def foreign_numbers(text: str, allowed: set[float]) -> list[str]:
    bad = []
    values = None
    for m in NUM.findall(CLOCK.sub(" ", text)):
        s = m.rstrip(",")
        v = float(s.replace(",", ""))
        if v.is_integer() and int(v) in FREE_INTEGERS:
            continue
        if round(v, 6) in allowed or round(abs(v), 6) in allowed:
            continue
        if values is None:
            values = sorted(allowed)
        if not _shortened_copy(s, v, values):
            bad.append(m)
    return bad


def _free_text_fields(obj: BaseModel) -> list[str]:
    d = obj.model_dump()
    texts = [v for k, v in d.items() if k in ("rationale", "thesis", "invalidation", "working_view", "watch",
                                              "brief", "escalate") and isinstance(v, str)]
    texts += d.get("lessons") or []
    if d.get("desk_plan"):
        texts += [d["desk_plan"]["story"], *(i["note"] for i in d["desk_plan"]["items"])]
    texts += [n["say"] for n in (d.get("post") or []) + (d.get("chase") or [])]
    texts += [h["text"] for h in d.get("hypotheses") or []]
    texts += [w["note"] for w in d.get("watches") or [] if isinstance(w, dict)]
    texts += [t["state"] for t in d.get("threads") or []]
    if d.get("idea"):
        texts.append(d["idea"]["why"])
    texts += [c["why"] for c in (d.get("cards") or []) + (d.get("recs") or [])]
    return texts


def resolve(fid: str, keys: set[str]) -> str | None:
    """The full packet path for a feature id, or None. Exact match first; then a section cited
    by a short name (BR.PCT_ADVANCING for BR_SUMMARY.PCT_ADVANCING); then a level skipped within
    the section (OC.CALL_WALL_2 for OC.CALL_WALLS.CALL_WALL_2); then a nested key cited by its
    tail (BR.PCT_ADVANCING inside REGIME.TREND_VOTES). Among several, the shallowest."""
    # A ref copied out of the DESK view keeps its path (DESK.INBOX[2].msgs[0].refs.OC.PCR_OI): cite the feature.
    if ".refs." in fid:
        fid = fid.rsplit(".refs.", 1)[1]
    if fid in keys:
        return fid
    hits = []
    if "." in fid:
        head, rest = fid.split(".", 1)

        def section(k: str) -> bool:
            return k.split(".", 1)[0].startswith(head) or k.split(".", 1)[0].endswith("_" + head)
        # BR.X for BR_SUMMARY.X, OC.X for HIST_OC.X
        hits = [k for k in keys if "." in k and k.split(".", 1)[1] == rest and section(k)]
        # OC.CALL_WALL_2 for OC.CALL_WALLS.CALL_WALL_2: a level skipped, within the same section
        # (run5: a strategist reply rejected for it).
        hits = hits or [k for k in keys if k.endswith("." + rest) and section(k)]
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


def _repair(data: Any, exc: ValidationError, dropped: list[str] | None = None) -> bool:
    """Fix in place what costs a whole read for nothing: an extra key set to null, an extra key inside a post, watch or hypothesis
    (dropped), and a number where a string is due (a threshold copied as 1.32, not "1.32").
    A top-level extra with a value is still an error (it may carry an invented number).
    With `dropped`, any other fault inside an optional list item drops that item, and one
    inside the strategist's idea drops the idea. True only if every error was fixed."""
    fixes, drops = [], {}
    for err in exc.errors():
        *path, last = err["loc"]
        parent = data
        try:
            for k in path:
                parent = parent[k]
        except (KeyError, IndexError, TypeError):
            return False
        loc = err["loc"]
        if err["type"] == "extra_forbidden" and (err["input"] is None or path):
            # Agents copy fields they see on the board (a post's "c"); nothing reads them.
            fixes.append(lambda p=parent, k=last: p.pop(k))
        elif err["type"] == "string_type" and isinstance(err["input"], (int, float)) \
                and not isinstance(err["input"], bool):
            fixes.append(lambda p=parent, k=last: p.__setitem__(k, str(p[k])))
        elif dropped is not None and err["type"] == "too_long" and isinstance(parent[last], list):
            limit = err["ctx"]["max_length"]
            fixes.append(lambda p=parent, k=last, n=limit: p.__setitem__(k, p[k][:n]))
            dropped.append(f"{'.'.join(map(str, loc))}: kept the first {limit}")
        elif dropped is not None and len(loc) >= 2 and loc[0] in OPTIONAL_LISTS and isinstance(loc[1], int):
            drops.setdefault(loc[0], set()).add(loc[1])
        elif dropped is not None and loc[0] in OPTIONAL_LISTS and isinstance(data, dict):
            drops.setdefault(loc[0], set())       # the whole field is malformed
        else:
            return False
    for fix in fixes:
        fix()
    for field, idx in drops.items():
        if idx and isinstance(data.get(field), list):
            data[field] = [x for i, x in enumerate(data[field]) if i not in idx]
            if field == "hypotheses" and not data[field]:
                data[field] = None                # all dropped: the notebook keeps its own
            dropped.append(f"{field} {sorted(idx)}: malformed")
        else:
            data[field] = None if field == "hypotheses" else []
            dropped.append(f"{field}: malformed")
    return bool(fixes or drops)


def validate(raw: str | dict, schema: type[BaseModel], packet: dict,
             candidate_ids: set[str] | None = None, message_ids: set[str] | None = None,
             dropped: list[str] | None = None) -> BaseModel:
    """message_ids: board messages the author was shown (a post may only reply to those).
    dropped: degrade instead of rejecting (see the module doc); what was dropped is appended."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        for _ in range(3):              # a fix can expose the next error
            try:
                obj = schema.model_validate(data)
                break
            except ValidationError as exc:
                if not _repair(data, exc, dropped):
                    raise
        else:
            obj = schema.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise AgentOutputError(f"schema: {exc}") from exc

    lenient = dropped is not None
    values = flatten(packet)
    keys = set(values)
    allowed = packet_numbers(packet)
    dumped = obj.model_dump()
    update: dict[str, Any] = {}

    def keep(items, check, what):
        """Each item through `check`; a failing one is dropped (lenient) or rejects the reply."""
        out = []
        for i, x in enumerate(items):
            try:
                out.append(check(x))
            except AgentOutputError as exc:
                if not lenient:
                    raise
                dropped.append(f"{what} {i}: {exc}")
        return out

    if "evidence" in dumped:
        if lenient:
            update["evidence"] = keep(dumped["evidence"], lambda f: _resolve_all([f], keys, "feature id")[0], "evidence")
            if not update["evidence"]:
                raise AgentOutputError(f"no known feature id in evidence {dumped['evidence']}")
        else:
            update["evidence"] = _resolve_all(dumped["evidence"], keys, "feature id")
    if getattr(obj, "hypotheses", None):
        update["hypotheses"] = keep(obj.hypotheses, lambda h: h.model_copy(
            update={"kill_ref": _resolve_all([h.kill_ref], keys, "feature id")[0]}), "hypothesis") or None
    if getattr(obj, "post", None):
        update["post"] = keep(obj.post, lambda n: _check_note(n, keys, message_ids, allowed, dropped), "post")
    if getattr(obj, "chase", None):
        def chase(n):
            if n.k != Kind.ASK:
                raise AgentOutputError("the lead may only chase with ASK")
            return _check_note(n, keys, message_ids, allowed, dropped)
        update["chase"] = keep(obj.chase, chase, "chase")
    if getattr(obj, "threads", None):
        def thread(t):
            if t.thread not in (message_ids or set()):
                raise AgentOutputError(f"unknown thread {t.thread!r}")
            return t
        update["threads"] = keep(obj.threads, thread, "thread")
    if isinstance(getattr(obj, "watches", None), list) and obj.watches:
        update["watches"] = keep(obj.watches, lambda w: _check_watch(w, keys, values, allowed), "watch")
    if getattr(obj, "inval", None):
        update["inval"] = keep(obj.inval, lambda c: _check_inval(c, keys, values, allowed), "inval")
    if getattr(obj, "idea", None):
        # The strategist's product: a bad idea bounces (the error says what to fix), even here.
        update["idea"] = _check_idea(obj.idea, keys, values, allowed, dropped if lenient else None)
    for ref_field in ("support_strike_ref", "resistance_strike_ref", "strongest_objection_ref"):
        ref = dumped.get(ref_field)
        if ref and resolve(ref, keys) is None and ref not in (candidate_ids or set()):
            if lenient and ref_field != "strongest_objection_ref":
                update[ref_field] = None
                dropped.append(f"{ref_field}: unknown reference {ref!r}")
            else:
                raise AgentOutputError(f"unknown reference {ref!r} in {ref_field}")
    for cid_field in ("candidate_id", "idea_id", "target_candidate_id"):
        cid = dumped.get(cid_field)
        if cid and candidate_ids is not None and cid not in candidate_ids:
            raise AgentOutputError(f"unknown candidate id {cid!r}")

    obj = obj.model_copy(update=update) if update else obj
    if lenient:
        return _redact(obj, allowed, dropped)
    for text in _free_text_fields(obj):
        bad = foreign_numbers(text, allowed)
        if bad:
            raise AgentOutputError(f"numbers not present in packet: {bad}")
    return obj


# Core free text: a number not in the packet is redacted here rather than costing the read.
REDACT_FIELDS = ("rationale", "brief", "escalate")


def _redact(obj: BaseModel, allowed: set[float], dropped: list[str]) -> BaseModel:
    """Posts, chases and hypotheses with a foreign number are dropped (they are optional and a
    redacted question reads wrong); in the core text, the number is replaced by "?"."""
    def scrub(text: str, where: str) -> str:
        bad = foreign_numbers(text, allowed)
        if not bad:
            return text
        dropped.append(f"{where}: redacted numbers not in the packet {bad}")
        clock = CLOCK.findall(text)
        out = NUM.sub(lambda m: m.group(0) if m.group(0) not in bad else "?", CLOCK.sub("\0", text))
        for c in clock:
            out = out.replace("\0", c, 1)
        return out

    update: dict[str, Any] = {}
    for f in REDACT_FIELDS:
        v = getattr(obj, f, None)
        if isinstance(v, str):
            update[f] = scrub(v, f)
    for f in ("post", "chase", "hypotheses"):
        items = getattr(obj, f, None)
        if items:
            text = (lambda x: x.text) if f == "hypotheses" else (lambda x: x.say)
            ok = [x for x in items if not foreign_numbers(text(x), allowed)]
            if len(ok) < len(items):
                dropped.append(f"{f}: {len(items) - len(ok)} with numbers not in the packet")
                update[f] = ok or (None if f == "hypotheses" else [])
    if getattr(obj, "watches", None):
        update["watches"] = [w.model_copy(update={"note": scrub(w.note, "watch note")}) for w in obj.watches]
    if getattr(obj, "desk_plan", None):
        plan = obj.desk_plan
        update["desk_plan"] = plan.model_copy(update={
            "story": scrub(plan.story, "desk_plan story"),
            "items": [i.model_copy(update={"note": scrub(i.note, f"desk_plan {i.id}")}) for i in plan.items]})
    if getattr(obj, "lessons", None):
        update["lessons"] = [scrub(x, "lesson") for x in obj.lessons]
    if getattr(obj, "threads", None):
        update["threads"] = [t.model_copy(update={"state": scrub(t.state, "thread state")}) for t in obj.threads]
    if getattr(obj, "idea", None):
        update["idea"] = obj.idea.model_copy(update={"why": scrub(obj.idea.why, "idea why")})
    if getattr(obj, "cards", None):
        update["cards"] = [c.model_copy(update={"why": scrub(c.why, f"card {c.idea} why")}) for c in obj.cards]
    if getattr(obj, "recs", None):
        update["recs"] = [r.model_copy(update={"why": scrub(r.why, f"rec {r.position} why")}) for r in obj.recs]
    return obj.model_copy(update=update)


def _check_note(n, keys: set[str], message_ids: set[str] | None, allowed: set[float] | None = None,
                dropped: list[str] | None = None):
    """A post. With `dropped`, the parts that cannot stand are dropped rather than the post: an
    unknown recipient on a post to the desk (python publishes, it is not addressed), an unknown
    `re` on an OBS or ASK, and unknown refs."""
    if n.k not in ANALYST_KINDS:
        raise AgentOutputError(f"post kind {n.k.value} is not allowed for an analyst")
    fix: dict[str, Any] = {}
    if n.to is not None and n.to not in AGENTS:
        if dropped is None or n.k == Kind.ASK:
            raise AgentOutputError(f"unknown recipient {n.to!r}")
        fix["to"] = None
        dropped.append(f"post to {n.to!r}: sent to the desk instead")
    if n.k in (Kind.SUPPORT, Kind.CHALLENGE, Kind.ANSWER) and not n.re:
        raise AgentOutputError(f"{n.k.value} needs re (the message it answers)")
    if n.k == Kind.ASK and not n.to:
        raise AgentOutputError("ASK needs to (the agent asked)")
    if n.re and n.re not in (message_ids or set()):
        if dropped is None or n.k not in (Kind.OBS, Kind.ASK, Kind.CLAIM):
            raise AgentOutputError(f"unknown message id {n.re!r}")
        fix["re"] = None
        dropped.append(f"post re {n.re!r}: not a message it was shown; posted without re")
    refs = []
    for r in n.refs:
        full = resolve(r, keys)
        if full is None:
            if dropped is None:
                raise AgentOutputError(f"unknown ref {r!r}")
            dropped.append(f"post ref {r!r}: unknown")
        else:
            refs.append(full)
    return n.model_copy(update={**fix, "refs": refs})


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


def _check_idea(idea, keys: set[str], values: dict[str, Any], allowed: set[float], dropped: list[str] | None = None):
    """With `dropped` (lenient), a faulty condition is dropped rather than bouncing the idea, as
    long as its part keeps one: a trigger left empty would arm at once and an idea needs an
    invalidation. run6 09:23: one invalidation comparing PX.FUT_OI_CHG_PCT with
    PX.FUT_PRICE_CHG_PCT cost a whole second strategist call."""
    legs = [l.model_copy(update={"at": _anchor(l.at, keys, values)}) for l in idea.legs]
    update = {"legs": legs, "refs": _resolve_all(idea.refs, keys, "ref")}
    for part in ("trigger", "invalidation", "target"):
        conds, kept, errs = getattr(idea, part), [], []
        for c in conds:
            try:
                kept.append(_check_condition(c, keys, values, allowed, part))
            except AgentOutputError as exc:
                errs.append(exc)
        if errs and (dropped is None or (part != "target" and not kept)):
            raise errs[0]
        if errs:
            dropped.extend(f"idea {part}: {e}" for e in errs)
        update[part] = kept
    checked = idea.model_copy(update=update)
    err = spec_error(checked.model_dump(mode="json"))
    if err:
        raise AgentOutputError(f"idea: {err}")
    return checked
