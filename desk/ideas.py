"""Trade ideas: the strategist's conditional trades, built, priced and watched by Python.

An idea (docs/TRADE_IDEAS_DESIGN.md) names a thesis, a family (S1-S7), legs anchored to
price-level features (`at`, then `steps` listed strikes up or down), and trigger, invalidation
and target conditions [feature, < or >, threshold]. The strategist only writes feature ids and
copied numbers; Python does the rest:

  spec_error()  the leg shape a family must have, checked when the reply arrives (a bounce)
  build()       anchors to listed strikes with two-sided quotes on the feed, strike order for the
                family, price and size (desk.strategies, the `today` block included), the grid's
                structure filters and the intraday floor; a reason with Python's numbers if not
  IdeaBook      the ideas in the desk database (table idea), the caps, and the lifecycle
                  PROPOSED -> TRACKED -> ARMED -> ENTERED -> CLOSED, or REJECTED / DEAD
                checked on every per-minute snapshot: an AND of conditions must hold for
                `arm_min` snapshots in a row to arm (trigger), kill (invalidation), lapse an
                armed idea back to TRACKED, or take an entered idea's profit (target)

Lifecycle notes go on the idea's board thread as "python", so the desk sees Python's numbers.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import pandas as pd

from desk.clock import hhmm
from desk.db import DeskDB, open_db
from desk.card import draft
from desk.strategies import (STRATEGY_NAMES, Candidate, Context, Leg, _cid, agent_today, candidate_from_dict, evaluate,
                             make_leg)

if TYPE_CHECKING:
    from desk.board import Board

LIVE = ("PROPOSED", "TRACKED", "ARMED")
DONE = ("REJECTED", "DEAD", "CLOSED")
STATUS = (*LIVE, "ENTERED", *DONE)

# Price-level features a leg can be anchored to; PLAN_LEVELS.LEVELS[i] is the morning plan's i-th level.
ANCHORS = ("OC.ATM_STRIKE", "OC.MAX_PAIN", "OC.EXPECTED_UPPER", "OC.EXPECTED_LOWER", "PX.SPOT", "PX.VWAP",
           "PX.OR_HIGH", "PX.OR_LOW", "PX.PREV_HIGH", "PX.PREV_LOW", "PX.PREV_CLOSE",
           "PX.CPR_PIVOT", "PX.CPR_BC", "PX.CPR_TC")
ANCHOR_GROUPS = ("OC.CALL_WALLS.", "OC.PUT_WALLS.")
PLAN_LEVEL = re.compile(r"^PLAN_LEVELS\.LEVELS\[(\d+)\]$")

DEBIT_SPREADS = ("S3", "S7")
S6_MAX_STEPS_FROM_ATM = 2     # an S6 buys a strike at most this many listed strikes from OC.ATM_STRIKE

DEFAULTS = {"max_live": 3, "max_per_day": None, "arm_min": 2}

SCHEMA = """
CREATE TABLE IF NOT EXISTS idea (day TEXT, id TEXT, data TEXT, PRIMARY KEY (day, id));
"""


def settings(cfg: dict) -> dict:
    """The `ideas` block of config/settings.yaml over the defaults."""
    return {**DEFAULTS, **(cfg.get("ideas") or {})}


# --- anchors and the shape of a family --------------------------------------------------

def is_anchor(fid: str) -> bool:
    return fid in ANCHORS or fid.startswith(ANCHOR_GROUPS) or bool(PLAN_LEVEL.match(fid))


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def level_values(values: dict) -> dict[str, float]:
    """Every price level an idea or a card may name, by feature id, with its value now."""
    out = {}
    for fid, v in values.items():
        if fid == "PLAN_LEVELS.LEVELS" and isinstance(v, list):
            for i in range(len(v)):
                lv = anchor_value(f"PLAN_LEVELS.LEVELS[{i}]", values)
                if lv is not None:
                    out[f"PLAN_LEVELS.LEVELS[{i}]"] = lv
        elif is_anchor(fid) and fid not in ("OC.ATM_STRIKE", "PX.SPOT"):
            lv = _num(v)
            if lv is not None:
                out[fid] = lv
    return out


def anchor_value(fid: str, values: dict) -> float | None:
    """The price level an anchor stands for now (`values`: the flattened packet)."""
    m = PLAN_LEVEL.match(fid)
    if m:
        levels = values.get("PLAN_LEVELS.LEVELS") or []
        i = int(m.group(1))
        return _num(levels[i][1]) if i < len(levels) and len(levels[i]) > 1 else None
    return _num(values.get(fid))


def wall_refs(spec: dict) -> list[str]:
    """The OI-wall anchors an idea cites (legs and conditions). They are ranks (CALL_WALL_3: the
    third-largest call OI strike now), so they move when OI reshuffles: run5's i2 target
    "spot > CALL_WALL_3" fired 3 minutes after arming on a reshuffle, not on price."""
    out = [l["at"] for l in spec["legs"]]
    out += [c[k] for part in ("trigger", "invalidation", "target") for c in spec[part] for k in ("feature", "threshold")]
    return list(dict.fromkeys(f for f in out if isinstance(f, str) and f.startswith(ANCHOR_GROUPS)))


def freeze(spec: dict, values: dict) -> dict[str, float]:
    """Each wall anchor of the idea at its strike now, kept for the idea's life from its first build."""
    return {f: v for f in wall_refs(spec) if (v := _num(values.get(f))) is not None}


