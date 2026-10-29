"""Paper execution and mechanical exits.

Fills cross the spread (buy at ask, sell at bid) plus configured slippage, and every
order pays the broker/statutory charges in config/costs.yaml. P&L is always net.
Exit rules follow the playbook; Claude may request an early exit but nothing
can delay one.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from math import isfinite
from typing import Callable

from desk.costs import order_charges
from desk.strategies import Candidate

Quote = Callable[[str], tuple[float, float]]    # instrument_key -> (bid, ask)


def valid_quote(bid: float, ask: float) -> bool:
    return isfinite(bid) and isfinite(ask) and 0 < bid <= ask

# Playbook exit parameters: profit target and stop as fractions of the entry
# credit (short premium) or debit (long premium).
EXIT_RULES = {
    "S1": {"basis": "credit", "target": 0.35, "stop": 1.5},
    "S2": {"basis": "credit", "target": 0.30, "stop": 1.0},
    "S3": {"basis": "debit", "target_of_max": 0.65, "stop": 0.5, "time_stop_min": 60},
    "S4": {"basis": "credit", "target": 0.45, "stop": 1.5},
    "S5": {"basis": "debit", "target": 0.40, "stop": 0.25},
    "S6": {"basis": "debit", "target": 0.50, "stop": 0.35, "time_stop_min": 30},
    "S7": {"basis": "debit", "target_of_max": 0.65, "stop": 0.5, "time_stop_min": 60},
}


@dataclass
class Position:
    cand: Candidate
    lots: int
    opened_at: datetime
    entry: dict[str, float]                    # instrument_key -> fill price
    entry_costs: float                         # charges paid on the opening orders
    costs: dict = field(repr=False, default_factory=dict)   # charge schedule, for exit estimates
    charges: dict[str, float] = field(default_factory=dict)  # breakdown by charge, entry + exit
    closed_at: datetime | None = None
    exit: dict[str, float] = field(default_factory=dict)
    exit_costs: float = 0.0
    exit_reason: str | None = None
    gross_pnl: float = 0.0
    pnl: float = 0.0                           # net of every charge
    last_mtm: float = 0.0                      # latest net MTM from a full set of two-sided quotes
    # Entered from a trade idea (desk.ideas): its id, and whether it brings its own profit rule in
    # place of the family's (S3/S7: the idea's target conditions, or `target_pnl`, its one-SD level;
    # S6: the idea's target conditions when it has any).
    idea: str | None = None
    own_target: bool = False
    target_pnl: float | None = None
    card: dict | None = None                   # its Trade Card (desk.card) as entered: per lot, with `lots`

    @property
    def qty(self) -> int:
        return self.lots * self.cand.lot_size

    @property
    def entry_net(self) -> float:
        """Per unit: + debit paid, - credit received."""
        return sum(l.sign * self.entry[l.instrument_key] for l in self.cand.legs)

    def close_prices(self, quote: Quote) -> dict[str, float]:
        out = {}
        for l in self.cand.legs:
            bid, ask = quote(l.instrument_key)
            out[l.instrument_key] = bid if l.action == "BUY" else ask
        return out

    def quoted(self, quote: Quote) -> bool:
        """True if every leg has a two-sided quote. A leg with no tick yet reads (0, 0)."""
        return all(valid_quote(b, a) for b, a in (quote(l.instrument_key) for l in self.cand.legs))

    def mtm(self, quote: Quote) -> float:
        """Net rupee P&L if closed now: executable prices, minus entry charges and the
        charges the closing orders would pay."""
        px = self.close_prices(quote)
        gross = sum(l.sign * (px[l.instrument_key] - self.entry[l.instrument_key]) for l in self.cand.legs)
        exit_est = sum(order_charges(px[l.instrument_key] * self.qty, l.action == "SELL", self.costs)["total"]
                       for l in self.cand.legs) if self.costs else 0.0
        return gross * self.qty - self.entry_costs - exit_est


def _add(acc: dict[str, float], ch: dict[str, float]) -> None:
    for k, v in ch.items():
        acc[k] = acc.get(k, 0.0) + v


class PaperBroker:
    def __init__(self, costs: dict, quote: Quote):
        self.costs = costs
        self.quote = quote
        self.open: list[Position] = []
        self.closed: list[Position] = []

    def _slip(self) -> float:
        return self.costs["extra_slippage_ticks"] * self.costs["tick_size"]

    def enter(self, cand: Candidate, lots: int, now: datetime, quotes: dict | None = None) -> Position:
        qty = lots * cand.lot_size
        fills, charges = {}, {}
        quotes = quotes if quotes is not None else {l.instrument_key: self.quote(l.instrument_key) for l in cand.legs}
        if not all(l.instrument_key in quotes and valid_quote(*quotes[l.instrument_key]) for l in cand.legs):
            raise ValueError("paper entry requires valid two-sided quotes on every leg")
        for l in cand.legs:
            bid, ask = quotes[l.instrument_key]
            buy = l.action == "BUY"
            fills[l.instrument_key] = ask + self._slip() if buy else max(bid - self._slip(), 0.05)
            _add(charges, order_charges(fills[l.instrument_key] * qty, buy, self.costs))
        pos = Position(cand, lots, now, fills, charges["total"], self.costs, charges)
        self.open.append(pos)
        return pos

    def reduce(self, pos: Position, lots: int, now: datetime, reason: str) -> Position:
        """Close `lots` of an open position (booking part of it): the booked part is a closed
        Position of its own, with its share of the entry charges; `pos` keeps the rest."""
        if not 0 < lots < pos.lots:
            raise ValueError(f"cannot book {lots} of {pos.lots} lots")
        share = lots / pos.lots
        part = Position(pos.cand, lots, pos.opened_at, dict(pos.entry), pos.entry_costs * share, pos.costs,
                        {k: v * share for k, v in pos.charges.items()}, idea=pos.idea)
        pos.entry_costs -= part.entry_costs
        pos.charges = {k: v - part.charges[k] for k, v in pos.charges.items()}
        pos.lots -= lots
        self.open.append(part)
        return self.exit(part, now, reason)

    def exit(self, pos: Position, now: datetime, reason: str) -> Position:
        exit_ch: dict[str, float] = {}
        quotes = {l.instrument_key: self.quote(l.instrument_key) for l in pos.cand.legs}
        if not all(valid_quote(*q) for q in quotes.values()):
            raise ValueError("paper exit requires valid two-sided quotes on every leg")
        for l in pos.cand.legs:
            bid, ask = quotes[l.instrument_key]
            buy_to_close = l.action == "SELL"
            px = ask + self._slip() if buy_to_close else max(bid - self._slip(), 0.05)
            pos.exit[l.instrument_key] = px
            _add(exit_ch, order_charges(px * pos.qty, buy_to_close, self.costs))
        gross = sum(l.sign * (pos.exit[l.instrument_key] - pos.entry[l.instrument_key]) for l in pos.cand.legs)
        pos.gross_pnl = gross * pos.qty
        pos.exit_costs = exit_ch["total"]
        _add(pos.charges, exit_ch)
        pos.pnl = pos.gross_pnl - pos.entry_costs - pos.exit_costs
        pos.closed_at, pos.exit_reason = now, reason
        self.open.remove(pos)
        self.closed.append(pos)
        return pos


def exit_signal(pos: Position, quote: Quote, now: datetime, force_flat: bool,
                short_strike_delta: float | None = None, trend_invalidated: bool = False,
                spot: float | None = None) -> str | None:
    """Return an exit reason, or None to hold."""
    if force_flat:
        return "time: forced flat"
    rules = EXIT_RULES[pos.cand.strategy]
    pnl = pos.mtm(quote)
    if rules["basis"] == "credit":
        credit = -pos.entry_net * pos.qty
        if pnl >= rules["target"] * credit:
            return "target"
        if pnl <= -rules["stop"] * credit:
            return "stop: loss vs credit"
        if short_strike_delta is not None and abs(short_strike_delta) > 0.30 and pos.cand.strategy == "S1":
            return "stop: short strike delta > 0.30"
        if spot is not None and pos.cand.strategy == "S1":
            shorts = [l.strike for l in pos.cand.legs if l.action == "SELL"]
            if spot <= min(shorts) or spot >= max(shorts):
                return "stop: spot touched short strike"
    else:
        debit = pos.entry_net * pos.qty
        if pos.own_target:
            # The idea's profit rule replaces the family's: a rupee level here, or its target
            # conditions (checked on the per-minute snapshot by the desk) when target_pnl is None.
            if pos.target_pnl is not None and pnl >= pos.target_pnl:
                return "target: idea profit level"
        elif "target_of_max" in rules and pos.cand.max_profit:
            max_profit_now = pos.cand.max_profit / pos.cand.lots * pos.lots
            if pnl >= rules["target_of_max"] * max_profit_now:
                return "target"
        elif "target" in rules and pnl >= rules["target"] * debit:
            return "target"
        if pnl <= -rules["stop"] * debit:
            return "stop: loss vs debit"
        if trend_invalidated:
            return "stop: trend invalidated"
        mins = rules.get("time_stop_min")
        if mins and (now - pos.opened_at).total_seconds() >= mins * 60 and pnl <= 0:
            return f"time stop: {mins} min without progress"
    return None
