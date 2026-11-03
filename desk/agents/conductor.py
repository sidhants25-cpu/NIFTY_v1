"""The mesh desk: agents wake for a reason, and the head trader is asked when something changed.

Every minute, after the snapshot, `observe` (Python only, never waits on a model):
  1. head-trader orders posted since the last minute are applied (mandates, pauses, watch
     approvals, devil challenges); tasks reach their agent through its inbox
  2. watches are checked against the snapshot (desk.watches); a position's invalidation
     watch firing is available at once through `position_trigger`
  3. each specialist (price, chain, vol+event, breadth) is queued for a wake if it has a reason:
       OPENING     09:20, its first read of the day with the day's context (and up to 3 watches)
       HEARTBEAT   15 minutes since its last review until 10:15, 30 after
       WATCH       one of its watches fired
       ASK/TASK    a question, challenge or task addressed to it since its last review
       LEVEL / REGIME     spot crossed a DAY_CONTEXT level (price, chain), or a regime label
                          changed in its domain
     the strategist (head trader's office, proposes trade ideas, desk.ideas) is queued at
     09:20 with the opening reads, on a level cross, when the desk is flat through a move (MOVE),
     when an idea of its own was rejected
     or died, on a head-trader order or a question or challenge addressed to it, and (in
     `work`) after specialist reads that changed a stance; never after the entry cutoff
Then `work` (the model calls; the desk runs it whenever the previous one has finished):
     queued specialists run in parallel; then the desk lead, in its own lane, summarises,
     settles threads, briefs the head trader (with an IDEAS line) and may escalate: `work`
     returns without waiting for it, and its escalation counts in the `work` after it finishes
     (at once in `tick`). The strategist runs in its
     own lane: `work` starts its call in the background and never waits for it (its calls are
     the desk's longest, 1-3 minutes); reasons that arrive while it is busy wait for its next
     call, and its finished call makes the lead due so the next brief picks up a new idea.
     Pacing keeps the talk behind the market, not ahead of it: conversation wakes (CONVERSATION)
     wait for the agent's `reply_gap_min` and are answered together; the lead runs at most every
     `lead_every_min` (at once for a watch, and before a request when there is news) and chases
     only questions `chase_after_min` old.
  4. the head trader is asked (a Trigger is returned) at 09:25 for the day view (no trade),
     at 09:30, when an idea arms (first in line; with an unanswered challenge from the
     specialist who owns its trigger, the reason says so), when the trend/vol regime changes,
     when the lead escalates, when a position's invalidation watch fires, when the desk is flat
     through a move (MOVE: spot `move_sd` of a day's SD from the last request, or LEVEL: a
     DAY_CONTEXT level crossed; the devil then argues FOR a trade), and at least every 30
     minutes; requests are at least 5 minutes apart except for position events.

The morning DAY_CONTEXT and the lead's DESK_PLAN are guidance: nothing here enforces them.

`tick` is observe + work in one call. `quiet` (nothing open, no entry possible for the rest of
the day) keeps the Python side running but wakes nobody.

`decide` then refreshes any specialist whose read is older than 10 minutes, has the devil
attack the idea the head trader is most likely to take (one it challenged, else the latest
armed, else the tracked one closest to arming) while the lead writes its brief, assembles the head trader's desk view with
the IDEAS table and asks. Building and pricing ideas and execution (re-price, coverage, risk
gate) stay in desk.runner.
"""
from __future__ import annotations

import logging
import math
import os
import re
import threading
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

from desk.agents.daycontext import CONFIRM_MIN, DayContext
from desk.clock import hhmm as _hhmm
from desk.agents.desk import CycleResult, _ask, _journal, guard, packet_hash, round_floats, section_packet
from desk.agents.llm import Transport
from desk.agents.mesh import Mesh
from desk.agents.prompts import HEAD_TRADER, LEAD, LESSONS, OBJECTION_ANSWER, RISK_OFFICER, ROLES, RULES, TRADE_MANAGER
from desk.agents.prompts import STRATEGIST as STRATEGIST_ROLE
from desk.agents.roles import DOMAIN, LABELS, MANAGER, RISK, SECTIONS, SPECIALISTS, STRATEGIST
from desk.agents.schemas import (ANALYST_SCHEMAS, Action, LeadLessons, LeadReport, ManagerReply, ObjectionReply, OnFire,
                                 RiskOfficerReply, Size, StrategistReply, TraderDecision)
from desk.agents.validator import AgentOutputError, flatten, packet_numbers, resolve
from desk.board import Board, ThreadLimit
from desk.ideas import LIVE, Idea, IdeaBook, condition_features, describe, level_values
from desk.strategies import agent_today
from desk.watches import MAX_LIVE_PER_AGENT, Watch, Watches

log = logging.getLogger(__name__)

OPUS_LABELS = ("REGIME.TREND", "REGIME.VOL")
# Wakes that are conversation, not market events: they wait for the agent's reply gap and are
# then answered together in one call. Everything else (opening, heartbeat, watch, head-trader
# orders, level crosses and regime changes, the refresh before a request) runs at once.
CONVERSATION = ("ASK ", "CHALLENGE ", "ASKED by ", "STANCE ", "IDEA_")
# A wake that asks an agent to respond to one board message.
NAMES_A_MESSAGE = re.compile(r"^(?:OBJECTION|ASK|CHALLENGE|ANSWER) (m\d+)\b")
ON_FIRE = {OnFire.OWNER.value: "owner", OnFire.OWNER_LEAD.value: "owner+lead"}
LEAD_THREADS = 8
# Who wakes when spot crosses a DAY_CONTEXT level (the strategist too, in its own wakes).
LEVEL_WAKES = ("price", "chain")


def day_sd(spot: float, atm_iv: float) -> float:
    """One day's standard deviation of spot in points, from the weekly ATM IV (percent)."""
    return spot * atm_iv / 100 / math.sqrt(252)


def _watch_wake(w: Watch) -> str:
    """The owner's WAKE line for its fired watch, with the note it set the watch with. The board's
    "Watch ... fired" post is kept out of the owner's INBOX (Board.inbox), so this is where it reads it."""
    return f"WATCH {w.describe()} fired. {w.note}" if w.note else f"WATCH {w.describe()} fired"


def _no_devil(trigger: "Trigger", case: str | None) -> str:
    """What the head trader's DEVIL says when the devil did not run, so an empty field is not
    read as an argument to answer (or supplied)."""
    if trigger.kind != "DECISION":
        return "NOT RUN: the devil runs on decision requests, not the opening"
    if case:
        return "NOT RUN: no live idea trades the move's direction; the strategist was woken to propose one"
    return "NOT RUN: no live idea to attack"


LEAD_TAPE = ("PX.SPOT", "PX.VWAP", "PX.OR_HIGH", "PX.OR_LOW", "PX.ADX_15M", "PX.FUT_BUILDUP", "OC.PCR_OI",
             "OC.MAX_PAIN", "OC.CALL_WALLS", "OC.PUT_WALLS", "OC.ATM_IV", "VOL.VIX", "VOL.VRP",
             "BR.PCT_ADVANCING", "BR.PCT_ABOVE_VWAP")


@dataclass
class MeshConfig:
    open_reads: time = time(9, 20)
    open_opus: time = time(9, 25)
    first_decision: time = time(9, 30)
    settle_until: time = time(10, 15)
    last_decision: time = time(14, 30)
    stop: time = time(15, 15)
    heartbeat_open_min: int = 15
    heartbeat_min: int = 30
    strategist_heartbeat_min: int = 30
    opus_every_min: int = 30
    opus_gap_min: int = 5
    refresh_older_min: int = 10
    fresh_min: int = 30
    challenge_delay_min: int = 2
    # Pacing, so the agents' talk cannot outrun the market (each call takes 15-90 s):
    reply_gap_min: int = 3          # conversation wakes wait until the agent's last call is this old
    lead_every_min: int = 5         # the lead summarises at most this often (sooner for a watch or a request)
    chase_after_min: int = 5        # the lead chases only questions unanswered this long
    # The case for trading: the desk flat while spot moves this many of a day's SDs (spot x ATM IV
    # / sqrt(252)) from the last request. run5 sat out +110 points in 30 minutes, 0.54 of an SD.
    move_sd: float = 0.5
    strategist_timeout_s: float = float(os.environ.get("DESK_STRATEGIST_TIMEOUT_S", "180"))
    # The lead and the risk officer timed out at the analysts' 90 s (30 Oct: lead 4 times, risk once;
    # a timeout gives nothing back), so they get the strategist's longer budget.
    lead_timeout_s: float = float(os.environ.get("DESK_LEAD_TIMEOUT_S", "180"))
    risk_timeout_s: float = float(os.environ.get("DESK_RISK_TIMEOUT_S", "180"))
    # The trade manager timed out at 90 s in the 30 Oct replay (2 Nov), on the open-trade path.
    manager_timeout_s: float = float(os.environ.get("DESK_MANAGER_TIMEOUT_S", "180"))
    manager_every_min: int = 15     # the trade manager's heartbeat while a trade is open
    rec_expiry_min: int = 15        # a recommendation not decided by then lapses

    @classmethod
    def from_cfg(cls, cfg: dict) -> "MeshConfig":
        m = dict(cfg.get("mesh") or {})
        kw: dict[str, Any] = {}
        for k, v in m.items():
            if k in cls.__dataclass_fields__:
                kw[k] = time.fromisoformat(v) if isinstance(v, str) else v
        if "no_entry_after" in cfg.get("risk", {}) and "last_decision" not in kw:
            kw["last_decision"] = time.fromisoformat(cfg["risk"]["no_entry_after"])
        return cls(**kw)


@dataclass
class Trigger:
    kind: str                       # OPENING | DECISION
    reasons: list[str]
    position: bool = False          # a position event: not held back by the 5-minute gap


@dataclass
class TickResult:
    fired: list[Watch] = field(default_factory=list)
    woken: dict[str, list[str]] = field(default_factory=dict)
    reviews: dict[str, dict | str] = field(default_factory=dict)
    strategist: dict | str | None = None
    lead: dict | str | None = None
    trigger: Trigger | None = None