def frozen_conditions(conds: list[dict], frozen: dict[str, float]) -> list[dict]:
    """Conditions with each frozen wall anchor replaced by its strike (for the position
    watches, which read conditions without the idea)."""
    def fix(v):
        return f"{frozen[v]:g}" if isinstance(v, str) and v in frozen else v
    return [{**c, "threshold": fix(c["threshold"])} if not (isinstance(c["feature"], str) and c["feature"] in frozen)
            else c for c in conds]


def direction_for(family: str) -> tuple[str, ...]:
    return {"S1": ("NEUTRAL",), "S2": ("NEUTRAL",), "S5": ("LONG_VOL",)}.get(family, ("BULL", "BEAR"))


def spec_error(spec: dict) -> str | None:
    """What is wrong with an idea's legs for its family, before any strike is known, or None."""
    fam, d, legs = spec["family"], spec["direction"], spec["legs"]
    if d not in direction_for(fam):
        return f"{fam} takes direction {' or '.join(direction_for(fam))}, not {d}"
    shape = sorted((l["side"], l["action"]) for l in legs)
    if fam in DEBIT_SPREADS or fam == "S4":
        side = {("S3", "BULL"): "CE", ("S3", "BEAR"): "PE", ("S7", "BULL"): "CE", ("S7", "BEAR"): "PE",
                ("S4", "BULL"): "PE", ("S4", "BEAR"): "CE"}[(fam, d)]
        if shape != [(side, "BUY"), (side, "SELL")]:
            kind = "debit" if fam != "S4" else "credit"
            return f"a {d} {kind} spread ({fam}) is one BUY and one SELL leg, both {side}"
    elif fam in ("S1", "S2"):
        if shape != [("CE", "BUY"), ("CE", "SELL"), ("PE", "BUY"), ("PE", "SELL")]:
            return f"{fam} is a bought and a sold put plus a sold and a bought call"
    elif fam == "S5" and shape != [("CE", "BUY"), ("PE", "BUY")]:
        return "S5 buys one call and one put"
    elif fam == "S6":
        side = "CE" if d == "BULL" else "PE"
        if shape != [(side, "BUY")]:
            return f"a {d} S6 buys one {side} and nothing else"
    return None


def _order(family: str, legs: list[Leg]) -> list[Leg]:
    """The legs in the order the grid builds them, so one structure has one candidate id."""
    if family in DEBIT_SPREADS:
        return sorted(legs, key=lambda l: l.action != "BUY")
    if family == "S4":
        return sorted(legs, key=lambda l: l.action != "SELL")
    if family == "S5":
        return sorted(legs, key=lambda l: l.side != "CE")
    if family == "S6":
        return legs
    # S1/S2: bought put, sold put, sold call, bought call
    rank = {("PE", "BUY"): 0, ("PE", "SELL"): 1, ("CE", "SELL"): 2, ("CE", "BUY"): 3}
    return sorted(legs, key=lambda l: rank[(l.side, l.action)])


