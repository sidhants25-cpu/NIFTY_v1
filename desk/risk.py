"""Hard risk gate (docs/RISK_DESIGN.md). Plain Python, no agent can override it.

A trade is sized 1, 2 or 3 lots by conviction and judged by its Trade Card (desk.card): each lot
may lose at most `loss_per_lot_at_stop` at the card's stop. A new trade is accepted only if
today's realised loss, every open trade's loss at its stop and this one's still fit the daily
stop; its expiry worst case (the catastrophe if a stop cannot be executed) fits the per-trade
cap; and the capital in use (premiums paid, margin blocked) stays under its cap.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from math import isfinite

from desk.clock import parse_hhmm as _t
from desk.strategies import Candidate

LOTS = {"ONE": 1, "TWO": 2, "THREE": 3}      # the head trader's size choice


@dataclass
class OpenRisk:
    candidate_id: str
    max_loss: float          # expiry worst case, rupees
    at_stop: float = 0.0     # loss at the card's stop for the lots held, rupees
    capital: float = 0.0     # premium paid or margin blocked, rupees


@dataclass
class RiskState:
    realized_today: float = 0.0
    realized_week: float = 0.0
    unrealized: float = 0.0
    consecutive_losses: int = 0
    open: list[OpenRisk] = field(default_factory=list)
    halted_reason: str | None = None
    day_peak: float = 0.0    # the day's best P&L (realised + open), for the profit lock

    def record_partial(self, candidate_id: str, pnl: float, remaining: float) -> None:
        """Part of an open trade was booked at T1: its P&L is realised, the rest's stop is at
        breakeven (nothing more at risk at the stop) and its worst case and capital shrink to the
        `remaining` share. Booking a profit does not end a losing streak or extend one."""
        self.realized_today += pnl
        self.realized_week += pnl
        for o in self.open:
            if o.candidate_id == candidate_id:
                o.at_stop, o.max_loss, o.capital = 0.0, o.max_loss * remaining, o.capital * remaining

    def release_stop(self, candidate_id: str) -> None:
        """T1 reached on one lot: the stop is at breakeven, nothing is at risk at the stop."""
        for o in self.open:
            if o.candidate_id == candidate_id:
                o.at_stop = 0.0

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


def capital_in_use(cand: Candidate, lots: int, spread_margin_per_lot: float) -> float:
    """What a trade ties up: the premium paid for a long-only structure; for one with a short
    leg, the margin a hedged structure blocks (an estimate per lot; SPAN nets the legs)."""
    if any(l.action == "SELL" for l in cand.legs):
        return spread_margin_per_lot * lots
    return max(cand.net_premium, 0.0) * cand.lot_size * lots


class RiskGate:
    def __init__(self, risk_cfg: dict):
        c = risk_cfg
        self.capital = float(c["capital"])
        self.daily_limit = self.capital * c["max_daily_loss_pct"] / 100
        self.weekly_limit = self.capital * c["max_weekly_loss_pct"] / 100
        # Agreed 29 Oct (docs/RISK_DESIGN.md); defaults so an older settings.yaml still loads.
        self.per_lot_at_stop = float(c.get("loss_per_lot_at_stop", 3000))
        self.expiry_cap = float(c.get("max_expiry_loss_per_trade", 36000))
        self.capital_cap = float(c.get("max_capital_in_use", 0.6 * self.capital))
        self.spread_margin = float(c.get("spread_margin_per_lot", 32000))
        self.streak_one_lot = int(c.get("losing_streak_one_lot", 2))
        self.lock_after = c.get("profit_lock_after", 10000)
        self.lock_at = c.get("profit_lock_at", 5000)
        self.max_open = int(c["max_open_structures"])
        self.max_lots = min(int(c.get("max_lots_per_structure", 3)), 3)
        self.no_entry_before = _t(c["no_entry_before"])
        self.no_entry_after = _t(c["no_entry_after"])
        self.no_entry_after_expiry = _t(c["no_entry_after_expiry_day"])
        self.force_flat = _t(c["force_flat"])
        self.max_tick_age = float(c["max_tick_age_s"])

    # --- kill switches -----------------------------------------------------------

    def update_kill_switch(self, st: RiskState) -> str | None:
        """Call on every mark-to-market. Returns a reason if the desk must go flat: the daily or
        weekly stop, or the profit lock (the day was +lock_after and fell back to +lock_at)."""
        day = st.realized_today + st.unrealized
        st.day_peak = max(st.day_peak, day)
        if day <= -self.daily_limit:
            st.halted_reason = f"daily loss limit hit ({day:.0f} <= -{self.daily_limit:.0f})"
        elif st.realized_week + st.unrealized <= -self.weekly_limit:
            st.halted_reason = f"weekly loss limit hit; manual reset required"
        elif self.lock_after and st.day_peak >= self.lock_after and day <= self.lock_at and not st.halted_reason:
            st.halted_reason = (f"profit lock: the day reached {st.day_peak:.0f} and fell back to {day:.0f} "
                                f"(lock at {self.lock_at:.0f})")
        return st.halted_reason

    def must_be_flat(self, now: datetime) -> bool:
        return now.time() >= self.force_flat

    # --- entry check -------------------------------------------------------------

    def cutoff(self, is_expiry_day: bool) -> time:
        return self.no_entry_after_expiry if is_expiry_day else self.no_entry_after

    def lots_allowed(self, st: RiskState, lots: int) -> int:
        """The size actually allowed: at most 3, and 1 after a losing streak."""
        lots = min(lots, self.max_lots)
        return 1 if st.consecutive_losses >= self.streak_one_lot and lots > 1 else lots

    def account_blocks(self, st: RiskState, now: datetime, is_expiry_day: bool,
                       decide_within_s: float = 0.0) -> list[str]:
        """Why no new structure can be opened now, whatever it is. `decide_within_s` is the time a
        decision may still take: an entry offered now must be able to land inside the window."""
        reasons: list[str] = []
        if st.halted_reason:
            reasons.append(f"desk halted: {st.halted_reason}")
        cutoff = self.cutoff(is_expiry_day)
        latest = (now + timedelta(seconds=decide_within_s)).time()
        if now.time() < self.no_entry_before or latest > cutoff:
            reasons.append(f"outside entry window {self.no_entry_before:%H:%M}-{cutoff:%H:%M}")
        if len(st.open) >= self.max_open:
            reasons.append(f"{len(st.open)} structures open (max {self.max_open})")
        return reasons

    def done_for_the_day(self, st: RiskState, now: datetime, is_expiry_day: bool) -> bool:
        """No entry is possible for the rest of today (halted or past the cutoff)."""
        return bool(st.halted_reason) or now.time() > self.cutoff(is_expiry_day)

    def check(
        self,
        cand: Candidate,
        st: RiskState,
        now: datetime,
        is_expiry_day: bool,
        leg_tick_ages_s: list[float],
        loss_per_lot_at_stop: float | None,
    ) -> Decision:
        """`cand` at the lots to enter (its max_loss is for them); `loss_per_lot_at_stop` from its card."""
        reasons = self.account_blocks(st, now, is_expiry_day)
        if cand.rejected:
            reasons.append(f"candidate rejected by engine: {cand.rejected}")
        if any(o.candidate_id == cand.candidate_id for o in st.open):
            reasons.append("this structure is already open")
        if not _is_defined_risk(cand):
            reasons.append("naked short option leg")
        if not leg_tick_ages_s or any(not isfinite(a) or a < 0 or a > self.max_tick_age for a in leg_tick_ages_s):
            reasons.append("stale quotes on a leg")

        lots = cand.lots
        if lots < 1:
            reasons.append("size rounds to zero lots")
        elif lots != self.lots_allowed(st, lots):
            reasons.append(f"{lots} lots: at most {self.lots_allowed(st, lots)} now")
        if loss_per_lot_at_stop is None:
            reasons.append("no trade card: no stop")
        elif loss_per_lot_at_stop > self.per_lot_at_stop + 1e-6:
            reasons.append(f"a lot loses {loss_per_lot_at_stop:.0f} at the stop (max {self.per_lot_at_stop:.0f})")
        at_stop = (loss_per_lot_at_stop or 0.0) * max(lots, 1)
        if cand.max_loss > self.expiry_cap + 1e-6:
            reasons.append(f"expiry worst case {cand.max_loss:.0f} > cap {self.expiry_cap:.0f}")

        committed = -min(st.realized_today, 0) + sum(o.at_stop for o in st.open)
        if committed + at_stop > self.daily_limit + 1e-6:
            reasons.append(f"losses at the stops {committed + at_stop:.0f} would breach the daily stop {self.daily_limit:.0f}")
        weekly = -min(st.realized_week, 0) + sum(o.at_stop for o in st.open)
        if weekly + at_stop > self.weekly_limit + 1e-6:
            reasons.append("losses at the stops would breach the weekly stop")

        used = sum(o.capital for o in st.open) + capital_in_use(cand, max(lots, 1), self.spread_margin)
        if used > self.capital_cap + 1e-6:
            reasons.append(f"capital in use {used:.0f} would exceed {self.capital_cap:.0f}")

        return Decision(ok=not reasons, lots=lots if not reasons else 0, reasons=reasons)


def _is_defined_risk(cand: Candidate) -> bool:
    """Every short option must be covered by a long option of the same type."""
    for side in ("CE", "PE"):
        sells = sum(1 for l in cand.legs if l.side == side and l.action == "SELL")
        buys = sum(1 for l in cand.legs if l.side == side and l.action == "BUY")
        if sells > buys:
            return False
    return True
