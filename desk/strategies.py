"""Strategy candidate engine: builds, prices, filters, sizes and scores defined-risk
option structures. Everything an agent sees about a trade is computed here.

Chain input: one expiry, columns strike, side (CE/PE), instrument_key, bid, ask,
ltp, oi, delta, iv (IV in percent), with iv and greeks solved locally by
`desk.features.options.with_local_greeks`, never taken from Upstox.

POP is reported under the market's implied distribution (lognormal, zero drift,
sigma = ATM IV), so it matches what the market prices. No expected-value filter:
with no directional view in the model every debit spread would show a loss, so the
filters are risk-based (liquidity, max loss, reward:risk, credit) and the edge has
to come from the desk's read.

Max loss is the structure's worst case at expiry, and sizing uses it. Intraday
stops usually exit earlier, but gaps and fast markets can blow through stops.

The desk is intraday: every position is closed by the force-flat time. Breakevens, POP and
max profit describe the structure at expiry; `today` says what the trade does by the flat
(`intraday`): P&L per Nifty point, P&L at the flat for spot unchanged and one standard
deviation up or down, the chance of a profit at the flat, and the spot each exit rule needs.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, replace
from itertools import product

import numpy as np
import pandas as pd

from desk.costs import load_costs, order_charges, slippage  # noqa: F401  (load_costs re-exported)
from desk.features.options import atm_strike, black76

STRATEGY_NAMES = {
    "S1": "Iron condor",
    "S2": "Iron butterfly",
    "S3": "Debit spread",
    "S4": "Credit spread",
    "S5": "Long straddle/strangle",
    "S6": "Long call/put",
    "S7": "Opening-range breakout debit spread",
}


@dataclass
class Leg:
    instrument_key: str
    strike: float
    side: str          # CE | PE
    action: str        # BUY | SELL
    price: float       # expected fill: ask for buys, bid for sells
    delta: float
    iv: float
    oi: float
    spread_pct: float
    spread_abs: float

    @property
    def sign(self) -> int:
        return 1 if self.action == "BUY" else -1


@dataclass
class Candidate:
    candidate_id: str
    strategy: str
    name: str
    direction: str                       # BULL | BEAR | NEUTRAL | LONG_VOL
    expiry: str
    legs: list[Leg]
    lots: int = 0
    lot_size: int = 0
    net_premium: float = 0.0             # per unit; + = debit paid, - = credit received
    max_profit: float | None = 0.0       # rupees for `lots`; None = unbounded (long options)
    max_loss: float = 0.0                # rupees for `lots`, positive number
    breakevens: list[float] = field(default_factory=list)
    pop_pct: float = 0.0
    costs: float = 0.0                   # round trip, rupees for `lots`
    net_delta: float = 0.0               # per lot, in index points
    reward_risk: float = 0.0
    liquidity_ok: bool = True
    min_reward_risk: float = 0.0
    score: float = 0.0
    rejected: list[str] = field(default_factory=list)
    today: dict | None = None            # by the force-flat time (`intraday`); None after it
    card: dict | None = None             # its Trade Card (desk.card), per lot, for an idea's candidate

    def table_row(self) -> dict:
        """Flat row for the head-trader packet. Expiry-only figures carry an expiry_ prefix so no
        reader mistakes them for what an intraday position earns; `today` holds that."""
        d = asdict(self)
        d["legs"] = [f"{l['action']} {l['strike']:.0f}{l['side']} @{l['price']:.2f}" for l in d["legs"]]
        for k in ("breakevens", "pop_pct", "max_profit"):
            d[f"expiry_{k}"] = d.pop(k)
        return d

    def resized(self, lots: int, costs: dict) -> "Candidate":
        """The same structure at `lots`: max loss/profit and costs recomputed for the new
        quantity (charges include a flat fee per order, so they do not scale with lots)."""
        if lots == self.lots:
            return self
        old_qty, qty = max(self.lots, 1) * self.lot_size, lots * self.lot_size
        new_costs = round_trip_costs(self.legs, qty, costs)
        unit_loss = (self.max_loss - self.costs) / old_qty
        max_loss = round(unit_loss * qty + new_costs, 2)
        max_profit = None
        if self.max_profit is not None:
            max_profit = round((self.max_profit + self.costs) / old_qty * qty - new_costs, 2)
        return replace(self, lots=lots, costs=round(new_costs, 2), max_loss=max_loss, max_profit=max_profit,
                       reward_risk=self.reward_risk if max_profit is None else round(max_profit / max_loss, 3))


def candidate_from_dict(d: dict) -> Candidate:
    """A Candidate back from asdict() (desk state on disk, the idea store)."""
    return Candidate(**{**d, "legs": [Leg(**l) for l in d["legs"]]})


# --- leg selection helpers -------------------------------------------------------

def _row(chain: pd.DataFrame, strike: float, side: str) -> pd.Series | None:
    r = chain[(chain["strike"] == strike) & (chain["side"] == side)]
    return None if r.empty else r.iloc[0]


def make_leg(chain: pd.DataFrame, strike: float, side: str, action: str) -> Leg | None:
    r = _row(chain, strike, side)
    if r is None or not (r["bid"] > 0 and r["ask"] > 0):
        return None
    mid = (r["bid"] + r["ask"]) / 2
    return Leg(
        instrument_key=str(r["instrument_key"]), strike=float(strike), side=side, action=action,
        price=float(r["ask"] if action == "BUY" else r["bid"]),
        delta=float(r["delta"]), iv=float(r["iv"]), oi=float(r["oi"]),
        spread_pct=float((r["ask"] - r["bid"]) / mid * 100),
        spread_abs=float(r["ask"] - r["bid"]),
    )


def strikes_by_delta(chain: pd.DataFrame, side: str, lo: float, hi: float) -> list[float]:
    legs = chain[(chain["side"] == side) & chain["delta"].abs().between(lo, hi)]
    return sorted(legs["strike"].astype(float).tolist())


# --- payoff analytics ----------------------------------------------------------

def payoff_at_expiry(legs: list[Leg], prices: np.ndarray) -> np.ndarray:
    """Per-unit P&L at expiry across a grid of underlying prices (premium included)."""
    pnl = np.zeros_like(prices, dtype=float)
    for l in legs:
        intrinsic = np.maximum(prices - l.strike, 0) if l.side == "CE" else np.maximum(l.strike - prices, 0)
        pnl += l.sign * (intrinsic - l.price)
    return pnl


def _price_grid(legs: list[Leg], spot: float) -> np.ndarray:
    ks = [l.strike for l in legs]
    lo, hi = min(ks + [spot]) * 0.85, max(ks + [spot]) * 1.15
    grid = np.unique(np.concatenate([np.linspace(lo, hi, 4001), ks]))
    return grid


def _lognormal_weights(grid: np.ndarray, spot: float, vol: float, t: float) -> np.ndarray:
    sd = vol * math.sqrt(t)
    mu = math.log(spot) - 0.5 * sd * sd
    x = np.log(grid)
    pdf = np.exp(-((x - mu) ** 2) / (2 * sd * sd)) / (grid * sd * math.sqrt(2 * math.pi))
    w = pdf * np.gradient(grid)
    return w / w.sum()


def breakevens(grid: np.ndarray, pnl: np.ndarray) -> list[float]:
    out = []
    s = np.sign(pnl)
    for i in np.where(s[:-1] * s[1:] < 0)[0]:
        x0, x1, y0, y1 = grid[i], grid[i + 1], pnl[i], pnl[i + 1]
        out.append(round(float(x0 - y0 * (x1 - x0) / (y1 - y0)), 2))
    return out


def round_trip_costs(legs: list[Leg], qty: int, c: dict) -> float:
    """Charges + slippage to open and later close every leg (exit assumed at the same premium)."""
    total = 0.0
    for l in legs:
        turnover = l.price * qty
        for opening in (True, False):
            buy = (l.action == "BUY") == opening
            total += order_charges(turnover, buy, c)["total"] + slippage(qty, c)
    return total


# --- evaluation ----------------------------------------------------------------

MAX_SCORED_RR = 3.0   # unbounded payoffs (long options) score as if capped here

@dataclass
class Context:
    spot: float                 # forward/futures price is better for index options; caller decides
    t_years: float              # time to expiry
    atm_iv: float               # decimal
    lot_size: int
    max_loss_per_trade: float   # rupees: the expiry worst case one trade may carry (risk.max_expiry_loss_per_trade)
    max_lots: int               # 1: candidates and ideas are priced per lot; the head trader picks 1, 2 or 3
    max_spread_pct: float = 2.0     # a leg passes if within this % of mid ...
    max_spread_ticks: int = 2       # ... or within this many ticks (cheap wings)
    tick_size: float = 0.05
    min_oi: float = 50_000
    # Intraday: the forward the IVs were solved on, years to expiry at the force-flat time,
    # trading-session fraction of a year left until it (for the spot distribution), its HH:MM.
    forward: float | None = None
    rate: float = 0.0
    t_at_flat: float | None = None
    session_left: float | None = None
    flat_at: str | None = None
    move_15: float | None = None    # the normal 15-minute move in points (desk.features.moves), if known


def evaluate(cand: Candidate, ctx: Context, costs: dict) -> Candidate:
    legs = cand.legs
    grid = _price_grid(legs, ctx.spot)
    pnl = payoff_at_expiry(legs, grid)
    unit_max_loss = float(-pnl.min())
    unit_max_profit = float(pnl.max())
    # Payoff still rising at the grid edge means upside is unbounded (long call/put exposure).
    unbounded = pnl[0] > pnl[1] + 1e-9 and pnl[0] == pnl.max() or pnl[-1] > pnl[-2] + 1e-9 and pnl[-1] == pnl.max()
    cand.net_premium = round(sum(l.sign * l.price for l in legs), 2)
    cand.net_delta = round(sum(l.sign * l.delta for l in legs) * ctx.lot_size, 2)

    if unit_max_loss <= 0:
        cand.rejected.append("no downside (pricing error)")
        return cand

    # Size by worst-case loss, including costs for that size.
    lots = min(ctx.max_lots, int(ctx.max_loss_per_trade // (unit_max_loss * ctx.lot_size)))
    while lots > 0 and (unit_max_loss * ctx.lot_size * lots
                        + round_trip_costs(legs, ctx.lot_size * lots, costs)) > ctx.max_loss_per_trade:
        lots -= 1
    sized = max(lots, 1)  # evaluate at 1 lot even if rejected, so the table shows why
    qty = ctx.lot_size * sized
    cand.lots, cand.lot_size = lots, ctx.lot_size
    cand.costs = round(round_trip_costs(legs, qty, costs), 2)
    cand.max_loss = round(unit_max_loss * qty + cand.costs, 2)
    if unbounded:
        cand.max_profit, cand.reward_risk = None, float("inf")
    else:
        cand.max_profit = round(unit_max_profit * qty - cand.costs, 2)
        cand.reward_risk = round(cand.max_profit / cand.max_loss, 3) if cand.max_loss > 0 else 0.0

    # Everything below is net of round-trip charges + slippage (Dhan schedule, config/costs.yaml).
    net = pnl - cand.costs / qty
    cand.breakevens = breakevens(grid, net)
    implied_w = _lognormal_weights(grid, ctx.spot, ctx.atm_iv, ctx.t_years)
    cand.pop_pct = round(float(implied_w[net > 0].sum() * 100), 1)

    worst_spread = max(l.spread_pct for l in legs)
    tight = all(l.spread_pct <= ctx.max_spread_pct or l.spread_abs <= ctx.max_spread_ticks * ctx.tick_size + 1e-9
                for l in legs)
    cand.liquidity_ok = tight and min(l.oi for l in legs) >= ctx.min_oi
    if not cand.liquidity_ok:
        cand.rejected.append(f"illiquid leg (spread {worst_spread:.2f}% / OI floor)")
    if lots < 1:
        cand.rejected.append("1 lot's expiry worst case exceeds the per-trade cap")
    if cand.max_profit is not None and cand.max_profit <= 0:
        cand.rejected.append("no profit after costs")

    if ctx.forward and ctx.t_at_flat is not None and ctx.session_left and lots >= 1:
        cand.today = intraday(cand, ctx)

    # Probability-weighted payoff per rupee risked, penalised for wide spreads and extra legs.
    rr = min(cand.reward_risk, MAX_SCORED_RR) if cand.max_loss > 0 else 0.0
    cand.score = round(cand.pop_pct / 100 * rr - 0.01 * min(worst_spread, 10) - 0.005 * len(legs), 4)
    return cand


def _exit_values(legs: list[Leg], fwds: np.ndarray, t: float, r: float) -> np.ndarray:
    """Per-unit value of closing every leg at the flat across forwards: Black-76 at each leg's
    IV now (sticky strike), less half the leg's spread for crossing it on the way out."""
    out = np.zeros_like(fwds, dtype=float)
    for l in legs:
        px = np.array([black76(f, l.strike, t, l.iv / 100, r, l.side) for f in fwds])
        out += l.sign * (np.maximum(px - l.spread_abs / 2, 0.0) if l.sign > 0 else px + l.spread_abs / 2)
    return out


