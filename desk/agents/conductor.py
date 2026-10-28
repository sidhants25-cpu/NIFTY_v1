"""The mesh desk: agents wake for a reason, and the head trader is asked when something changed.

Every minute, after the snapshot, `observe` (Python only, never waits on a model):
  1. head-trader orders posted since the last minute are applied (mandates, pauses, watch
     approvals, devil challenges); tasks reach their agent through its inbox
  2. watches are checked against the snapshot (desk.watches); a position's invalidation
     watch firing is available at once through `position_trigger`
  3. each specialist (price, chain, vol+event, breadth) is queued for a wake if it has a reason:
       OPENING     09:20, its first read against the plan (and up to 3 watches)
       HEARTBEAT   15 minutes since its last review until 10:15, 30 after
       WATCH       one of its watches fired
       ASK/TASK    a question, challenge or task addressed to it since its last review
       SCENARIO / REGIME  a plan scenario or regime label changed in its domain
Then `work` (the model calls; the desk runs it whenever the previous one has finished):
     queued specialists run in parallel; then the desk lead summarises, settles threads,
     briefs the head trader and may escalate.
  4. the head trader is asked (a Trigger is returned) at 09:25 for the day view (no trade),
     at 09:30, when a scenario or the trend/vol regime changes, when the lead escalates,
     when a position's invalidation watch fires, and at least every 30 minutes; requests
     are at least 5 minutes apart except for position events.

`tick` is observe + work in one call. `quiet` (nothing open, no entry possible for the rest of
the day) keeps the Python side running but wakes nobody.

`decide` then refreshes any specialist whose read is older than 10 minutes (and the lead's
brief after them), prices the desk lead's trade idea, has the devil attack it (or the trade the head trader challenged, or the
desk's lean when there is no idea), assembles the head trader's desk view and asks. The head
trader consumes the desk's distilled work, not the raw market: one row per specialist, which
structures each backs or opposes, the levels they named, the lead's brief and idea, the devil.
Its ENTER is a trade ticket that Python builds (desk.ticket); execution (re-price, coverage,
risk gate) stays in desk.runner.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable

from desk.agents.daycontext import DayContext
from desk.clock import hhmm as _hhmm
from desk.agents.desk import CycleResult, _ask, _journal, guard, packet_hash, round_floats, section_packet
from desk.agents.llm import Transport
from desk.agents.mesh import Mesh, _scalar
from desk.agents.prompts import HEAD_TRADER, LEAD, ROLES, RULES
from desk.agents.roles import DOMAIN, LABELS, SECTIONS, SPECIALISTS, TAPE
from desk.agents.schemas import ANALYST_SCHEMAS, Action, LeadReport, OnFire, Size, TradeTicket, TraderDecision
from desk.agents.validator import AgentOutputError, flatten
from desk.board import Board, ThreadLimit
from desk.strategies import Candidate
from desk.ticket import TicketError, describe, package_brief, package_row, parse
from desk.watches import Watch, Watches

# Builds the head trader's (or the lead's) ticket on this request's snapshot (desk.runner).
Builder = Callable[[TradeTicket], Candidate]

log = logging.getLogger(__name__)

OPUS_LABELS = ("REGIME.TREND", "REGIME.VOL")
ON_FIRE = {OnFire.OWNER.value: "owner", OnFire.OWNER_LEAD.value: "owner+lead"}
LEAD_THREADS = 8
SINCE_KEPT = 10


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
    opus_every_min: int = 30
    opus_gap_min: int = 5
    refresh_older_min: int = 10
    fresh_min: int = 30
    challenge_delay_min: int = 2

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
    lead: dict | str | None = None
    trigger: Trigger | None = None


class Conductor:
    def __init__(self, board: Board, mesh: Mesh, watches: Watches, analyst: Transport, trader: Transport,
                 day: DayContext | None = None, cfg: MeshConfig | None = None,
                 journal_dir: str | Path | None = None):
        self.board, self.mesh, self.watches = board, mesh, watches
        self.analyst, self.trader, self.day = analyst, trader, day
        self.cfg = cfg or MeshConfig()
        self.journal_dir = journal_dir
        self._lock = threading.Lock()          # pending reasons, queued wakes, challenge
        self._run_lock = threading.Lock()      # one specialist run at a time (minute work vs a request's refresh)
        self._kv_lock = threading.Lock()       # read-modify-write of board kv values shared across threads
        # Wakes queued by `observe` for the next `work`, with the label changes behind them.
        self._wakes: dict[str, list[str]] = {}
        self._lead_wake: list[str] = []
        self._changes: dict[str, tuple[Any, Any]] = {}
        self._quiet = False
        self._open: list[str] = []                   # the desk's open trades, as of the last minute
        # The market packet the desk is on and its flattened values, so observe, work and decide
        # flatten it once between them (one tuple, swapped whole, so threads never see a mix).
        self._flat: tuple[dict, dict] | None = None
        # Bookkeeping that must survive a restart lives on the board (kv); the rest is per process.
        self.labels: dict[str, Any] = {}
        self.pending: list[str] = []                 # head-trader reasons held back by the gap
        self.position_reasons: list[str] = []
        self.challenge: tuple[str, datetime] | None = None
        self.scenarios_asked: dict[str, str] = {}    # scenario status when the head trader was last asked

    # --- state kept on the board -----------------------------------------------------------

    def _last_opus(self) -> datetime | None:
        t = self.board.get("last_opus")
        return datetime.fromisoformat(t) if t else None

    def _since(self) -> list[str]:
        return self.board.get("since", [])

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
        """One minute of the desk in one call: observe, then work."""
        fired = self.observe(market, now, open_ids, quiet).fired
        out = self.work(market, now)
        out.fired = fired
        return out

    def observe(self, market: dict, now: datetime, open_ids: set[str] = frozenset(), quiet: bool = False,
                values: dict | None = None) -> TickResult:
        """The minute's Python side: orders, watches, label changes and the wakes they cause
        (queued for `work`). `market` is the minute's built packet (with HIST_*, DATA);
        `values` the same flattened (Built.flat), if the caller has it."""
        out = TickResult()
        t = now.time()
        values = self._values(market, values)
        self.watches.drop_positions(set(open_ids))
        self._open = sorted(open_ids)
        self._apply_orders(now)
        out.fired = self.watches.evaluate(values, now)
        changes = self._label_changes(values)
        for w in out.fired:
            line = f"{_hhmm(now)} watch {w.describe()} fired ({w.owner})"
            self._note_since(line)
            self.board.post("python", "OBS", f"Watch {w.describe()} fired. {w.note}".strip(), now,
                            snap=self.mesh.snap(), to=w.owner if w.owner in SPECIALISTS else None,
                            refs={f: values.get(f) for f in (w.feature, w.thr_ref) if f})
            if w.priority == "POSITION":
                with self._lock:
                    self.position_reasons.append(f"POSITION {w.position}: invalidation {w.describe()} holds")
        for fid, (old, new) in changes.items():
            self._note_since(f"{_hhmm(now)} {fid} {old} -> {new}")
        with self._lock:
            self._quiet = quiet
            if quiet:
                self._wakes, self._lead_wake, self._changes = {}, [], {}
                return out
        if t < self.cfg.open_reads or t > self.cfg.stop:
            return out

        wakes: dict[str, list[str]] = defaultdict(list)
        lead_wake: list[str] = []
        opening = not self.board.get("opening_reads")
        if opening:
            self.board.put("opening_reads", now.isoformat(timespec="seconds"))
            for s in SPECIALISTS:
                wakes[s].append("OPENING: your first read of the day against the plan; propose up to 3 watches")
        notebooks = self.board.notebooks()
        tried = self.board.get("tried", {})
        read_upto = self.board.get("read_upto", {})       # last board message each agent was shown
        hb = timedelta(minutes=self.cfg.heartbeat_open_min if t < self.cfg.settle_until else self.cfg.heartbeat_min)
        for s in SPECIALISTS:
            nb = notebooks.get(s, {})
            if nb.get("paused"):
                continue
            # The last call, answered or not, so an agent that abstains is not re-called every minute.
            last = max((datetime.fromisoformat(x) for x in (nb.get("at"), tried.get(s)) if x), default=None)
            if not opening and (last is None or now - last >= hb):
                wakes[s].append("HEARTBEAT")
            for m in self.board.messages(after=read_upto.get(s, 0)):
                if m["to"] != s or m["f"] == s:
                    continue
                if m["k"] in ("ASK", "CHALLENGE"):
                    wakes[s].append(f"{m['k']} {m['id']} from {m['f']}")
                elif m["k"] == "ORDER" and m["say"].upper().startswith(("TASK", "RESET")):
                    wakes[s].append(f"TASK {m['id']} from {m['f']}")
        for w in out.fired:
            if w.owner in SPECIALISTS:
                wakes[w.owner].append(f"WATCH {w.describe()} fired")
            if w.on_fire == "owner+lead":
                lead_wake.append(f"watch {w.id} fired")
            elif w.on_fire.startswith("ask:") and w.on_fire[4:] in SPECIALISTS:
                wakes[w.on_fire[4:]].append(f"ASKED by {w.owner}'s watch {w.id}: {w.note}")
        for fid, (old, new) in changes.items():
            for s in LABELS.get(fid, SPECIALISTS):
                wakes[s].append(("SCENARIO " if fid.startswith("SC.") else "REGIME ") + f"{fid} {old} -> {new}")

        with self._lock:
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
        return out

    def work(self, market: dict, now: datetime) -> TickResult:
        """Run the queued wakes (specialists, then the lead) and say whether to ask the head trader."""
        out = TickResult()
        with self._lock:
            wakes, self._wakes = self._wakes, {}
            lead_wake, self._lead_wake = self._lead_wake, []
            changes, self._changes = self._changes, {}
            quiet = self._quiet
        if quiet:
            return out
        out.woken = wakes
        out.reviews = self._run(wakes, market, now)
        if out.reviews or lead_wake:
            out.lead = self._run_lead(market, now, lead_wake)
        out.trigger = self._trigger(now, changes, out.lead)
        return out

    def position_trigger(self) -> Trigger | None:
        """A position's invalidation fired: ask the head trader now, without waiting for `work`."""
        with self._lock:
            if not self.position_reasons:
                return None
            position, self.position_reasons = self.position_reasons, []
            reasons, self.pending = position + self.pending, []
        return Trigger("DECISION", reasons, position=True)

    def _label_changes(self, values: dict) -> dict[str, tuple[Any, Any]]:
        now = {fid: values.get(fid) for fid in LABELS}
        if self.day:
            now.update({f"SC.{k}": v for k, v in self.day.scenario_status().items()})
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
            elif sub == "CHALLENGE":
                with self._lock:
                    self.challenge = (text, now + timedelta(minutes=self.cfg.challenge_delay_min))
        self.board.put("order_cursor", cursor)

    # --- specialists and the lead ----------------------------------------------------------------

    def _run(self, wakes: dict[str, list[str]], market: dict, now: datetime,
             older_than: timedelta | None = None) -> dict[str, dict | str]:
        """Run the woken specialists. One run at a time: a request's refresh waits for the
        minute's run and then only calls those still older than `older_than`."""
        with self._run_lock:
            if older_than is not None:
                nbs = self.board.notebooks()
                wakes = {s: r for s, r in wakes.items() if not nbs.get(s, {}).get("paused")
                         and (not nbs.get(s, {}).get("at") or now - datetime.fromisoformat(nbs[s]["at"]) >= older_than)}
            return self._run_locked(wakes, market, now)

    def _run_locked(self, wakes: dict[str, list[str]], market: dict, now: datetime) -> dict[str, dict | str]:
        roles = [s for s in SPECIALISTS if wakes.get(s)]
        if not roles:
            return {}
        tried = self.board.get("tried", {})
        self.board.put("tried", {**tried, **{r: now.isoformat(timespec="seconds") for r in roles}})
        self.board.put("read_upto", {**self.board.get("read_upto", {}), **{r: self.board.last_n() for r in roles}})
        packets = {}
        for r in roles:
            p = round_floats(section_packet(market, r))
            p["DESK"] = round_floats(self.mesh.lens(r, market, SECTIONS[r], wake=wakes[r], values=self._values(market),
                                                    positions=self._open))
            packets[r] = p

        def run(role: str):
            try:
                view = _ask(self.analyst, f"{RULES}\n\n{ROLES[role]}", packets[role], ANALYST_SCHEMAS[role],
                            None, message_ids=self.mesh.visible_ids(packets[role]["DESK"]))
                return role, view.model_dump(mode="json")
            except AgentOutputError as exc:
                log.warning("specialist %s abstained: %s", role, exc)
                return role, f"ABSTAIN: {exc}"

        with ThreadPoolExecutor(max_workers=len(roles)) as pool:
            views = dict(pool.map(run, roles))
        values = self._values(market)
        before_opening = not self.board.get("opening_opus")
        for r in roles:
            if not isinstance(views[r], dict):
                self.mesh.record_abstain(r, views[r], now)
                continue
            self.mesh.record_view(r, views[r], packets[r], now)
            for w in views[r].get("watches") or []:
                on_fire = ON_FIRE.get(w["on_fire"], f"ask:{w['ask']}")
                try:
                    self.watches.add(r, w["feature"], w["op"], values, now, thr_ref=w["threshold_ref"],
                                     on_fire=on_fire, note=w["note"],
                                     status="PROPOSED" if before_opening else "LIVE")
                except ValueError as exc:
                    self.board.reject(r, f"watch dropped: {exc}", now)
        return views

    # --- what the specialists said, distilled ---------------------------------------------------

    def _fresh(self, now: datetime) -> dict[str, dict]:
        """Specialist notebooks with a read younger than `fresh_min` (the ones coverage counts)."""
        fresh = timedelta(minutes=self.cfg.fresh_min)
        return {s: nb for s, nb in self.board.notebooks().items()
                if s in SPECIALISTS and nb.get("at") and now - datetime.fromisoformat(nb["at"]) <= fresh}

    @staticmethod
    def _tally(nbs: dict[str, dict]) -> dict[str, str]:
        """{structure: '+price +chain -breadth'}: which fresh reads back or oppose each structure."""
        out: dict[str, list[str]] = {}
        for s, nb in nbs.items():
            for code in nb.get("fav") or []:
                out.setdefault(code, []).append(f"+{s}")
            for code in nb.get("avoid") or []:
                out.setdefault(code, []).append(f"-{s}")
        return {k: " ".join(v) for k, v in sorted(out.items())}

    @staticmethod
    def _levels(nbs: dict[str, dict], values: dict) -> dict[str, list]:
        """Support and resistance the specialists named: {S|R: [[feature id, value now, who]]}.
        Feature ids a ticket can use as strike references."""
        out: dict[str, dict[str, list]] = {"S": {}, "R": {}}
        for s, nb in nbs.items():
            for kind, key in (("S", "sup"), ("R", "res")):
                fid = nb.get(key)
                if fid:
                    row = out[kind].setdefault(fid, [fid, values.get(fid), ""])
                    row[2] = f"{row[2]}+{s}" if row[2] else s
        return {k: list(v.values()) for k, v in out.items() if v}

    @staticmethod
    def _tape(values: dict) -> dict:
        return {f: values[f] for f in TAPE if f in values}

    def _read(self, s: str, nb: dict, values: dict) -> dict:
        """One specialist's latest read, complete: what it concluded and why, the evidence it cited
        as [value when it read, value now], its hypotheses with the feature that would kill each,
        the structures it backs or opposes and the levels it named (with their values now)."""
        r = nb.get("read") or {}
        claim = self.board.message(nb["msg"]) if nb.get("msg") else None
        then = (claim or {}).get("refs") or {}
        out: dict[str, Any] = {"stance": nb.get("stance"), "c": nb.get("c"), "t": nb.get("t"), "msg": nb.get("msg"),
                               "headline": nb.get("view"), "why": r.get("rationale")}
        if r.get("evidence"):
            out["evidence"] = {f: [then.get(f), _scalar(values.get(f))] for f in r["evidence"]}
        if nb.get("hyp"):
            out["hyp"] = nb["hyp"]
        for k in ("fav", "avoid"):
            if nb.get(k):
                out[k] = nb[k]
        for k in ("sup", "res"):
            if nb.get(k):
                out[k] = [nb[k], _scalar(values.get(nb[k]))]
        for k in ("positioning", "leaders", "event_flags", "recommend_size"):
            if r.get(k):
                out[k] = r[k]
        if nb.get("mandate"):
            out["mandate"] = nb["mandate"]
        if nb.get("paused"):
            out["paused"] = True
        return out

    def _run_lead(self, market: dict, now: datetime, reasons: list[str]) -> dict | str:
        notebooks = self.board.notebooks()
        values = self._values(market)
        stale_after = timedelta(minutes=self.cfg.heartbeat_min + 5)
        reads, stale = {}, []
        for s in SPECIALISTS:
            nb = notebooks.get(s, {})
            at = datetime.fromisoformat(nb["at"]) if nb.get("at") else None
            reads[s] = self._read(s, nb, values) if nb.get("stance") else None
            if at is None or now - at > stale_after:
                stale.append(s)
        threads = []
        for th in self.board.threads()[-LEAD_THREADS:]:
            if th["status"] not in ("OPEN", "UNRESOLVED"):
                continue
            msgs = self.board.messages(thread=th["id"])
            if len(msgs) < 2:
                continue
            threads.append({"thread": th["id"], "topic": th["topic"], "status": th["status"], "state": th["state"],
                            "msgs": [[m["id"], m["t"][11:16], m["f"], m["to"], m["k"], m["say"]] for m in msgs[-3:]]})
        fresh = {s: nb for s, nb in notebooks.items() if s in SPECIALISTS and s not in stale}
        packet = round_floats({
            "TIME": _hhmm(now), "WAKE": reasons or ["after reviews"], "REGIME": market.get("REGIME"),
            "DATA_STATUS": (market.get("DATA") or {}).get("STATUS"), "READS": reads, "STALE": stale,
            "TALLY": self._tally(fresh), "LEVELS": self._levels(fresh, values), "TAPE": self._tape(values),
            "THREADS": threads, "DESK_SO_FAR": self.board.desk_so_far(),
            "MANDATES": {s: notebooks.get(s, {}).get("mandate") for s in SPECIALISTS if notebooks.get(s, {}).get("mandate")},
            "SCENARIOS": self.day.scenario_status() if self.day else {},
        })
        ids = {t["thread"] for t in threads} | {m[0] for t in threads for m in t["msgs"]} | \
              {r["msg"] for r in reads.values() if r and r.get("msg")}
        try:
            # Ticket references resolve against the whole snapshot; the lead is shown its key numbers.
            rep = _ask(self.analyst, LEAD, packet, LeadReport, None, message_ids=ids,
                       context=_market_only(market)).model_dump(mode="json")
        except AgentOutputError as exc:
            log.warning("desk lead abstained: %s", exc)
            self.board.reject("lead", str(exc), now)
            return f"ABSTAIN: {exc}"
        self.board.set_desk_so_far(rep["desk_so_far"], now)
        for u in rep["threads"]:
            self.board.set_thread(u["thread"], status=u["status"], state=u["state"])
        idea = TradeTicket.model_validate(rep["idea"]) if rep.get("idea") else None
        text = rep["agree"] + "".join(f" | split: {x['topic']} ({', '.join(x['yes'])} vs {', '.join(x['no'])})"
                                      for x in rep["splits"])
        if idea:
            text += f" | idea: {describe(idea)}" + (f" ({rep['idea_why']})" if rep.get("idea_why") else "")
        mid = self.board.post("lead", "BRIEF", text, now, snap=self.mesh.snap(), to="opus")
        self.board.put("brief", {"id": mid, "t": _hhmm(now), "agree": rep["agree"],
                                 "splits": [[x["topic"], x["yes"], x["no"], x["msgs"]] for x in rep["splits"]],
                                 "open": rep["open_asks"], "idea": rep.get("idea"), "why": rep.get("idea_why")})
        if rep.get("escalate"):
            self.board.post("lead", "ESCALATE", rep["escalate"], now, snap=self.mesh.snap(), to="opus")
            self._note_since(f"{_hhmm(now)} lead escalated: {rep['escalate']}")
        for n in rep["chase"]:
            try:
                self.board.post("lead", "ASK", n["say"], now, snap=self.mesh.snap(), to=n["to"], re=n["re"])
            except (ThreadLimit, KeyError) as exc:
                self.board.reject("lead", f"chase dropped: {exc}", now)
        return rep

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
        reasons = [f"{k} {a} -> {b}" for k, (a, b) in changes.items() if k in OPUS_LABELS or k.startswith("SC.")]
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
            self.pending += [r for r in reasons if r not in self.pending]
            if not self.pending:
                return None
            if last is not None and now - last < timedelta(minutes=self.cfg.opus_gap_min):
                return None                                   # held until the gap has passed
            reasons, self.pending = self.pending, []
        return Trigger("DECISION", reasons)

    def hold(self, trigger: Trigger) -> None:
        """A trigger that could not be served (a request is still open): ask again next minute."""
        with self._lock:
            if trigger.position:
                self.position_reasons += [r for r in trigger.reasons if r.startswith("POSITION")]
            self.pending += [r for r in trigger.reasons if r not in self.pending and not r.startswith("POSITION")]

    # --- the head trader's request -------------------------------------------------------------------

    def coverage(self, now: datetime) -> int:
        """Specialists with a non-abstained read less than `fresh_min` minutes old."""
        return len(self._fresh(now))

    def fits_off(self, decision: TraderDecision) -> str | None:
        """The scenario an ENTER was made under, if it was ACTIVE when the head trader was asked
        and no longer is."""
        sc = decision.scenario_id
        if decision.action != Action.ENTER or not self.day or not sc:
            return None
        if self.scenarios_asked.get(sc) == "ACTIVE" and self.day.scenario_status().get(sc) != "ACTIVE":
            return sc
        return None

    def decide(self, trigger: Trigger, market: dict, open_ids: set[str], now: datetime, book: dict | None = None,
               entries: str | None = None, builder: Builder | None = None, context: dict | None = None) -> CycleResult:
        """Ask the head trader. `entries` says why no entry is possible (None: entries open);
        `book` is the desk's P&L and positions; `builder` prices a ticket on this snapshot
        (none: no entry); `context` goes with an interactive request so `scripts.trader` can
        build tickets and drill into the market exactly as the desk would."""
        self._open = sorted(open_ids)
        can_enter = trigger.kind == "DECISION" and not entries and builder is not None
        idea = devil = None
        if trigger.kind == "DECISION":
            fresh = self._run({s: ["REFRESH: the head trader is about to decide"] for s in SPECIALISTS}, market, now,
                              older_than=timedelta(minutes=self.cfg.refresh_older_min))
            # The brief and the idea must rest on the reads the head trader is about to see.
            if fresh or not self.board.get("brief"):
                self._run_lead(market, now, ["REFRESH: the head trader is about to decide"])
        if can_enter:
            idea = self._idea(builder)
            devil = self._devil(market, now, builder, idea)
        self.scenarios_asked = self.day.scenario_status() if self.day else {}

        packet = self._desk_view(trigger, market, open_ids, now, idea, devil, book, entries)
        built: dict[str, Candidate] = {}

        def check(d: TraderDecision) -> None:
            if d.action != Action.ENTER or not can_enter or d.trade is None:
                return
            try:
                c = builder(d.trade)
            except TicketError as exc:
                raise AgentOutputError(f"trade: {exc}") from exc
            if c.rejected:
                raise AgentOutputError(f"trade {c.candidate_id} cannot be entered: {'; '.join(c.rejected)}")
            built["trade"] = c

        attach = getattr(self.trader, "attach", None)
        if attach:
            attach(context)
        overridden = None
        try:
            # Feature ids (inval, ticket references) resolve against the whole snapshot.
            decision = _ask(self.trader, HEAD_TRADER, packet, TraderDecision, None,
                            context=_market_only(market), check=check)
        except AgentOutputError as exc:
            decision = TraderDecision(action=Action.NO_TRADE, size_choice=Size.NONE,
                                      thesis="Head trader reply failed validation.", invalidation="n/a")
            overridden = f"trader reply invalid: {exc}"
        if trigger.kind == "DECISION" and entries and decision.action == Action.ENTER:
            overridden = f"no entry possible: {entries}"
        if trigger.kind == "OPENING" and decision.action != Action.NO_TRADE:
            overridden = "no trade before the opening range is complete"
            decision = TraderDecision(action=Action.NO_TRADE, size_choice=Size.NONE, thesis=decision.thesis,
                                      invalidation=decision.invalidation, working_view=decision.working_view)
        trade = built.get("trade")
        if decision.action == Action.ENTER and trade is not None:
            decision = decision.model_copy(update={"candidate_id": trade.candidate_id})
        decision, overridden = guard(decision, trade, set(open_ids), overridden)

        self.mesh.record_decision(decision.model_dump(mode="json"), now)
        self.board.put("last_opus", now.isoformat(timespec="seconds"))
        with self._kv_lock:
            self.board.put("since", [])
        self.board.put("seen", {s: self.board.notebook(s).get("msg") for s in SPECIALISTS})
        if trigger.kind == "OPENING":
            self.board.put("opening_opus", now.isoformat(timespec="seconds"))
        else:
            self.board.put("first_decision", self.board.get("first_decision") or now.isoformat(timespec="seconds"))
        with self._lock:
            if self.challenge and any(r.startswith("CHALLENGE") for r in trigger.reasons):
                self.challenge = None
        views: dict[str, dict | str] = {s: nb for s, nb in self.board.notebooks().items() if s in SPECIALISTS}
        if devil is not None:
            views["devil"] = devil
        result = CycleResult(now, views, decision, overridden, {"trader": packet_hash(packet)},
                             package=trade if decision.action == Action.ENTER else None)
        if self.journal_dir:
            _journal(result, packet, self.journal_dir, market)
        return result

    def _idea(self, builder: Builder) -> tuple[dict, Candidate | None] | None:
        """The lead's latest trade idea, priced on this snapshot: (what the head trader sees, the package)."""
        brief = self.board.get("brief") or {}
        if not brief.get("idea"):
            return None
        t = TradeTicket.model_validate(brief["idea"])
        shown: dict[str, Any] = {"t": brief["t"], "ticket": describe(t), "why": brief.get("why")}
        try:
            c = builder(t)
        except TicketError as exc:
            return {**shown, "error": str(exc)}, None
        return {**shown, **package_brief(c)}, c

    def _devil(self, market: dict, now: datetime, builder: Builder,
               idea: tuple[dict, Candidate | None] | None) -> dict | str | None:
        """The devil attacks what the head trader is most likely to take: a trade it challenged,
        else the lead's idea, else the desk's lean (VIEW)."""
        with self._lock:
            wanted = self.challenge[0] if self.challenge else None
        target = None
        if wanted:
            try:
                c = builder(parse(wanted))
                target = {"ID": c.candidate_id, "TICKET": wanted, **package_row(c)}
            except TicketError as exc:
                self.board.reject("opus", f"challenge {wanted!r}: {exc}", now)
        if target is None and idea and idea[1] is not None:
            target = {"ID": idea[1].candidate_id, "TICKET": idea[0]["ticket"], **package_row(idea[1])}
        if target is None:
            nbs = self.board.notebooks()
            brief = self.board.get("brief") or {}
            target = {"ID": "VIEW", "WORKING_VIEW": ((self.day.state.get("view") or {}).get("text") if self.day else None),
                      "AGREE": brief.get("agree"),
                      "READS": {s: [nbs.get(s, {}).get("stance"), nbs.get(s, {}).get("view")] for s in SPECIALISTS}}
        p = round_floats(section_packet({**market, "TARGET": target}, "devil"))
        p["DESK"] = round_floats(self.mesh.lens("devil", market, [], wake=["ATTACK the TARGET"],
                                                values=self._values(market), positions=self._open))
        try:
            view = _ask(self.analyst, f"{RULES}\n\n{ROLES['devil']}", p, ANALYST_SCHEMAS["devil"],
                        {target["ID"]}, message_ids=self.mesh.visible_ids(p["DESK"])).model_dump(mode="json")
        except AgentOutputError as exc:
            self.mesh.record_abstain("devil", str(exc), now)
            return f"ABSTAIN: {exc}"
        self.mesh.record_view("devil", view, p, now)
        return view

    def _desk_view(self, trigger: Trigger, market: dict, open_ids: set[str], now: datetime,
                   idea: tuple[dict, Candidate | None] | None, devil: dict | str | None,
                   book: dict | None = None, entries: str | None = None) -> dict:
        """The head trader's packet: the desk's work, distilled. Every number in it is Python's."""
        values = self._values(market)
        notebooks = self.board.notebooks()
        fresh = self._fresh(now)
        seen = self.board.get("seen", {})
        desk: dict[str, Any] = {}
        for s in SPECIALISTS:
            nb = notebooks.get(s, {})
            desk[s] = {**self._read(s, nb, values), "new": nb.get("msg") != seen.get(s),
                       "fresh": s in fresh} if nb.get("stance") else None
        desk["COVERAGE"] = len(fresh)
        desk["TALLY"] = self._tally(fresh)
        desk["LEVELS"] = self._levels(fresh, values)
        size = (fresh.get("vol") or {}).get("size")
        if size:
            desk["SIZE"] = size
        status = (market.get("DATA") or {}).get("STATUS") or {}
        stale = [k for k, v in status.items() if v != "OK"]
        brief = self.board.get("brief")
        open_book = dict((book or {}).get("OPEN") or {})
        theses = self.day.position_notes(set(open_ids)) if self.day else {}
        positions = {cid: {**open_book.get(cid, {}), **theses.get(cid, {})} for cid in sorted(open_ids)}
        watches = [[w.id, w.feature, w.op, w.thr_ref or w.threshold, w.position] for w in self.watches.all()
                   if w.status == "LIVE" and w.priority == "POSITION"]
        if trigger.kind == "OPENING":
            watches += [[w.id, w.owner, w.feature, w.op, w.thr_ref or w.threshold, w.note]
                        for w in self.watches.all("PROPOSED")]
        regime = market.get("REGIME") or {}
        packet = {
            "HEADER": {"KIND": trigger.kind, "TIME": _hhmm(now), "TRIGGER": trigger.reasons,
                       "DATA": "STALE: " + ", ".join(stale) if stale else "OK", "ENTRIES": entries or "OPEN"},
            "BOOK": {k: v for k, v in (book or {}).items() if k != "OPEN" and v is not None},
            "POSITIONS": positions,
            "TAPE": self._tape(values),
            "REGIME": {k: regime[k] for k in ("TREND", "VOL", "POSITIONING", "EVENT_RISK", "PLAYBOOK") if k in regime},
            "DESK": desk,
            "BRIEF": {**{k: brief[k] for k in ("t", "id", "agree", "splits", "open") if brief.get(k)},
                      "desk_so_far": self.board.desk_so_far()} if brief else None,
            "IDEA": idea[0] if idea else None,
            "DEVIL": _devil_line(devil, values),
            "SINCE_YOU_LOOKED": (self._since() + self._wall_moves(market, now))[-SINCE_KEPT:],
            "WATCHES": watches,
        }
        if self.day:
            packet.update(self.day.round_context(set(open_ids)))
        return round_floats({k: v for k, v in packet.items() if v not in (None, [], {})})

    def _wall_moves(self, market: dict, now: datetime) -> list[str]:
        last = self._last_opus()
        moves = (market.get("HIST_OC") or {}).get("WALL_MOVES") or []
        cut = _hhmm(last) if last else "00:00"
        return [f"{t} {name} {a} -> {b}" for t, name, a, b in moves if t > cut]

    # --- after an entry ---------------------------------------------------------------------------------

    def position_watches(self, decision: TraderDecision, candidate_id: str, market: dict, now: datetime) -> list[Watch]:
        """The head trader's invalidation conditions as POSITION watches, owned by the domain's specialist."""
        values = self._values(market)
        out = []
        for c in decision.inval:
            owner = DOMAIN.get(c.feature.split(".", 1)[0], "price")
            try:
                num = float(c.threshold)
                kw: dict[str, Any] = {"threshold": num}
            except ValueError:
                kw = {"thr_ref": c.threshold}
            try:
                # rearm=each: if the head trader holds on, a fresh break after it clears asks again.
                out.append(self.watches.add(owner, c.feature, c.op, values, now, priority="POSITION",
                                            position=candidate_id, note=f"invalidation of {candidate_id}",
                                            rearm="each", lifetime_min=None, **kw))
            except ValueError as exc:
                self.board.reject("opus", f"invalidation watch dropped: {exc}", now)
        return out


def _market_only(market: dict) -> dict:
    """The snapshot without its history series: what feature ids in a reply resolve against."""
    return {k: v for k, v in market.items() if not k.startswith("HIST_")}


def _devil_line(devil: dict | str | None, values: dict) -> dict | str | None:
    """The devil as the head trader reads it: what it attacked, how hard, the weak point and its
    value now, the failure scenario and the reasoning behind it."""
    if not isinstance(devil, dict):
        return devil
    ref = devil.get("strongest_objection_ref")
    return {"on": devil.get("target"), "c": devil.get("conviction"), "ref": ref, "ref_now": _scalar(values.get(ref)),
            "says": devil.get("headline"), "why": devil.get("rationale"), "evidence": devil.get("evidence")}