def _strike_error(family: str, direction: str, legs: list[Leg]) -> str | None:
    """Strike order the family needs (legs in `_order`), or None."""
    k = [l.strike for l in legs]
    if family in DEBIT_SPREADS:
        ok = k[0] < k[1] if direction == "BULL" else k[0] > k[1]
        want = "below" if direction == "BULL" else "above"
        return None if ok else f"a {direction} debit spread buys {want} the strike it sells (BUY {k[0]:.0f} SELL {k[1]:.0f})"
    if family == "S4":
        ok = k[0] > k[1] if direction == "BULL" else k[0] < k[1]
        return None if ok else f"a {direction} credit spread sells nearer the money than it buys (SELL {k[0]:.0f} BUY {k[1]:.0f})"
    if family == "S1":
        return None if k[0] < k[1] < k[2] < k[3] else \
            f"a condor needs bought put < sold put < sold call < bought call ({' '.join(f'{x:.0f}' for x in k)})"
    if family == "S2":
        return None if k[0] < k[1] == k[2] < k[3] else \
            f"a fly sells the put and call on one strike with wings outside ({' '.join(f'{x:.0f}' for x in k)})"
    if family == "S5":
        return None if k[0] >= k[1] else f"a long strangle's call is at or above its put ({k[0]:.0f} / {k[1]:.0f})"
    return None


def own_target(family: str, spec: dict) -> bool:
    """Whether a trade from this idea takes the idea's profit rule in place of the family's:
    S3/S7 always (their expiry max-value target is out of reach intraday), S6 when the idea
    names target conditions (else the family's premium target)."""
    return family in DEBIT_SPREADS or family == "S6" and bool(spec["target"])


def profit_level(cand: Candidate) -> tuple[str, float | None]:
    """An S3/S7 trade's profit level without a target of its own: its P&L at the flat after a
    one-SD move its way (today.PNL_UP_1SD for BULL, PNL_DOWN_1SD for BEAR)."""
    key = "PNL_UP_1SD" if cand.direction == "BULL" else "PNL_DOWN_1SD"
    return key, (cand.today or {}).get(key)


def _priced(c: Candidate) -> str:
    t, card = agent_today(c.today), c.card or {}
    out = (f"{c.candidate_id} per lot: net premium {c.net_premium}, expiry worst case {c.max_loss}, "
           f"PNL_PER_PT {t.get('PNL_PER_PT')}")
    if card:
        stop = card.get("stop_below", card.get("stop_above"))
        out += (f"; card: stop {stop} loses {card.get('loss_at_stop')} a lot, T1 {card.get('t1', card.get('t1_pnl'))} "
                f"gains {card.get('gain_t1')}, needs {card.get('win_rate_needed')}% wins")
        if card.get("issues"):
            out += "; card issues: " + "; ".join(card["issues"])
    return out


def build(spec: dict, chain: pd.DataFrame, values: dict, ctx: Context, costs: dict, expiry: str,
          streamable: set[str] | None = None, per_lot_limit: float | None = None) -> tuple[Candidate | None, str | None]:
    """The idea's candidate now, or why it cannot be built (with Python's numbers).

    `values`: the flattened packet of the minute (Built.flat); `ctx`: the desk's pricing context
    (desk.runner.Desk.context), pricing one lot. The candidate carries its Trade Card (desk.card):
    Python's draft until the Risk Officer writes one; a card's issues block entry, not the build.
    `per_lot_limit`: risk.loss_per_lot_at_stop."""
    fam = spec["family"]
    legs = []
    for l in spec["legs"]:
        level = anchor_value(l["at"], values)
        if level is None:
            return None, f"anchor {l['at']} has no value now"
        side = chain[(chain["side"] == l["side"]) & (chain["bid"] > 0) & (chain["ask"] > 0)]
        strikes = sorted(set(side["strike"].astype(float)))
        if not strikes:
            return None, f"no {l['side']} strike has a two-sided quote"
        near = min(range(len(strikes)), key=lambda i: abs(strikes[i] - level))
        i = near + int(l.get("steps") or 0)
        if not 0 <= i < len(strikes):
            return None, f"{l['at']} ({level}) moved {l.get('steps')} strikes is off the quoted chain"
        if fam == "S6":
            atm = anchor_value("OC.ATM_STRIKE", values)
            if atm is None:
                return None, "OC.ATM_STRIKE has no value now"
            atm_i = min(range(len(strikes)), key=lambda j: abs(strikes[j] - atm))
            if abs(i - atm_i) > S6_MAX_STEPS_FROM_ATM:
                return None, (f"S6 buys within {S6_MAX_STEPS_FROM_ATM} strikes of OC.ATM_STRIKE ({atm:g}); "
                              f"{strikes[i]:.0f}{l['side']} is {abs(i - atm_i)} away")
        leg = make_leg(chain, strikes[i], l["side"], l["action"])
        if leg is None:
            return None, f"no two-sided quote at {strikes[i]:.0f}{l['side']}"
        if streamable is not None and leg.instrument_key not in streamable:
            return None, f"{strikes[i]:.0f}{l['side']} is not on the live feed"
        legs.append(leg)
    legs = _order(fam, legs)
    err = _strike_error(fam, spec["direction"], legs)
    if err:
        return None, err
    if len({(l.strike, l.side) for l in legs}) < len(legs):
        return None, "two legs land on the same option"
    cand = Candidate(_cid(fam, expiry, legs), fam, STRATEGY_NAMES[fam], spec["direction"], expiry, legs)
    evaluate(cand, ctx, costs)
    if cand.rejected:
        return None, "; ".join(cand.rejected) + f" ({_priced(cand)})"
    if not cand.today:
        return None, f"no intraday numbers for it (after the flat) ({_priced(cand)})"
    cand.card = draft(cand, spec, values, ctx, costs, per_lot_limit).row()
    return cand, None


