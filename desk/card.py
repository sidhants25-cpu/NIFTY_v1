"""The Trade Card (docs/RISK_DESIGN.md): a trade's plan, priced by Python.

A card says where the trade is wrong (the stop, a spot level), where it takes money (T1, where
half is booked and the stop moves to breakeven; T2, the stretch target), how long it gets to
work (the time limit) and its size (1, 2 or 3 lots). Python prices every level into rupees per
lot with `pnl_at` and checks the plan with `check`:

  - a directional trade has a stop level, beyond the normal 15-minute move (the noise);
  - a lot loses at most the per-lot limit at the stop (risk.loss_per_lot_at_stop);
  - T1 is a gain; the win rate the trade needs is loss / (loss + gain at T1).

Directional cards (BULL, BEAR) carry their stop and targets as spot levels. A NEUTRAL card
has a stop on each side and rupee targets (the decay it earns); a LONG_VOL card has no stop
level: what it risks is the decay over its time limit, after which it is closed.

Python drafts a card from the idea (`draft`): its invalidation and target where they are spot
levels, else levels from the normal move. The Risk Officer then writes the card (desk.agents:
its stop, targets, time limit and lots, picked from `levels`, the priced levels around spot),
which replaces the draft; its NO_GO keeps the idea out of reach.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from desk.strategies import Candidate, Context, _exit_values, round_trip_costs

SESSION_MIN_PER_YEAR = 375 * 252        # trading minutes a year: index vol accrues in market hours
CAL_MIN_PER_YEAR = 365 * 24 * 60        # option time decays on the calendar
NOISE_MIN = 15                          # the stop must be beyond the normal move over this many minutes
STOP_NOISE_MULT = 1.5                   # a drafted stop: this many normal 15-minute moves away
DEFAULT_TIME_LIMIT = {"S6": 30}         # minutes; others DEFAULT_TIME_LIMIT_MIN
DEFAULT_TIME_LIMIT_MIN = 45
STOP_PRICED_AFTER_MIN = 15              # a stop is priced as if hit this many minutes from now
DIRECTIONAL = ("BULL", "BEAR")


@dataclass
class TradeCard:
    direction: str
    stop_below: float | None = None      # spot level: the thesis is wrong below it (BULL, NEUTRAL)
    stop_above: float | None = None      # ... above it (BEAR, NEUTRAL)
    t1: float | None = None              # spot level (directional cards)
    t2: float | None = None
    t1_pnl: float | None = None          # rupees per lot (NEUTRAL, LONG_VOL targets)
    t2_pnl: float | None = None
    time_limit_min: int | None = DEFAULT_TIME_LIMIT_MIN
    lots: int = 1
    src: dict[str, str] = field(default_factory=dict)      # where each level came from (feature id)
    by: str = "python"                   # python (the draft) or risk (the Risk Officer's card)
    verdict: str | None = None           # the Risk Officer's GO / NO_GO
    why: str | None = None               # its reason
    # Priced by Python, per lot, net of round-trip charges and slippage:
    loss_at_stop: float | None = None
    gain_t1: float | None = None
    gain_t2: float | None = None
    win_rate_needed: float | None = None  # % of trades that must win for it to pay: loss / (loss + gain at T1)
    noise_pts: float | None = None       # the normal 15-minute move, in points
    # Where the card stands from spot when priced, so no agent works it out (30 Oct: the risk
    # officer and the devil typed "53.1 pts, 1.35 normal moves" and "159.01 pts of headroom"):
    spot: float | None = None            # spot the card was priced at
    stop_pts: float | None = None        # points from spot to the stop (the nearer one for NEUTRAL)
    stop_moves: float | None = None      # ... in normal 15-minute moves (stop_pts / noise_pts)
    t1_pts: float | None = None          # points from spot to T1 (directional)
    t2_pts: float | None = None          # points from spot to T2 (directional)
    issues: list[str] = field(default_factory=list)       # what fails the plan checks

    def row(self) -> dict:
        """The card as the agents read it: only what is set."""
        return {k: v for k, v in asdict(self).items() if v not in (None, [], {})}


def card_from_dict(d: dict) -> TradeCard:
    return TradeCard(**{k: v for k, v in d.items() if k in TradeCard.__dataclass_fields__})


# --- the pricer ------------------------------------------------------------------------

def move_pts(ctx: Context, minutes: float) -> float:
    """The normal move (one standard deviation) of spot over `minutes` of trading: measured from the
    market (desk.features.moves), or from implied volatility only if no measure is available."""
    if ctx.move_15:
        return ctx.move_15 * math.sqrt(minutes / NOISE_MIN)
    return ctx.spot * ctx.atm_iv * math.sqrt(minutes / SESSION_MIN_PER_YEAR)


def pnl_at(cand: Candidate, spot: float, ctx: Context, costs: dict, minutes: float = 0.0) -> float:
    """Net rupees per lot if spot is at `spot` `minutes` from now and the trade is closed there:
    Black-76 at each leg's IV (sticky strike), crossing half the spread on the way out, less
    the round trip's charges and slippage."""
    basis = (ctx.forward or ctx.spot) - ctx.spot
    t = max(ctx.t_years - minutes / CAL_MIN_PER_YEAR, 1e-9)
    value = float(_exit_values(cand.legs, np.array([spot + basis]), t, ctx.rate)[0])
    entry = sum(l.sign * l.price for l in cand.legs)
    return round((value - entry) * ctx.lot_size - round_trip_costs(cand.legs, ctx.lot_size, costs), 2)