def _spot_for(pnl: np.ndarray, moves: np.ndarray, level: float) -> float | None:
    """The smallest move (in points, either way) at which the P&L curve reaches `level`."""
    hit = np.where(pnl >= level)[0] if level >= 0 else np.where(pnl <= level)[0]
    if hit.size == 0:
        return None
    return float(moves[hit[np.argmin(np.abs(moves[hit]))]])


def intraday(cand: Candidate, ctx: Context) -> dict:
    """What the trade does by the force-flat time, at its sized lots, net of round-trip costs.

    Spot moves are drawn from a lognormal with sigma = ATM IV over the trading time left
    (index vol accrues in market hours), exits are priced with Black-76 on calendar time to
    expiry. TARGET/STOP are the exit rules (desk.paper.EXIT_RULES) in rupees, with the spot
    move that reaches each at the flat (null: not within three standard deviations).
    """
    from desk.paper import EXIT_RULES          # paper imports this module

    qty = cand.lots * cand.lot_size
    sd_pts = ctx.spot * ctx.atm_iv * math.sqrt(ctx.session_left)
    moves = np.linspace(-3 * sd_pts, 3 * sd_pts, 241)
    entry = sum(l.sign * l.price for l in cand.legs)
    pnl = (_exit_values(cand.legs, ctx.forward + moves, ctx.t_at_flat, ctx.rate) - entry) * qty - cand.costs
    z = moves / sd_pts
    w = np.exp(-0.5 * z * z)
    w /= w.sum()
    at = lambda m: round(float(np.interp(m, moves, pnl)), 2)
    out = {"FLAT_AT": ctx.flat_at, "PNL_PER_PT": round(cand.net_delta * cand.lots, 2), "SD_PTS": round(sd_pts, 2),
           "PNL_SPOT_UNCHANGED": at(0.0), "PNL_UP_1SD": at(sd_pts), "PNL_DOWN_1SD": at(-sd_pts),
           "POP_PCT": round(float(w[pnl > 0].sum() * 100), 1)}
    rules = EXIT_RULES.get(cand.strategy)
    if rules:
        basis = abs(entry) * qty
        if "target_of_max" in rules:
            target = rules["target_of_max"] * (cand.max_profit or 0.0)
        else:
            target = rules["target"] * basis
        stop = -rules["stop"] * basis
        out.update({"TARGET": round(target, 2), "TARGET_MOVE_PTS": _spot_for(pnl, moves, target),
                    "STOP": round(stop, 2), "STOP_MOVE_PTS": _spot_for(pnl, moves, stop)})
        for k in ("TARGET_MOVE_PTS", "STOP_MOVE_PTS"):
            out[k] = None if out[k] is None else round(out[k], 2)
    return out


