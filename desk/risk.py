"""Hard risk gate. Plain Python, no agent can override it.

A new trade is accepted only if, even when it and every open structure hit
their worst case, the day's loss stays within the daily stop.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from math import isfinite

from desk.clock import parse_hhmm as _t
from desk.strategies import Candidate


@dataclass
class OpenRisk:
    candidate_id: str
    max_loss: float          # remaining worst case, rupees


@dataclass
class RiskState:
    realized_today: float = 0.0
    realized_week: float = 0.0
    unrealized: float = 0.0
    consecutive_losses: int = 0
    open: list[OpenRisk] = field(default_factory=list)
    halted_reason: str | None = None

    def record_close(self, candidate_id: str, pnl: float) -> None:
        i = next((i for i, o in enumerate(self.open) if o.candidate_id == candidate_id), None)
        if i is not None:
            del self.open[i]
        self.realized_today += pnl
        self.realized_week += pnl
        self.consecutive_losses = self.consecutive_losses + 1 if pnl < 0 else 0


@dataclass
class Decision:
    ok: bool
    lots: int
    reasons: list[str]


class RiskGate:
    def __init__(self, risk_cfg: dict):
        c = risk_cfg
        self.capital = float(c["capital"])
        self.daily_limit = self.capital * c["max_daily_loss_pct"] / 100
        self.weekly_limit = self.capital * c["max_weekly_loss_pct"] / 100
        self.trade_limit = self.capital * c["max_loss_per_trade_pct"] / 100
        # Daily profit target (Sidhant, 2026-10-28: Rs 10,000 = 5%). Once realised P&L reaches it,
        # no new entries; open positions keep their mechanical exits. null in settings disables it.
        target_pct = c.get("daily_profit_target_pct", 5.0)
        self.profit_target = self.capital * target_pct / 100 if target_pct else None
        self.max_open = int(c["max_open_structures"])
        self.max_lots = int(c["max_lots_per_structure"])
        self.max_margin_pct = float(c["max_margin_utilisation_pct"])
        self.no_entry_before = _t(c["no_entry_before"])
        self.no_entry_after = _t(c["no_entry_after"])
        self.no_entry_after_expiry = _t(c["no_entry_after_expiry_day"])
        self.force_flat = _t(c["force_flat"])
        self.max_tick_age = float(c["max_tick_age_s"])
        self.halve_after = int(c["consecutive_losses_halve_size"])

    # --- kill switches -----------------------------------------------------------

    def update_kill_switch(self, st: RiskState) -> str | None:
        """Call on every mark-to-market. Returns a reason if the desk must go flat."""
        day = st.realized_today + st.unrealized
        if day <= -self.daily_limit:
            st.halted_reason = f"daily loss limit hit ({day:.0f} <= -{self.daily_limit:.0f})"
        elif st.realized_week + st.unrealized <= -self.weekly_limit:
            st.halted_reason = f"weekly loss limit hit; manual reset required"
        return st.halted_reason

    def must_be_flat(self, now: datetime) -> bool:
        return now.time() >= self.force_flat

    # --- entry check -------------------------------------------------------------

    def cutoff(self, is_expiry_day: bool) -> time:
        return self.no_entry_after_expiry if is_expiry_day else self.no_entry_after

    def account_blocks(self, st: RiskState, now: datetime, is_expiry_day: bool,
                       decide_within_s: float = 0.0) -> list[str]:
        """Why no new structure can be opened now, whatever it is. `decide_within_s` is the time a
        decision may still take: an entry offered now must be able to land inside the window."""
        reasons: list[str] = []
        if st.halted_reason:
            reasons.append(f"desk halted: {st.halted_reason}")
        if self.profit_target is not None and st.realized_today >= self.profit_target:
            reasons.append(f"daily profit target reached ({st.realized_today:.0f} >= {self.profit_target:.0f})")
        cutoff = self.cutoff(is_expiry_day)
        latest = (now + timedelta(seconds=decide_within_s)).time()
        if now.time() < self.no_entry_before or latest > cutoff:
            reasons.append(f"outside entry window {self.no_entry_before:%H:%M}-{cutoff:%H:%M}")
        if len(st.open) >= self.max_open:
            reasons.append(f"{len(st.open)} structures open (max {self.max_open})")
        return reasons

    def done_for_the_day(self, st: RiskState, now: datetime, is_expiry_day: bool) -> bool:
        """No entry is possible for the rest of today (halted, target reached or past the cutoff)."""
        return bool(st.halted_reason) or (self.profit_target is not None and st.realized_today >= self.profit_target) \
            or now.time() > self.cutoff(is_expiry_day)

    def check(
        self,
        cand: Candidate,
        st: RiskState,
        now: datetime,
        is_expiry_day: bool,
        leg_tick_ages_s: list[float],
        margin_required: float,
        margin_in_use: float,
    ) -> Decision:
        reasons = self.account_blocks(st, now, is_expiry_day)
        if cand.rejected:
            reasons.append(f"candidate rejected by engine: {cand.rejected}")
        if any(o.candidate_id == cand.candidate_id for o in st.open):
            reasons.append("this structure is already open")
        if not _is_defined_risk(cand):
            reasons.append("naked short option leg")
        if not leg_tick_ages_s or any(not isfinite(a) or a < 0 or a > self.max_tick_age for a in leg_tick_ages_s):
            reasons.append("stale quotes on a leg")

        lots = min(cand.lots, self.max_lots)
        if st.consecutive_losses >= self.halve_after and lots > 1:
            lots //= 2      # never below 1 lot
        if lots < 1:
            reasons.append("size rounds to zero lots")
        # Worst case scales with lots; candidate.max_loss is for cand.lots.
        per_lot = cand.max_loss / cand.lots if cand.lots else cand.max_loss
        worst = per_lot * max(lots, 1)
        if worst > self.trade_limit + 1e-6:
            reasons.append(f"worst case {worst:.0f} > per-trade limit {self.trade_limit:.0f}")

        committed = -min(st.realized_today, 0) + sum(o.max_loss for o in st.open)
        if committed + worst > self.daily_limit + 1e-6:
            reasons.append(f"worst case of all positions {committed + worst:.0f} would breach daily stop {self.daily_limit:.0f}")
        weekly_committed = -min(st.realized_week, 0) + sum(o.max_loss for o in st.open)
        if weekly_committed + worst > self.weekly_limit + 1e-6:
            reasons.append("worst case of all positions would breach weekly stop")

        margin_needed = margin_required / cand.lots * max(lots, 1) if cand.lots else margin_required
        if (margin_in_use + margin_needed) / self.capital * 100 > self.max_margin_pct:
            reasons.append("margin utilisation above limit")

        return Decision(ok=not reasons, lots=lots if not reasons else 0, reasons=reasons)


def _is_defined_risk(cand: Candidate) -> bool:
    """Every short option must be covered by a long option of the same type."""
    for side in ("CE", "PE"):
        sells = sum(1 for l in cand.legs if l.side == side and l.action == "SELL")
        buys = sum(1 for l in cand.legs if l.side == side and l.action == "BUY")
        if sells > buys:
            return False
    return True