# --- drafting a card from an idea --------------------------------------------------------

def _spot_levels(conds: list[dict], values: dict, op: str) -> list[tuple[float, str]]:
    """Spot levels named by conditions `PX.SPOT <op> threshold` (a feature or a number)."""
    out = []
    for c in conds or []:
        if c.get("feature") != "PX.SPOT" or c.get("op") != op:
            continue
        thr = c.get("threshold")
        try:
            out.append((float(thr), str(thr)))
        except (TypeError, ValueError):
            v = values.get(thr)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append((float(v), str(thr)))
    return out


def draft(cand: Candidate, spec: dict, values: dict, ctx: Context, costs: dict,
          per_lot_limit: float | None = None) -> TradeCard:
    """Python's card for an idea until the Risk Officer writes one: the idea's own spot levels
    where it has them (invalidation for the stop, target for T1), else levels from the normal
    move, then priced and checked."""
    d = cand.direction
    tl = DEFAULT_TIME_LIMIT.get(cand.strategy, DEFAULT_TIME_LIMIT_MIN)
    card = TradeCard(direction=d, time_limit_min=tl)
    spot, noise = ctx.spot, move_pts(ctx, NOISE_MIN)
    hold = move_pts(ctx, tl)
    if d in DIRECTIONAL:
        sgn = 1 if d == "BULL" else -1
        bad, good = ("<", ">") if d == "BULL" else (">", "<")
        # The idea's levels are used if they still make sense from here: written earlier, they can have
        # been passed or come too close (8 Oct i7 armed 7.78 points from its T1, 96.44 from its stop).
        stops = [(v, s) for v, s in _spot_levels(spec.get("invalidation"), values, bad) if (spot - v) * sgn >= noise]
        stop, ssrc = max(stops, key=lambda x: x[0] * sgn) if stops else (spot - sgn * STOP_NOISE_MULT * noise, "noise")
        targets = [(v, s) for v, s in _spot_levels(spec.get("target"), values, good) if (v - spot) * sgn >= noise]
        t1, tsrc = min(targets, key=lambda x: x[0] * sgn) if targets else (spot + sgn * hold, "normal move")
        card.t1, card.t2 = round(t1, 2), round(t1 + sgn * max(abs(t1 - spot), hold), 2)
        card.src = {"stop": ssrc, "t1": tsrc, "t2": "T1 again"}
        if d == "BULL":
            card.stop_below = round(stop, 2)
        else:
            card.stop_above = round(stop, 2)
    elif d == "NEUTRAL":
        below = [v for v, _ in _spot_levels(spec.get("invalidation"), values, "<") if v < spot]
        above = [v for v, _ in _spot_levels(spec.get("invalidation"), values, ">") if v > spot]
        card.stop_below = round(max(below) if below else spot - 2 * STOP_NOISE_MULT * noise, 2)
        card.stop_above = round(min(above) if above else spot + 2 * STOP_NOISE_MULT * noise, 2)
        card.time_limit_min = None                     # a range trade earns its decay until the flat
        card.src = {"stop": "invalidation" if below or above else "noise", "t1": "decay to the flat"}
    else:                                              # LONG_VOL: it needs a move within its time limit
        card.src = {"t1": "normal move either way"}
    return price(card, cand, ctx, costs, per_lot_limit)


# --- pricing and checking a card ---------------------------------------------------------