# The strategist's MENU: standard shapes at the money, priced every minute exactly as an idea is
# built, so it picks a shape that passes instead of guessing at the filters (run6: 5 of 8 ideas
# could never be built). (family, direction, [(action, side, steps from OC.ATM_STRIKE)]).
MENU_SHAPES = (
    ("S6", "BULL", [("BUY", "CE", 0)]),
    ("S6", "BEAR", [("BUY", "PE", 0)]),
    ("S3", "BULL", [("BUY", "CE", 0), ("SELL", "CE", 4)]),
    ("S3", "BEAR", [("BUY", "PE", 0), ("SELL", "PE", -4)]),
    ("S4", "BULL", [("SELL", "PE", -2), ("BUY", "PE", -4)]),
    ("S4", "BEAR", [("SELL", "CE", 2), ("BUY", "CE", 4)]),
    ("S5", "LONG_VOL", [("BUY", "CE", 0), ("BUY", "PE", 0)]),
)
# What arming fixes of a card; the rupees and distances are priced fresh from these.
LOCKED_CARD = ("stop_below", "stop_above", "t1", "t2", "time_limit_min", "src")
MENU_CARD = ("stop_below", "stop_above", "loss_at_stop", "t1", "t1_pnl", "gain_t1", "win_rate_needed", "issues")


def menu(chain: pd.DataFrame, values: dict, ctx: Context, costs: dict, expiry: str,
         streamable: set[str] | None = None, per_lot_limit: float | None = None) -> list[dict]:
    """MENU rows: each standard shape with its legs as an idea writes them, and either its numbers
    per lot (`passes`: true, with its drafted card at the normal move) or why Python would reject it."""
    rows = []
    for fam, direction, legs in MENU_SHAPES:
        spec = {"family": fam, "direction": direction, "target": [],
                "legs": [{"action": a, "side": s, "at": "OC.ATM_STRIKE", "steps": n} for a, s, n in legs]}
        spec["invalidation"] = []
        cand, why = build(spec, chain, values, ctx, costs, expiry, streamable, per_lot_limit)
        issues = (cand.card or {}).get("issues") if cand else None
        row = {"family": fam, "direction": direction, "legs": spec["legs"],
               "passes": why if cand is None else ("card: " + "; ".join(issues) if issues else True)}
        if cand:
            row.update({"net_premium": cand.net_premium, "max_loss": cand.max_loss,
                        "PNL_PER_PT": agent_today(cand.today).get("PNL_PER_PT"),
                        "card": {k: v for k, v in (cand.card or {}).items() if k in MENU_CARD}})
        rows.append(row)
    return rows


# --- conditions -------------------------------------------------------------------------

def _threshold(thr: str, values: dict) -> float | None:
    try:
        return float(thr)
    except (TypeError, ValueError):
        return _num(values.get(thr))


