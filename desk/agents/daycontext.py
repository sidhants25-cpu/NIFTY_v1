"""The desk's context across the day and from one day to the next.

Python carries this, not the model, so it survives context compaction, a stateless
backend (`claude -p`) and a desk restart:

  DAY_CONTEXT   the morning context (data/briefs/<date>.plan.json): guidance, not rules. Python
                adds where spot is against each of its levels (and when it crossed them) and
                each live feature's range so far today. Nothing in it gates a trade.
  TRADER_STATE  the head trader's latest working view, its last few round notes, and the
                entry thesis/invalidation of every open position
  DESK_LOG      written at the close (`close_day`): the day's facts, trades, ideas and how they
                would have done, each agent's calls, the lead's working plan and lessons. The next
                mornings' briefs read the last HISTORY_DAYS of them (`desk_history`) as context.

Stored in data/desk/trader_state/<date>.json, rewritten atomically after every round.
Short keys throughout: every round re-sends this to the model.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any

from desk.agents.validator import flatten
from desk.files import atomic_write

log = logging.getLogger(__name__)

RECENT_NOTES = 4
# Spot must read on the new side of a level for this many minutes in a row before it counts as
# crossed: with spot sitting on a level it flipped every minute and each flip woke the desk.
CONFIRM_MIN = 3
HISTORY_DAYS = 3
# What the specialists get of DAY_CONTEXT (plus the recent days' lessons): context, not the lean.
BRIEF_KEYS = ("for", "asof", "recap", "pos", "flows", "lv", "scale", "today", "cav")
# Live features whose range so far today goes with the context (scale: the plan's LIVE_SCALE).
TODAY = ("PX.SPOT", "PX.FUT_PRICE_CHG_PCT", "PX.FUT_OI_CHG_PCT", "PX.ADX_15M", "OC.PCR_OI", "OC.ATM_IV",
         "VOL.VIX", "VOL.VIX_CHG_PCT", "BR_SUMMARY.PCT_ADVANCING", "BR_SUMMARY.PCT_ABOVE_VWAP")


def load_plan(briefs_dir: str | Path, day: date) -> dict | None:
    path = Path(briefs_dir) / f"{day:%Y-%m-%d}.plan.json"
    if not path.exists():
        return None
    plan = json.loads(path.read_text(encoding="utf-8"))
    return plan if plan.get("for") == day.isoformat() else None


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _fmt(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def level_id(value: float) -> str:
    return f"LV.{_fmt(value)}"


class DayContext:
    def __init__(self, path: str | Path, day: date, plan: dict | None, confirm_min: int = CONFIRM_MIN):
        self.path, self.day, self.plan, self.confirm_min = Path(path), day, plan, confirm_min
        self.state: dict[str, Any] = {"date": day.isoformat(), "view": None, "notes": [], "pos": {}, "lv": {},
                                      "today": {}}
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if saved.get("date") == day.isoformat():
                self.state = {**self.state, **saved}

    # --- per minute ----------------------------------------------------------------

    def update(self, market: dict, now: datetime, values: dict | None = None) -> list[str]:
        """Each live feature's open, low and high so far today, and spot against each level of the
        context; a side change counts once it has read the same way for `confirm_min` minutes in a
        row. Returns the crosses confirmed this minute ("spot crossed above 22800 (R call wall)").
        `values`: the market already flattened (Built.flat), if the caller has it."""
        values = values if values is not None else flatten(market)
        for f in TODAY:
            v = values.get(f)
            if _num(v):
                o, lo, hi = self.state["today"].get(f) or (v, v, v)
                self.state["today"][f] = [o, min(lo, v), max(hi, v)]
        spot = values.get("PX.SPOT")
        crossed = []
        if not self.plan or not _num(spot):
            return crossed
        t = now.strftime("%H:%M")
        for kind, value, note, *_ in self.plan.get("lv", []):
            side = "ABOVE" if spot > value else "BELOW"
            rec = self.state["lv"].setdefault(level_id(value), {"side": side, "pend": 0, "x": []})
            if side == rec["side"]:
                rec["pend"] = 0
                continue
            rec["pend"] += 1
            if rec["pend"] >= self.confirm_min:
                rec.update(side=side, pend=0)
                rec["x"] = (rec["x"] + [[t, side]])[-4:]
                crossed.append(f"spot crossed {side.lower()} {_fmt(value)} ({kind} {note})")
        return crossed

    def level_status(self) -> dict[str, str]:
        """{LV.<value>: ABOVE | BELOW}: where spot is against each level, as confirmed."""
        return {k: v["side"] for k, v in self.state["lv"].items()}

    # --- what the agents read ----------------------------------------------------------

    def context(self, brief: bool = False) -> dict | None:
        """DAY_CONTEXT: the morning context with each level's side now (and its crosses today) and
        each live feature's [open, low, high] so far today. `brief`: for the specialists, without
        the lean, thesis and things to watch, so their reads stay their own."""
        if not self.plan:
            return None
        lv = []
        for row in self.plan.get("lv", []):
            rec = self.state["lv"].get(level_id(row[1]), {})
            lv.append([*row, rec.get("side"), *([rec["x"]] if rec.get("x") else [])])
        today = {f: [round(x, 2) for x in v] for f, v in self.state["today"].items()}
        out = {**self.plan, "lv": lv, **({"today": today} if today else {})}
        if brief:
            out = {k: v for k, v in out.items() if k in BRIEF_KEYS}
            lessons = [[d.get("date"), d["lessons"]] for d in self.plan.get("recent") or [] if d.get("lessons")]
            if lessons:
                out["lessons"] = lessons
        return out

    def describe(self, fid: str) -> str:
        """A level (LV.<value>) as the agents read it: "22800 (R call wall)"."""
        for kind, value, note, *_ in (self.plan or {}).get("lv", []):
            if level_id(value) == fid:
                return f"{_fmt(value)} ({kind} {note})"
        return fid

    def round_context(self, open_ids: set[str]) -> dict:
        """Sections added to the head trader's packet."""
        out: dict[str, Any] = {}
        ctx = self.context()
        if ctx:
            out["DAY_CONTEXT"] = ctx
        out["TRADER_STATE"] = {
            "view": self.state["view"],
            "recent": self.state["notes"][-RECENT_NOTES:],
            "pos": {k: v for k, v in self.state["pos"].items() if k in open_ids},
        }
        return out

    def plan_levels(self) -> dict | None:
        """The plan's levels for the analysts: values only, no lean, so their reads stay independent."""
        if not self.plan:
            return None
        return {"LEVELS": [[k, v] for k, v, *_ in self.plan["lv"]]}

    def record(self, decision: dict, now: datetime, entered: str | None = None, idea: dict | None = None) -> None:
        """Store the round's decision notes; on an executed entry keep its thesis for later rounds
        (and the idea it came from: its case and invalidation)."""
        t = now.strftime("%H:%M")
        note = {"t": t, "act": decision["action"], "idea": decision.get("idea_id"), "cand": decision.get("candidate_id"),
                "plan": decision.get("plan_item"), "view": decision.get("working_view"), "watch": decision.get("watch")}
        self.state["notes"].append({k: v for k, v in note.items() if v is not None})
        if decision.get("working_view"):
            self.state["view"] = {"t": t, "text": decision["working_view"]}
        if entered:
            pos = {"t": t, "thesis": decision.get("thesis"), "inval": decision.get("invalidation")}
            if idea:
                pos.update({"idea": decision.get("idea_id"), "why": idea.get("why"),
                            "idea_inval": [[c["feature"], c["op"], c["threshold"]] for c in idea.get("invalidation", [])],
                            "idea_target": [[c["feature"], c["op"], c["threshold"]] for c in idea.get("target", [])]})
            self.state["pos"][entered] = pos
        self.save()

    def close_day(self, closed: list[dict], ideas: list[str] | None = None, calls: dict | None = None,
                  plan: dict | None = None, lessons: list[str] | None = None) -> None:
        """The DESK_LOG, read by the next mornings' briefs: the day's facts (Python), trades, ideas
        and the shadow book (desk.runner.Desk.ideas_day), each agent's calls with spot at the time
        (desk.agents.mesh.Mesh.calls), the lead's last working plan and its lessons. Lessons are
        context for later days, not rules."""
        today = self.state["today"]
        self.state["eod"] = {
            "day": {f: today[f] for f in ("PX.SPOT", "VOL.VIX", "PX.FUT_OI_CHG_PCT", "BR_SUMMARY.PCT_ADVANCING")
                    if f in today},
            "crossed": {k: v["x"] for k, v in self.state["lv"].items() if v.get("x")},
            "trades": closed,
            "net_pnl": round(sum(c.get("net_pnl", 0.0) for c in closed), 2),
            "last_view": self.state["view"],
            **({"ideas": ideas} if ideas else {}),
            **({"calls": calls} if calls else {}),
            **({"plan": plan} if plan else {}),
            **({"lessons": lessons} if lessons else {}),
        }
        self.save()

    def trader_notes(self) -> dict:
        """The head trader's latest view and what it said to watch, for the strategist."""
        watch = next((n["watch"] for n in reversed(self.state["notes"]) if n.get("watch")), None)
        return {"view": (self.state["view"] or {}).get("text"), "watch": watch}

    def save(self) -> None:
        atomic_write(self.path, json.dumps(self.state, separators=(",", ":"), default=str))


def desk_history(state_dir: str | Path, before: date, days: int = HISTORY_DAYS) -> list[dict] | None:
    """The DESK_LOG of the last `days` sessions before `before` that have one, oldest first, for
    the morning brief: context from earlier days, not rules."""
    files = sorted(p for p in Path(state_dir).glob("*.json") if p.stem < before.isoformat())
    out = []
    for p in reversed(files):
        s = json.loads(p.read_text(encoding="utf-8"))
        if s.get("eod"):
            out.append({"date": s.get("date"), **s["eod"]})
        if len(out) == days:
            break
    return list(reversed(out)) or None
