"""The desk loop logic, independent of where data comes from.

decision_cycle(): snapshot -> regime -> candidates -> agents -> risk gate -> paper fill
manage_exits():   mark-to-market, playbook exits, kill switches, forced flat
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from desk import persist
from desk.agents.daycontext import DayContext
from desk.agents.desk import CycleResult, run_cycle
from desk.agents.llm import Transport
from desk.agents.mesh import Mesh
from desk.agents.schemas import Action, Size
from desk.features import options as op
from desk.paper import PaperBroker, Position, exit_signal
from desk.regime import Trend, allowed_strategies
from desk.risk import Decision, OpenRisk, RiskGate, RiskState
from desk.snapshot import EXPIRY_TIME, Built, Inputs, build
from desk.strategies import Candidate, Context, generate, tradeable

log = logging.getLogger(__name__)

Quote = Callable[[str], tuple[float, float]]


# An ENTER needs this many of the four specialists (price, chain, vol, breadth) with a fresh read.
MIN_COVERAGE = 3
SPECIALISTS = ("price", "chain", "vol", "breadth")
REPRICE_TOLERANCE_PCT = 10.0
REPRICE_MIN_POINTS = 0.5          # so a near-zero net premium is not refused for a tick


def fresh_reads(views: dict) -> int:
    """Specialists with a non-abstained read in this round's views."""
    return sum(isinstance(views.get(r), dict) for r in SPECIALISTS)


@dataclass
class CycleOutcome:
    built: Built
    candidates: list[Candidate]
    agents: CycleResult
    gate: Decision | None = None
    entered: Position | None = None
    exited: Position | None = None
    blocked: str | None = None       # why an ENTER was refused before the risk gate