def conditions(conds: list[dict], values: dict) -> tuple[bool | None, list[list]]:
    """Whether all conditions hold now (None: a feature is missing, so no change this minute),
    and each as [feature, op, threshold, value now, holds]. No conditions hold vacuously."""
    rows, states = [], []
    for c in conds:
        v, thr = _num(values.get(c["feature"])), _threshold(c["threshold"], values)
        holds = None if v is None or thr is None else (v < thr if c["op"] == "<" else v > thr)
        states.append(holds)
        rows.append([c["feature"], c["op"], c["threshold"], None if v is None else round(v, 2), holds])
    if False in states:
        return False, rows
    return (None if None in states else True), rows


def describe(spec: dict) -> str:
    """One line for the board: the structure, conditions and the case, ids and copied numbers only."""
    def legs():
        return ", ".join(f"{l['action']} {l['side']} @{l['at']}" + (f" {l['steps']:+d}" if l.get("steps") else "")
                         for l in spec["legs"])

    def conds(cs):
        return " and ".join(f"{c['feature']} {c['op']} {c['threshold']}" for c in cs) or "none"
    return (f"{spec['thesis']} {spec['family']} {spec['direction']}: {legs()} | trigger {conds(spec['trigger'])}"
            f" | invalidation {conds(spec['invalidation'])} | target {conds(spec['target'])} | {spec['why']}")


def condition_features(spec: dict) -> list[str]:
    return [c[k] for part in ("trigger", "invalidation", "target") for c in spec[part]
            for k in ("feature", "threshold") if not _is_number(c[k])]


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except (TypeError, ValueError):
        return False


# --- the store and the lifecycle ----------------------------------------------------------

@dataclass
class Idea:
    id: str
    by: str
    born: str
    spec: dict
    status: str = "PROPOSED"
    since: str = ""                       # HH:MM of the last status change
    history: list[list] = field(default_factory=list)       # [HH:MM, status, note]
    thread: str | None = None             # board message that started its thread
    cand: dict | None = None              # asdict(Candidate) of the latest build
    issue: str | None = None              # why it does not build now (TRACKED / ARMED)
    reject: str | None = None             # why its first build failed (REJECTED)
    trig: list[list] = field(default_factory=list)          # conditions now: [feature, op, thr, value, holds]
    inval_now: list[list] = field(default_factory=list)
    target_now: list[list] = field(default_factory=list)
    hold: dict[str, int] = field(default_factory=lambda: {"trigger": 0, "inval": 0, "lapse": 0, "target": 0})
    manual: bool = False                  # armed by the head trader's `arm`
    announced: bool = False               # its ARMED reason went to the head trader
    told: bool = False                    # its author was woken about its rejection or death
    target_hit: bool = False              # entered: its target held (the desk closes the position)
    devil: dict | None = None             # the devil's last attack: c, ref, msg, t
    position: str | None = None           # candidate id once entered
    pnl: float | None = None              # realised net P&L of that position, once closed
    frozen: dict[str, float] = field(default_factory=dict)  # wall anchors at their strike from the first build
    levels: list[list] = field(default_factory=list)        # priced levels around spot (desk.card.levels)
    card_set: dict | None = None          # the Risk Officer's card: levels as numbers, src, time limit, lots, verdict
    armed_at: dict | None = None          # fixed when it armed: t, anchors (so its strikes stay), card (its levels)

    def values(self, values: dict) -> dict:
        """The minute's values with this idea's wall anchors at their frozen strikes."""
        return {**values, **self.frozen} if self.frozen else values

    def candidate(self) -> Candidate | None:
        return candidate_from_dict(self.cand) if self.cand else None


def _load(data: str) -> Idea:
    """An idea from its stored row. Keys no longer on Idea (e.g. `shadow`, removed 2 Nov 2026)
    are dropped, so rows saved by an older desk still load."""
    known = {f.name for f in fields(Idea)}
    return Idea(**{k: v for k, v in json.loads(data).items() if k in known})