class Conductor:
    def __init__(self, board: Board, mesh: Mesh, watches: Watches, analyst: Transport, trader: Transport,
                 day: DayContext | None = None, cfg: MeshConfig | None = None,
                 journal_dir: str | Path | None = None, ideas: IdeaBook | None = None):
        self.board, self.mesh, self.watches = board, mesh, watches
        self.ideas = ideas
        self.analyst, self.trader, self.day = analyst, trader, day
        self.cfg = cfg or MeshConfig()
        # The strategist's replies are the desk's longest: the same model with more time, so a slow
        # useful reply comes back instead of timing out.
        timed = getattr(analyst, "with_timeout", None)
        self.strategist_llm = timed(self.cfg.strategist_timeout_s) if timed else analyst
        self.lead_llm = timed(self.cfg.lead_timeout_s) if timed else analyst
        self.risk_llm = timed(self.cfg.risk_timeout_s) if timed else analyst
        self.manager_llm = timed(self.cfg.manager_timeout_s) if timed else analyst
        self.journal_dir = journal_dir
        self._lock = threading.Lock()          # pending reasons, queued wakes, challenge
        self._run_lock = threading.Lock()      # one specialist run at a time (minute work vs a request's refresh)
        self._kv_lock = threading.Lock()       # read-modify-write of board kv values shared across threads
        # The strategist's lane: one call at a time, in the background, so `work` never waits on it.
        self._strat_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="strategist")
        self._strat_job: Future | None = None
        self._strat_done: dict | str | None = None     # a finished call's reply, for the next TickResult
        # The risk officer's lane, the same way: it writes each idea's Trade Card.
        self._risk_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="risk")
        self._risk_job: Future | None = None
        self._risk_wake: list[str] = []
        # The trade manager's lane: it watches open trades and recommends to the head trader.
        self._mgr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="manager")
        self._mgr_job: Future | None = None
        self._mgr_wake: list[str] = []
        # The desk lead's lane: its call (the working plan, threads and brief, often a minute of
        # reasoning) runs beside the specialists, so the next minute's reviews never wait on it
        # (29 Oct 13:41: 79 s with no specialist able to wake). Its reply reaches the next `work`.
        self._lead_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lead")
        self._lead_job: Future | None = None
        self._lead_done: dict | str | None = None
        # Wakes queued by `observe` for the next `work`, with the label changes behind them.
        self._wakes: dict[str, list[str]] = {}
        self._strat_wake: list[str] = []
        self._lead_wake: list[str] = []
        self._changes: dict[str, tuple[Any, Any]] = {}
        self._quiet = False
        # The market packet the desk is on and its flattened values, so observe, work and decide
        # flatten it once between them (one tuple, swapped whole, so threads never see a mix).
        self._flat: tuple[dict, dict] | None = None
        # Bookkeeping that must survive a restart lives on the board (kv); the rest is per process.
        self.labels: dict[str, Any] = {}
        self._label_pend: dict[str, tuple[Any, int]] = {}      # label -> (new value, minutes held)
        self.position_reasons: list[str] = []
        self.challenge: tuple[str, datetime] | None = None
        self.offered: list[dict] = []                # the last request's IDEAS rows
        self._case: list[str] = []                   # MOVE / LEVEL reasons while the desk is flat

    # --- state kept on the board -----------------------------------------------------------

    def _last_opus(self) -> datetime | None:
        t = self.board.get("last_opus")
        return datetime.fromisoformat(t) if t else None

    @property
    def pending(self) -> list[str]:
        """Head-trader reasons held back by the gap, on the board so a restart does not lose
        an escalation that was waiting for its request."""
        return self.board.get("pending", [])

    @pending.setter
    def pending(self, reasons: list[str]) -> None:
        self.board.put("pending", list(reasons))

    def _since(self) -> list[str]:
        return self.board.get("since", [])

    def _kv_merge(self, key: str, updates: dict) -> None:
        """Merge into a dict on the board (per-agent bookkeeping written from several threads)."""
        with self._kv_lock:
            self.board.put(key, {**self.board.get(key, {}), **updates})

    def _note_since(self, line: str) -> None:
        with self._kv_lock:
            self.board.put("since", (self._since() + [line])[-20:])

    def _values(self, market: dict, values: dict | None = None) -> dict:
        """The market flattened to dotted ids: `values` if given (Built.flat), else computed once per packet."""
        cached = self._flat
        if values is not None:
            self._flat = (market, values)
            return values
        if cached is not None and cached[0] is market:
            return cached[1]
        values = flatten(market)
        self._flat = (market, values)
        return values

    # --- every minute ------------------------------------------------------------------------

    def tick(self, market: dict, now: datetime, open_ids: set[str] = frozenset(), quiet: bool = False) -> TickResult:
        """One minute of the desk in one call: observe, then work (the lead waited for, in lockstep)."""
        fired = self.observe(market, now, open_ids, quiet).fired
        out = self.work(market, now, wait_lead=True)
        self.wait_strategist()
        self.wait_risk()
        self.wait_manager()
        out.strategist = out.strategist if out.strategist is not None else self._take_strategist()
        out.fired = fired
        return out

    # --- the strategist's lane -------------------------------------------------------------------

    @property
    def strategist_busy(self) -> bool:
        """A strategist call is running (a replay in lockstep can wait on it: `wait_strategist`)."""
        job = self._strat_job
        return job is not None and not job.done()

    def wait_strategist(self, timeout: float | None = None) -> None:
        """Wait for the strategist's running call, if any (a minute in one call, tests, a replay)."""
        job = self._strat_job
        if job is not None:
            job.result(timeout)

    def _take_strategist(self) -> dict | str | None:
        with self._lock:
            done, self._strat_done = self._strat_done, None
        return done

    def _strategist_lane(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        """One strategist call in the background. Reasons queued again while it ran and already
        answered by it are dropped; the lead is due so its next brief sees a new idea."""
        try:
            rep = self._run_strategist(market, now, reasons)
        except Exception as exc:              # never lose the lane to one bad call
            log.exception("strategist call failed")
            rep = f"ABSTAIN: {exc}"
        with self._lock:
            self._strat_wake = [r for r in self._strat_wake if r not in reasons]
            self._strat_done = rep
        self.board.put("lead_due", True)
        return rep

    # --- the desk lead's lane ------------------------------------------------------------------

    @property
    def lead_busy(self) -> bool:
        job = self._lead_job
        return job is not None and not job.done()

    def wait_lead(self, timeout: float | None = None) -> None:
        job = self._lead_job
        if job is not None:
            job.result(timeout)

    def _take_lead(self) -> dict | str | None:
        with self._lock:
            done, self._lead_done = self._lead_done, None
        return done

    def _submit_lead(self, market: dict, now: datetime, reasons: list[str]) -> Future:
        self._lead_job = job = self._lead_pool.submit(self._lead_lane, market, now, reasons)
        return job

    def _lead_lane(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        try:
            rep = self._run_lead(market, now, reasons)
        except Exception as exc:              # never lose the lane to one bad call
            log.exception("desk lead call failed")
            rep = f"ABSTAIN: {exc}"
        with self._lock:
            self._lead_done = rep
        return rep

    # --- the risk officer's lane ----------------------------------------------------------------

    @property
    def risk_busy(self) -> bool:
        job = self._risk_job
        return job is not None and not job.done()

    def wait_risk(self, timeout: float | None = None) -> None:
        job = self._risk_job
        if job is not None:
            job.result(timeout)

    def _risk_lane(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        try:
            rep = self._run_risk(market, now, reasons)
        except Exception as exc:              # never lose the lane to one bad call
            log.exception("risk officer call failed")
            rep = f"ABSTAIN: {exc}"
        with self._lock:
            self._risk_wake = [r for r in self._risk_wake if r not in reasons]
        return rep

    @property
    def manager_busy(self) -> bool:
        job = self._mgr_job
        return job is not None and not job.done()

    def wait_manager(self, timeout: float | None = None) -> None:
        job = self._mgr_job
        if job is not None:
            job.result(timeout)

    def _manager_lane(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        try:
            rep = self._run_manager(market, now, reasons)
        except Exception as exc:              # never lose the lane to one bad call
            log.exception("trade manager call failed")
            rep = f"ABSTAIN: {exc}"
        with self._lock:
            self._mgr_wake = [r for r in self._mgr_wake if r not in reasons]
        return rep

    def ensure_cards(self, market: dict, now: datetime, iids: list[str]) -> None:
        """Before a head-trader request: every armed idea has the risk officer's card (its call in
        the lane is waited for; if a card is still missing, it is asked now)."""
        if self.ideas is None or not iids:
            return
        self.wait_risk()
        missing = [i for i in iids if (idea := self.ideas.get(i)) and idea.cand and not idea.card_set]
        if missing:
            self._run_risk(market, now, [f"REQUEST: the head trader is about to decide on {', '.join(missing)}: "
                                         f"write their cards"])

    def observe(self, market: dict, now: datetime, open_ids: set[str] = frozenset(), quiet: bool = False,
                values: dict | None = None) -> TickResult:
        """The minute's Python side: orders, watches, label changes and the wakes they cause
        (queued for `work`). `market` is the minute's built packet (with HIST_*, DATA);
        `values` the same flattened (Built.flat), if the caller has it."""
        out = TickResult()
        t = now.time()
        values = self._values(market, values)
        self.watches.drop_positions(set(open_ids))
        self._apply_orders(now)
        out.fired = self.watches.evaluate(values, now)
        changes = self._label_changes(values)
        for w in out.fired:
            line = f"{_hhmm(now)} watch {w.describe()} fired ({w.owner})"
            self._note_since(line)
            self.board.post("python", "OBS", f"Watch {w.describe()} fired. {w.note}".strip(), now,
                            snap=self.mesh.snap(), to=w.owner if w.owner in (*SPECIALISTS, STRATEGIST) else None,
                            refs={f: round_floats(values.get(f)) for f in (w.feature, w.thr_ref) if f})
            if w.priority == "POSITION":
                with self._lock:
                    self.position_reasons.append(f"POSITION {w.position}: invalidation {w.describe()} holds")
        for fid, (old, new) in changes.items():
            self._note_since(f"{_hhmm(now)} " + (f"spot crossed {new.lower()} {self.day.describe(fid)}"
                                                if fid.startswith("LV.") and self.day else f"{fid} {old} -> {new}"))
        case = self._case_for(values, now, open_ids, changes)
        with self._lock:
            self._case += [r for r in case if r not in self._case]
            self._strat_wake += [r for r in case if r not in self._strat_wake]
            self._quiet = quiet
            if quiet:
                self._wakes, self._strat_wake, self._lead_wake, self._changes = {}, [], [], {}
                self._risk_wake = []
                if not open_ids:
                    self._mgr_wake = []
                    return out
        if t < self.cfg.open_reads or t > self.cfg.stop:
            return out

        wakes: dict[str, list[str]] = defaultdict(list)
        lead_wake: list[str] = []
        opening = not self.board.get("opening_reads")
        if opening:
            self.board.put("opening_reads", now.isoformat(timespec="seconds"))
            for s in SPECIALISTS:
                wakes[s].append("OPENING: your first read of the day, with DAY_CONTEXT as background; propose up to 3 watches")
        notebooks = self.board.notebooks()
        tried = self.board.get("tried", {})
        read, closed, messages = self.board.get("read", {}), self._closed_threads(), self.board.messages()

        def new_for(agent: str) -> list[dict]:
            """Messages from others this agent has not been shown, on threads that still matter."""
            seen = set(read.get(agent, ()))
            return [m for m in messages if m["f"] != agent and m["id"] not in seen and m["thread"] not in closed]
        hb = timedelta(minutes=self.cfg.heartbeat_open_min if t < self.cfg.settle_until else self.cfg.heartbeat_min)
        for s in SPECIALISTS:
            nb = notebooks.get(s, {})
            if nb.get("paused"):
                continue
            # The last call, answered or not, so an agent that abstains is not re-called every minute.
            last = max((datetime.fromisoformat(x) for x in (nb.get("at"), tried.get(s)) if x), default=None)
            if not opening and (last is None or now - last >= hb):
                wakes[s].append("HEARTBEAT")
            for m in new_for(s):
                if m["to"] != s:
                    continue
                if m["k"] in ("ASK", "CHALLENGE"):
                    wakes[s].append(f"{m['k']} {m['id']} from {m['f']}")
                elif m["k"] == "ORDER" and m["say"].upper().startswith(("TASK", "RESET")):
                    wakes[s].append(f"TASK {m['id']} from {m['f']}")
        for w in out.fired:
            if w.owner in SPECIALISTS:
                wakes[w.owner].append(_watch_wake(w))
            if w.on_fire == "owner+lead":
                lead_wake.append(f"watch {w.id} fired")
            elif w.on_fire.startswith("ask:") and w.on_fire[4:] in SPECIALISTS:
                wakes[w.on_fire[4:]].append(f"ASKED by {w.owner}'s watch {w.id}: {w.note}")
        for fid, (old, new) in changes.items():
            if fid.startswith("LV."):
                for s in LEVEL_WAKES:
                    wakes[s].append(f"LEVEL spot crossed {new.lower()} {self.day.describe(fid)}")
            else:
                for s in LABELS.get(fid, SPECIALISTS):
                    wakes[s].append(f"REGIME {fid} {old} -> {new}")
        strat = self._strategist_wakes(now, opening, changes, new_for(STRATEGIST),
                                       notebooks.get(STRATEGIST, {}).get("paused"), out.fired)

        risk = self._risk_wakes(now, new_for(RISK))
        mgr = self._manager_wakes(market, now, new_for(MANAGER), changes)
        with self._lock:
            self._strat_wake += [r for r in strat if r not in self._strat_wake]
            self._risk_wake += [r for r in risk if r not in self._risk_wake]
            self._mgr_wake += [r for r in mgr if r not in self._mgr_wake]
            for s, reasons in wakes.items():
                if not notebooks.get(s, {}).get("paused"):
                    queued = self._wakes.setdefault(s, [])
                    queued += [r for r in reasons if r not in queued]
            self._lead_wake += [r for r in lead_wake if r not in self._lead_wake]
            for fid, (old, new) in changes.items():
                first = self._changes.get(fid, (old, new))[0]
                if first == new:                  # flipped back before anyone looked
                    self._changes.pop(fid, None)
                else:
                    self._changes[fid] = (first, new)
            out.woken = {s: list(r) for s, r in self._wakes.items()}
            if self._strat_wake:
                out.woken[STRATEGIST] = list(self._strat_wake)
            if self._risk_wake:
                out.woken[RISK] = list(self._risk_wake)
            if self._mgr_wake:
                out.woken[MANAGER] = list(self._mgr_wake)
        return out

    def _manager_wakes(self, market: dict, now: datetime, unread: list[dict], changes: dict) -> list[str]:
        """Why the trade manager should look this minute, from POSITIONS (Python's live state of
        each open trade): a new trade, T1 reached, half its peak profit given back, near its stop,
        little of its time limit left without a profit, a trend label change, 30 minutes to the
        flat, its heartbeat while a trade is open, or a question to it. Each event once."""
        positions = market.get("POSITIONS") or {}
        flags = self.board.get("mgr_flags", {})
        out, new_flags = [], {}
        last = self.board.get("tried", {}).get(MANAGER)
        noise = self._values(market).get("RISK.NOISE_15M")
        for cid, p in positions.items():
            f = dict(flags.get(cid, {}))

            def once(key: str, reason: str) -> None:
                if not f.get(key):
                    f[key] = _hhmm(now)
                    out.append(reason)
            once("entered", f"ENTERED {cid}: a new trade; read its thesis and card")
            if p.get("T1_DONE"):
                once("t1", f"T1 {cid}: stop at breakeven (half booked if it had 2 or more lots; "
                                   f"with 1 lot nothing booked, the whole lot still runs); manage it")
            if p.get("TARGET_HELD"):
                once("target", f"TARGET {cid}: the idea's target conditions hold, not taken as T1 "
                               f"(T1 done or not in profit); book, exit or let it run?")
            peak, mtm = p.get("PEAK"), p.get("NET_MTM")
            if isinstance(peak, (int, float)) and peak > 0 and isinstance(mtm, (int, float)) and mtm <= peak / 2:
                once(f"giveback{int(peak)}", f"GIVEBACK {cid}: P&L {mtm} from a peak of {peak}")
            to_stop = p.get("TO_STOP_PTS")
            if isinstance(to_stop, (int, float)) and isinstance(noise, (int, float)) and to_stop < noise / 2:
                once("near_stop", f"NEAR_STOP {cid}: {to_stop} points from its stop")
            left = p.get("TIME_LEFT_MIN")
            if isinstance(left, (int, float)) and left <= 10 and isinstance(mtm, (int, float)) and mtm <= 0:
                once("time", f"TIME {cid}: {left} minutes of its time limit left, not in profit")
            new_flags[cid] = f
        if positions:
            if now.time() >= (datetime.combine(now.date(), self.cfg.stop) - timedelta(minutes=30)).time():
                if not self.board.get("mgr_flat"):
                    self.board.put("mgr_flat", True)
                    out.append("FLAT_SOON: 30 minutes to the flat")
            for fid, (old, new) in changes.items():
                if fid == "REGIME.TREND":
                    out.append(f"REGIME {fid} {old} -> {new}: does it change a thesis?")
            if last is None or now - datetime.fromisoformat(last) >= timedelta(minutes=self.cfg.manager_every_min):
                out.append("HEARTBEAT: the open trades")
            for m in unread:
                if m["to"] == MANAGER and m["k"] in ("ASK", "CHALLENGE", "ANSWER"):
                    out.append(f"{m['k']} {m['id']} from {m['f']}")
        self.board.put("mgr_flags", new_flags)
        return out

    def _risk_wakes(self, now: datetime, unread: list[dict]) -> list[str]:
        """Why the risk officer should look this minute: an armed idea without its check (asked once
        every `reply_gap_min` while it has none), a question or challenge to it, or a challenge on a
        card it wrote."""
        if self.ideas is None or now.time() > self.cfg.last_decision:
            return []
        out = []
        tried = self.board.get("risk_tried", {})
        gap = timedelta(minutes=self.cfg.reply_gap_min)
        for idea in self.ideas.live():
            if idea.cand and not idea.card_set and idea.status == "ARMED":
                last = tried.get(idea.id)
                if last is None or now - datetime.fromisoformat(last) >= gap:
                    out.append(f"CARD {idea.id}: write its trade card")
        cards = {i.card_set.get("msg") for i in self.ideas.live() if i.card_set} - {None}
        threads = {i.thread for i in self.ideas.live() if i.card_set and i.thread}
        for m in unread:
            if m["k"] == "CHALLENGE" and (m["re"] in cards or (m["thread"] in threads and m["to"] == RISK)):
                out.append(f"OBJECTION {m['id']} from {m['f']} on your card: answer it (ANSWER, re {m['id']})")
            elif m["to"] == RISK and m["k"] in ("ASK", "CHALLENGE"):
                out.append(f"{m['k']} {m['id']} from {m['f']}")
        return out

    def _case_for(self, values: dict, now: datetime, open_ids: set[str], changes: dict) -> list[str]:
        """While the desk is flat in the entry window: MOVE when spot has moved `move_sd` of a day's
        SD from the last request (once per request), LEVEL when it crossed a DAY_CONTEXT level. Each
        asks the head trader, with the devil arguing FOR a trade, and wakes the strategist."""
        t = now.time()
        if open_ids or not self.board.get("first_decision") or not self.cfg.first_decision <= t <= self.cfg.last_decision:
            return []
        out = []
        ref = self.board.get("opus_spot")
        spot, iv = values.get("PX.SPOT"), values.get("OC.ATM_IV")
        if ref and all(isinstance(v, (int, float)) and v > 0 for v in (spot, iv)) and self.board.get("move_told") != ref[0]:
            sd = day_sd(spot, iv)
            moved = spot - ref[1]
            if abs(moved) >= self.cfg.move_sd * sd:
                self.board.put("move_told", ref[0])
                out.append(f"MOVE: spot {moved:+.2f} points ({moved / sd:+.2f} of a day's SD {sd:.2f}) since the "
                           f"request at {ref[0]}, desk flat")
        for fid, (_, new) in changes.items():
            if fid.startswith("LV.") and self.day:
                out.append(f"LEVEL: spot crossed {new.lower()} {self.day.describe(fid)}, desk flat")
        return out

    def _strategist_wakes(self, now: datetime, opening: bool, changes: dict, unread: list[dict], paused: bool,
                          fired: list[Watch] = ()) -> list[str]:
        """Why the strategist should look this minute (its stance-change wake is added in `work`)."""
        if self.ideas is None or paused or now.time() > self.cfg.last_decision:
            return []
        out = [_watch_wake(w) for w in fired if w.owner == STRATEGIST]
        if opening:
            out.append("OPENING: the desk's first reads and the day's context; propose an idea if a setup is clear")
        tried = self.board.get("tried", {}).get(STRATEGIST)
        at = self.board.notebook(STRATEGIST).get("at")
        last = max((datetime.fromisoformat(x) for x in (at, tried) if x), default=None)
        if not opening and (last is None or now - last >= timedelta(minutes=self.cfg.strategist_heartbeat_min)):
            out.append("HEARTBEAT")
        threads = {i.thread for i in self.ideas.live() if i.by == STRATEGIST and i.thread}
        for m in unread:
            # An objection to its own idea is answered at once, not after the reply gap: run5's
            # head trader passed on i6 twice over vol's challenge m264 while it sat unanswered.
            if m["thread"] in threads and (m["k"] == "CHALLENGE" or (m["f"] == "devil" and m["k"] == "CLAIM")):
                out.append(f"OBJECTION {m['id']} from {m['f']} on your idea: answer it (ANSWER, re {m['id']})")
            elif m["to"] == STRATEGIST and m["k"] in ("ASK", "CHALLENGE"):
                out.append(f"{m['k']} {m['id']} from {m['f']}")
            elif m["to"] == STRATEGIST and m["k"] == "ORDER" and m["say"].upper().startswith(("TASK", "IDEA", "RESET")):
                out.append(f"{m['say'].split(':')[0].upper()} {m['id']} from {m['f']}")
        for fid, (old, new) in changes.items():
            if fid.startswith("LV."):
                out.append(f"LEVEL spot crossed {new.lower()} {self.day.describe(fid)}")
        for idea in self.ideas.untold(STRATEGIST):
            out.append(f"IDEA_{idea.status} {idea.id}: {idea.reject or idea.history[-1][2]}")
        return out

    def work(self, market: dict, now: datetime, wait_lead: bool = False) -> TickResult:
        """Run the queued wakes (specialists; the strategist and the lead in their lanes) and say
        whether to ask the head trader. The lead's reply (its escalation) counts in the `work`
        after it finishes; `wait_lead` waits for it here instead (a minute in one call)."""
        out = TickResult()
        with self._lock:
            wakes, self._wakes = self._wakes, {}
            strat_wake, self._strat_wake = self._strat_wake, []
            risk_wake = [] if self.risk_busy else self._risk_wake
            if risk_wake:
                self._risk_wake = []
            mgr_wake = [] if self.manager_busy else self._mgr_wake
            if mgr_wake:
                self._mgr_wake = []
            lead_wake, self._lead_wake = self._lead_wake, []
            changes, self._changes = self._changes, {}
            quiet = self._quiet
        if quiet:
            return out
        # A reason queued while the agent was busy may have gone by now. The lanes are checked below, after
        # the specialists' run: their previous call can land during it (30 Oct, 3 Nov: 6 repeated wakes).
        wakes = {s: self._current(s, r) for s, r in wakes.items()}
        wakes = {s: r for s, r in ((s, self._paced(s, r, now)) for s, r in wakes.items()) if r}
        out.woken = dict(wakes)
        before = {s: nb.get("stance") for s, nb in self.board.notebooks().items() if s in SPECIALISTS}
        out.reviews = self._run(wakes, market, now)
        if out.reviews and self.ideas is not None and now.time() <= self.cfg.last_decision \
                and not self.board.notebook(STRATEGIST).get("paused"):
            after = {s: nb.get("stance") for s, nb in self.board.notebooks().items() if s in SPECIALISTS}
            strat_wake += [f"STANCE {s} {before[s]} -> {after.get(s)}" for s in SPECIALISTS
                           if isinstance(out.reviews.get(s), dict) and before.get(s) and after.get(s) != before[s]]
        strat_wake = self._paced(STRATEGIST, self._current(STRATEGIST, strat_wake), now)
        risk_wake, mgr_wake = self._current(RISK, risk_wake), self._current(MANAGER, mgr_wake)
        if strat_wake and self.strategist_busy:
            # Its call is still running: these reasons wait for its next one, nothing waits on it.
            with self._lock:
                self._strat_wake += [r for r in strat_wake if r not in self._strat_wake]
            strat_wake = []
        if out.reviews:
            self.board.put("lead_due", True)
        run_lead = bool(lead_wake) or (self.board.get("lead_due") and
                                       self._lead_age(now) >= timedelta(minutes=self.cfg.lead_every_min))
        # The strategist reads the specialists' new reads in its own lane; the lead's next brief
        # (at the latest just before a request) picks up its idea.
        out.strategist = self._take_strategist()
        if strat_wake:
            out.woken[STRATEGIST] = strat_wake
            self._kv_merge("tried", {STRATEGIST: now.isoformat(timespec="seconds")})    # its pacing starts now
            self._strat_job = self._strat_pool.submit(self._strategist_lane, market, now, strat_wake)
        if risk_wake:
            out.woken[RISK] = risk_wake
            self._risk_job = self._risk_pool.submit(self._risk_lane, market, now, risk_wake)
        if mgr_wake:
            out.woken[MANAGER] = mgr_wake
            self._kv_merge("tried", {MANAGER: now.isoformat(timespec="seconds")})
            self._mgr_job = self._mgr_pool.submit(self._manager_lane, market, now, mgr_wake)
        if run_lead and self.lead_busy:
            with self._lock:                      # its next call picks these up
                self._lead_wake += [r for r in lead_wake if r not in self._lead_wake]
        elif run_lead:
            self._submit_lead(market, now, lead_wake)
        if wait_lead:
            self.wait_lead()
        out.lead = self._take_lead()
        out.trigger = self._trigger(now, changes, out.lead)
        return out

    # --- what each agent has read -----------------------------------------------------------------

    def _read(self, agent: str) -> set[str]:
        """The board messages this agent has been shown, in a reply it got accepted."""
        return set(self.board.get("read", {}).get(agent, ()))

    def _mark_read(self, agent: str, lens: dict) -> None:
        """Only what its packet showed counts as read: a message still waiting is shown next time,
        and a question to it wakes it again. Nine replays, 2 Nov: everything up to the latest message
        counted as read, so 46 of 112 answers never reached the agent who asked."""
        self._mark_ids(agent, Mesh.shown_ids(lens))

    def _mark_ids(self, agent: str, ids: set[str]) -> None:
        with self._kv_lock:
            read = self.board.get("read", {})
            read[agent] = sorted(set(read.get(agent, ())) | set(ids))
            self.board.put("read", read)

    def _closed_threads(self) -> set[str]:
        """Threads of ideas that have ended: nobody is woken for them or shown them."""
        if self.ideas is None:
            return set()
        return {i.thread for i in self.ideas.all() if i.thread and i.status not in (*LIVE, "ENTERED")}

    def _current(self, agent: str, reasons: list[str]) -> list[str]:
        """`reasons` without the messages the agent has since read or whose idea has since ended.
        Nine replays, 2 Nov: 204 of the strategist's 484 objection wakes were for ideas already over."""
        if not reasons:
            return reasons
        read, closed = self._read(agent), self._closed_threads()

        def gone(reason: str) -> bool:
            named = NAMES_A_MESSAGE.match(reason)
            if not named:
                return False
            m = self.board.message(named.group(1))
            return named.group(1) in read or (m is not None and m["thread"] in closed)
        return [r for r in reasons if not gone(r)]

    def _paced(self, agent: str, reasons: list[str], now: datetime) -> list[str]:
        """The reasons to run `agent` now. Conversation alone (CONVERSATION) waits until its last
        call is `reply_gap_min` old; it goes back in the queue and is answered in one later call."""
        if not reasons or any(not r.startswith(CONVERSATION) for r in reasons):
            return reasons
        last = self.board.get("tried", {}).get(agent)
        if last is None or now - datetime.fromisoformat(last) >= timedelta(minutes=self.cfg.reply_gap_min):
            return reasons
        with self._lock:
            if agent == STRATEGIST:
                self._strat_wake += [r for r in reasons if r not in self._strat_wake]
            else:
                queued = self._wakes.setdefault(agent, [])
                queued += [r for r in reasons if r not in queued]
        return []

    def _lead_age(self, now: datetime) -> timedelta:
        last = self.board.get("last_lead")
        return now - datetime.fromisoformat(last) if last else timedelta.max

    def position_trigger(self) -> Trigger | None:
        """A position's invalidation fired: ask the head trader now, without waiting for `work`."""
        with self._lock:
            # A rec already ruled on in a request that showed it (replay 30 Oct, 2 Nov: r1 approved
            # at 11:15 still raised a request at 11:16).
            pending = {r["id"] for r in self.recs() if r["status"] == "PENDING"}
            self.position_reasons = [r for r in self.position_reasons
                                     if not r.startswith("MANAGER ") or r.split()[1].rstrip(":") in pending]
            if not self.position_reasons:
                return None
            position, self.position_reasons = self.position_reasons, []
            reasons, self.pending = position + self.pending, []
        return Trigger("DECISION", reasons, position=True)

    def _label_changes(self, values: dict) -> dict[str, tuple[Any, Any]]:
        """Labels that changed. A regime label counts once it has held for CONFIRM_MIN minutes
        (it flickered UP/RANGE on a borderline score); level sides are confirmed by the DayContext."""
        raw = {fid: values.get(fid) for fid in LABELS}
        now = dict(self.labels) if self.labels else dict(raw)
        for fid, v in raw.items():
            if v == now.get(fid):
                self._label_pend.pop(fid, None)
                continue
            cand, n = self._label_pend.get(fid, (v, 0))
            n = n + 1 if cand == v else 1
            if n >= CONFIRM_MIN:
                now[fid] = v
                self._label_pend.pop(fid, None)
            else:
                self._label_pend[fid] = (v, n)
        if self.day:
            now.update(self.day.level_status())
        prev, self.labels = self.labels, now
        if not prev:
            return {}
        return {k: (prev.get(k), v) for k, v in now.items() if k in prev and prev[k] != v}

    # --- head-trader orders --------------------------------------------------------------------

    def _apply_orders(self, now: datetime) -> None:
        """Orders posted by `scripts.trader order` since the last minute (tasks need nothing here)."""
        cursor = self.board.get("order_cursor", 0)
        for m in self.board.messages(after=cursor):
            cursor = int(m["id"][1:])
            if m["k"] != "ORDER":
                continue
            sub, _, text = m["say"].partition(":")
            sub, text = sub.strip().upper(), text.strip()
            agent = m["to"]
            if sub in ("MANDATE", "PAUSE", "RESUME", "RESET") and agent:
                nb = self.board.notebook(agent)
                if sub == "MANDATE":
                    nb["mandate"] = text
                elif sub in ("PAUSE", "RESUME"):
                    nb["paused"] = sub == "PAUSE"
                else:
                    for k in ("stance", "c", "hyp", "at", "review", "view", "msg"):
                        nb.pop(k, None)
                self.board.save_notebook(agent, nb, now)
            elif sub in ("APPROVE", "DROP"):
                ids = [w.id for w in self.watches.all("PROPOSED")] if text.upper() == "ALL" else text.split()
                for wid in ids:
                    try:
                        self.watches.set_status(wid, "LIVE" if sub == "APPROVE" else "DROPPED")
                    except (KeyError, ValueError) as exc:
                        self.board.reject("opus", f"order {m['id']}: {exc}", now)
            elif sub == "PLAN" and agent == "lead":
                with self._lock:
                    self._lead_wake.append(f"PLAN ORDER {m['id']} from the head trader: {text}")
            elif sub == "CHALLENGE":
                with self._lock:
                    self.challenge = (text, now + timedelta(minutes=self.cfg.challenge_delay_min))
            elif sub in ("KILL", "ARM") and self.ideas is not None:
                for iid in text.split():
                    try:
                        self.ideas.kill(iid, now, "opus") if sub == "KILL" else self.ideas.arm(iid, now)
                    except (KeyError, ValueError) as exc:
                        self.board.reject("opus", f"order {m['id']}: {exc}", now)
        self.board.put("order_cursor", cursor)

    # --- specialists and the lead ----------------------------------------------------------------

    def _run(self, wakes: dict[str, list[str]], market: dict, now: datetime,
             older_than: timedelta | None = None) -> dict[str, dict | str]:
        """Run the woken specialists. One run at a time: a request's refresh waits for the
        minute's run and then only calls those still older than `older_than`."""
        with self._run_lock:
            if older_than is not None:
                nbs = self.board.notebooks()
                tried = self.board.get("tried", {})
                def needs_refresh(s):
                    nb = nbs.get(s, {})
                    if nb.get("paused"):
                        return False
                    if nb.get("failure"):
                        last = tried.get(s) or nb["failure"].get("at")
                        return not last or now - datetime.fromisoformat(last) >= older_than
                    return not nb.get("at") or now - datetime.fromisoformat(nb["at"]) >= older_than
                wakes = {s: r for s, r in wakes.items() if needs_refresh(s)}
            return self._run_locked(wakes, market, now)

    def _run_locked(self, wakes: dict[str, list[str]], market: dict, now: datetime) -> dict[str, dict | str]:
        roles = [s for s in SPECIALISTS if wakes.get(s)]
        if not roles:
            return {}
        self._kv_merge("tried", {r: now.isoformat(timespec="seconds") for r in roles})
        closed = self._closed_threads()
        packets = {}
        for r in roles:
            p = round_floats(section_packet(market, r))
            ctx = self.day.context(brief=True) if self.day else None
            if ctx:
                p["DAY_CONTEXT"] = round_floats(ctx)
            p["DESK"] = round_floats(self.mesh.lens(r, market, SECTIONS[r], wake=wakes[r], values=self._values(market),
                                                    read=self._read(r), closed=closed))
            mine = self._my_watches(r)
            if mine:
                p["DESK"]["MY_WATCHES"] = mine
            packets[r] = p

        def run(role: str):
            try:
                dropped: list[str] = []
                view = _ask(self.analyst, f"{RULES}\n\n{ROLES[role]}", packets[role], ANALYST_SCHEMAS[role],
                            None, message_ids=self.mesh.visible_ids(packets[role]["DESK"]), dropped=dropped)
                self._dropped(role, dropped, now)
                return role, view.model_dump(mode="json")
            except AgentOutputError as exc:
                log.warning("specialist %s abstained: %s", role, exc)
                return role, f"ABSTAIN: {exc}"

        with ThreadPoolExecutor(max_workers=len(roles)) as pool:
            views = dict(pool.map(run, roles))
        # Only an accepted reply marks what it was shown as read: an agent that abstained is woken
        # again by the questions it was shown and did not answer.
        for r in roles:
            if isinstance(views[r], dict):
                self._mark_read(r, packets[r]["DESK"])
        values = self._values(market)
        before_opening = not self.board.get("opening_opus")
        for r in roles:
            if not isinstance(views[r], dict):
                self.mesh.record_abstain(r, views[r], now)
                continue
            self.mesh.record_view(r, views[r], packets[r], now)
            self._add_watches(r, views[r], values, now, before_opening)
        return views

    def _add_watches(self, role: str, view: dict, values: dict, now: datetime, before_opening: bool) -> None:
        """The tripwires of an accepted reply (a specialist's or the strategist's)."""
        for w in view.get("watches") or []:
            on_fire = ON_FIRE.get(w["on_fire"], f"ask:{w['ask']}")
            try:
                num = float(w["threshold_ref"])
                thr: dict[str, Any] = {"threshold": num}
            except ValueError:
                thr = {"thr_ref": w["threshold_ref"]}
            live = [x for x in self.watches.all("LIVE", role) if x.priority == "NORMAL"]
            if not before_opening and len(live) >= MAX_LIVE_PER_AGENT:
                # The agent's newest tripwire replaces its oldest; it sees its own in DESK.MY_WATCHES.
                oldest = min(live, key=lambda x: x.created)
                self.watches.set_status(oldest.id, "DROPPED")
                self.board.reject(role, f"watch {oldest.id} replaced by a new one", now)
            try:
                self.watches.add(role, w["feature"], w["op"], values, now, **thr,
                                 on_fire=on_fire, note=w["note"],
                                 status="PROPOSED" if before_opening else "LIVE")
            except ValueError as exc:
                self.board.reject(role, f"watch dropped: {exc}", now)

    def _my_watches(self, role: str) -> list[list]:
        """DESK.MY_WATCHES: the agent's own live and proposed tripwires."""
        return [[w.id, w.feature, w.op, w.thr_ref or w.threshold, w.status, w.note]
                for w in self.watches.all(owner=role) if w.status in ("LIVE", "PROPOSED") and w.priority == "NORMAL"]

    def _run_lead(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        notebooks = self.board.notebooks()
        tape, stale = {}, self._stale_specialists(now)
        for s in SPECIALISTS:
            nb = notebooks.get(s, {})
            tape[s] = [nb.get("stance"), nb.get("c"), nb.get("t"), nb.get("msg"), nb.get("view")]
        for seat in (STRATEGIST, RISK, MANAGER):
            nb = notebooks.get(seat, {})
            if nb.get("t"):
                tape[seat] = [nb.get("stance"), nb.get("c"), nb.get("t"), nb.get("msg"), nb.get("view")]
        threads = []
        for th in self.board.threads()[-LEAD_THREADS:]:
            if th["status"] not in ("OPEN", "UNRESOLVED"):
                continue
            msgs = self.board.messages(thread=th["id"])
            if len(msgs) < 2:
                continue
            threads.append({"thread": th["id"], "topic": th["topic"], "status": th["status"], "state": th["state"],
                            "msgs": [[m["id"], m["t"][11:16], m["f"], m["to"], m["k"], m["say"]] for m in msgs[-3:]]})
        packet = round_floats({
            "TIME": _hhmm(now), "WAKE": reasons or ["after reviews"], "REGIME": market.get("REGIME"),
            # The desk tape: what the lead's notes and chases may cite besides messages.
            "MARKET": {f: v for f, v in self._values(market).items() if f in LEAD_TAPE},
            "DATA_STATUS": (market.get("DATA") or {}).get("STATUS"), "TAPE": tape, "STALE": stale,
            "FAILURES": {s: notebooks[s]["failure"] for s in SPECIALISTS if notebooks.get(s, {}).get("failure")},
            "THREADS": threads, "DESK_PLAN": self.board.desk_plan(),
            "MANDATES": {s: notebooks.get(s, {}).get("mandate") for s in SPECIALISTS if notebooks.get(s, {}).get("mandate")},
            "DAY_CONTEXT": self.day.context() if self.day else None,
        })
        ideas = self._lead_ideas()
        packet["IDEAS"] = ideas or "none: no live ideas"
        ended = self._ideas_ended()
        if ended:
            # run5 09:30: the lead's brief still described i1 and i2 as live after both had ended.
            packet["IDEAS_ENDED"] = ended
        # 30 Oct: with no positions in its packet the lead escalated a trade that had closed at
        # 11:58 five times (12:03 to 14:27); it saw the manager's last view, not the close.
        packet["POSITIONS"] = round_floats(market.get("POSITIONS") or {}) or "none: no open trade"
        if market.get("CLOSED_TODAY"):
            packet["CLOSED_TODAY"] = market["CLOSED_TODAY"]
        ids = {t["thread"] for t in threads} | {m[0] for t in threads for m in t["msgs"]} | \
              {row[3] for row in tape.values() if row[3]} | self.mesh.idea_ids(ideas)
        self.board.put("last_lead", now.isoformat(timespec="seconds"))
        self.board.put("lead_due", False)
        try:
            dropped: list[str] = []
            rep = _ask(self.lead_llm, LEAD, packet, LeadReport, None, message_ids=ids,
                       dropped=dropped).model_dump(mode="json")
            # A question gets time to be answered before it is chased (a chase wakes its agent).
            young = now - timedelta(minutes=self.cfg.chase_after_min)
            fresh = [n for n in rep["chase"] if (m := self.board.message(n["re"] or "")) is not None
                     and datetime.fromisoformat(m["t"]) > young]
            if fresh:
                rep["chase"] = [n for n in rep["chase"] if n not in fresh]
                dropped.append(f"chase of {[n['re'] for n in fresh]}: asked under {self.cfg.chase_after_min} minutes ago")
            self._dropped("lead", dropped, now)
        except AgentOutputError as exc:
            log.warning("desk lead abstained: %s", exc)
            self.board.reject("lead", str(exc), now)
            return f"ABSTAIN: {exc}"
        self.board.set_desk_plan(rep["desk_plan"], now)
        for u in rep["threads"]:
            self.board.set_thread(u["thread"], status=u["status"], state=u["state"])
        self.board.post("lead", "BRIEF", rep["brief"], now, snap=self.mesh.snap(), to="opus")
        if rep.get("escalate"):
            self.board.post("lead", "ESCALATE", rep["escalate"], now, snap=self.mesh.snap(), to="opus")
            self._note_since(f"{_hhmm(now)} lead escalated: {rep['escalate']}")
        for n in rep["chase"]:
            try:
                self.board.post("lead", "ASK", n["say"], now, snap=self.mesh.snap(), to=n["to"], re=n["re"])
            except (ThreadLimit, KeyError) as exc:
                self.board.reject("lead", f"chase dropped: {exc}", now)
        return rep

    def lessons(self, market: dict, now: datetime, eod: dict) -> list[str] | None:
        """The lead's lessons at the close, from the day's DESK_LOG facts (`eod`) and its last
        working plan: context for the next mornings, not rules."""
        packet = round_floats({"TIME": _hhmm(now), "DESK_LOG": eod, "DESK_PLAN": self.board.desk_plan(),
                               "DAY_CONTEXT": self.day.context() if self.day else None})
        try:
            rep = _ask(self.lead_llm, LESSONS, packet, LeadLessons, None)
        except AgentOutputError as exc:
            log.warning("lessons not written: %s", exc)
            return None
        return rep.lessons

    def _dropped(self, agent: str, dropped: list[str], now: datetime) -> None:
        """What was dropped from an accepted reply, on the board's reject log."""
        if dropped:
            self.board.reject(agent, "kept; dropped " + "; ".join(dropped)[:900], now)

    # --- when to ask the head trader ---------------------------------------------------------------

    def _trigger(self, now: datetime, changes: dict, lead: dict | str | None) -> Trigger | None:
        t = now.time()
        if not self.board.get("opening_opus"):
            if t >= self.cfg.open_opus:
                return Trigger("OPENING", ["OPENING: set the day view, mandates, approve watches"])
            return None
        position = self.position_trigger()
        if position:
            return position
        if t < self.cfg.first_decision or t > self.cfg.last_decision:
            return None
        reasons = [f"{k} {a} -> {b}" for k, (a, b) in changes.items() if k in OPUS_LABELS]
        with self._lock:
            reasons += self._case
            self._case = []
        if isinstance(lead, dict) and lead.get("escalate"):
            reasons.append(f"ESCALATE: {lead['escalate']}")
        last = self._last_opus()
        if not self.board.get("first_decision"):
            reasons.append("FIRST: opening range complete")
        elif last is None or now - last >= timedelta(minutes=self.cfg.opus_every_min):
            reasons.append("HEARTBEAT: 30 minutes without a request")
        with self._lock:
            if self.challenge and now >= self.challenge[1]:
                reasons.append(f"CHALLENGE: devil tested {self.challenge[0]}")
            armed = self._armed_reasons()
            pending = [r for r in self.pending if not self._stale(r)]
            pending += [r for r in reasons if r not in pending]
            # An armed idea goes to the front of the line.
            self.pending = pending = armed + [r for r in pending if r not in armed]
            if not pending:
                return None
            if last is not None and now - last < timedelta(minutes=self.cfg.opus_gap_min):
                return None                                   # held until the gap has passed
            reasons, self.pending = pending, []
        return Trigger("DECISION", reasons)

    def _armed_reasons(self) -> list[str]:
        """A reason for each idea that armed since the head trader was last told. With an
        unanswered CHALLENGE from the specialist who owns its trigger's domain, the reason says so."""
        if self.ideas is None:
            return []
        out = []
        for idea in self.ideas.all("ARMED"):
            if idea.announced:
                continue
            spec = idea.spec
            r = f"IDEA {idea.id} ARMED{' by the head trader' if idea.manual else ''}: {spec['thesis']} {spec['family']}"
            owner = DOMAIN.get(spec["trigger"][0]["feature"].split(".", 1)[0]) if spec["trigger"] else None
            hit = next((u for u in self._stances(idea)[2] if u.split()[1] == owner), None)
            if hit:
                r += f" (unanswered CHALLENGE {hit.split()[0]} from {owner})"
            self.ideas.announce(idea.id)
            out.append(r)
        return out

    def _stale(self, reason: str) -> bool:
        """An idea's ARMED reason whose idea is no longer armed."""
        if self.ideas is None or not reason.startswith("IDEA "):
            return False
        idea = self.ideas.get(reason.split()[1])
        return idea is None or idea.status != "ARMED"

    def hold(self, trigger: Trigger) -> None:
        """A trigger that could not be served (a request is still open): ask again next minute."""
        with self._lock:
            if trigger.position:
                self.position_reasons += [r for r in trigger.reasons if r.startswith("POSITION")]
            self.pending += [r for r in trigger.reasons if r not in self.pending and not r.startswith("POSITION")]

    # --- the head trader's request -------------------------------------------------------------------

    def coverage(self, now: datetime) -> int:
        """Specialists with a non-abstained read less than `fresh_min` minutes old."""
        fresh = timedelta(minutes=self.cfg.fresh_min)
        return sum(1 for s in SPECIALISTS if not (nb := self.board.notebook(s)).get("failure")
                   and (at := nb.get("at")) and now - datetime.fromisoformat(at) <= fresh)

    def decide(self, trigger: Trigger, market: dict, ideas: dict[str, dict] | None, open_ids: set[str],
               now: datetime, book: dict | None = None, entries: str | None = None) -> CycleResult:
        """Ask the head trader. `ideas`: for each live idea, whether it can be entered now (True,
        or why not) and its regime-matrix fit (desk.runner.Desk.idea_offers); `entries` says why
        no entry is possible, if so. `book` is the desk's P&L and positions."""
        ideas = ideas or {}

        def idea_rows() -> list[dict]:
            rows = []
            for i in (self.ideas.live() if self.ideas else []):
                r = self._idea_row(i, ideas.get(i.id) or {"enterable": "not offered by the desk"})
                if trigger.kind == "OPENING" and r["enterable"] is True:
                    r["enterable"] = "no entry at the opening"
                if r["enterable"] is True and i.thread:
                    r["discussion"] = self._discussion(i)      # whoever decides reads the arguments
                rows.append(r)
            return rows
        rows = idea_rows()
        devil, case = None, None
        if trigger.kind == "DECISION":
            refreshed = self._run({s: ["REFRESH: the head trader is about to decide"] for s in SPECIALISTS}, market,
                                  now, older_than=timedelta(minutes=self.cfg.refresh_older_min))
            self.wait_lead()                          # a brief already being written
            lead = None
            if refreshed or self.board.get("lead_due"):
                lead = self._submit_lead(market, now, ["REFRESH: the head trader is about to decide"])
            case = next((r for r in trigger.reasons if r.startswith(("MOVE:", "LEVEL:"))), None)
            # The devil reads the specialists and the ideas, not the lead's new brief: it runs while
            # the lead writes, so the request waits for the slower of the two, not both.
            devil = self._devil(market, rows, now, case=case)
            # Objections on what can be entered get their answer before the head trader rules (the
            # devil used to speak last by construction: answered first on 4 of 42 enterable rows).
            for r in idea_rows():
                if r["enterable"] is True:
                    self._answer_objections(self.ideas.get(r["id"]), r, market, now)
            if lead is not None:
                lead.result()
            self._take_lead()                         # this request carries its brief
            rows = idea_rows()                        # with the devil's verdict and the answers
            devil = self._with_answer(devil, rows)
        self.offered = rows
        cand_ids = {r["id"] for r in rows if r["enterable"] is True}

        packet = self._desk_view(trigger, market, rows, open_ids, now,
                                 devil if devil is not None else _no_devil(trigger, case), book, entries)
        overridden = None
        try:
            decision = _ask(self.trader, HEAD_TRADER, packet, TraderDecision, cand_ids | set(open_ids))
        except AgentOutputError as exc:
            decision = TraderDecision(action=Action.NO_TRADE, candidate_id=None, size_choice=Size.NONE,
                                      thesis="Head trader reply failed validation.", invalidation="n/a")
            overridden = f"trader reply invalid: {exc}"
        if trigger.kind == "OPENING" and decision.action != Action.NO_TRADE:
            overridden = "no trade before the opening range is complete"
            decision = TraderDecision(action=Action.NO_TRADE, candidate_id=None, size_choice=Size.NONE,
                                      thesis=decision.thesis, invalidation=decision.invalidation,
                                      working_view=decision.working_view, approve=decision.approve)
        decision, overridden = guard(decision, cand_ids, set(open_ids), overridden)

        self.mesh.record_decision(decision.model_dump(mode="json"), now)
        self.board.put("last_opus", now.isoformat(timespec="seconds"))
        spot = self._values(market).get("PX.SPOT")
        if isinstance(spot, (int, float)):
            self.board.put("opus_spot", [_hhmm(now), spot])          # where MOVE measures from
        with self._kv_lock:
            self.board.put("since", [])
        self.board.put("seen", {s: self.board.notebook(s).get("msg") for s in (*SPECIALISTS, STRATEGIST, RISK, MANAGER)})
        if trigger.kind == "OPENING":
            self.board.put("opening_opus", now.isoformat(timespec="seconds"))
        else:
            self.board.put("first_decision", self.board.get("first_decision") or now.isoformat(timespec="seconds"))
        with self._lock:
            if self.challenge and any(r.startswith("CHALLENGE") for r in trigger.reasons):
                self.challenge = None
            self.pending = [r for r in self.pending if r not in trigger.reasons
                            and not r.startswith(("FIRST", "HEARTBEAT"))]
        views: dict[str, dict | str] = {s: nb for s, nb in self.board.notebooks().items() if s in SPECIALISTS and nb.get("stance")}
        if devil is not None:
            views["devil"] = devil
        shown = [r["id"] for r in packet.get("RECS") or []]
        approved = self._settle_recs(decision.approve, shown, set(open_ids), now)
        result = CycleResult(now, views, decision, overridden, {"trader": packet_hash(packet)}, approved)
        if self.journal_dir:
            _journal(result, packet, self.journal_dir, market)
        return result

    def _devil(self, market: dict, rows: list[dict], now: datetime, case: str | None = None) -> dict | str | None:
        """The devil attacks the idea the head trader is most likely to take: one it challenged,
        else the most recently armed, else the tracked one closest to arming (most trigger
        conditions holding, then the longest hold). Its attack goes on the idea's thread.
        On a `case` (MOVE or LEVEL while the desk is flat) it argues FOR the live idea that trades
        the move's direction instead (armed first); with none, the strategist was woken to propose."""
        with self._lock:
            wanted = self.challenge[0] if self.challenge else None
        target = next((r for r in rows if r["id"] == wanted), None)
        if case:
            up = "+" in case.split("spot ", 1)[1][:2] if case.startswith("MOVE") else "above" in case
            fits = [r for r in rows if r.get("direction") == ("BULL" if up else "BEAR")]
            target = max(fits, key=lambda r: (r["status"] == "ARMED", r["since"], r["id"])) if fits else None
            if target is None:
                return None
        elif target is None:
            armed = [r for r in rows if r["status"] == "ARMED"]
            tracked = [r for r in rows if r["status"] == "TRACKED"]
            if armed:
                target = max(armed, key=lambda r: (r["since"], r["id"]))
            elif tracked:
                hold = {i.id: i.hold["trigger"] for i in self.ideas.live()}
                target = max(tracked, key=lambda r: (sum(1 for c in r["trigger"] if isinstance(c, list) and c[4]), hold.get(r["id"], 0)))
        if target is None:
            return None
        p = round_floats(section_packet({**market, "TOP_CANDIDATE": target}, "devil"))
        wake = [f"CASE FOR: {case}. Argue FOR trading TOP_CANDIDATE now"] if case else ["ATTACK the idea in TOP_CANDIDATE"]
        p["DESK"] = round_floats(self.mesh.lens("devil", market, [], wake=wake, values=self._values(market),
                                                read=self._read("devil"), closed=self._closed_threads()))
        try:
            dropped: list[str] = []
            view = _ask(self.analyst, f"{RULES}\n\n{ROLES['devil']}", p, ANALYST_SCHEMAS["devil"],
                        {target["id"]}, message_ids=self.mesh.visible_ids(p["DESK"], [target]),
                        dropped=dropped).model_dump(mode="json")
            self._dropped("devil", dropped, now)
        except AgentOutputError as exc:
            self.mesh.record_abstain("devil", str(exc), now)
            return f"ABSTAIN: {exc}"
        self._mark_read("devil", p["DESK"])
        mid = self.mesh.record_view("devil", view, p, now, re=target.get("thread"))
        self.ideas.update(target["id"], devil={"c": view["conviction"], "ref": view["strongest_objection_ref"],
                                               "msg": mid, "t": _hhmm(now), **({"case": "FOR"} if case else {})})
        return {**view, "case": "FOR"} if case else view

    def _discussion(self, idea: Idea) -> list[dict]:
        """Each seat's latest support or challenge on an idea, in full, with the answer to it."""
        msgs = self.board.messages(thread=idea.thread)
        answers = {m["re"]: m for m in msgs if m["k"] == "ANSWER"}
        latest = {m["f"]: m for m in msgs if m["k"] in ("SUPPORT", "CHALLENGE") and m["f"] != idea.by}
        out = []
        for who, m in sorted(latest.items()):
            row = {"id": m["id"], "t": m["t"][11:16], "from": who, "kind": m["k"], "say": m["say"]}
            a = answers.get(m["id"])
            if a:
                row["answer"] = {"t": a["t"][11:16], "from": a["f"], "say": a["say"]}
            out.append(row)
        return out

    def _objections(self, idea: Idea) -> list[dict]:
        """What is still unanswered on an idea: each seat's latest challenge, and the devil's attack
        where it posted no challenge of its own (not its case FOR a trade)."""
        msgs = self.board.messages(thread=idea.thread)
        by = {m["id"]: m for m in msgs}
        out = [by[u.split()[0]] for u in self._stances(idea)[2] if u.split()[0] in by]
        devil = idea.devil or {}
        attack = by.get(devil.get("msg"))
        if attack and devil.get("case") != "FOR":
            answered = {m["re"] for m in msgs if m["f"] == idea.by}
            later = any(m["f"] == "devil" and m["k"] == "CHALLENGE" and int(m["id"][1:]) > int(attack["id"][1:]) for m in msgs)
            if not later and attack["id"] not in answered:
                out.append(attack)
        return out

    def _answer_objections(self, idea: Idea, row: dict, market: dict, now: datetime) -> None:
        """The idea's author answers what is open on it. It can only answer here: the idea stays as
        it is for the head trader to rule on, and these objections no longer wake it afterwards
        (nine replays: 107 of 167 kills and replacements followed a devil objection)."""
        objections = self._objections(idea) if idea and idea.thread else []
        if not objections:
            return
        slim = {k: row[k] for k in ("id", "thesis", "family", "direction", "status", "legs", "trigger", "invalidation",
                                    "target", "why", "cand") if k in row}
        p = round_floats({"TIME": _hhmm(now), "IDEA": slim,
                          "OBJECTIONS": [{"id": m["id"], "t": m["t"][11:16], "from": m["f"], "say": m["say"]}
                                         for m in objections],
                          "TAPE": self.mesh.lens(STRATEGIST, market, [], wake=[], values=self._values(market))["TAPE"],
                          **section_packet(market, STRATEGIST)})
        p.pop("MENU", None)
        ids = {m["id"] for m in objections}
        dropped: list[str] = []
        try:
            rep = _ask(self.strategist_llm, OBJECTION_ANSWER, p, ObjectionReply, None, message_ids=ids,
                       dropped=dropped).model_dump(mode="json")
        except AgentOutputError as exc:
            log.warning("objections on %s not answered: %s", idea.id, exc)
            self.board.reject(STRATEGIST, f"objections on {idea.id} not answered: {exc}", now)
            return
        self._dropped(STRATEGIST, dropped, now)
        values = self._values(market)
        by = {m["id"]: m for m in objections}
        for n in rep["post"]:
            if n["k"] == "ANSWER" and n["re"] in by:
                self.board.post(STRATEGIST, "ANSWER", n["say"], now, snap=self.mesh.snap(), to=by[n["re"]]["f"], re=n["re"],
                                refs={f: round_floats(values.get(f)) for f in n["refs"]})
        self._mark_ids(STRATEGIST, ids)

    def _with_answer(self, devil: dict | str | None, rows: list[dict]) -> dict | str | None:
        """The devil's attack with the strategist's reply to it, when it has one."""
        if not isinstance(devil, dict) or devil.get("case") == "FOR":
            return devil
        idea = self.ideas.get(devil.get("target_candidate_id")) if self.ideas else None
        if idea is None or not idea.thread or not idea.devil:
            return devil
        msgs = self.board.messages(thread=idea.thread)
        start = int(idea.devil["msg"][1:])
        mine = {m["id"] for m in msgs if m["f"] == "devil" and int(m["id"][1:]) >= start}
        said = [m["say"] for m in msgs if m["k"] == "ANSWER" and m["re"] in mine]
        return {**devil, "answer": said} if said else devil

    def _desk_view(self, trigger: Trigger, market: dict, rows: list[dict], open_ids: set[str], now: datetime,
                   devil: dict | str | None, book: dict | None = None, entries: str | None = None) -> dict:
        notebooks = self.board.notebooks()
        seen = self.board.get("seen", {})
        desk = {}
        for s in SPECIALISTS:
            nb = notebooks.get(s, {})
            desk[s] = {"stance": nb.get("stance"), "c": nb.get("c"), "t": nb.get("t"),
                       "changed": nb.get("msg") != seen.get(s), "view": nb.get("view"),
                       **({"mandate": nb["mandate"]} if nb.get("mandate") else {}),
                       **({"paused": True} if nb.get("paused") else {}),
                       **({"failure": nb["failure"]} if nb.get("failure") else {})}
        for seat in (STRATEGIST, RISK, MANAGER):
            nb = notebooks.get(seat, {})
            if nb.get("t"):
                desk[seat] = {"stance": nb.get("stance"), "c": nb.get("c"), "t": nb.get("t"), "view": nb.get("view"),
                              "changed": nb.get("msg") != seen.get(seat)}
        brief = next((m for m in reversed(self.board.messages()) if m["k"] == "BRIEF"), None)
        status = (market.get("DATA") or {}).get("STATUS") or {}
        stale = [k for k, v in status.items() if v != "OK"]
        live = [w for w in self.watches.all() if w.status in ("LIVE", "PROPOSED")]
        packet = {
            "HEADER": {"KIND": trigger.kind, "TIME": _hhmm(now), "SNAP": self.mesh.snap(),
                       "TRIGGER": [self._as_of_now(r) for r in trigger.reasons],
                       "DATA_HEALTH": "STALE: " + ", ".join(stale) if stale else "OK",
                       "ENTRIES": entries or "OPEN"},
            # Python's P&L and positions: day P&L against the stop and the target, each position's MTM.
            "BOOK": book,
            # What the market did while the desk watched: a missed move is a cost too.
            "MOVE": self._move(market, now),
            "SINCE_YOU_LOOKED": self._since() + self._wall_moves(market, now),
            "DESK": {**desk, "COVERAGE": self.coverage(now)},
            "DESK_PLAN": self.board.desk_plan(),
            "BRIEF": {"t": brief["t"][11:16], "id": brief["id"], "text": brief["say"]} if brief else None,
            "DESK_FACTS": self._desk_facts(market, now),
            "DEVIL": devil,
            "WATCHES": [[w.id, w.owner, w.feature, w.op, w.thr_ref or w.threshold, w.status, w.note] for w in live],
            "REGIME": market.get("REGIME"),
            "IDEAS": rows,
            # Open trades with their cards' live state, and the trade manager's recommendations.
            "POSITIONS": market.get("POSITIONS") or {},
            "RECS": [{k: v for k, v in r.items() if k not in ("msg", "status")} for r in self.recs()
                     if r["status"] == "PENDING" and r["position"] in open_ids],
            # Every feature of the minute, for citing and for invalidation conditions (scripts.trader
            # show feature gives its history).
            "MARKET": {k: v for k, v in market.items() if not k.startswith("HIST_")
                       and k not in ("REGIME", "DATA", "VENDOR", "MENU", "POSITIONS", "CLOSED_TODAY")},
            "OPEN_POSITIONS": sorted(open_ids),
        }
        if self.day:
            packet.update(self.day.round_context(set(open_ids)))
        return round_floats(packet)

    def _as_of_now(self, reason: str) -> str:
        """A trigger reason as of the packet: an idea's ARMED reason says so if the idea has since
        left ARMED (replay 30 Oct, 2 Nov: i4 armed 10:26, the request started 10:28, and the
        strategist's kill landed while the desk was refreshing for it)."""
        if self.ideas is None or not reason.startswith("IDEA ") or " ARMED" not in reason:
            return reason
        idea = self.ideas.get(reason.split()[1])
        if idea is None or idea.status == "ARMED" or not idea.history:
            return reason
        t, st, note = idea.history[-1]
        return f"{reason} [since then {st}: {note[:80]}]"

    def _stale_specialists(self, now: datetime) -> list[str]:
        """Specialists with no read, a failed one, or none for a heartbeat and 5 minutes."""
        notebooks = self.board.notebooks()
        stale_after = timedelta(minutes=self.cfg.heartbeat_min + 5)
        out = []
        for s in SPECIALISTS:
            nb = notebooks.get(s, {})
            at = datetime.fromisoformat(nb["at"]) if nb.get("at") else None
            if nb.get("failure") or at is None or now - at > stale_after:
                out.append(s)
        return out

    def _unanswered_asks(self, now: datetime) -> list[list]:
        """ASKs to one agent on an open thread, older than chase_after_min, with nothing posted by
        that agent on the thread since: [id, HH:MM, from, to] (the last 6)."""
        young = now - timedelta(minutes=self.cfg.chase_after_min)
        out = []
        for th in self.board.threads(status="OPEN"):
            msgs = self.board.messages(thread=th["id"])
            for m in msgs:
                if m["k"] != "ASK" or not m["to"] or datetime.fromisoformat(m["t"]) > young:
                    continue
                if not any(int(x["id"][1:]) > int(m["id"][1:]) and x["f"] == m["to"] for x in msgs):
                    out.append([m["id"], m["t"][11:16], m["f"], m["to"]])
        return out[-6:]

    def _desk_facts(self, market: dict, now: datetime) -> dict:
        """The facts the head trader used to get only through the lead's brief (H1): ideas that
        ended today, trades closed today, stale specialists, questions left unanswered."""
        return {"IDEAS_ENDED_TODAY": self._ideas_ended() or "none",
                "CLOSED_TODAY": market.get("CLOSED_TODAY") or "none",
                "STALE": self._stale_specialists(now) or "none",
                "UNANSWERED_ASKS": self._unanswered_asks(now) or "none"}

    def _move(self, market: dict, now: datetime) -> dict | None:
        """Spot now against the day's first snapshot and the last request, in points and in a day's
        SD (spot x ATM IV / sqrt(252))."""
        values = self._values(market)
        spot, iv = values.get("PX.SPOT"), values.get("OC.ATM_IV")
        snaps = self.mesh.snapshots
        if not isinstance(spot, (int, float)) or not isinstance(iv, (int, float)) or iv <= 0:
            return None
        sd = day_sd(spot, iv)
        out = {"DAY_SD_PTS": sd}
        first = snaps.items[0]["v"].get("PX.SPOT") if snaps and snaps.items else None
        if isinstance(first, (int, float)):
            out.update(SINCE_OPEN_PTS=spot - first, SINCE_OPEN_SD=(spot - first) / sd)
        ref = self.board.get("opus_spot")
        if ref:
            out.update(LAST_REQUEST=ref[0], SINCE_LAST_REQUEST_PTS=spot - ref[1], SINCE_LAST_REQUEST_SD=(spot - ref[1]) / sd)
        return out

    def _wall_moves(self, market: dict, now: datetime) -> list[str]:
        last = self._last_opus()
        moves = (market.get("HIST_OC") or {}).get("WALL_MOVES") or []
        cut = _hhmm(last) if last else "00:00"
        return [f"{t} {name} {a} -> {b}" for t, name, a, b in moves if t > cut]

    # --- after an entry ---------------------------------------------------------------------------------

    def position_watches(self, decision: TraderDecision, candidate_id: str, market: dict, now: datetime,
                         extra: list[dict] = ()) -> list[Watch]:
        """The head trader's invalidation conditions and `extra` (the entered idea's invalidation)
        as POSITION watches, owned by the domain's specialist."""
        values = self._values(market)
        out = []
        for c in [c.model_dump() for c in decision.inval] + [dict(c) for c in extra]:
            owner = DOMAIN.get(c["feature"].split(".", 1)[0], "price")
            try:
                num = float(c["threshold"])
                kw: dict[str, Any] = {"threshold": num}
            except ValueError:
                kw = {"thr_ref": c["threshold"]}
            try:
                # rearm=each: if the head trader holds on, a fresh break after it clears asks again.
                out.append(self.watches.add(owner, c["feature"], c["op"], values, now, priority="POSITION",
                                            position=candidate_id, note=f"invalidation of {candidate_id}",
                                            rearm="each", lifetime_min=None, **kw))
            except ValueError as exc:
                self.board.reject("opus", f"invalidation watch dropped: {exc}", now)
        return out

    # --- trade ideas: the strategist, and each idea as the desk sees it -----------------------------

    def _stances(self, idea: Idea) -> tuple[list[str], list[str], list[str]]:
        """Who supports and who challenges the idea (each agent's latest on its thread), and the
        challenges its author has not answered, as "m52 price"."""
        if not idea.thread:
            return [], [], []
        msgs = self.board.messages(thread=idea.thread)
        latest = {m["f"]: m for m in msgs if m["k"] in ("SUPPORT", "CHALLENGE") and m["f"] != idea.by}
        answered = {m["re"] for m in msgs if m["f"] == idea.by}
        return (sorted(a for a, m in latest.items() if m["k"] == "SUPPORT"),
                sorted(a for a, m in latest.items() if m["k"] == "CHALLENGE"),
                [f"{m['id']} {a}" for a, m in sorted(latest.items()) if m["k"] == "CHALLENGE" and m["id"] not in answered])

    def _idea_row(self, idea: Idea, info: dict | None = None) -> dict:
        """One idea for a packet: its conditions with their values now, the desk on it, and the
        priced candidate. Every number is Python's."""
        spec, c = idea.spec, idea.cand
        support, challenge, unanswered = self._stances(idea)

        def conds(now_rows, part):
            return now_rows or [[x["feature"], x["op"], x["threshold"], None, None] for x in spec[part]]
        row = {"id": idea.id, "thesis": spec["thesis"], "family": spec["family"], "direction": spec["direction"],
               "status": idea.status, "since": idea.since, **(info or {}),
               "legs": [f"{l['action']} {l['side']} @{l['at']}" + (f" {l['steps']:+d}" if l.get("steps") else "")
                        for l in spec["legs"]],
               "trigger": conds(idea.trig, "trigger") or "none: arms at once",
               "invalidation": conds(idea.inval_now, "invalidation"),
               "target": conds(idea.target_now, "target") or "none: the family's rule", "why": spec["why"], "by": idea.by,
               "thread": idea.thread, "support": support, "challenge": challenge, "unanswered": unanswered,
               "devil": idea.devil,
               "cand": None if c is None else {
                   "candidate_id": c["candidate_id"], "net_premium": c["net_premium"],
                   "max_loss": c["max_loss"], "costs": c["costs"],
                   "legs": [f"{l['action']} {l['strike']:.0f}{l['side']} @{l['price']:.2f}" for l in c["legs"]],
                   "today": agent_today(c["today"]), "card": c.get("card")},
               "issue": idea.issue,
               # Wall anchors fixed at the strikes the idea was first built on (desk.ideas.freeze).
               "walls": idea.frozen or None}
        return {k: v for k, v in row.items() if v is not None and v != []}

    def _strategist_ideas(self) -> dict:
        ideas = self.ideas.all()
        live = [i for i in ideas if i.status in LIVE]
        revised = {i.spec.get("revises") for i in ideas} - {None}
        done = [{"id": i.id, "status": i.status, "thesis": i.spec["thesis"], "family": i.spec["family"],
                 "note": i.reject or (i.history[-1][2] if i.history else None),
                 # A rejected idea may be revised once: say whether this one still can.
                 **({"revisable": not (i.spec.get("revises") or i.id in revised)} if i.status == "REJECTED" else {})}
                for i in ideas if i.status not in LIVE and i.status != "ENTERED"][-5:]
        out = {"LIVE": [self._idea_row(i) for i in ideas if i.status in (*LIVE, "ENTERED")], "DONE": done,
               "SLOTS": max(self.ideas.max_live - len(live), 0)}
        if self.ideas.max_per_day is not None:
            out["LEFT_TODAY"] = max(self.ideas.max_per_day - len(ideas), 0)
        return out

    def _lead_ideas(self) -> list[dict]:
        if self.ideas is None:
            return []
        out = []
        for i in self.ideas.all():
            if i.status not in (*LIVE, "ENTERED"):
                continue
            support, challenge, unanswered = self._stances(i)
            trig = i.trig or [[x["feature"], x["op"], x["threshold"], None, None] for x in i.spec["trigger"]]
            row = {"id": i.id, "thesis": i.spec["thesis"], "family": i.spec["family"], "status": i.status,
                   "trigger": trig or "none: arms at once",
                   "thread": i.thread, "support": support, "challenge": challenge, "unanswered": unanswered}
            out.append({k: v for k, v in row.items() if v not in (None, [])})
        return out

    def _ideas_ended(self) -> list[list]:
        """Every idea that ended today (REJECTED, DEAD, CLOSED): [id, status, HH:MM, why]."""
        if self.ideas is None:
            return []
        return [[i.id, i.status, i.history[-1][0], (i.reject or i.history[-1][2])[:120]]
                for i in self.ideas.all() if i.status in ("REJECTED", "DEAD", "CLOSED") and i.history]

    def _run_manager(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        """The trade manager's call: its read of the open trades and up to 2 recommendations, each
        put to the head trader at once (a position event, not held by the gap)."""
        positions = market.get("POSITIONS") or {}
        if not positions:
            return "ABSTAIN: no open trade"
        values = self._values(market)
        p: dict[str, Any] = {}
        if self.day:
            ctx = self.day.context(brief=True)
            if ctx:
                p["DAY_CONTEXT"] = round_floats(ctx)
        p.update(round_floats(section_packet(market, MANAGER)))
        ideas = [i for i in (self.ideas.all() if self.ideas else []) if i.position in positions]
        rows = [self._idea_row(i) for i in ideas]
        if rows:
            p["IDEAS"] = round_floats(rows)
        p["DESK"] = round_floats(self.mesh.lens(MANAGER, market, SECTIONS[MANAGER], wake=reasons, values=values,
                                                read=self._read(MANAGER), closed=self._closed_threads()))
        pending = [r for r in self.recs() if r["status"] == "PENDING"]
        if pending:
            p["DESK"]["MY_PENDING_RECS"] = pending
        dropped: list[str] = []
        try:
            rep = _ask(self.manager_llm, f"{RULES}\n\n{TRADE_MANAGER}", p, ManagerReply, None,
                       message_ids=self.mesh.visible_ids(p["DESK"], rows), dropped=dropped).model_dump(mode="json")
        except AgentOutputError as exc:
            self._dropped(MANAGER, dropped, now)
            log.warning("trade manager abstained: %s", exc)
            self.mesh.record_abstain(MANAGER, str(exc), now)
            return f"ABSTAIN: {exc}"
        self._mark_read(MANAGER, p["DESK"])
        # The numbers are Python's, stamped next to the review; the manager writes the thesis read.
        rep["rationale"] = f"{rep['rationale']} " + " ".join(position_line(c, pos) for c, pos in positions.items())
        self.mesh.record_view(MANAGER, rep, p, now)
        known = level_values(values)
        allowed = packet_numbers(p)
        for rec in rep["recs"]:
            try:
                self._add_rec(rec, positions, known, allowed, values, now)
            except ValueError as exc:
                dropped.append(f"rec {rec['position']} {rec['action']}: {exc}")
        self._dropped(MANAGER, dropped, now)
        return rep

    def _add_rec(self, rec: dict, positions: dict, known: dict, allowed: set[float], values: dict,
                 now: datetime) -> None:
        """Check a recommendation and put it to the head trader."""
        if rec["action"] == "HOLD":
            return
        if rec["position"] not in positions:
            raise ValueError("not an open trade")
        out = {"position": rec["position"], "action": rec["action"], "why": rec["why"]}
        if rec["action"] in ("TIGHTEN", "RAISE_TARGET"):
            ref = rec.get("level")
            if ref is None:
                raise ValueError("needs a level")
            try:
                value = float(str(ref).replace(",", ""))
                if round(value, 6) not in allowed:
                    raise ValueError(f"level {ref} is not a number in the packet")
            except ValueError as exc:
                if "not a number" in str(exc):
                    raise
                fid = resolve(ref, set(known))
                if fid is None:
                    raise ValueError(f"{ref} is not a price level")
                value = known[fid]
            out.update(level=str(ref), value=value)
        if rec["action"] == "BOOK":
            lots = positions[rec["position"]].get("LOTS", 1)
            if not rec.get("lots") or lots < 2:
                raise ValueError("BOOK needs lots, and a trade of 2 or more lots (on a 1-lot trade, use EXIT)")
            out["lots"] = rec["lots"]
        with self._kv_lock:
            recs = self.board.get("recs", [])
            rid = f"r{len(recs) + 1}"
            idea = next((i for i in (self.ideas.all() if self.ideas else []) if i.position == rec["position"]), None)
            mid = self.board.post(MANAGER, "CLAIM", f"{rid} {rec['action']} {rec['position']}: {rec['why']} "
                                  f"{position_line(rec['position'], positions[rec['position']])}", now,
                                  snap=self.mesh.snap(), re=idea.thread if idea else None)
            recs.append({"id": rid, **out, "status": "PENDING", "at": now.isoformat(timespec="seconds"), "msg": mid})
            self.board.put("recs", recs)
        with self._lock:
            self.position_reasons.append(f"MANAGER {rid}: {rec['action']} {rec['position']}: {rec['why']}")

    def recs(self) -> list[dict]:
        """The trade manager's recommendations today, with their status (PENDING, APPROVED, REJECTED,
        LAPSED) and, once carried out, what was done."""
        return self.board.get("recs", [])

    def rec_done(self, rid: str, done: str, now: datetime) -> None:
        with self._kv_lock:
            recs = self.board.get("recs", [])
            for r in recs:
                if r["id"] == rid:
                    r["done"] = done
            self.board.put("recs", recs)

    def _settle_recs(self, approve: list[str], shown: list[str], open_ids: set[str], now: datetime) -> list[dict]:
        """After a decision: approved recs go to Python; the rest shown are rejected; pending ones on
        closed trades or older than rec_expiry_min lapse."""
        approved = []
        with self._kv_lock:
            recs = self.board.get("recs", [])
            for r in recs:
                if r["status"] != "PENDING":
                    continue
                if r["id"] in approve and r["id"] in shown:
                    r["status"] = "APPROVED"
                    approved.append(dict(r))
                elif r["id"] in shown:
                    r["status"] = "REJECTED"
                elif r["position"] not in open_ids or \
                        now - datetime.fromisoformat(r["at"]) >= timedelta(minutes=self.cfg.rec_expiry_min):
                    r["status"] = "LAPSED"
            self.board.put("recs", recs)
        return approved

    def _run_risk(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        """The risk officer's call: a Trade Card for each armed idea (desk.card):
        its levels picked from the idea's priced LEVELS, checked and stored on the idea, which
        Python prices from the next minute (or at once before a request), and posted on its thread."""
        values = self._values(market)
        ideas = [i for i in self.ideas.all("ARMED") if i.cand] if self.ideas else []
        if not ideas:
            return "ABSTAIN: no armed idea to check a card for"
        p: dict[str, Any] = {}
        if self.day:
            ctx = self.day.context(brief=True)
            if ctx:
                p["DAY_CONTEXT"] = round_floats(ctx)
        p.update(round_floats(section_packet(market, RISK)))
        rows = [{**self._idea_row(i), "levels": i.levels, **({"your_card": {k: v for k, v in i.card_set.items()
                                                                          if k not in ("msg",)}} if i.card_set else {})}
                for i in ideas]
        p["IDEAS"] = round_floats(rows)
        p["DESK"] = round_floats(self.mesh.lens(RISK, market, SECTIONS[RISK], wake=reasons, values=values,
                                                read=self._read(RISK), closed=self._closed_threads()))
        self._kv_merge("tried", {RISK: now.isoformat(timespec="seconds")})
        self._kv_merge("risk_tried", {i.id: now.isoformat(timespec="seconds") for i in ideas if not i.card_set})
        dropped: list[str] = []
        try:
            rep = _ask(self.risk_llm, f"{RULES}\n\n{RISK_OFFICER}", p, RiskOfficerReply, None,
                       message_ids=self.mesh.visible_ids(p["DESK"], rows), dropped=dropped).model_dump(mode="json")
        except AgentOutputError as exc:
            self._dropped(RISK, dropped, now)
            log.warning("risk officer abstained: %s", exc)
            self.mesh.record_abstain(RISK, str(exc), now)
            return f"ABSTAIN: {exc}"
        self._mark_read(RISK, p["DESK"])
        self.mesh.record_view(RISK, rep, p, now)
        for card in rep["cards"]:
            try:
                self._set_card(card, values, p, now)
            except ValueError as exc:
                dropped.append(f"card {card['idea']}: {exc}")
        self._dropped(RISK, dropped, now)
        self.board.put("lead_due", True)
        return rep

    def _set_card(self, card: dict, values: dict, packet: dict, now: datetime) -> None:
        """Check one card's levels (a price level by feature id, or a number copied from the packet;
        each on the idea's side of spot is Python's to check when it prices it) and store it."""
        idea = self.ideas.get(card["idea"])
        if idea is None or idea.status != "ARMED" or not idea.cand:
            raise ValueError("not an armed idea with a candidate")
        d = idea.cand["direction"]
        known = {**level_values(idea.values(values)), **{r[0]: r[1] for r in idea.levels}}
        allowed = packet_numbers(packet)

        def level(ref: str | None) -> tuple[float | None, str | None]:
            if ref is None:
                return None, None
            try:
                num = float(str(ref).replace(",", ""))
            except ValueError:
                fid = resolve(ref, set(known))
                if fid is None:
                    raise ValueError(f"{ref} is not a price level in LEVELS")
                return known[fid], fid
            if round(num, 6) not in allowed:
                raise ValueError(f"level {ref} is not a number in the packet")
            return num, str(ref)
        out: dict[str, Any] = {"verdict": card["verdict"], "why": card["why"], "lots": card["lots"],
                               "time_limit_min": card.get("time_limit_min"), "src": {}}
        if out["time_limit_min"] is None:
            out.pop("time_limit_min")
        names = {"stop": "stop_below" if d == "BULL" else "stop_above"} if d in ("BULL", "BEAR") else {}
        for field_, ref in (("stop", card.get("stop")), ("stop_below", card.get("stop_below")),
                            ("stop_above", card.get("stop_above")), ("t1", card.get("t1")), ("t2", card.get("t2"))):
            value, src = level(ref)
            if value is None:
                continue
            key = names.get(field_, field_)
            if d in ("BULL", "BEAR") and key in ("stop_below", "stop_above") and key != names["stop"]:
                raise ValueError(f"a {d} card has one stop: give it as stop")
            if d not in ("BULL", "BEAR") and key in ("stop", "t1", "t2"):
                raise ValueError(f"a {d} card takes stop_below and stop_above only")
            out[key] = value
            out["src"]["stop" if key.startswith("stop") else key] = src
        why = card["why"]
        mid = self.board.post(RISK, "CLAIM", f"{idea.id} card {card['verdict']} {card['lots']}: {why}", now,
                              snap=self.mesh.snap(), re=idea.thread,
                              refs={f: round_floats(values.get(f)) for f in out["src"].values() if f in values})
        self.ideas.set_card(idea.id, out, now, msg=mid)

    def _run_strategist(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        """The strategist's call: its read, then kills, at most one new idea (posted as an IDEA on
        the board, which starts the idea's thread) and its posts. Python builds the idea next minute."""
        values = self._values(market)
        # Slowest-changing first, so the model's prefix cache reaches past the prompt (run6: it
        # stopped at 4,096 of ~10,700 tokens): the plan's levels, the day's plan with its live parts
        # (level sides, today's ranges) last, the head trader's notes, the minute's market, the desk.
        p: dict[str, Any] = {k: market[k] for k in ("PLAN_LEVELS",) if k in market}
        if self.day:
            ctx = self.day.context()
            if ctx:
                live = {k: ctx.pop(k) for k in ("lv", "today") if k in ctx}
                p["DAY_CONTEXT"] = {**ctx, **live}
            p["HEAD_TRADER"] = self.day.trader_notes()
        p.update(round_floats(section_packet(market, STRATEGIST)))
        p["IDEAS"] = round_floats(self._strategist_ideas())
        # Its idea rows list the challenges it has not answered: it gets to read them.
        owed = {u.split()[0] for row in p["IDEAS"]["LIVE"] for u in row.get("unanswered", [])}
        p["DESK"] = round_floats(self.mesh.lens(STRATEGIST, market, SECTIONS[STRATEGIST], wake=reasons, values=values,
                                                read=self._read(STRATEGIST), wanted=owed,
                                                closed=self._closed_threads()))
        watches = self._my_watches(STRATEGIST)
        if watches:
            p["DESK"]["MY_WATCHES"] = watches
        mine = {i.id for i in self.ideas.live() if i.by == STRATEGIST}

        dropped: list[str] = []

        def check(reply: StrategistReply) -> None:
            """A kill of an idea that is not its own is dropped. A `revises` or `replaces` that does
            not apply is dropped and the idea goes in as a new one (run5/run6: "a rejected idea may
            be revised once" cost a whole second call twice). An idea over the live cap bounces
            once: the idea is the strategist's product and the fix (replaces) is its to make."""
            bad = [k for k in reply.kill if k not in mine]
            if bad:
                reply.kill = [k for k in reply.kill if k in mine]
                dropped.append(f"kill {bad}: not live ideas of yours")
            if reply.idea:
                err = self.ideas.check_new(reply.idea.model_dump(mode="json"), STRATEGIST, reply.kill)
                if err and err.startswith(("revises ", "replaces ")):
                    setattr(reply.idea, err.split()[0], None)
                    dropped.append(f"idea {err}; taken as a new idea")
                    err = self.ideas.check_new(reply.idea.model_dump(mode="json"), STRATEGIST, reply.kill)
                if err:
                    raise AgentOutputError(f"idea: {err}")
        try:
            rep = _ask(self.strategist_llm, f"{RULES}\n\n{STRATEGIST_ROLE}", p, StrategistReply, None,
                       message_ids=self.mesh.visible_ids(p["DESK"], p["IDEAS"]["LIVE"]), check=check,
                       dropped=dropped).model_dump(mode="json")
            self._dropped(STRATEGIST, dropped, now)
        except AgentOutputError as exc:
            log.warning("strategist abstained: %s", exc)
            self.mesh.record_abstain(STRATEGIST, str(exc), now)
            return f"ABSTAIN: {exc}"
        self._mark_read(STRATEGIST, p["DESK"])
        for k in rep["kill"]:
            try:
                self.ideas.kill(k, now, STRATEGIST)
            except ValueError as exc:
                self.board.reject(STRATEGIST, f"kill dropped: {exc}", now)
        self.mesh.record_view(STRATEGIST, rep, p, now)
        self._add_watches(STRATEGIST, rep, values, now, before_opening=not self.board.get("opening_opus"))

        def start_thread(idea: Idea) -> str:
            """The IDEA message that starts the idea's thread; to the whole desk, so every inbox has it."""
            spec = idea.spec
            refs = list(dict.fromkeys([*spec["refs"], *(l["at"] for l in spec["legs"]), *condition_features(spec)]))
            mid = self.board.post(STRATEGIST, "IDEA", f"{idea.id} {describe(spec)}", now, snap=self.mesh.snap(),
                                  c=rep["conviction"], refs={f: round_floats(values.get(f)) for f in refs})
            self.board.set_thread(mid, topic=f"{idea.id} {spec['thesis']} {spec['family']}")
            return mid
        if rep["idea"]:
            try:
                idea = self.ideas.propose(STRATEGIST, rep["idea"], now, start_thread=start_thread)
                spec = idea.spec
                self._note_since(f"{_hhmm(now)} strategist proposed {idea.id} {spec['thesis']} {spec['family']}")
            except ValueError as exc:
                self.board.reject(STRATEGIST, f"idea dropped: {exc}", now)
        return rep


def position_line(cid: str, p: dict) -> str:
    """A position's numbers in one fixed line (Python's), stamped next to the trade manager's
    review and recommendations, e.g. "[i6 1 lot | net 545.75 peak 1454.0 | T1 28.1 pts | stop
    41.95 pts | 6.1 min left | T1 done: no]"."""
    nxt = "T2" if p.get("T1_DONE") else "T1"
    parts = [f"{p.get('IDEA') or cid} {p.get('LOTS')} lot", f"net {p.get('NET_MTM')} peak {p.get('PEAK')}"]
    if p.get("TO_TARGET_PTS") is not None:
        parts.append(f"{nxt} {p['TO_TARGET_PTS']} pts")
    if p.get("TO_STOP_PTS") is not None:
        parts.append(f"stop {p['TO_STOP_PTS']} pts")
    if p.get("TIME_LEFT_MIN") is not None:
        parts.append(f"{p['TIME_LEFT_MIN']} min left")
    parts.append(f"T1 done: {'yes' if p.get('T1_DONE') else 'no'}")
    return "[" + " | ".join(parts) + "]"