# What an agent is shown of `intraday`. A trade is managed by its card (stop, T1, T2, time limit), so
# the numbers about holding to the flat stay in Python, which uses them for exits on trades without a
# card: POP_PCT read about 47 for any trade and decided passes; TARGET_MOVE_PTS came from an expiry
# rule no carded trade is managed to (docs/PHASE1_REVIEW.md, Issue 1).
AGENT_TODAY = ("FLAT_AT", "PNL_PER_PT")


def agent_today(today: dict | None) -> dict:
    return {k: today[k] for k in AGENT_TODAY if k in (today or {})}


# --- generators -----------------------------------------------------------------

def _cid(strategy: str, expiry: str, legs: list[Leg]) -> str:
    body = "/".join(f"{l.action[0]}{l.strike:.0f}{l.side}" for l in legs)
    return f"{strategy}:{expiry}:{body}"


def _cand(strategy: str, direction: str, expiry: str, legs: list[Leg | None]) -> Candidate | None:
    if any(l is None for l in legs):
        return None
    return Candidate(_cid(strategy, expiry, legs), strategy, STRATEGY_NAMES[strategy], direction, expiry, legs)


def gen_iron_condor(chain, expiry, step, short_delta=(0.15, 0.22), wings=(100, 150, 200), min_credit_ratio=0.25):
    out = []
    for kp, kc, w in product(strikes_by_delta(chain, "PE", *short_delta),
                             strikes_by_delta(chain, "CE", *short_delta), wings):
        legs = [make_leg(chain, kp - w, "PE", "BUY"), make_leg(chain, kp, "PE", "SELL"),
                make_leg(chain, kc, "CE", "SELL"), make_leg(chain, kc + w, "CE", "BUY")]
        c = _cand("S1", "NEUTRAL", expiry, legs)
        if c:
            credit = -sum(l.sign * l.price for l in c.legs)
            if credit < w * min_credit_ratio:
                c.rejected.append(f"credit below {min_credit_ratio:.0%} of wing width")
            out.append(c)
    return out


