"""The desk loop logic, independent of where data comes from.

prepare():       snapshot -> regime -> history sections, the day context's levels (every minute)
track_ideas():   the trade ideas (desk.ideas) every minute: build and re-price them, check their
                 conditions, take an entered idea's target, and follow the shadow book (desk.shadow)
request():       one head-trader request: the ideas it may enter (only when an entry is possible),
                 the grid's top candidate into the shadow book, the conductor's decision,
                 re-price/coverage checks, risk gate, paper fill
manage_exits():  mark-to-market, playbook exits, kill switches, forced flat
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from desk import persist
from desk.agents.daycontext import DayContext
from desk.agents.desk import CycleResult
from desk.agents.llm import Transport
from desk.agents.mesh import Mesh
from desk.agents.schemas import Action, Size
from desk.agents.validator import flatten
from desk.features import options as op
from desk.files import atomic_write
from desk.card import NOISE_MIN, SESSION_MIN_PER_YEAR, TradeCard, card_from_dict, manage, move_pts, pnl_at, price
from desk.card import levels as card_levels
from desk.card import target_as_t1
from desk.ideas import DEBIT_SPREADS, IdeaBook, freeze, frozen_conditions, level_values, own_target, profit_level
from desk.ideas import build as build_idea
from desk.ideas import menu as idea_menu
from desk.ideas import settings as idea_settings
from desk.paper import PaperBroker, Position, exit_signal, valid_quote
from desk.costs import order_charges
from desk.marketdata import stale_limits
from desk.regime import Trend, allowed_strategies
from desk.risk import LOTS, Decision, OpenRisk, RiskGate, RiskState, capital_in_use
from desk.shadow import ShadowBook
from desk.snapshot import EXPIRY_TIME, Built, Inputs, build
from desk.strategies import Candidate, Context, candidate_from_dict, generate, tradeable

if TYPE_CHECKING:
    from desk.agents.conductor import Conductor, Trigger

log = logging.getLogger(__name__)

Quote = Callable[[str], tuple[float, float]]


# An ENTER needs this many of the four specialists (price, chain, vol, breadth) with a fresh read.
MIN_COVERAGE = 3
REPRICE_TOLERANCE_PCT = 10.0
REPRICE_MIN_POINTS = 0.5          # so a near-zero net premium is not refused for a tick


@dataclass
class CycleOutcome:
    built: Built
    candidates: list[Candidate]
    agents: CycleResult
    gate: Decision | None = None
    entered: Position | None = None
    exited: Position | None = None
    blocked: str | None = None       # why an ENTER was refused before the risk gate
    entries: str | None = None       # why no idea could be entered (no entry possible)
    offered: dict[str, Candidate] | None = None   # idea id -> the candidate the head trader could enter


class Desk:
    def __init__(self, cfg: dict, regime_cfg: dict, costs: dict, analyst: Transport, trader: Transport,
                 quote: Quote, tick_age: Callable[[str], float], delta: Callable[[str], float | None] | None = None,
                 journal_dir: str | None = None, max_candidates: int = 8, state_path: str | None = None,
                 day: DayContext | None = None, extra_sections: Callable[[Built, Inputs], dict] | None = None,
                 mesh: Mesh | None = None, decide_within_s: float = 300.0, ideas: IdeaBook | None = None,
                 shadow: ShadowBook | None = None,
                 execution_health: Callable[[datetime], dict | None] | None = None):
        self.cfg, self.regime_cfg, self.costs = cfg, regime_cfg, costs
        self.analyst, self.trader = analyst, trader
        # `delta` is the vendor's (Upstox feed) delta, logged for comparison only; exits use local deltas.
        self.quote, self.tick_age, self.delta = quote, tick_age, delta
        self.journal_dir, self.max_candidates, self.state_path = journal_dir, max_candidates, state_path
        self.day = day   # morning plan + the head trader's notes across rounds
        # Live desk: the day's history sections (HIST_*), computed from the snapshot log.
        self.extra_sections = extra_sections
        # Live desk: the board, notebooks and each analyst's DESK section (desk.agents.mesh).
        self.mesh = mesh
        # The strategist's trade ideas (what the head trader may enter) and the shadow book.
        self.ideas, self.shadow = ideas, shadow
        self.idea_cfg = idea_settings(cfg)
        self.gate = RiskGate(cfg["risk"])
        self.state = RiskState()
        self.broker = PaperBroker(costs, quote)
        self.last_trend: Trend | None = None
        self.is_expiry_day = False
        # The last two per-minute trend labels, which trend exits read.
        self.trends: deque[Trend] = deque(maxlen=2)
        # How long the head trader may take; candidates are offered only while an entry decided
        # that late still lands inside the entry window.
        self.decide_within_s = decide_within_s
        # Where marks come from (desk.marketdata.QuoteBook.source): FEED, REST or STALE.
        self.quote_source: Callable[[], str] | None = None
        # For local greeks between rounds: forward = spot + basis from the last round's parity forward.
        self.basis: float | None = None
        self.rate: float = regime_cfg.get("pricing", {}).get("risk_free_rate", 0.065)
        # Requests run in a worker thread while manage_exits keeps running on the event
        # loop, so every broker/risk-state mutation happens under this lock.
        self.lock = threading.RLock()
        self._latest_snapshot = None
        self.execution_health = execution_health
        self.last_exposure: dict = {"OPEN": 0, "DIRECTION": "FLAT"}     # the book view (`exposure`), each minute

    # --- persistence ---------------------------------------------------------------

    def restore(self, today) -> bool:
        """Resume today's risk state and positions after a restart. True if anything was loaded."""
        if not self.state_path:
            return False
        loaded = persist.load(self.state_path, today, self.costs)
        if loaded is None:
            return False
        with self.lock:
            self.state, self.broker.open, self.broker.closed = loaded
        log.info("resumed state: realized today %.0f, week %.0f, %d open, %d closed, halted=%s",
                 self.state.realized_today, self.state.realized_week, len(self.broker.open),
                 len(self.broker.closed), self.state.halted_reason)
        return True

    def _save(self, now: datetime) -> None:
        if self.state_path:
            persist.save(self.state_path, now.date(), self.state, self.broker.open, self.broker.closed)

    # --- entries -------------------------------------------------------------------

    def prepare(self, x: Inputs) -> Built:
        """Snapshot, regime, the live desk's extra sections, and the day context's levels (where spot
        is against them, and each live feature's range so far today)."""
        built = build(x, self.regime_cfg)
        self.last_trend, self.is_expiry_day = built.regime.trend, built.is_expiry_day
        self.basis, self.rate = built.forward - built.spot, built.risk_free_rate
        if self.extra_sections:
            built.market.update(self.extra_sections(built, x))
        levels = self.day.plan_levels() if self.day else None
        if levels:
            built.market["PLAN_LEVELS"] = levels
        # The packet is complete: flatten it once for every reader this minute.
        built.flat = flatten(built.market)
        if self.day:
            self.day.update(built.market, x.now, values=built.flat)
        with self.lock:
            self._latest_snapshot = (x, built)
        return built

    def open_ids(self) -> set[str]:
        with self.lock:
            return {p.cand.candidate_id for p in self.broker.open}

    def entry_block(self, now: datetime) -> str | None:
        """Why no new structure can be offered now (halted, target reached, max open, or too close
        to the entry cutoff for a decision to land inside it), or None."""
        with self.lock:
            reasons = self.gate.account_blocks(self.state, now, self.is_expiry_day, self.decide_within_s)
        return "; ".join(reasons) or None

    def done_for_the_day(self, now: datetime) -> bool:
        """No entry is possible for the rest of today; with nothing open the agents can stand down."""
        with self.lock:
            return self.gate.done_for_the_day(self.state, now, self.is_expiry_day)

    def context(self, built: Built, x: Inputs, lot_size: int) -> Context:
        """The pricing context of the minute. Intraday: every position is closed at the force-flat
        time, so candidates also say what they do by then (desk.strategies.intraday)."""
        now = x.now.replace(tzinfo=None)
        flat = datetime.combine(now.date(), self.gate.force_flat)
        intraday = {}
        if now < flat:
            intraday = {"forward": built.forward, "rate": built.risk_free_rate, "flat_at": f"{flat:%H:%M}",
                        "t_at_flat": op.year_fraction(flat, datetime.combine(x.expiry.date(), EXPIRY_TIME)),
                        "session_left": (flat - now).total_seconds() / 60 / SESSION_MIN_PER_YEAR}
        # One lot: ideas are priced per lot and the head trader picks 1, 2 or 3 (docs/RISK_DESIGN.md).
        return Context(spot=built.spot, t_years=built.t_years, atm_iv=built.atm_iv, lot_size=lot_size,
                       max_loss_per_trade=self.gate.expiry_cap, max_lots=1, **intraday)

    def offer(self, built: Built, x: Inputs, lot_size: int, streamable: set[str]) -> tuple[list[Candidate], list[Candidate]]:
        """The grid: every candidate built this round, and the tradeable ones (the shadow book's
        baseline; the head trader is offered ideas, not the grid)."""
        allowed, _ = allowed_strategies(built.regime, self.regime_cfg)
        ctx = self.context(built, x, lot_size)
        direction = {"UP": "BULL", "STRONG_UP": "BULL", "DOWN": "BEAR", "STRONG_DOWN": "BEAR"}.get(
            built.regime.trend.value)
        cands = generate(allowed, built.chain, f"{x.expiry:%Y-%m-%d}", ctx, self.costs, direction,
                         built.expected_move, built.strike_step)
        open_ids = self.open_ids()
        for c in cands:
            # Exits need live quotes, so only structures whose legs are on the feed are eligible.
            if any(l.instrument_key not in streamable for l in c.legs):
                c.rejected.append("leg not on live feed")
            if c.candidate_id in open_ids:
                c.rejected.append("already open")
        return cands, tradeable(cands)[: self.max_candidates]

    # --- trade ideas ------------------------------------------------------------------

    def track_ideas(self, built: Built, x: Inputs, lot_size: int, streamable: set[str] | None = None) -> list:
        """Every minute, Python only: build the proposed ideas and re-price the live ones, check
        every idea's conditions, open a shadow trade for each idea that armed, close a position
        whose idea's target held, and follow the shadow book. Past the entry cutoff every live
        idea dies. Returns the ideas' events [(idea, ARMED | LAPSED | DEAD | TARGET)]."""
        if not self.ideas:
            return []
        now = x.now
        ctx = self.context(built, x, lot_size)
        if now.time() > self.gate.cutoff(built.is_expiry_day):
            self.ideas.close_window(now)
        else:
            for idea in self.ideas.live():
                # Wall anchors are fixed at their strikes from the first build (desk.ideas.freeze).
                frozen = idea.frozen or freeze(idea.spec, built.flat)
                values = {**built.flat, **frozen}
                cand, issue = build_idea(idea.spec, built.chain, values, ctx, self.costs,
                                         f"{x.expiry:%Y-%m-%d}", streamable, self.gate.per_lot_at_stop)
                lv = None
                if cand is not None:
                    cand.card = self.card_for(idea, cand, ctx).row()
                    lv_values = level_values(values)
                    lv = card_levels(cand, lv_values, ctx, self.costs, list(lv_values))
                self.ideas.built(idea.id, cand, issue, now, frozen=frozen, levels=lv)
            # The strategist's MENU: the standard shapes priced now, as its ideas would be.
            built.market["MENU"] = idea_menu(built.chain, built.flat, ctx, self.costs, f"{x.expiry:%Y-%m-%d}",
                                             streamable, self.gate.per_lot_at_stop)
        events = self.ideas.evaluate(built.flat, now)
        for idea, ev in events:
            if ev == "ARMED" and self.shadow:
                self._shadow_idea(idea, now)
            elif ev == "TARGET":
                self._idea_target(idea, now)
        # The book after this minute's idea events (a target taken as T1 shows at once).
        self.last_exposure = self.exposure(ctx)
        built.market["RISK"] = {**self.risk_section(), "NOISE_15M": round(move_pts(ctx, NOISE_MIN), 2),
                                "EXPOSURE": self.last_exposure}
        built.market["POSITIONS"] = self.positions_section(built.spot, now)
        if self.shadow:
            flat = self.gate.must_be_flat(now)
            moved = {t.id for t in self.shadow.update(now, built.flat,
                                                      lambda p: self.exit_action(p, now, built.spot, flat), flat)}
            for t in self.shadow.all():
                if t.src == "IDEA" and (not t.closed or t.id in moved):
                    self.ideas.update(t.ref, shadow=t.summary())
        return events

    def card_for(self, idea, cand: Candidate, ctx: Context) -> TradeCard:
        """The idea's Trade Card now: the Risk Officer's (its levels, with Python's draft for any it
        left out) once it wrote one, else Python's draft; priced on `cand`."""
        draft_card = card_from_dict(cand.card) if cand.card else TradeCard(cand.direction)
        cs = idea.card_set
        if not cs:
            return draft_card
        card = TradeCard(direction=cand.direction, by="risk", verdict=cs.get("verdict"), why=cs.get("why"),
                         lots=LOTS.get(cs.get("lots") or "", 1),
                         time_limit_min=cs.get("time_limit_min", draft_card.time_limit_min),
                         t1_pnl=draft_card.t1_pnl, t2_pnl=draft_card.t2_pnl)
        src = dict(draft_card.src)
        for name in ("stop_below", "stop_above", "t1", "t2"):
            given = cs.get(name)
            setattr(card, name, given if given is not None else getattr(draft_card, name))
        src.update(cs.get("src") or {})
        card.src = src
        return price(card, cand, ctx, self.costs, self.gate.per_lot_at_stop)

    def risk_section(self) -> dict:
        """RISK in the minute's packet: the limits a new trade's card must fit, and the room left."""
        with self.lock:
            st, g = self.state, self.gate
            return {"LOSS_PER_LOT_AT_STOP_MAX": g.per_lot_at_stop, "MAX_LOTS_NOW": g.lots_allowed(st, 3),
                    "RISK_ROOM": round(g.daily_limit + min(st.realized_today, 0) - sum(o.at_stop for o in st.open), 2),
                    "EXPIRY_WORST_CASE_MAX": g.expiry_cap,
                    "CAPITAL_ROOM": round(g.capital_cap - sum(o.capital for o in st.open), 2),
                    "OPEN": len(st.open), "OPEN_MAX": g.max_open}

    def exposure(self, ctx: Context) -> dict:
        """The book view: what all open trades add up to. Rupees per Nifty point (net delta), time
        decay per hour, the trades' P&L if spot moves a normal 30 minutes or to the flat either way,
        and how many trades lean each way. Python's numbers; no limit is set on them here (the
        stops' total is the daily stop's), they are for the desk to weigh a new trade against."""
        with self.lock:
            pos = list(self.broker.open)
        if not pos:
            return {"OPEN": 0, "DIRECTION": "FLAT"}
        spot = ctx.spot

        def book(at: float, minutes: float = 0.0) -> float:
            return sum(pnl_at(p.cand, at, ctx, self.costs, minutes) * p.lots for p in pos)
        flat_min = max((ctx.session_left or 0) * SESSION_MIN_PER_YEAR, 1.0)
        m30, mflat = move_pts(ctx, 30), move_pts(ctx, flat_min)
        delta = (book(spot + 1) - book(spot - 1)) / 2
        lean: dict[str, int] = {}
        for p in pos:
            lean[p.cand.direction] = lean.get(p.cand.direction, 0) + 1
        return {"OPEN": len(pos), "PNL_PER_PT": round(delta, 2),
                "DIRECTION": "LONG" if delta > 5 else "SHORT" if delta < -5 else "FLAT",
                "DECAY_PER_HOUR": round(book(spot, 60) - book(spot), 2), "BY_DIRECTION": lean,
                "MOVE_30M_PTS": round(m30, 2), "MOVE_TO_FLAT_PTS": round(mflat, 2),
                "PNL_IF": {"DOWN_TO_FLAT": round(book(spot - mflat, flat_min), 2),
                           "DOWN_30M": round(book(spot - m30, 30), 2), "NOW": round(book(spot), 2),
                           "UP_30M": round(book(spot + m30, 30), 2),
                           "UP_TO_FLAT": round(book(spot + mflat, flat_min), 2)}}

    def positions_section(self, spot: float | None, now: datetime) -> dict:
        """POSITIONS in the minute's packet: each open trade with its card's live state (Python's
        numbers, for the trade manager and the head trader)."""
        out = {}
        with self.lock:
            risk = {o.candidate_id: o for o in self.state.open}
            for p in self.broker.open:
                card = p.card or {}
                live = card.get("live") or {}
                d = card.get("direction")
                stop = card.get("stop_below") if d == "BULL" else card.get("stop_above") if d == "BEAR" else None
                nxt = card.get("t2") if live.get("t1") else card.get("t1")
                mins = (now - p.opened_at).total_seconds() / 60
                row = {"IDEA": p.idea, "STRATEGY": p.cand.strategy, "DIRECTION": p.cand.direction, "LOTS": p.lots,
                       "OPENED": p.opened_at.strftime("%H:%M"), "MIN_OPEN": round(mins, 1),
                       "NET_MTM": round(self._mark(p), 2), "PEAK": live.get("peak"), "T1_DONE": bool(live.get("t1")),
                       "TARGET_HELD": live.get("target_held"),
                       "STOP": stop, "STOP_BELOW": card.get("stop_below") if d not in ("BULL", "BEAR") else None,
                       "STOP_ABOVE": card.get("stop_above") if d not in ("BULL", "BEAR") else None,
                       "T1": card.get("t1"), "T2": card.get("t2"), "T1_PNL": card.get("t1_pnl"),
                       "TIME_LIMIT_MIN": card.get("time_limit_min"),
                       "AT_STOP": getattr(risk.get(p.cand.candidate_id), "at_stop", None)}
                if card.get("time_limit_min") and not live.get("t1"):
                    row["TIME_LEFT_MIN"] = round(card["time_limit_min"] - mins, 1)
                if spot is not None and stop is not None:
                    row["TO_STOP_PTS"] = round(abs(spot - stop), 2)
                if spot is not None and nxt is not None:
                    row["TO_TARGET_PTS"] = round(abs(nxt - spot), 2)
                out[p.cand.candidate_id] = {k: v for k, v in row.items() if v is not None}
        return out

    def apply_rec(self, rec: dict, now: datetime, spot: float | None) -> str:
        """Carry out a trade-manager recommendation the head trader approved. Agents only reduce
        risk: a stop only moves toward spot (never past it), a target only further in the trade's
        favour, a booking is part of the lots. Returns what was done, or why not."""
        with self.lock:
            pos = next((p for p in self.broker.open if p.cand.candidate_id == rec["position"]), None)
            if pos is None:
                return "not open any more"
            if not pos.quoted(self.quote) and rec["action"] in ("EXIT", "BOOK"):
                return "no two-sided quote: not carried out"
            why = f"trade manager {rec['id']} (approved): {rec['why']}"
            act, card = rec["action"], pos.card or {}
            if act == "EXIT" or (act == "BOOK" and (rec.get("lots") or 0) >= pos.lots):
                self._close(pos, now, why)
                self._save(now)
                return "closed"
            if act == "BOOK":
                self._book(pos, rec["lots"], now, why)
                self._save(now)
                return f"booked {rec['lots']} lots"
            d, level = card.get("direction"), rec.get("value")
            if d not in ("BULL", "BEAR") or level is None or spot is None:
                return f"{act} needs a directional card and a level"
            sgn = 1 if d == "BULL" else -1
            if act == "TIGHTEN":
                key = "stop_below" if d == "BULL" else "stop_above"
                old = card.get(key)
                if (level - old) * sgn <= 0 or (spot - level) * sgn <= 0:
                    return f"stop {level:g} is not tighter than {old:g} and short of spot {spot:g}"
                card[key] = level
                card.setdefault("src", {})["stop"] = rec.get("level")
                self._save(now)
                return f"stop moved to {level:g}"
            key = "t2" if (card.get("live") or {}).get("t1") else "t1"
            old = card.get(key)
            if old is None or (level - old) * sgn <= 0:
                return f"target {level:g} is not beyond {old}"
            card[key] = level
            if key == "t1" and card.get("t2") is not None and (card["t2"] - level) * sgn <= 0:
                card["t2"] = level + (level - old)
            self._save(now)
            return f"{key.upper()} moved to {level:g}"

    def _shadow_idea(self, idea, now: datetime) -> None:
        """An idea armed: its virtual entry, with the exits a real position from it would have."""
        cand = idea.candidate()
        own = own_target(cand.strategy, idea.spec)
        level = profit_level(cand)[1] if cand.strategy in DEBIT_SPREADS and not idea.spec["target"] else None
        t = self.shadow.open("IDEA", idea.id, cand, now, inval=frozen_conditions(idea.spec["invalidation"], idea.frozen),
                             target=frozen_conditions(idea.spec["target"], idea.frozen), own_target=own, target_pnl=level,
                             card=cand.card)
        if t:
            self.ideas.update(idea.id, shadow=t.summary())

    def _shadow_grid(self, cand: Candidate, now: datetime) -> None:
        """The grid's top candidate at a request: the baseline the ideas have to beat."""
        own = cand.strategy in DEBIT_SPREADS
        self.shadow.open("GRID", cand.candidate_id, cand, now, own_target=own,
                         target_pnl=profit_level(cand)[1] if own else None)

    def _idea_target(self, idea, now: datetime) -> None:
        """An entered idea's target held. A position with a Trade Card takes it as T1 when in
        profit (desk.card.target_as_t1: book half, the stop to breakeven, the trail and T2 run the
        rest); otherwise (T1 done, or not in profit) the trade manager is told (POSITIONS
        TARGET_HELD). One without a card is closed. Without a full quote it is tried again next minute."""
        with self.lock:
            pos = next((p for p in self.broker.open if p.cand.candidate_id == idea.position), None)
            if pos is not None and pos.quoted(self.quote):
                why = f"idea {idea.id} target holds"
                if not pos.card:
                    self._close(pos, now, f"target: idea {idea.id} conditions hold")
                elif (action := target_as_t1(pos.card, pos.lots, pos.mtm(self.quote), why)) is None:
                    pos.card["live"]["target_held"] = f"{now:%H:%M}"
                    self.ideas.note(idea.id, f"{why}: not taken as T1 (T1 done or not in profit); "
                                             f"the trade manager is told", now)
                elif action[0] == "BOOK":
                    self._book(pos, math.ceil(pos.lots / 2), now, action[1])
                else:
                    self.state.release_stop(pos.cand.candidate_id)
                    self.ideas.note(idea.id, action[1], now)
                self._save(now)
                return
        if pos is not None:
            self.ideas.update(idea.id, target_hit=False)

    def _cards_before_request(self, conductor: Conductor, built: Built, x: Inputs, lot_size: int) -> None:
        """Every armed idea goes to the head trader with the risk officer's card, priced now."""
        armed = [i.id for i in self.ideas.live() if i.status == "ARMED" and i.cand]
        if not armed:
            return
        conductor.ensure_cards(built.market, x.now, armed)
        ctx = self.context(built, x, lot_size)
        for iid in armed:
            idea = self.ideas.get(iid)
            if idea.card_set and idea.cand:
                cand = candidate_from_dict(idea.cand)
                cand.card = self.card_for(idea, cand, ctx).row()
                self.ideas.update(iid, cand=asdict(cand))

    def idea_offers(self, built: Built, block: str | None) -> tuple[dict[str, Candidate], dict[str, dict]]:
        """The ideas the head trader may enter now (id -> candidate), and for every live idea
        whether it can be entered (True, or why not) and whether the regime's matrix allows
        its family."""
        allowed, _ = allowed_strategies(built.regime, self.regime_cfg)
        short = set(self.regime_cfg.get("short_premium", ("S1", "S2", "S4")))
        open_ids = self.open_ids()
        offered, info = {}, {}
        for idea in self.ideas.live():
            fam = idea.spec["family"]
            if block:
                why = f"no entry now: {block}"
            elif idea.status == "PROPOSED":
                why = "proposed: Python builds it at the next minute"
            elif not idea.cand:
                why = f"does not build now: {idea.issue}"
            elif idea.status != "ARMED":
                why = "tracked: its trigger has not held"
            elif built.regime.event_risk and fam in short:
                why = "EVENT_RISK: no short-premium entry (playbook)"
            elif idea.cand["candidate_id"] in open_ids:
                why = "this structure is already open"
            elif (idea.cand.get("card") or {}).get("issues"):
                why = "trade card: " + "; ".join(idea.cand["card"]["issues"])
            elif not idea.card_set:
                why = "waiting for the risk officer's card"
            else:
                why = None
                offered[idea.id] = candidate_from_dict(idea.cand)
            info[idea.id] = {"enterable": True if why is None else why, "matrix": "IN" if fam in allowed else "OUT"}
        return offered, info

    # --- head-trader requests ------------------------------------------------------------

    def request(self, conductor: Conductor, trigger: Trigger, built: Built, x: Inputs, lot_size: int,
                streamable: set[str], clock: Callable[[], datetime] | None = None) -> CycleOutcome:
        """One head-trader request. Ideas can be entered only when an entry is possible; the head
        trader always gets the book. While entries are open the grid's top candidate goes into
        the shadow book. `clock` gives the moment of execution (the head trader may take
        minutes); by default the request time plus the time it took."""
        started = time.monotonic()
        now = x.now
        block = self.entry_block(now)
        if trigger.kind == "OPENING":
            block = block or "no entry before the opening range is complete"
        cands: list[Candidate] = []
        if not block:
            cands, ok = self.offer(built, x, lot_size, streamable)
            if ok and self.shadow:
                self._shadow_grid(ok[0], now)
        if self.ideas and not block:
            self._cards_before_request(conductor, built, x, lot_size)
        offered, info = self.idea_offers(built, block) if self.ideas else ({}, {})
        agents = conductor.decide(trigger, built.market, info, self.open_ids(), now, book=self.book(now), entries=block)
        out = CycleOutcome(built, cands, agents, entries=block, offered=offered)
        exec_now = clock() if clock else now + timedelta(seconds=time.monotonic() - started)
        self.execute(out, offered, exec_now, built, conductor.coverage(exec_now))
        for rec in agents.approved:
            done = self.apply_rec(rec, exec_now, built.spot)
            conductor.rec_done(rec["id"], done, exec_now)
            log.info("rec %s %s %s: %s", rec["id"], rec["action"], rec["position"], done)
        if out.entered:
            idea = self.ideas.get(out.entered.idea) if self.ideas and out.entered.idea else None
            conductor.position_watches(agents.decision, out.entered.cand.candidate_id, built.market, exec_now,
                                       extra=frozen_conditions(idea.spec["invalidation"], idea.frozen) if idea else ())
        if self.ideas:
            self.ideas.after_decision(exec_now, out.entered.idea if out.entered else None)
        return out

    def execute(self, out: CycleOutcome, offered: dict[str, Candidate], now: datetime, built: Built,
                coverage: int | None = None) -> None:
        """Carry out the head trader's decision. An ENTER needs `coverage` (fresh specialist
        reads) of at least MIN_COVERAGE and a net premium that has not moved more than the
        re-price tolerance since it was offered. The day context never blocks an entry."""
        d = out.agents.decision
        with self.lock:
            # Idea mutations use their own shared database lock. Hold it through the fill
            # and transition so a minute update cannot invalidate an accepted entry.
            idea_lock = self.ideas._lock if self.ideas else threading.RLock()
            with idea_lock:
                latest = self._latest_snapshot
                if d.action == Action.ENTER:
                    cand = offered.get(d.idea_id)
                    idea = self.ideas.get(d.idea_id) if self.ideas else None
                    latest = self._latest_snapshot
                    if cand is None:
                        out.blocked = "idea was not offered"
                    elif self.ideas and (not idea or idea.status != "ARMED" or not idea.cand or
                                         idea.cand["candidate_id"] != cand.candidate_id or
                                         idea.cand.get("rejected") or not idea.cand.get("lots") or
                                         [(l["instrument_key"], l["strike"], l["side"], l["action"]) for l in idea.cand["legs"]] !=
                                         [(l.instrument_key, l.strike, l.side, l.action) for l in cand.legs]):
                        out.blocked = "idea is no longer armed with the offered candidate"
                    elif coverage is not None and coverage < MIN_COVERAGE:
                        out.blocked = f"only {coverage} of 4 specialists have a fresh read (need {MIN_COVERAGE})"
                    elif latest and (health_issue := self._snapshot_issue(*latest, now)):
                        out.blocked = health_issue
                    elif latest and latest[1].regime.event_risk and cand.strategy in set(self.regime_cfg.get("short_premium", ("S1", "S2", "S4"))):
                        out.blocked = "EVENT_RISK: no short-premium entry"
                    else:
                        quotes = {l.instrument_key: self.quote(l.instrument_key) for l in cand.legs}
                        out.blocked = self._reprice(cand, quotes)
                    if out.blocked:
                        log.info("ENTER %s refused: %s", d.idea_id, out.blocked)
                if not out.blocked:
                    self._execute(out, offered, now, latest[1] if latest else built,
                                  quotes if d.action == Action.ENTER else None)
        if self.day:
            idea = self.ideas.get(out.entered.idea) if self.ideas and out.entered and out.entered.idea else None
            self.day.record(d.model_dump(mode="json"), now,
                            entered=out.entered.cand.candidate_id if out.entered else None,
                            idea=idea.spec if idea else None)

    def _snapshot_issue(self, x: Inputs, built: Built, now: datetime) -> str | None:
        age = (now - x.now).total_seconds()
        if age < 0 or age > 120:
            return "latest snapshot is stale or from the future"
        if self.execution_health is not None:
            try:
                health = self.execution_health(now)
            except Exception:
                log.exception("live execution health check failed")
                return "live execution health is unavailable"
            # Live ages are measured at execution, not at snapshot preparation.
            age = 0
            if health is None:
                return "live execution health is unavailable"
        else:
            health = x.health
            if health is None:  # Offline/replay inputs do not provide live health.
                return None
        limits = stale_limits(self.cfg)
        # The inputs a fill is priced and gated on. India VIX is disseminated in steps (about every
        # 15 s) and prices nothing here; the agents see VOL's status in their packets.
        fields = {"SPOT_AGE_S": "spot", "FUT_AGE_S": "futures",
                  "CHAIN_REST_AGE_S": "chain_rest", "OPTION_OI_AGE_S": "option_oi",
                  "STOCKS_MAX_AGE_S": "constituents", "BARS_AGE_S": "bars"}
        status = health.get("STATUS", {})
        if age < 0 or any(status.get(k) != "OK" for k in ("PX", "OC", "BR")):
            return "latest snapshot health is stale or incomplete"
        for field, limit in fields.items():
            value = health.get(field)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or value + age > limits[limit]:
                return f"latest snapshot {field} is stale or unavailable"
        return None

    def _reprice(self, cand: Candidate, quotes: dict | None = None) -> str | None:
        """Rebuild the net premium from live quotes; a reason to refuse, or None."""
        net = 0.0
        for l in cand.legs:
            bid, ask = quotes[l.instrument_key] if quotes is not None else self.quote(l.instrument_key)
            if not valid_quote(bid, ask):
                return f"re-price: no two-sided quote for {l.instrument_key}"
            net += l.sign * (ask if l.action == "BUY" else bid)
        tol = self.cfg["risk"].get("reprice_tolerance_pct", REPRICE_TOLERANCE_PCT)
        if abs(net - cand.net_premium) > max(abs(cand.net_premium) * tol / 100, REPRICE_MIN_POINTS):
            return f"re-price: net premium {cand.net_premium:.2f} is now {net:.2f}"
        return None

    def _from_idea(self, pos: Position, iid: str, offered: Candidate, offered_lots: int, now: datetime) -> None:
        """The position takes its idea's profit rule: S3/S7 drop "65% of the expiry max profit"
        (out of reach intraday) for the idea's target conditions, or without any, its one-SD
        profit level scaled to the lots held. S6 drops its premium target only for the idea's
        target conditions."""
        idea = self.ideas.enter(iid, pos.cand.candidate_id, now)
        pos.idea = iid
        pos.own_target = own_target(pos.cand.strategy, idea.spec)
        if pos.cand.strategy in DEBIT_SPREADS:
            level = profit_level(offered)[1]
            if not idea.spec["target"] and level is not None:
                pos.target_pnl = round(level / offered_lots * pos.lots, 2)

    def observe_regime(self, trend: Trend) -> None:
        """The per-minute regime, so trend exits do not wait for a head-trader request."""
        self.trends.append(trend)

    def _execute(self, out: CycleOutcome, offered: dict[str, Candidate], now: datetime, built: Built, quotes: dict | None = None) -> None:
        d = out.agents.decision
        if d.action == Action.EXIT_REQUEST:
            pos = next((p for p in self.broker.open if p.cand.candidate_id == d.candidate_id), None)
            if pos is None:  # a stop or target closed it while the head trader was deciding
                log.info("exit request for %s ignored: already closed", d.candidate_id)
            elif pos.quoted(self.quote):
                out.exited = self._close(pos, now, "head trader exit request")
        elif d.action == Action.ENTER:
            cand = offered[d.idea_id]
            offered_lots = cand.lots
            # Size by conviction: 1, 2 or 3 lots (1 after a losing streak). The quantity is fixed
            # first: per-order fees do not scale with lots.
            lots = self.gate.lots_allowed(self.state, LOTS.get(d.size_choice.value, 0))
            if lots < 1:
                out.blocked = "no size chosen"
                return
            cand = cand.resized(lots, self.costs)
            qty = lots * cand.lot_size
            slip = self.broker._slip()
            legs = []
            opening = closing = 0.0
            for leg in cand.legs:
                bid, ask = quotes[leg.instrument_key]
                buy = leg.action == "BUY"
                fill = ask + slip if buy else max(bid - slip, 0.05)
                exit_fill = max(bid - slip, 0.05) if buy else ask + slip
                opening += order_charges(fill * qty, buy, self.costs)["total"]
                closing += order_charges(exit_fill * qty, not buy, self.costs)["total"]
                legs.append(replace(leg, price=fill))
            net = sum(l.sign * l.price for l in legs)
            old_net = sum(l.sign * l.price for l in cand.legs)
            unit_loss = (cand.max_loss - cand.costs) / (cand.lots * cand.lot_size)
            # Exit charges use the frozen opposite-side prices as an estimate. Include
            # exit slippage separately: entry slippage is already in the fill premium.
            estimated_costs = opening + closing + slip * qty * len(legs)
            max_loss = max(0.0, (unit_loss + net - old_net) * qty + estimated_costs)
            max_profit = None
            if cand.max_profit is not None:
                unit_profit = (cand.max_profit + cand.costs) / (cand.lots * cand.lot_size)
                max_profit = round((unit_profit - (net - old_net)) * qty - estimated_costs, 2)
            cand = replace(cand, legs=legs, lots=lots, net_premium=net,
                           costs=round(estimated_costs, 2), max_loss=round(max_loss, 2),
                           max_profit=max_profit,
                           reward_risk=round(max_profit / max_loss, 3) if max_profit is not None and max_loss else 0.0)
            ages = [self.tick_age(l.instrument_key) for l in cand.legs]
            # The card is per lot at the offered prices; a worse fill loses that much more at the stop.
            card = dict(cand.card or {})
            loss_lot = card.get("loss_at_stop")
            if loss_lot is not None:
                loss_lot = round(loss_lot + max(net - old_net, 0.0) * cand.lot_size, 2)
            out.gate = self.gate.check(cand, self.state, now, built.is_expiry_day, ages, loss_lot)
            if out.gate.ok:
                out.entered = pos = self.broker.enter(cand, cand.lots, now, quotes)
                pos.card = {**card, "loss_at_stop": loss_lot, "lots": lots}
                self.state.open.append(OpenRisk(cand.candidate_id, cand.max_loss, at_stop=loss_lot * lots,
                                                capital=capital_in_use(cand, lots, self.gate.spread_margin)))
                log.info("ENTER %s x%d from idea %s (loses %.0f at the stop, expiry worst case %.0f)",
                         cand.candidate_id, cand.lots, d.idea_id, loss_lot * lots, cand.max_loss)
                if self.ideas:
                    self._from_idea(pos, d.idea_id, offered[d.idea_id], offered_lots, now)
            else:
                log.info("risk gate blocked %s: %s", cand.candidate_id, out.gate.reasons)
        if out.entered or out.exited:
            self._save(now)

    # --- status --------------------------------------------------------------------

    def status(self, now: datetime) -> dict:
        with self.lock:
            return self._status(now)

    def _open_rows(self) -> list[dict]:
        risk = {o.candidate_id: o for o in self.state.open}
        return [{"candidate_id": p.cand.candidate_id, "lots": p.lots, "opened": p.opened_at.isoformat(),
                 "net_mtm": round(self._mark(p), 2), "quoted": p.quoted(self.quote),
                 "at_stop": getattr(risk.get(p.cand.candidate_id), "at_stop", None),
                 "worst_case": getattr(risk.get(p.cand.candidate_id), "max_loss", None)}
                for p in self.broker.open]

    def book(self, now: datetime) -> dict:
        """The head trader's view of the book: P&L against the daily stop and target, and each
        open position. Python's numbers, so the head trader may cite them."""
        with self.lock:
            st, g = self.state, self.gate
            day = st.realized_today + st.unrealized
            return {
                "REALISED_TODAY": round(st.realized_today, 2), "UNREALISED": round(st.unrealized, 2),
                "DAY_PNL": round(day, 2), "DAILY_STOP": g.daily_limit, "ROOM_TO_STOP": round(g.daily_limit + day, 2),
                # Room for a new trade's loss at its stop: the daily stop less realised losses and open stops.
                "RISK_ROOM": round(g.daily_limit + min(st.realized_today, 0) - sum(o.at_stop for o in st.open), 2),
                "LOSS_PER_LOT_AT_STOP_MAX": g.per_lot_at_stop, "MAX_LOTS_NOW": g.lots_allowed(st, 3),
                "PROFIT_LOCK": {"AFTER": g.lock_after, "AT": g.lock_at, "DAY_PEAK": round(st.day_peak, 2)},
                "EXPOSURE": self.last_exposure,
                "CONSECUTIVE_LOSSES": st.consecutive_losses, "HALTED": st.halted_reason,
                "QUOTES": self.quote_source() if self.quote_source else "FEED",
                "OPEN": {r["candidate_id"]: {"LOTS": r["lots"], "OPENED": r["opened"][11:16], "NET_MTM": r["net_mtm"],
                                             "AT_STOP": r["at_stop"], "WORST_CASE": r["worst_case"],
                                             "QUOTED": r["quoted"]}
                         for r in self._open_rows()},
            }

    def _status(self, now: datetime) -> dict:
        return {
            "time": now.isoformat(timespec="seconds"),
            "realized_today": round(self.state.realized_today, 2),
            "unrealized": round(self.state.unrealized, 2),
            "daily_stop": self.gate.daily_limit,
            "profit_lock": {"after": self.gate.lock_after, "at": self.gate.lock_at,
                            "day_peak": round(self.state.day_peak, 2)},
            "halted": self.state.halted_reason,
            "consecutive_losses": self.state.consecutive_losses,
            "last_trend": self.last_trend.value if self.last_trend else None,
            "open": self._open_rows(),
            "charges_today": round(sum(p.entry_costs + p.exit_costs for p in self.broker.closed)
                                   + sum(p.entry_costs for p in self.broker.open), 2),
            "closed": [{"candidate_id": p.cand.candidate_id, "net_pnl": round(p.pnl, 2),
                        "gross_pnl": round(p.gross_pnl, 2), "charges": round(p.entry_costs + p.exit_costs, 2),
                        "reason": p.exit_reason}
                       for p in self.broker.closed],
        }

    # --- exits ---------------------------------------------------------------------

    def manage_exits(self, now: datetime, spot: float | None) -> list[Position]:
        with self.lock:
            return self._manage_exits(now, spot)

    def _mark(self, pos: Position) -> float:
        """Net MTM from live quotes; the last good value while any leg lacks a two-sided quote
        (e.g. right after a restart, before the feed has ticked), so a missing quote never
        reads as a total loss."""
        if pos.quoted(self.quote):
            pos.last_mtm = pos.mtm(self.quote)
        return pos.last_mtm

    def _manage_exits(self, now: datetime, spot: float | None) -> list[Position]:
        closed, changed = [], False
        self.state.unrealized = sum(self._mark(p) for p in self.broker.open)
        was_halted = self.state.halted_reason
        halted = self.gate.update_kill_switch(self.state)
        flat = self.gate.must_be_flat(now) or bool(halted)
        # The trail runs from each card's peak: a new peak is saved, so a restart keeps it.
        peaks = [(p.card or {}).get("live", {}).get("peak") for p in self.broker.open]
        for pos in list(self.broker.open):
            if not pos.quoted(self.quote):
                if not flat:  # stops and targets wait for real quotes
                    log.warning("%s: a leg has no two-sided quote; exit checks skipped", pos.cand.candidate_id)
                    continue
                log.error("%s: forced exit pending usable quotes; position remains unresolved", pos.cand.candidate_id)
                continue
            action = self.exit_action(pos, now, spot, flat)
            if halted and flat:
                action = ("CLOSE", f"kill switch: {halted}")
            if action is None:
                continue
            kind, reason = action
            if kind == "CLOSE":
                closed.append(self._close(pos, now, reason))
            elif kind == "BOOK":
                self._book(pos, math.ceil(pos.lots / 2), now, reason)
                changed = True
            else:                                   # T1 on one lot: the stop is at breakeven
                self.state.release_stop(pos.cand.candidate_id)
                if pos.idea and self.ideas:
                    self.ideas.note(pos.idea, reason, now)
                changed = True
        if not changed and not closed and len(peaks) == len(self.broker.open):
            changed = peaks != [(p.card or {}).get("live", {}).get("peak") for p in self.broker.open]
        if closed or changed or halted != was_halted:
            self._save(now)
        self.state.unrealized = sum(self._mark(p) for p in self.broker.open)
        return closed

    def exit_action(self, pos: Position, now: datetime, spot: float | None, flat: bool) -> tuple[str, str] | None:
        """What to do with one position (real or shadow) now: ("CLOSE" | "BOOK" | "T1", reason) or
        None. A position with a Trade Card is managed by it (desk.card.manage: the thesis stop, the
        backstop, T1, the trail, T2, the time limit); one without (the grid's) by the playbook."""
        if pos.card:
            if flat:
                return "CLOSE", "time: forced flat"
            return manage(pos.card, pos.lots, pos.mtm(self.quote), spot, (now - pos.opened_at).total_seconds() / 60)
        reason = self.exit_reason(pos, now, spot, flat)
        return ("CLOSE", reason) if reason else None

    def exit_reason(self, pos: Position, now: datetime, spot: float | None, flat: bool) -> str | None:
        """The playbook's exit rules for a position without a Trade Card, or None to hold."""
        short_delta = self._short_delta(pos, now, spot) if pos.cand.strategy == "S1" else None
        return exit_signal(pos, self.quote, now, force_flat=flat, short_strike_delta=short_delta,
                           trend_invalidated=self._trend_invalidated(pos), spot=spot)

    def _book(self, pos: Position, lots: int, now: datetime, reason: str) -> Position:
        """Book part of a position at T1: realised now, the rest runs with its stop at breakeven."""
        part = self.broker.reduce(pos, lots, now, reason)
        self.state.record_partial(pos.cand.candidate_id, part.pnl, pos.lots / (pos.lots + lots))
        pos.card["lots"] = pos.lots
        if pos.idea and self.ideas:
            self.ideas.note(pos.idea, f"{reason}: booked {lots} lots, net {part.pnl:.2f}; {pos.lots} run", now)
        log.info("BOOK %s x%d (%s) net %.0f, %d lots run", pos.cand.candidate_id, lots, reason, part.pnl, pos.lots)
        if self.journal_dir:
            self._journal_trade(part)
        return part

    def _short_delta(self, pos: Position, now: datetime, spot: float | None) -> float | None:
        """Largest |delta| of the short legs, solved locally from the live quote."""
        if spot is None:
            return None
        expiry = datetime.combine(datetime.fromisoformat(pos.cand.expiry).date(), EXPIRY_TIME)
        t = op.year_fraction(now, expiry)
        fwd = spot + self.basis if self.basis is not None else spot * math.exp(self.rate * t)
        deltas = []
        for l in pos.cand.legs:
            if l.action != "SELL":
                continue
            bid, ask = self.quote(l.instrument_key)
            d = op.local_delta(op.option_price(bid, ask, None), fwd, l.strike, t, self.rate, l.side)
            if d is not None:
                deltas.append(abs(d))
            vendor = self.delta(l.instrument_key) if self.delta else None
            log.debug("%s delta local %s vendor %s", l.instrument_key, d, vendor)
        return max(deltas) if deltas else None

    def _trend_invalidated(self, pos: Position) -> bool:
        """A directional trade's trend is gone: two consecutive labels against it, so one
        noisy minute does not close it."""
        if pos.cand.strategy not in ("S3", "S6", "S7") or len(self.trends) < self.trends.maxlen:
            return False
        against = ("DOWN", "STRONG_DOWN", "RANGE") if pos.cand.direction == "BULL" else ("UP", "STRONG_UP", "RANGE")
        return all(t.value in against for t in self.trends)

    def _close(self, pos: Position, now: datetime, reason: str) -> Position:
        self.broker.exit(pos, now, reason)
        self.state.record_close(pos.cand.candidate_id, pos.pnl)
        if pos.idea and self.ideas:
            self.ideas.closed(pos.idea, pos.pnl, reason, now)
        log.info("EXIT %s (%s) net %.0f = gross %.0f - charges %.0f", pos.cand.candidate_id, reason, pos.pnl,
                 pos.gross_pnl, pos.entry_costs + pos.exit_costs)
        if self.journal_dir:
            self._journal_trade(pos)
        return pos

    def _journal_trade(self, pos: Position) -> None:
        path = Path(self.journal_dir) / f"trades-{pos.closed_at:%Y-%m-%d}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"candidate_id": pos.cand.candidate_id, "idea": pos.idea, "strategy": pos.cand.strategy, "lots": pos.lots,
                 "qty": pos.qty, "opened": pos.opened_at.isoformat(), "closed": pos.closed_at.isoformat(),
                 "reason": pos.exit_reason, "entry": pos.entry, "exit": pos.exit,
                 "gross_pnl": round(pos.gross_pnl, 2),
                 "charges": {k: round(v, 2) for k, v in pos.charges.items()},
                 "net_pnl": round(pos.pnl, 2)}
        with open(path, "a") as fh:
            fh.write(json.dumps(entry) + "\n")

    # --- the day's ideas --------------------------------------------------------------------

    def ideas_day(self, out_dir: str | Path, now: datetime) -> list[str]:
        """data/desk/ideas/<date>.json: every idea with its history, the shadow book, and the
        summary lines (also returned, for the end-of-day record the morning brief reads)."""
        if not self.ideas:
            return []
        ideas = self.ideas.all()
        names = {i.id: {"thesis": i.spec["thesis"]} for i in ideas}
        summary = self.shadow.summary(names) if self.shadow else []
        entered = [i for i in ideas if i.pnl is not None]
        if entered:
            summary.append("entered: " + ", ".join(f"{i.id} net {i.pnl:+.0f}" for i in entered))
        data = {"date": now.date().isoformat(), "ideas": [asdict(i) for i in ideas],
                "shadow": [asdict(t) for t in self.shadow.all()] if self.shadow else [], "summary": summary}
        path = Path(out_dir) / f"{now:%Y-%m-%d}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(data, indent=1, default=str))
        return summary
