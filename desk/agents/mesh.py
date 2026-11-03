"""What each agent is shown from the desk board, and what the desk keeps from its reply.

lens()    the DESK section added to an agent's packet on every call:
            WAKE               why it was called (its heartbeat, a watch, a question, a change)
            MANDATE            the head trader's standing instruction to it, if any
            NOTEBOOK           its own stance, conviction, last review (whole), hypotheses and review time
            SINCE_LAST_REVIEW  features in its sections that changed since that review, [then, now,
                               change] (change only when both are numbers)
            TAPE               every other seat's latest read: [stance, conviction, time, msg id, whole review]
            DESK_PLAN          the lead's working plan: the day so far and what the desk watches
            MY_RECORD          the agent's own calls today, each with spot (and VIX for vol) then
                               and now, so it can judge its record itself
            INBOX              what its wake names, in full, then the open threads it is in, unread
                               messages to it first (desk.board.Board.inbox); each ref printed as
                               [value then, value now, change]
          A section the prompts point to that is empty (NOTEBOOK, TAPE, DESK_PLAN, INBOX) says so
          in words (EMPTY) rather than being left out.
record_*  after the call: the review becomes a CLAIM on the board and updates the notebook;
          the agent's own posts (ASK, CHALLENGE, ...) go on the board; rejects are logged.

Everything the lens shows is Python's (values from snapshots, text the validator passed),
and it is part of the packet, so an agent may copy its numbers like any other.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Iterable

from desk.agents.roles import STANCE
from desk.agents.validator import flatten
from desk.board import Board, ThreadLimit
from desk.history import SnapshotLog

log = logging.getLogger(__name__)

CHANGES_KEPT = 20
SKIP_IN_CHANGES = ("HIST_", "DATA", "DESK", "MENU")
MSG_ID = re.compile(r"^m\d+$")
WAKE_ID = re.compile(r"\bm\d+\b")
RECORD_KEPT = 8
# What MY_RECORD shows with each call: spot for everyone, VIX too for the vol seat.
RECORD_FEATURES = {"vol": ("PX.SPOT", "VOL.VIX"), None: ("PX.SPOT",)}
# What the lens says when a section the prompts point to is empty. A missing section reads as
# "look harder" and a model then supplies the other side itself (TradingAgents #1176).
EMPTY = {"NOTEBOOK": "none: this is your first review today",
         "TAPE": "none: no other seat has a view yet today",
         "DESK_PLAN": "none yet: the lead has not written one",
         "INBOX": "none: no new messages for you"}


def _scalar(v: Any) -> Any:
    """A ref's value as shown to readers; a small group of numbers (OC.CALL_WALLS) is kept whole."""
    if isinstance(v, dict) and len(v) <= 5 and all(isinstance(x, (int, float, str, bool)) for x in v.values()):
        return {k: _round(x) for k, x in v.items()}
    return v if isinstance(v, (int, float, str, bool)) or v is None else None


def _round(v: Any) -> Any:
    return round(v, 2) if isinstance(v, float) else v


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def then_now(then: Any, now: Any) -> list:
    """[then, now], and the change (now - then) when both are numbers: agents compared the two
    and typed the difference themselves (30 Oct: "PUT_WALL_1 lost 626340 OI", "RELIANCE subtracts
    9.83"), a number no packet held, so it was redacted. Python gives it to copy instead."""
    then, now = _round(then), _round(now)
    if _is_num(then) and _is_num(now):
        return [then, now, _round(now - then)]
    return [then, now]


def wake_ids(wake: str | list[str]) -> set[str]:
    """The board messages an agent's wake reasons name, e.g. "OBJECTION m37 from devil ..."."""
    return set(WAKE_ID.findall(wake if isinstance(wake, str) else " ".join(wake)))


