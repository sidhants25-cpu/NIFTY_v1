"""The head trader's context across the day: the morning plan and its own notes.

Python carries this, not the model, so it survives context compaction, a stateless
backend (`claude -p`) and a desk restart:

  DAY_PLAN      the morning plan (data/briefs/<date>.plan.json) with each scenario's live
                status, evaluated by Python against the round's features every round
  TRADER_STATE  the trader's latest working view, its last few round notes, and the
                entry thesis/invalidation of every open position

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
# A scenario changes state only after its conditions have read the same way for this many
# minutes in a row: with spot sitting on a trigger it flipped every minute and each flip
# woke the desk and asked the head trader.
CONFIRM_MIN = 3


def load_plan(briefs_dir: str | Path, day: date) -> dict | None:
    path = Path(briefs_dir) / f"{day:%Y-%m-%d}.plan.json"
    if not path.exists():
        return None
    plan = json.loads(path.read_text(encoding="utf-8"))
    return plan if plan.get("for") == day.isoformat() else None


def _holds(cond: list, values: dict) -> bool | None:
    feature, op, threshold = cond
    v = values.get(feature)
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return None
    return v < threshold if op == "<" else v > threshold


class DayContext:
    def __init__(self, path: str | Path, day: date, plan: dict | None, confirm_min: int = CONFIRM_MIN):
        self.path, self.day, self.plan, self.confirm_min = Path(path), day, plan, confirm_min
        self.state: dict[str, Any] = {"date": day.isoformat(), "view": None, "notes": [], "pos": {}, "sc": {}}
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if saved.get("date") == day.isoformat():
                self.state = saved

    @property
    def scenario_ids(self) -> set[str]:
        return {s["id"] for s in (self.plan or {}).get("sc", [])}

    # --- per round ---------------------------------------------------------------

    def update_scenarios(self, market: dict, now: datetime, values: dict | None = None) -> None:
        """Mark each plan scenario ACTIVE (all conditions hold), ARMED (never held yet) or OFF
        (held earlier today, not now); a change counts once it has read the same way for
        `confirm_min` minutes in a row. Unknown feature values leave a scenario ARMED.
        `values`: the market already flattened (Built.flat), if the caller has it."""
        if not self.plan:
            return
        values = values if values is not None else flatten(market)
        t = now.strftime("%H:%M")
        for s in self.plan["sc"]:
            checks = [_holds(c, values) for c in s["if"]]
            rec = self.state["sc"].setdefault(s["id"], {"first": None, "last": None, "now": False})
            raw = bool(checks) and all(c is True for c in checks)
            if raw == rec["now"]:
                rec["pend"] = 0
            else:
                rec["pend"] = rec.get("pend", 0) + 1
                if rec["pend"] >= self.confirm_min:
                    rec["now"], rec["pend"] = raw, 0
            if rec["now"]:
                rec["first"] = rec["first"] or t
                rec["last"] = t

    def scenario_status(self) -> dict[str, str]:
        """{scenario id: ACTIVE | ARMED | OFF} as of the last update."""
        out = {}
        for s in (self.plan or {}).get("sc", []):
            rec = self.state["sc"].get(s["id"], {})
            out[s["id"]] = "ACTIVE" if rec.get("now") else "OFF" if rec.get("first") else "ARMED"
        return out

    def fits(self, strategy: str) -> str | None:
        """FITS <id> when an ACTIVE scenario favours the strategy, AVOID <id> when one avoids it."""
        status = self.scenario_status()
        for s in (self.plan or {}).get("sc", []):
            if status[s["id"]] == "ACTIVE" and strategy in s.get("avoid", []):
                return f"AVOID {s['id']}"
        for s in (self.plan or {}).get("sc", []):
            if status[s["id"]] == "ACTIVE" and strategy in s.get("fav", []):
                return f"FITS {s['id']}"
        return None

    def round_context(self, open_ids: set[str]) -> dict:
        """Sections added to the head trader's packet."""
        out: dict[str, Any] = {}
        if self.plan:
            sc = []
            for s in self.plan["sc"]:
                rec = self.state["sc"].get(s["id"], {})
                st = "ACTIVE" if rec.get("now") else "OFF" if rec.get("first") else "ARMED"
                sc.append({**s, "st": st, **({"since": rec["first"]} if rec.get("first") else {})})
            out["DAY_PLAN"] = {**self.plan, "sc": sc}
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
        return {"LEVELS": [[k, v] for k, v, _ in self.plan["lv"]]}

    def record(self, decision: dict, now: datetime, entered: str | None = None, idea: dict | None = None) -> None:
        """Store the round's decision notes; on an executed entry keep its thesis for later rounds
        (and the idea it came from: its case and invalidation)."""
        t = now.strftime("%H:%M")
        sc = decision.get("scenario_id")
        if sc and sc not in self.scenario_ids:
            log.info("trader cited unknown scenario %r; dropped", sc)
            sc = None
        note = {"t": t, "act": decision["action"], "idea": decision.get("idea_id"), "cand": decision.get("candidate_id"),
                "sc": sc, "view": decision.get("working_view"), "watch": decision.get("watch")}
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

    def close_day(self, closed: list[dict], ideas: list[str] | None = None) -> None:
        """End-of-session summary (Python only), read by the next morning's brief. `ideas`: the
        day's trade ideas and shadow book in a few lines (desk.runner.Desk.ideas_day)."""
        self.state["eod"] = {
            "trades": closed,
            "net_pnl": round(sum(c.get("net_pnl", 0.0) for c in closed), 2),
            "scenarios_fired": {k: v["first"] for k, v in self.state["sc"].items() if v.get("first")},
            "last_view": self.state["view"],
            **({"ideas": ideas} if ideas else {}),
        }
        self.save()

    def trader_notes(self) -> dict:
        """The head trader's latest view and what it said to watch, for the strategist."""
        watch = next((n["watch"] for n in reversed(self.state["notes"]) if n.get("watch")), None)
        return {"view": (self.state["view"] or {}).get("text"), "watch": watch}

    def save(self) -> None:
        atomic_write(self.path, json.dumps(self.state, separators=(",", ":"), default=str))


def yesterday_summary(state_dir: str | Path, before: date) -> dict | None:
    """The latest trader state before `before`, trimmed for the morning brief."""
    files = sorted(p for p in Path(state_dir).glob("*.json") if p.stem < before.isoformat())
    if not files:
        return None
    s = json.loads(files[-1].read_text(encoding="utf-8"))
    return {"DATE": s.get("date"), "LAST_VIEW": (s.get("view") or {}).get("text"),
            "EOD": s.get("eod"), "NOTES": s.get("notes", [])[-RECENT_NOTES:]}