def gen_iron_fly(chain, expiry, step, spot, expected_move):
    atm = atm_strike(chain, spot)
    out = []
    for adj in (-step, 0, step):
        w = max(step, round((expected_move + adj) / step) * step)
        legs = [make_leg(chain, atm - w, "PE", "BUY"), make_leg(chain, atm, "PE", "SELL"),
                make_leg(chain, atm, "CE", "SELL"), make_leg(chain, atm + w, "CE", "BUY")]
        c = _cand("S2", "NEUTRAL", expiry, legs)
        if c:
            out.append(c)
    return out


def gen_debit_spreads(chain, expiry, step, direction, strategy="S3",
                      long_delta=(0.45, 0.62), short_delta=(0.2, 0.36), min_rr=1.5):
    side, sgn = ("CE", 1) if direction == "BULL" else ("PE", -1)
    out = []
    for kl, ks in product(strikes_by_delta(chain, side, *long_delta), strikes_by_delta(chain, side, *short_delta)):
        if (ks - kl) * sgn <= 0:
            continue
        c = _cand(strategy, direction, expiry, [make_leg(chain, kl, side, "BUY"), make_leg(chain, ks, side, "SELL")])
        if c:
            c.min_reward_risk = min_rr
            out.append(c)
    return out


def gen_credit_spreads(chain, expiry, step, direction, short_delta=(0.18, 0.28), widths=(100, 150, 200)):
    side, sgn = ("PE", -1) if direction == "BULL" else ("CE", 1)
    out = []
    for ks, w in product(strikes_by_delta(chain, side, *short_delta), widths):
        legs = [make_leg(chain, ks, side, "SELL"), make_leg(chain, ks + sgn * w, side, "BUY")]
        c = _cand("S4", direction, expiry, legs)
        if c:
            out.append(c)
    return out