def price(card: TradeCard, cand: Candidate, ctx: Context, costs: dict, per_lot_limit: float | None = None) -> TradeCard:
    """The card's rupees per lot and its plan checks (in place; returned for chaining)."""
    spot = ctx.spot
    card.noise_pts = round(move_pts(ctx, NOISE_MIN), 2)
    _distances(card, spot)
    after = STOP_PRICED_AFTER_MIN
    issues = []
    if card.direction in DIRECTIONAL:
        stop = card.stop_below if card.direction == "BULL" else card.stop_above
        sgn = 1 if card.direction == "BULL" else -1
        if stop is not None and (spot - stop) * sgn <= 0:
            issues.append(f"stop {stop:g} is not {'below' if sgn > 0 else 'above'} spot {spot:g}")
        for name in ("t1", "t2"):
            level = getattr(card, name)
            if level is not None and (level - spot) * sgn <= 0:
                issues.append(f"{name.upper()} {level:g} is not {'above' if sgn > 0 else 'below'} spot {spot:g}")
        if stop is None:
            issues.append("no stop level")
        else:
            card.loss_at_stop = -pnl_at(cand, stop, ctx, costs, after)
            if abs(spot - stop) < card.noise_pts:
                issues.append(f"stop {stop:g} is {abs(spot - stop):.2f} points away, inside the normal "
                              f"15-minute move of {card.noise_pts:g}")
        if card.t1 is not None:
            card.gain_t1 = pnl_at(cand, card.t1, ctx, costs, after)
        if card.t2 is not None:
            card.gain_t2 = pnl_at(cand, card.t2, ctx, costs, (card.time_limit_min or after))
    elif card.direction == "NEUTRAL":
        if not (card.stop_below or 0) < spot < (card.stop_above or float("inf")):
            issues.append(f"stops {card.stop_below} / {card.stop_above} do not bracket spot {spot:g}")
        card.loss_at_stop = -min(pnl_at(cand, card.stop_below, ctx, costs, after),
                                 pnl_at(cand, card.stop_above, ctx, costs, after))
        flat = (ctx.session_left or 0) * SESSION_MIN_PER_YEAR
        decay = pnl_at(cand, spot, ctx, costs, flat)
        card.t2_pnl = card.gain_t2 = round(decay, 2)
        card.t1_pnl = card.gain_t1 = round(decay / 2, 2)
    else:
        tl = card.time_limit_min or DEFAULT_TIME_LIMIT_MIN
        card.loss_at_stop = -pnl_at(cand, spot, ctx, costs, tl)          # nothing happens: it bleeds
        move = move_pts(ctx, tl)
        gain = min(pnl_at(cand, spot + move, ctx, costs, after), pnl_at(cand, spot - move, ctx, costs, after))
        card.t1_pnl = card.gain_t1 = round(gain, 2)
        card.t2_pnl = card.gain_t2 = round(2 * gain, 2)
    if card.loss_at_stop is not None:
        card.loss_at_stop = round(card.loss_at_stop, 2)
        if per_lot_limit is not None and card.loss_at_stop > per_lot_limit:
            issues.append(f"a lot loses {card.loss_at_stop:g} at the stop, over the {per_lot_limit:g} a lot allows")
    if card.verdict == "NO_GO":
        issues.append(f"risk officer: NO_GO: {card.why}")
    if card.gain_t1 is not None and card.gain_t1 <= 0:
        issues.append(f"T1 is not a gain ({card.gain_t1:g} a lot)")
    if card.loss_at_stop and card.gain_t1 and card.loss_at_stop > 0 and card.gain_t1 > 0:
        card.win_rate_needed = round(100 * card.loss_at_stop / (card.loss_at_stop + card.gain_t1), 1)
    card.issues = issues
    return card


def _distances(card: TradeCard, spot: float) -> None:
    """The card's levels as points from spot (and the stop in normal moves), in place."""
    card.spot = round(spot, 2)
    stops = [abs(spot - x) for x in (card.stop_below, card.stop_above) if x is not None]
    card.stop_pts = round(min(stops), 2) if stops else None
    card.stop_moves = round(card.stop_pts / card.noise_pts, 2) if card.stop_pts is not None and card.noise_pts else None
    card.t1_pts = round(abs(card.t1 - spot), 2) if card.t1 is not None else None
    card.t2_pts = round(abs(card.t2 - spot), 2) if card.t2 is not None else None