class Desk:
    def __init__(self, cfg: dict, regime_cfg: dict, costs: dict, analyst: Transport, trader: Transport,
                 quote: Quote, tick_age: Callable[[str], float], delta: Callable[[str], float | None] | None = None,
                 journal_dir: str | None = None, max_candidates: int = 8, state_path: str | None = None,
                 day: DayContext | None = None, extra_sections: Callable[[Built, Inputs], dict] | None = None,
                 mesh: Mesh | None = None):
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
        self.gate = RiskGate(cfg["risk"])
        self.state = RiskState()
        self.broker = PaperBroker(costs, quote)
        self.last_trend: Trend | None = None
        # The last two trend labels exits read: per minute on the live desk, else per round.
        self.trends: deque[Trend] = deque(maxlen=2)
        self.minute_regime = False
        # For local greeks between rounds: forward = spot + basis from the last round's parity forward.
        self.basis: float | None = None
        self.rate: float = regime_cfg.get("pricing", {}).get("risk_free_rate", 0.065)
        # decision_cycle runs in a worker thread while manage_exits keeps running on the
        # event loop, so every broker/risk-state mutation happens under this lock.
        self.lock = threading.RLock()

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
        """Snapshot, regime, the live desk's extra sections, and the plan's scenarios and levels."""
        built = build(x, self.regime_cfg)
        self.last_trend = built.regime.trend
        self.basis, self.rate = built.forward - built.spot, built.risk_free_rate
        if self.extra_sections:
            built.market.update(self.extra_sections(built, x))
        if self.day:
            self.day.update_scenarios(built.market, x.now)
            levels = self.day.plan_levels()
            if levels:
                built.market["PLAN_LEVELS"] = levels
        return built

    def offer(self, built: Built, x: Inputs, lot_size: int, streamable: set[str]) -> tuple[list[Candidate], list[Candidate]]:
        """All candidates built this round, and the tradeable ones offered to the head trader."""
        allowed, half = allowed_strategies(built.regime, self.regime_cfg)
        ctx = Context(spot=built.spot, t_years=built.t_years, atm_iv=built.atm_iv,
                      forecast_vol=built.forecast_vol, lot_size=lot_size,
                      max_loss_per_trade=self.gate.trade_limit, max_lots=self.gate.max_lots, half_size=half)
        direction = {"UP": "BULL", "STRONG_UP": "BULL", "DOWN": "BEAR", "STRONG_DOWN": "BEAR"}.get(
            built.regime.trend.value)
        cands = generate(allowed, built.chain, f"{x.expiry:%Y-%m-%d}", ctx, self.costs, direction,
                         built.expected_move, built.strike_step)
        # Exits need live quotes, so only structures whose legs are on the feed are eligible.
        for c in cands:
            if any(l.instrument_key not in streamable for l in c.legs):
                c.rejected.append("leg not on live feed")
        return cands, tradeable(cands)[: self.max_candidates]

    def decision_cycle(self, x: Inputs, lot_size: int, streamable: set[str]) -> CycleOutcome:
        started = time.monotonic()
        built = self.prepare(x)
        if not self.minute_regime:
            self.trends.append(built.regime.trend)
        cands, ok = self.offer(built, x, lot_size, streamable)
        rows = [c.table_row() for c in ok]

        open_ids = {p.cand.candidate_id for p in self.broker.open}
        context = self.day.round_context(open_ids) if self.day else None
        agents = run_cycle(built.market, rows, self.analyst, self.trader, x.now, open_ids, self.journal_dir,
                           context=context, mesh=self.mesh)
        out = CycleOutcome(built, cands, agents)
        # The head trader may take minutes; time checks and fills use the moment of execution.
        exec_now = x.now + timedelta(seconds=time.monotonic() - started)
        self.execute(out, ok, exec_now, built, coverage=fresh_reads(agents.views))
        return out

    def execute(self, out: CycleOutcome, ok: list[Candidate], now: datetime, built: Built,
                coverage: int | None = None, fits_off: str | None = None) -> None:
        """Carry out the head trader's decision. An ENTER needs `coverage` (fresh specialist
        reads) of at least MIN_COVERAGE, a scenario it was offered under still on, and a net
        premium that has not moved more than the re-price tolerance since it was offered."""
        d = out.agents.decision
        if d.action == Action.ENTER:
            cand = next(c for c in ok if c.candidate_id == d.candidate_id)
            if coverage is not None and coverage < MIN_COVERAGE:
                out.blocked = f"only {coverage} of 4 specialists have a fresh read (need {MIN_COVERAGE})"
            elif fits_off:
                out.blocked = f"scenario {fits_off} it was offered under is no longer active"
            else:
                out.blocked = self._reprice(cand)
            if out.blocked:
                log.info("ENTER %s refused: %s", d.candidate_id, out.blocked)
        with self.lock:
            if not out.blocked:
                self._execute(out, ok, now, built)
        if self.day:
            self.day.record(d.model_dump(mode="json"), now,
                            entered=out.entered.cand.candidate_id if out.entered else None)

    def _reprice(self, cand: Candidate) -> str | None:
        """Rebuild the net premium from live quotes; a reason to refuse, or None."""
        net = 0.0
        for l in cand.legs:
            bid, ask = self.quote(l.instrument_key)
            if not (bid > 0 and ask > 0):
                return f"re-price: no two-sided quote for {l.instrument_key}"
            net += l.sign * (ask if l.action == "BUY" else bid)
        tol = self.cfg["risk"].get("reprice_tolerance_pct", REPRICE_TOLERANCE_PCT)
        if abs(net - cand.net_premium) > max(abs(cand.net_premium) * tol / 100, REPRICE_MIN_POINTS):
            return f"re-price: net premium {cand.net_premium:.2f} is now {net:.2f}"
        return None

    def observe_regime(self, trend: Trend) -> None:
        """The per-minute regime (live desk), so trend exits do not wait for a decision round."""
        self.minute_regime = True
        self.trends.append(trend)

    def _execute(self, out: CycleOutcome, ok: list[Candidate], now: datetime, built: Built) -> None:
        d = out.agents.decision
        if d.action == Action.EXIT_REQUEST:
            pos = next((p for p in self.broker.open if p.cand.candidate_id == d.candidate_id), None)
            if pos is None:  # a stop or target closed it while the head trader was deciding
                log.info("exit request for %s ignored: already closed", d.candidate_id)
            else:
                out.exited = self._close(pos, now, "head trader exit request")
        elif d.action == Action.ENTER:
            cand = next(c for c in ok if c.candidate_id == d.candidate_id)
            if d.size_choice == Size.HALF and cand.lots > 1:
                per_lot = cand.max_loss / cand.lots
                cand = replace(cand, lots=cand.lots // 2, max_loss=round(per_lot * (cand.lots // 2), 2))
            ages = [self.tick_age(l.instrument_key) for l in cand.legs]
            margin_in_use = sum(o.max_loss for o in self.state.open)  # max-loss proxy until margin API is wired
            out.gate = self.gate.check(cand, self.state, now, built.is_expiry_day, ages,
                                       margin_required=cand.max_loss, margin_in_use=margin_in_use)
            if out.gate.ok:
                cand = replace(cand, max_loss=round(cand.max_loss / cand.lots * out.gate.lots, 2),
                               lots=out.gate.lots) if out.gate.lots != cand.lots else cand
                out.entered = self.broker.enter(cand, cand.lots, now)
                self.state.open.append(OpenRisk(cand.candidate_id, cand.max_loss))
                log.info("ENTER %s x%d (worst case %.0f)", cand.candidate_id, cand.lots, cand.max_loss)
            else:
                log.info("risk gate blocked %s: %s", cand.candidate_id, out.gate.reasons)
        if out.entered or out.exited:
            self._save(now)

    # --- status --------------------------------------------------------------------

    def status(self, now: datetime) -> dict:
        with self.lock:
            return self._status(now)

    def _status(self, now: datetime) -> dict:
        return {
            "time": now.isoformat(timespec="seconds"),
            "realized_today": round(self.state.realized_today, 2),
            "unrealized": round(self.state.unrealized, 2),
            "daily_stop": self.gate.daily_limit,
            "profit_target": self.gate.profit_target,
            "halted": self.state.halted_reason,
            "consecutive_losses": self.state.consecutive_losses,
            "last_trend": self.last_trend.value if self.last_trend else None,
            "open": [{"candidate_id": p.cand.candidate_id, "lots": p.lots, "opened": p.opened_at.isoformat(),
                      "net_mtm": round(self._mark(p), 2), "quoted": p.quoted(self.quote), "worst_case": next(
                          (o.max_loss for o in self.state.open if o.candidate_id == p.cand.candidate_id), None)}
                     for p in self.broker.open],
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
        closed = []
        self.state.unrealized = sum(self._mark(p) for p in self.broker.open)
        was_halted = self.state.halted_reason
        halted = self.gate.update_kill_switch(self.state)
        flat = self.gate.must_be_flat(now) or bool(halted)
        for pos in list(self.broker.open):
            if not pos.quoted(self.quote):
                if not flat:  # stops and targets wait for real quotes
                    log.warning("%s: a leg has no two-sided quote; exit checks skipped", pos.cand.candidate_id)
                    continue
                log.warning("%s: closing on forced flat without a full quote", pos.cand.candidate_id)
            short_delta = self._short_delta(pos, now, spot) if pos.cand.strategy == "S1" else None
            reason = exit_signal(pos, self.quote, now, force_flat=flat, short_strike_delta=short_delta,
                                 trend_invalidated=self._trend_invalidated(pos), spot=spot)
            if halted and flat:
                reason = f"kill switch: {halted}"
            if reason:
                closed.append(self._close(pos, now, reason))
        if closed or halted != was_halted:
            self._save(now)
        return closed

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
        if pos.cand.strategy not in ("S3", "S7") or len(self.trends) < self.trends.maxlen:
            return False
        against = ("DOWN", "STRONG_DOWN", "RANGE") if pos.cand.direction == "BULL" else ("UP", "STRONG_UP", "RANGE")
        return all(t.value in against for t in self.trends)

    def _close(self, pos: Position, now: datetime, reason: str) -> Position:
        self.broker.exit(pos, now, reason)
        self.state.record_close(pos.cand.candidate_id, pos.pnl)
        log.info("EXIT %s (%s) net %.0f = gross %.0f - charges %.0f", pos.cand.candidate_id, reason, pos.pnl,
                 pos.gross_pnl, pos.entry_costs + pos.exit_costs)
        if self.journal_dir:
            self._journal_trade(pos)
        return pos

    def _journal_trade(self, pos: Position) -> None:
        path = Path(self.journal_dir) / f"trades-{pos.closed_at:%Y-%m-%d}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"candidate_id": pos.cand.candidate_id, "strategy": pos.cand.strategy, "lots": pos.lots,
                 "qty": pos.qty, "opened": pos.opened_at.isoformat(), "closed": pos.closed_at.isoformat(),
                 "reason": pos.exit_reason, "entry": pos.entry, "exit": pos.exit,
                 "gross_pnl": round(pos.gross_pnl, 2),
                 "charges": {k: round(v, 2) for k, v in pos.charges.items()},
                 "net_pnl": round(pos.pnl, 2)}
        with open(path, "a") as fh:
            fh.write(json.dumps(entry) + "\n")