def gen_long_vol(chain, expiry, step, spot):
    atm = atm_strike(chain, spot)
    out = [_cand("S5", "LONG_VOL", expiry, [make_leg(chain, atm, "CE", "BUY"), make_leg(chain, atm, "PE", "BUY")])]
    for kc, kp in zip(strikes_by_delta(chain, "CE", 0.27, 0.34), reversed(strikes_by_delta(chain, "PE", 0.27, 0.34))):
        out.append(_cand("S5", "LONG_VOL", expiry, [make_leg(chain, kc, "CE", "BUY"), make_leg(chain, kp, "PE", "BUY")]))
    return [c for c in out if c]


def generate(allowed: list[str], chain: pd.DataFrame, expiry: str, ctx: Context, costs: dict,
             trend_direction: str | None, expected_move: float, step: float, top_n: int = 4) -> list[Candidate]:
    """Build, evaluate and rank candidates for every allowed strategy.

    Returns the best `top_n` per strategy (rejected ones included, flagged), so the
    head trader sees what was considered and why things were excluded.
    """
    built: list[Candidate] = []
    for s in allowed:
        if s == "S1":
            built += gen_iron_condor(chain, expiry, step)
        elif s == "S2":
            built += gen_iron_fly(chain, expiry, step, ctx.spot, expected_move)
        elif s in ("S3", "S7") and trend_direction in ("BULL", "BEAR"):
            built += gen_debit_spreads(chain, expiry, step, trend_direction, strategy=s)
        elif s == "S4" and trend_direction in ("BULL", "BEAR"):
            built += gen_credit_spreads(chain, expiry, step, trend_direction)
        elif s == "S5":
            built += gen_long_vol(chain, expiry, step, ctx.spot)

    ranked: list[Candidate] = []
    for s in allowed:
        group = []
        for c in (x for x in built if x.strategy == s):
            evaluate(c, ctx, costs)
            if c.min_reward_risk and c.reward_risk < c.min_reward_risk:
                c.rejected.append(f"reward:risk below {c.min_reward_risk}")
            group.append(c)
        group.sort(key=lambda c: (not c.rejected, c.score), reverse=True)
        ranked += group[:top_n]
    return ranked


def tradeable(cands: list[Candidate]) -> list[Candidate]:
    return sorted((c for c in cands if not c.rejected), key=lambda c: c.score, reverse=True)