class Mesh:
    def __init__(self, board: Board, snapshots: SnapshotLog | None = None):
        self.board, self.snapshots = board, snapshots

    def snap(self) -> str | None:
        """Id of the latest per-minute snapshot, which the round's packet reflects."""
        return self.snapshots.latest["id"] if self.snapshots and self.snapshots.latest else None

    # --- what an agent sees ----------------------------------------------------------

    def lens(self, role: str, market: dict, sections: list[str], wake: str | list[str] = "HEARTBEAT",
             values: dict | None = None, read: Iterable[str] = (), wanted: Iterable[str] = (),
             closed: Iterable[str] = ()) -> dict:
        """`values`: the market already flattened (Built.flat), if the caller has it. `read`: the
        board messages this agent has already been shown. `wanted`: messages it must see besides
        those its wake names (an agent is never asked about a message it cannot read). `closed`:
        threads of ended ideas, kept out of its inbox."""
        nb = self.board.notebook(role)
        now_values = values if values is not None else flatten(market)
        out: dict[str, Any] = {"WAKE": wake}
        if nb.get("mandate"):
            out["MANDATE"] = nb["mandate"]
        if nb.get("stance"):
            # Its own last review whole, so it can build on its reasoning instead of starting again.
            out["NOTEBOOK"] = {k: nb[k] for k in ("stance", "c", "t", "view", "hyp") if nb.get(k)}
            changes = self._changes(nb.get("review"), sections)
            if changes:
                out["SINCE_LAST_REVIEW"] = changes
        else:
            out["NOTEBOOK"] = EMPTY["NOTEBOOK"]
        tape = {a: [n.get("stance"), n.get("c"), n.get("t"), n.get("msg"), n.get("view")]
                for a, n in sorted(self.board.notebooks().items()) if a != role and a in STANCE}
        out["TAPE"] = tape or EMPTY["TAPE"]
        failures = {a: n["failure"] for a, n in self.board.notebooks().items()
                    if a != role and a in STANCE and n.get("failure")}
        if failures:
            out["FAILURES"] = failures
        record = self.record(role, nb)
        if record:
            out["MY_RECORD"] = record
        # What Python dropped from its last reply (or its ideas, watches, posts) and since,
        # so a slip that cost no second call is still told to it once.
        dropped = [[r["t"][11:16], r["error"]] for r in self.board.rejects(role, nb.get("at"))][-3:]
        if dropped:
            out["DROPPED"] = dropped
        out["DESK_PLAN"] = self.board.desk_plan() or EMPTY["DESK_PLAN"]
        inbox = []
        for th in self.board.inbox(role, read=read, wanted=wake_ids(wake) | set(wanted), closed=closed):
            for m in th.get("msgs", []):
                m["t"] = m["t"][11:16]
                refs = {}
                for f, v in m["refs"].items():
                    then, now = _round(v), _round(_scalar(now_values.get(f)))
                    if then is not None or now is not None:
                        refs[f] = then if then == now else then_now(then, now)
                m["refs"] = refs
                for k in ("snap", "thread"):
                    m.pop(k, None)
                for k in [k for k, v in m.items() if v in (None, {}, [])]:
                    m.pop(k)
            inbox.append(th)
        out["INBOX"] = inbox or EMPTY["INBOX"]
        return out

    def _changes(self, since: str | None, sections: list[str]) -> dict[str, list]:
        """{fid: [then, now]} for this agent's features that changed since its last review,
        label changes first, then the largest relative moves."""
        if not since or not self.snapshots:
            return {}
        diff = {f: v for f, v in self.snapshots.changes(since).items()
                if f.split(".", 1)[0] in sections and not f.startswith(SKIP_IN_CHANGES)}

        def size(item):
            old, new = item[1]
            if isinstance(old, (int, float)) and isinstance(new, (int, float)) and old:
                return abs(new / old - 1)
            return float("inf")
        kept = sorted(diff.items(), key=size, reverse=True)[:CHANGES_KEPT]
        return {"FROM": since, **{f: then_now(a, b) for f, (a, b) in kept}}

    @staticmethod
    def visible_ids(lens: dict, ideas: list[dict] = ()) -> set[str]:
        """Board message ids the agent may reply to, because it can read them: messages shown in its
        inbox, the tape, and the thread of each idea row in its packet (the row shows the idea). A
        message named but not shown is not here: 2 Nov replays, 158 strategist answers to text it
        was never given were accepted and counted as answered. The inbox now shows what an agent
        is asked about, so its reply can be to the real text."""
        tape = lens.get("TAPE") if isinstance(lens.get("TAPE"), dict) else {}
        ids = Mesh.shown_ids(lens)
        ids |= {row[3] for row in tape.values() if row[3]}
        ids |= {i["thread"] for i in ideas if i.get("thread")}
        return {i for i in ids if MSG_ID.match(i)}

    @staticmethod
    def shown_ids(lens: dict) -> set[str]:
        """The messages whose text is in this packet's inbox: what the agent has now read."""
        inbox = lens.get("INBOX") if isinstance(lens.get("INBOX"), list) else []
        return {m["id"] for th in inbox for m in th.get("msgs", []) if m.get("id")}

    @staticmethod
    def idea_ids(ideas: list[dict]) -> set[str]:
        """The thread and unanswered challenge ids ("m52 price") of idea rows."""
        return ({i["thread"] for i in ideas if i.get("thread")} |
                {u.split()[0] for i in ideas for u in i.get("unanswered", [])})

    # --- what the desk keeps -----------------------------------------------------------

    def record_view(self, role: str, view: dict, packet: dict, now: datetime, re: str | None = None,
                    stance: str | None = None) -> str:
        """The review as a CLAIM (in the thread of `re`, e.g. the devil's attack on an idea), the
        notebook updated, then the agent's own posts."""
        values = flatten(packet)
        snap = self.snap()
        stance = stance or (view.get(STANCE[role]) if role in STANCE else "OBJECTS")
        mid = self.board.post(role, "CLAIM", view["rationale"], now, snap=snap, c=view["conviction"], re=re,
                              refs={f: _scalar(values.get(f)) for f in view["evidence"]})
        nb = self.board.notebook(role)
        nb.pop("failure", None)
        nb.update({"stance": stance, "c": view["conviction"], "t": now.strftime("%H:%M"),
                   "at": now.isoformat(timespec="seconds"), "review": snap,
                   "msg": mid, "view": view["rationale"]})
        nb["log"] = (nb.get("log", []) + [[now.strftime("%H:%M"), stance, view["conviction"], snap]])[-RECORD_KEPT:]
        if view.get("hypotheses") is not None:
            nb["hyp"] = [[h["text"], h["kill_ref"]] for h in view["hypotheses"]]
        self.board.save_notebook(role, nb, now)
        for n in view.get("post") or []:
            try:
                self.board.post(role, n["k"], n["say"], now, snap=snap, to=n["to"], re=n["re"],
                                c=view["conviction"], refs={f: _scalar(values.get(f)) for f in n["refs"]})
            except (ThreadLimit, KeyError) as exc:
                self.board.reject(role, f"post dropped: {exc}", now)
        return mid

    def record(self, role: str, nb: dict | None = None) -> dict | None:
        """MY_RECORD: the agent's last calls today with the record features then, and now. No score:
        the agent judges its own record (run5: price was BULL and right 9 times, every time LOW,
        because it never saw what followed its calls)."""
        nb = nb if nb is not None else self.board.notebook(role)
        if not nb.get("log") or not self.snapshots or not self.snapshots.latest:
            return None
        feats = RECORD_FEATURES.get(role, RECORD_FEATURES[None])

        def at(sid):
            snap = self.snapshots.get(sid) if sid else None
            return [_round(_scalar(snap["v"].get(f))) if snap else None for f in feats]
        latest = self.snapshots.latest
        return {"COLS": ["t", "stance", "c", *feats],
                "CALLS": [[t, stance, c, *at(sid)] for t, stance, c, sid in nb["log"]],
                "NOW": [latest["t"].strftime("%H:%M"), *at(latest["id"])]}

    def calls(self) -> dict[str, list]:
        """Every agent's calls today with the record features then, for the DESK_LOG."""
        out = {}
        for role, nb in sorted(self.board.notebooks().items()):
            rec = self.record(role, nb)
            if rec:
                out[role] = {"cols": rec["COLS"], "calls": rec["CALLS"]}
        return out

    def record_abstain(self, role: str, reason: str, now: datetime) -> None:
        nb = self.board.notebook(role)
        nb["failure"] = {"at": now.isoformat(timespec="seconds"), "reason": reason}
        self.board.save_notebook(role, nb, now)
        self.board.reject(role, reason, now)

    def record_decision(self, decision: dict, now: datetime) -> str:
        head = decision["action"] + (f" {decision['candidate_id']}" if decision.get("candidate_id") else "")
        return self.board.post("opus", "DECISION", f"{head}: {decision['thesis']}", now, snap=self.snap())
