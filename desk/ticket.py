"""The head trader's trade ticket, and the package Python builds from it.

The head trader owns the trade: the structure, the direction and where each strike goes, named
by reference. Python owns every number: it resolves each reference to a listed strike, builds
the legs from the chain at executable quotes (ask for buys, bid for sells), sizes the lots
against the per-trade limit, and costs, scores and checks the result with the same engine as
before (desk.strategies). Re-price, coverage, the risk gate and the exits are unchanged.

Ticket text (`scripts.trader build` / `decide --trade`); JSON form is schemas.TradeTicket:

    S3 BULL: BUY CE ATM; SELL CE OC.CALL_WALLS.CALL_WALL_1
    S4 BEAR: SELL CE OC.CALL_WALLS.CALL_WALL_1+1; BUY CE W2
    S1                               no legs: the playbook's default construction, best score

Strike references (`at`), never a strike price:
    ATM, ATM+2, ATM-1     the ATM strike (OC.ATM_STRIKE), +/- n listed strikes (+ is higher)
    D20                   the strike on the leg's side whose |delta| is nearest 0.20
    <feature id>[+/-n]    the listed strike nearest that feature's value, e.g. OC.PUT_WALLS.PUT_WALL_1, PX.OR_LOW
    W2                    BUY only: n listed strikes further out of the money than the SELL on its side

A ticket Python cannot build (wrong shape for the structure, unknown reference, no quote)
raises TicketError. A package it can build but must not trade carries `rejected` reasons:
illiquid legs, size rounding to zero, no profit or EV not positive after costs, reward:risk or
credit below the playbook filter, a leg off the live feed, a structure already open, or short
premium with an event before the close. `notes` are facts that never block (e.g. the
structure is outside the playbook's regime matrix: a hint, the call is the head trader's).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

import pandas as pd

from desk.agents.schemas import Bias, LegSpec, TradeTicket
from desk.agents.validator import resolve
from desk.features.options import atm_strike
from desk.strategies import STRATEGY_NAMES, Candidate, Context, Leg, _cand, evaluate, generate, make_leg

MAX_OFFSET = 10
CHAIN_COLS = ["strike", "side", "instrument_key", "bid", "ask", "ltp", "oi", "delta", "iv"]
DIRECTIONAL = {"S3", "S4", "S7"}
MIN_RR = 1.5                    # debit spreads, to the short strike (playbook S3)
MIN_CREDIT_OF_WING = 0.25       # iron condor credit against its narrower wing (playbook S1)

_TICKET = re.compile(r"^\s*(S\d)\s*(BULL|BEAR|NEUTRAL)?\s*(?::\s*(.*?))?\s*$", re.I)
_OFFSET = re.compile(r"^(.*?)([+-]\d+)?$")


class TicketError(ValueError):
    pass


@dataclass
class BuildContext:
    """What Python needs to build a ticket, from one snapshot. Saved with each head-trader
    request so `scripts.trader build` prices exactly what the desk would."""
    expiry: str
    spot: float
    t_years: float
    atm_iv: float                  # decimal
    forecast_vol: float            # decimal
    expected_move: float
    strike_step: float
    lot_size: int
    max_loss_per_trade: float
    max_lots: int
    half_size: bool = False        # the regime cell trades at half size (config/regime.yaml)
    event_risk: bool = False
    short_premium: list[str] = field(default_factory=list)
    playbook: list[str] | None = None                    # the matrix's structures for this regime cell
    regime: str = ""                                     # "TREND/VOL", for the playbook note

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "BuildContext":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


# --- text form ----------------------------------------------------------------------

def parse(text: str) -> TradeTicket:
    """'S3 BULL: BUY CE ATM; SELL CE OC.CALL_WALLS.CALL_WALL_1' -> TradeTicket."""
    m = _TICKET.match(text or "")
    if not m:
        raise TicketError(f"cannot read ticket {text!r}: use 'S3 BULL: BUY CE ATM; SELL CE D25' or just 'S1'")
    legs = []
    for part in (m.group(3) or "").split(";"):
        if not part.strip():
            continue
        words = part.split()
        if len(words) != 3:
            raise TicketError(f"cannot read leg {part.strip()!r}: use ACTION SIDE AT, e.g. 'SELL PE D20'")
        action, side, at = words
        legs.append({"action": action.upper(), "side": side.upper(), "at": at})
    try:
        return TradeTicket(structure=m.group(1).upper(), direction=(m.group(2) or "NEUTRAL").upper(), legs=legs)
    except ValueError as exc:
        raise TicketError(f"ticket {text!r}: {exc}") from exc


def describe(t: TradeTicket) -> str:
    head = t.structure.value + ("" if t.direction == Bias.NEUTRAL else f" {t.direction.value}")
    legs = "; ".join(f"{l.action.value} {l.side.value} {l.at}" for l in t.legs)
    return f"{head}: {legs}" if legs else head


# --- the chain, saved with a request -----------------------------------------------------

def chain_records(chain: pd.DataFrame, live: set[str] | None) -> list[dict]:
    rows = chain[CHAIN_COLS].to_dict("records")
    for r in rows:
        r["live"] = live is None or r["instrument_key"] in live
    return rows


def chain_from_records(rows: list[dict]) -> tuple[pd.DataFrame, set[str]]:
    chain = pd.DataFrame(rows, columns=CHAIN_COLS + ["live"])
    return chain[CHAIN_COLS], set(chain.loc[chain["live"].astype(bool), "instrument_key"])


# --- strikes ----------------------------------------------------------------------------

def _strikes(chain: pd.DataFrame, side: str) -> list[float]:
    return sorted(chain.loc[chain["side"] == side, "strike"].astype(float).unique())


def _step(strikes: list[float], k: float, n: int, at: str) -> float:
    if abs(n) > MAX_OFFSET:
        raise TicketError(f"{at}: offset is limited to {MAX_OFFSET} strikes")
    i = strikes.index(k) + n
    if not 0 <= i < len(strikes):
        raise TicketError(f"{at}: no listed strike there")
    return strikes[i]


def _nearest(strikes: list[float], value: float) -> float:
    return min(strikes, key=lambda k: (abs(k - value), k))


def _strike(leg: LegSpec, chain: pd.DataFrame, values: dict, bc: BuildContext) -> float:
    side, at = leg.side.value, leg.at.strip()
    strikes = _strikes(chain, side)
    if not strikes:
        raise TicketError(f"no {side} strikes in the chain")
    if m := re.fullmatch(r"D(\d{1,2})", at, re.I):
        rows = chain[(chain["side"] == side) & chain["delta"].notna()]
        if rows.empty:
            raise TicketError(f"{at}: no {side} deltas in the chain")
        target = int(m.group(1)) / 100
        return float(rows.loc[(rows["delta"].abs() - target).abs().idxmin(), "strike"])
    ref, off = _OFFSET.match(at).groups()
    n = int(off) if off else 0
    if ref.upper() == "ATM":
        atm = values.get("OC.ATM_STRIKE")
        base = _nearest(strikes, float(atm) if isinstance(atm, (int, float)) else atm_strike(chain, bc.spot))
        return _step(strikes, base, n, at)
    keys = set(values)
    fid = resolve(ref, keys)
    v = values.get(fid) if fid else None
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise TicketError(f"{at}: not ATM, D<delta>, W<n> or a numeric feature id")
    return _step(strikes, _nearest(strikes, float(v)), n, at)


def _wing(leg: LegSpec, sells: dict[str, float], chain: pd.DataFrame) -> float:
    n = int(leg.at[1:])
    side = leg.side.value
    if leg.action.value != "BUY" or side not in sells:
        raise TicketError(f"{leg.at}: a wing is a BUY beyond a SELL on the same side")
    return _step(_strikes(chain, side), sells[side], n if side == "CE" else -n, leg.at)


# --- shape ------------------------------------------------------------------------------

def _shape(structure: str, direction: str, legs: list[tuple[str, str, float]]) -> str | None:
    """Why these legs are not the named structure, or None. legs: (action, side, strike)."""
    def pick(action, side):
        return sorted(k for a, s, k in legs if a == action and s == side)
    n = len(legs)
    if structure in ("S3", "S7", "S4"):
        if direction not in ("BULL", "BEAR"):
            return f"{structure} needs BULL or BEAR"
        debit = structure != "S4"
        side = ("CE" if direction == "BULL" else "PE") if debit else ("PE" if direction == "BULL" else "CE")
        buy, sell = pick("BUY", side), pick("SELL", side)
        if n != 2 or len(buy) != 1 or len(sell) != 1:
            return f"{structure} {direction} is one BUY {side} and one SELL {side}"
        near_is_buy = debit
        b, s = buy[0], sell[0]
        nearer_buy = b < s if side == "CE" else b > s
        if nearer_buy != near_is_buy or b == s:
            return f"{structure}: the {'BUY' if debit else 'SELL'} must be nearer the money than the other leg"
        return None
    if structure == "S1":
        bp, sp, sc, bc = pick("BUY", "PE"), pick("SELL", "PE"), pick("SELL", "CE"), pick("BUY", "CE")
        if n != 4 or not all(len(x) == 1 for x in (bp, sp, sc, bc)):
            return "S1 is BUY PE, SELL PE, SELL CE, BUY CE"
        if not bp[0] < sp[0] < sc[0] < bc[0]:
            return "S1 strikes must run BUY PE < SELL PE < SELL CE < BUY CE"
        return None
    if structure == "S2":
        bp, sp, sc, bc = pick("BUY", "PE"), pick("SELL", "PE"), pick("SELL", "CE"), pick("BUY", "CE")
        if n != 4 or not all(len(x) == 1 for x in (bp, sp, sc, bc)):
            return "S2 is BUY PE, SELL PE, SELL CE, BUY CE"
        if sp[0] != sc[0] or not bp[0] < sp[0] < bc[0]:
            return "S2 sells the put and call at one strike with a wing either side"
        return None
    if structure == "S5":
        ce, pe = pick("BUY", "CE"), pick("BUY", "PE")
        if n != 2 or len(ce) != 1 or len(pe) != 1:
            return "S5 is BUY CE and BUY PE"
        if ce[0] < pe[0]:
            return "S5: the call strike must not be below the put strike"
        return None
    return f"unknown structure {structure}"


# --- build ------------------------------------------------------------------------------

def _ctx(bc: BuildContext, structure: str) -> Context:
    return Context(spot=bc.spot, t_years=bc.t_years, atm_iv=bc.atm_iv, forecast_vol=bc.forecast_vol,
                   lot_size=bc.lot_size, max_loss_per_trade=bc.max_loss_per_trade, max_lots=bc.max_lots,
                   half_size=bc.half_size or structure == "S7")


def _checks(c: Candidate, bc: BuildContext, live: set[str] | None, open_ids) -> Candidate:
    """The desk's rules on top of the engine's: feed, open book, events; and the playbook hint."""
    if live is not None and any(l.instrument_key not in live for l in c.legs):
        c.rejected.append("leg not on live feed")
    if c.candidate_id in open_ids:
        c.rejected.append("already open")
    if bc.event_risk and c.strategy in bc.short_premium:
        c.rejected.append("event before the close: no short premium (playbook)")
    if bc.playbook is not None and c.strategy not in bc.playbook:
        c.notes.append(f"outside the playbook matrix for {bc.regime or 'this regime'}"
                       + (f" (matrix: {', '.join(bc.playbook)})" if bc.playbook else " (matrix: none)"))
    return c


def _default(t: TradeTicket, chain: pd.DataFrame, bc: BuildContext, costs: dict,
             live: set[str] | None, open_ids) -> Candidate:
    s, direction = t.structure.value, t.direction.value
    if s in DIRECTIONAL and direction not in ("BULL", "BEAR"):
        raise TicketError(f"{s} needs BULL or BEAR")
    built = generate([s], chain, bc.expiry, _ctx(bc, s), costs, direction if s in DIRECTIONAL else None,
                     bc.expected_move, bc.strike_step, top_n=1000)
    if not built:
        raise TicketError(f"no {s} could be built from the chain")
    for c in built:
        _checks(c, bc, live, open_ids)
    return max(built, key=lambda c: (not c.rejected, c.score))


def build(t: TradeTicket, chain: pd.DataFrame, values: dict, bc: BuildContext, costs: dict,
          live: set[str] | None = None, open_ids=frozenset()) -> Candidate:
    """The priced, sized package for a ticket. `values`: the snapshot flattened to feature ids
    (references resolve against it); `live`: instrument keys on the feed (None: all)."""
    s = t.structure.value
    if not t.legs:
        return _default(t, chain, bc, costs, live, open_ids)
    sells: dict[str, float] = {}
    strikes: list[float | None] = []
    for leg in t.legs:
        if re.fullmatch(r"W\d{1,2}", leg.at.strip(), re.I):
            strikes.append(None)                 # wings resolve once the sells are known
        else:
            k = _strike(leg, chain, values, bc)
            strikes.append(k)
            if leg.action.value == "SELL":
                sells.setdefault(leg.side.value, k)
    strikes = [k if k is not None else _wing(leg, sells, chain) for leg, k in zip(t.legs, strikes)]
    spec = [(l.action.value, l.side.value, k) for l, k in zip(t.legs, strikes)]
    why = _shape(s, t.direction.value, spec)
    if why:
        raise TicketError(why)
    # Legs in strike order (puts before calls at one strike), so equal trades get equal ids.
    order = sorted(spec, key=lambda x: (x[2], x[1] == "CE"))
    legs: list[Leg | None] = [make_leg(chain, k, side, action) for action, side, k in order]
    for (action, side, k), leg in zip(order, legs):
        if leg is None:
            raise TicketError(f"no two-sided quote for {k:.0f}{side}")
    direction = {"S5": "LONG_VOL"}.get(s, t.direction.value if s in DIRECTIONAL else "NEUTRAL")
    c = _cand(s, direction, bc.expiry, legs)
    if s in ("S3", "S7"):
        c.min_reward_risk = MIN_RR
    evaluate(c, _ctx(bc, s), costs)
    if c.min_reward_risk and c.reward_risk < c.min_reward_risk:
        c.rejected.append(f"reward:risk below {c.min_reward_risk}")
    if s == "S1":
        wing = min(order[1][2] - order[0][2], order[3][2] - order[2][2])
        if -c.net_premium < wing * MIN_CREDIT_OF_WING:
            c.rejected.append(f"credit below {MIN_CREDIT_OF_WING:.0%} of wing width")
    return _checks(c, bc, live, open_ids)


PACKAGE_FIELDS = ["candidate_id", "strategy", "name", "direction", "legs", "lots", "net_premium", "max_loss",
                  "max_profit", "breakevens", "pop_pct", "ev_after_costs", "reward_risk", "costs", "rejected", "notes"]


def package_row(c: Candidate) -> dict:
    """The built trade as the head trader and the devil see it."""
    row = c.table_row()
    return {k: row[k] for k in PACKAGE_FIELDS}


def package_brief(c: Candidate) -> dict:
    """The built trade in the head trader's packet: short keys, only what a decision needs."""
    out = {"id": c.candidate_id, "legs": package_row(c)["legs"], "lots": c.lots, "net": c.net_premium,
           "max_loss": c.max_loss, "max_profit": c.max_profit, "rr": c.reward_risk, "pop": c.pop_pct,
           "ev": c.ev_after_costs, "be": c.breakevens}
    if c.rejected:
        out["cannot"] = c.rejected
    if c.notes:
        out["notes"] = c.notes
    return out


def package_text(c: Candidate) -> str:
    r = package_row(c)
    lines = [f"{r['candidate_id']}   {r['strategy']} {STRATEGY_NAMES[r['strategy']]} {r['direction']}",
             f"  legs       {'; '.join(r['legs'])}",
             f"  lots {r['lots']}   net premium {r['net_premium']}   max loss {r['max_loss']}   "
             f"max profit {r['max_profit']}   reward:risk {r['reward_risk']}",
             f"  breakevens {r['breakevens']}   POP {r['pop_pct']}%   EV after costs {r['ev_after_costs']}   "
             f"costs {r['costs']}"]
    if r["rejected"]:
        lines.append(f"  CANNOT ENTER: {'; '.join(r['rejected'])}")
    for n in r["notes"]:
        lines.append(f"  note: {n}")
    return "\n".join(lines)
