"""Enforces 'Python computes, agents interpret' on every agent reply.

A reply is rejected if it fails its schema, cites a feature id or candidate id
that is not in the packet, or contains a number in free text that does not
appear in the packet it was given.
"""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

NUM = re.compile(r"(?<![A-Za-z_])[-+]?\d[\d,]*(?:\.\d+)?")
# Small integers are allowed as ordinary words ("two analysts", "top 3 walls").
FREE_INTEGERS = set(range(0, 11))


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
    return [v for k, v in obj.model_dump().items() if k in ("rationale", "thesis", "invalidation", "working_view", "watch") and isinstance(v, str)]


def validate(raw: str | dict, schema: type[BaseModel], packet: dict,
             candidate_ids: set[str] | None = None) -> BaseModel:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        obj = schema.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise AgentOutputError(f"schema: {exc}") from exc

    keys = set(flatten(packet))
    dumped = obj.model_dump()
    for fid in dumped.get("evidence", []):
        # Accept a nested key cited by its tail, e.g. "BR.PCT_ADVANCING" inside REGIME.TREND_VOTES.
        if fid not in keys and not any(k.endswith("." + fid) for k in keys):
            raise AgentOutputError(f"unknown feature id {fid!r}")
    for ref_field in ("support_strike_ref", "resistance_strike_ref", "strongest_objection_ref"):
        ref = dumped.get(ref_field)
        if ref and not any(k == ref or k.endswith("." + ref) for k in keys) and ref not in (candidate_ids or set()):
            raise AgentOutputError(f"unknown reference {ref!r} in {ref_field}")
    for cid_field in ("candidate_id", "target_candidate_id"):
        cid = dumped.get(cid_field)
        if cid and candidate_ids is not None and cid not in candidate_ids:
            raise AgentOutputError(f"unknown candidate id {cid!r}")

    allowed = packet_numbers(packet)
    for text in _free_text_fields(obj):
        bad = foreign_numbers(text, allowed)
        if bad:
            raise AgentOutputError(f"numbers not present in packet: {bad}")
    return obj