def levels(cand: Candidate, values: dict, ctx: Context, costs: dict, ids: list[str], span_sd: float = 1.5) -> list[list]:
    """LEVELS for the Risk Officer: each spot-scale price level within `span_sd` of the move to the
    flat, [feature id, value, points from spot, in normal 15-minute moves, P&L a lot if spot is
    there in STOP_PRICED_AFTER_MIN minutes], lowest first."""
    spot, noise = ctx.spot, move_pts(ctx, NOISE_MIN)
    span = span_sd * move_pts(ctx, max((ctx.session_left or 0) * SESSION_MIN_PER_YEAR, NOISE_MIN))
    rows = []
    for fid in ids:
        v = values.get(fid)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v - spot) <= span:
            rows.append([fid, round(v, 2), round(v - spot, 2), round((v - spot) / noise, 2),
                         pnl_at(cand, v, ctx, costs, STOP_PRICED_AFTER_MIN)])
    return sorted(rows, key=lambda r: r[1])


# --- managing a live trade by its card ---------------------------------------------------

TRAIL_GIVEBACK = 0.40      # after T1, the rest closes when it gives back this share of its peak profit
BACKSTOP_MULT = 1.5        # closed at once if a loss reaches this many times the planned loss at the stop


def _crossed(spot: float | None, level: float | None, up: bool) -> bool:
    return spot is not None and level is not None and (spot >= level if up else spot <= level)


def target_as_t1(card: dict, lots: int, pnl: float, why: str) -> tuple[str, str] | None:
    """The idea's target conditions held on a trade with a card: they count as T1 if T1 has not
    been reached and the trade is in profit (book half with 2 or more lots, else the stop to
    breakeven; the trail and T2 run the rest). None if T1 is done or the trade is not in profit."""
    live = card.setdefault("live", {"peak": None, "t1": False})
    if live["t1"] or pnl <= 0:
        return None
    live["t1"], live["peak"] = True, None
    if lots >= 2:
        return "BOOK", f"T1 ({why}): book {math.ceil(lots / 2)} of {lots} lots, stop to breakeven"
    return "T1", f"T1 ({why}): stop to breakeven"


def manage(card: dict, lots: int, pnl: float, spot: float | None, minutes_open: float) -> tuple[str, str] | None:
    """What the card says to do with a live trade now, Python's automatic exits:
      ("CLOSE", reason)  the thesis stop, the backstop, T2, the breakeven stop or the trail after
                         T1, or the time limit without a profit;
      ("BOOK", reason)   T1 with 2 or more lots: book half (rounded up), the rest runs;
      ("T1", reason)     T1 with 1 lot: nothing to book, the stop moves to breakeven;
      None               hold.
    `pnl` is the net MTM of the `lots` held; the card's rupees are per lot. The live state
    (peak, whether T1 was reached) is kept in card["live"]."""
    live = card.setdefault("live", {"peak": None, "t1": False})
    live["peak"] = pnl if live["peak"] is None else max(live["peak"], pnl)
    d = card.get("direction")
    below, above = card.get("stop_below"), card.get("stop_above")
    if _crossed(spot, below, up=False) or _crossed(spot, above, up=True):
        level = below if _crossed(spot, below, up=False) else above
        return "CLOSE", f"stop: spot {spot:g} through {level:g} ({(card.get('src') or {}).get('stop', 'card')})"
    planned = card.get("loss_at_stop")
    if planned and pnl <= -BACKSTOP_MULT * planned * lots:
        return "CLOSE", f"backstop: loss {pnl:.0f} is over {BACKSTOP_MULT:g} times the planned {planned * lots:.0f}"
    up = d != "BEAR"
    if d in DIRECTIONAL:
        t1_hit, t2_hit = _crossed(spot, card.get("t1"), up), _crossed(spot, card.get("t2"), up)
    else:
        t1_hit = card.get("t1_pnl") is not None and pnl >= card["t1_pnl"] * lots
        t2_hit = card.get("t2_pnl") is not None and pnl >= card["t2_pnl"] * lots
    if not live["t1"]:
        if t1_hit:
            live["t1"], live["peak"] = True, None          # the trail starts from the rest's own peak
            if lots >= 2:
                return "BOOK", f"T1: book {math.ceil(lots / 2)} of {lots} lots, stop to breakeven"
            return "T1", "T1: stop to breakeven"
        tl = card.get("time_limit_min")
        if tl and minutes_open >= tl and pnl <= 0:
            return "CLOSE", f"time limit: {tl} min without a profit"
        return None
    if t2_hit:
        return "CLOSE", "T2"
    if pnl <= 0:
        return "CLOSE", "breakeven stop after T1"
    peak = live["peak"]
    if peak and peak > 0 and pnl <= peak * (1 - TRAIL_GIVEBACK):
        return "CLOSE", f"trail: gave back {TRAIL_GIVEBACK:.0%} of the peak {peak:.0f}"
    return None