class IdeaBook:
    def __init__(self, db: str | Path | DeskDB, day: date, board: Board | None = None, max_live: int = 3,
                 max_per_day: int | None = None, arm_min: int = 2):
        self._dbh, self._owned = open_db(db)
        self.day = day.isoformat()
        self._db, self._lock = self._dbh.conn, self._dbh.lock
        self.board = board
        self.max_live, self.max_per_day, self.arm_min = max_live, max_per_day, arm_min
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    @classmethod
    def from_cfg(cls, db, day: date, cfg: dict, board: Board | None = None) -> "IdeaBook":
        s = settings(cfg)
        return cls(db, day, board, s["max_live"], s["max_per_day"], s["arm_min"])

    def close(self) -> None:
        if self._owned:
            self._dbh.close()

    # --- storage ----------------------------------------------------------------------------

    def all(self, *status: str) -> list[Idea]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM idea WHERE day=?", (self.day,)).fetchall()
        ideas = sorted((_load(r[0]) for r in rows), key=lambda i: int(i.id[1:]))
        return [i for i in ideas if not status or i.status in status]

    def live(self) -> list[Idea]:
        return self.all(*LIVE)

    def get(self, iid: str) -> Idea | None:
        with self._lock:
            r = self._db.execute("SELECT data FROM idea WHERE day=? AND id=?", (self.day, iid)).fetchone()
        return _load(r[0]) if r else None

    def save(self, idea: Idea) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO idea VALUES (?,?,?)",
                             (self.day, idea.id, json.dumps(asdict(idea), default=str)))

    def update(self, iid: str, **kw: Any) -> Idea:
        with self._lock:
            idea = self.get(iid)
            if idea is None:
                raise KeyError(iid)
            for k, v in kw.items():
                setattr(idea, k, v)
            self.save(idea)
        return idea

    # --- the board ------------------------------------------------------------------------

    def lock_at_arming(self, iid: str, values: dict, now: datetime) -> Idea | None:
        """The trade an armed idea offers, fixed from this minute: its strikes (each leg's anchor at
        its value now) and its card's levels, which are priced fresh every minute from here but do not
        move. A card written while an idea waits is out of date when it matters: 8 Oct i7 needed 49.3%
        when written and 95.2% minutes later at arming, on a strike that had moved."""
        with self._lock:
            idea = self.get(iid)
            if idea is None or idea.status != "ARMED" or idea.armed_at or not idea.cand:
                return None
            card = idea.cand.get("card") or {}
            idea.armed_at = {"t": hhmm(now),
                             "anchors": {l["at"]: v for l in idea.spec["legs"] if (v := anchor_value(l["at"], values)) is not None},
                             "card": {k: card.get(k) for k in LOCKED_CARD if card.get(k) is not None}}
            legs = ", ".join(f"{l['action']} {l['strike']:.0f}{l['side']}" for l in idea.cand["legs"])
            self._note(idea, f"fixed at arming: {legs}; stop {card.get('stop_below', card.get('stop_above'))}, "
                             f"T1 {card.get('t1', card.get('t1_pnl'))}, T2 {card.get('t2', card.get('t2_pnl'))}", now)
            self.save(idea)
        return idea

    def set_card(self, iid: str, card: dict, now: datetime, msg: str | None = None) -> Idea:
        """The Risk Officer's card for an armed idea (it replaces the levels fixed at arming from the next price)."""
        with self._lock:
            idea = self.get(iid)
            if idea.status != "ARMED":
                raise ValueError(f"{iid} is {idea.status}, not armed")
            idea.card_set = {**card, "at": hhmm(now), "msg": msg}
            idea.history.append([hhmm(now), idea.status, f"card by the risk officer: {card.get('verdict')}"])
            self.save(idea)
        return idea

    def note(self, iid: str, text: str, now: datetime) -> None:
        """A line from Python on the idea's thread (e.g. part of its position booked at T1)."""
        with self._lock:
            idea = self.get(iid)
            idea.history.append([hhmm(now), idea.status, text])
            self._note(idea, text, now)
            self.save(idea)

    def _note(self, idea: Idea, text: str, now: datetime) -> None:
        if self.board is not None and idea.thread:
            self.board.post("python", "OBS", f"{idea.id} {text}", now, re=idea.thread)

    def _move(self, idea: Idea, status: str, now: datetime, note: str, post: bool = True) -> None:
        if idea.status == "ARMED" and status == "TRACKED":     # if it arms again, that moment gets its own card
            idea.armed_at, idea.card_set = None, None
        idea.status, idea.since = status, hhmm(now)
        idea.history.append([hhmm(now), status, note])
        if post:
            self._note(idea, f"{status}: {note}", now)
        if status in DONE and self.board is not None and idea.thread:
            self.board.set_thread(idea.thread, status="SETTLED", state=f"{idea.id} {status}: {note}"[:160])

    # --- proposals --------------------------------------------------------------------------

    def check_new(self, spec: dict, by: str, kills: list[str] = ()) -> str | None:
        """Why a new idea from `by` cannot be accepted (caps, revises, replaces), or None."""
        ideas = self.all()
        if self.max_per_day is not None and len(ideas) >= self.max_per_day:
            return f"{len(ideas)} ideas proposed today (max {self.max_per_day}); no more today"
        live = [i for i in ideas if i.status in LIVE and i.id not in kills]
        rep = spec.get("replaces")
        if rep and rep not in {i.id for i in live}:
            return f"replaces {rep}: not a live idea"
        rev = spec.get("revises")
        if rev:
            old = next((i for i in ideas if i.id == rev), None)
            if old is None or old.by != by or old.status != "REJECTED":
                return f"revises {rev}: not a rejected idea of yours"
            if old.spec.get("revises") or any(i.spec.get("revises") == rev for i in ideas):
                return f"revises {rev}: a rejected idea may be revised once"
        if len(live) - (1 if rep else 0) >= self.max_live:
            return f"{len(live)} ideas are live (max {self.max_live}): name the one this replaces in replaces"
        return None

    def propose(self, by: str, spec: dict, now: datetime,
                start_thread: Callable[[Idea], str] | None = None) -> Idea:
        """Store a new idea as PROPOSED (built at the next minute). `start_thread` posts the idea
        on the board and returns the message id, inside the store's lock, so the minute's build
        never sees the idea without its thread. Raises ValueError."""
        with self._lock:
            err = self.check_new(spec, by)
            if err:
                raise ValueError(err)
            idea = Idea(f"i{len(self.all()) + 1}", by, now.isoformat(timespec="seconds"), spec)
            self._move(idea, "PROPOSED", now, "proposed", post=False)
            if start_thread:
                idea.thread = start_thread(idea)
            if spec.get("replaces"):
                old = self.get(spec["replaces"])
                self._move(old, "DEAD", now, f"replaced by {idea.id}")
                old.told = True
                self.save(old)
            self.save(idea)
        return idea

    # --- every minute ----------------------------------------------------------------------

    def built(self, iid: str, cand: Candidate | None, issue: str | None, now: datetime,
              frozen: dict[str, float] | None = None, levels: list[list] | None = None) -> Idea:
        """Record a build: the first decides TRACKED or REJECTED (and, built, keeps `frozen`: its
        wall anchors at the strikes it was built on); later ones refresh the candidate."""
        with self._lock:
            idea = self.get(iid)
            if idea.status == "PROPOSED":
                if cand is not None and frozen:
                    idea.frozen = dict(frozen)
                    self._note(idea, "walls fixed at " + ", ".join(f"{k} {v:g}" for k, v in frozen.items()), now)
                if cand is None:
                    idea.reject = issue
                    # A revision that fails again does not wake its author a second time.
                    idea.told = bool(idea.spec.get("revises"))
                    self._move(idea, "REJECTED", now, issue)
                else:
                    idea.cand = asdict(cand)
                    self._move(idea, "TRACKED", now, f"built: {_priced(cand)}")
            elif idea.status in ("TRACKED", "ARMED"):
                if cand is None and idea.issue is None:
                    self._note(idea, f"does not build now: {issue}", now)
                idea.cand, idea.issue = (asdict(cand) if cand else None), issue
                if cand is None and idea.status == "ARMED":
                    self._move(idea, "TRACKED", now, f"no candidate now: {issue}")
            if levels is not None and idea.status in LIVE:
                idea.levels = levels
            self.save(idea)
        return idea

    def evaluate(self, values: dict, now: datetime) -> list[tuple[Idea, str]]:
        """Advance every tracked, armed and entered idea by one snapshot. Returns (idea, event)
        for ARMED, LAPSED, DEAD (invalidation) and TARGET (an entered idea's target held)."""
        events: list[tuple[Idea, str]] = []
        with self._lock:
            for idea in self.all("TRACKED", "ARMED", "ENTERED"):
                s, h, v = idea.spec, idea.hold, idea.values(values)
                trig, idea.trig = conditions(s["trigger"], v)
                inval, idea.inval_now = conditions(s["invalidation"], v)
                target, idea.target_now = conditions(s["target"], v)
                if idea.status == "ENTERED":
                    if s["target"] and target is not None:
                        h["target"] = h["target"] + 1 if target else 0
                    if h["target"] >= self.arm_min and not idea.target_hit:
                        idea.target_hit = True
                        events.append((idea, "TARGET"))
                    self.save(idea)
                    continue
                if inval is not None:
                    h["inval"] = h["inval"] + 1 if inval else 0
                if h["inval"] >= self.arm_min:
                    self._move(idea, "DEAD", now, "invalidation holds: " + _held(idea.inval_now))
                    events.append((idea, "DEAD"))
                elif idea.status == "TRACKED":
                    if trig is not None:
                        h["trigger"] = h["trigger"] + 1 if trig else 0
                    need = self.arm_min if s["trigger"] else 1
                    if h["trigger"] >= need and idea.cand:
                        h["lapse"], idea.manual, idea.announced = 0, False, False
                        self._move(idea, "ARMED", now, "trigger holds: " + (_held(idea.trig) or "none set"))
                        events.append((idea, "ARMED"))
                elif not idea.manual and trig is not None:
                    h["lapse"] = 0 if trig else h["lapse"] + 1
                    if h["lapse"] >= self.arm_min:
                        h["trigger"] = 0
                        self._move(idea, "TRACKED", now, "trigger no longer holds")
                        events.append((idea, "LAPSED"))
                self.save(idea)
        return events

    # --- orders and the head trader -------------------------------------------------------------

    def kill(self, iid: str, now: datetime, by: str) -> Idea:
        with self._lock:
            idea = self.get(iid)
            if idea is None or idea.status not in LIVE:
                raise ValueError(f"{iid} is not a live idea")
            idea.told = True
            self._move(idea, "DEAD", now, f"killed by {by}")
            self.save(idea)
        return idea

    def arm(self, iid: str, now: datetime) -> Idea:
        """The head trader asks for it now; it stays armed until the head trader's next decision."""
        with self._lock:
            idea = self.get(iid)
            if idea is None or idea.status not in ("TRACKED", "ARMED"):
                raise ValueError(f"{iid} is not tracked or armed")
            if not idea.cand:
                raise ValueError(f"{iid} has no candidate now: {idea.issue or 'not built yet'}")
            idea.manual, idea.announced = True, False
            self._move(idea, "ARMED", now, "armed by the head trader")
            self.save(idea)
        return idea

    def announce(self, iid: str) -> None:
        self.update(iid, announced=True)

    def after_decision(self, now: datetime, entered: str | None = None) -> None:
        """An `arm` lasts one decision: if the idea was not entered it goes back to TRACKED."""
        with self._lock:
            for idea in self.all("ARMED"):
                if idea.manual and idea.id != entered:
                    idea.manual, idea.hold["trigger"] = False, 0
                    self._move(idea, "TRACKED", now, "the head trader's arm ended with its decision")
                    self.save(idea)

    def enter(self, iid: str, position: str, now: datetime) -> Idea:
        with self._lock:
            idea = self.get(iid)
            if idea is None or idea.status != "ARMED" or not idea.cand:
                raise ValueError(f"{iid} is not armed with a candidate")
            idea.position = position
            idea.hold["target"] = 0
            self._move(idea, "ENTERED", now, f"entered as {position}")
            self.save(idea)
        return idea

    def closed(self, iid: str, pnl: float, reason: str, now: datetime) -> None:
        with self._lock:
            idea = self.get(iid)
            idea.pnl, idea.told = round(pnl, 2), True
            self._move(idea, "CLOSED", now, f"position closed ({reason}), net {pnl:.2f}")
            self.save(idea)

    def close_window(self, now: datetime) -> list[Idea]:
        """The entry cutoff passed: every live idea dies (its record stays)."""
        out = []
        with self._lock:
            for idea in self.live():
                idea.told = True
                self._move(idea, "DEAD", now, "the entry window closed")
                self.save(idea)
                out.append(idea)
        return out

    def untold(self, by: str) -> list[Idea]:
        """Ideas of `by` rejected or killed by their invalidation that it has not been woken about
        yet; marks them told."""
        out = []
        with self._lock:
            for idea in self.all("REJECTED", "DEAD"):
                if idea.by == by and not idea.told:
                    idea.told = True
                    self.save(idea)
                    out.append(idea)
        return out

    def proposed_today(self) -> int:
        return len(self.all())


def _held(rows: list[list]) -> str:
    return " and ".join(f"{f} {op} {thr} ({v})" for f, op, thr, v, _ in rows)
