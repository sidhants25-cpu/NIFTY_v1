"""Output contracts for every agent. Enums and references only; numbers are never produced here."""
from __future__ import annotations

from enum import Enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema


class Conviction(str, Enum):
    LOW = "LOW"
    MED = "MED"
    HIGH = "HIGH"


class Bias(str, Enum):
    BULL = "BULL"
    BEAR = "BEAR"
    NEUTRAL = "NEUTRAL"


def _text(n: int):
    """Free text with a length the agent is shown (maxLength in its schema) but that Python does
    not enforce: a long reply is kept whole, never rejected or cut."""
    return Annotated[str, WithJsonSchema({"maxLength": n, "type": "string"})]


Text120, Text160, Text200, Text300, Text400, Text600, Text800 = (_text(n) for n in (120, 160, 200, 300, 400, 600, 800))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Kind(str, Enum):
    """Message kinds on the desk board (desk.board)."""
    OBS = "OBS"                # what I see
    CLAIM = "CLAIM"            # a view with its refs
    SUPPORT = "SUPPORT"        # agree with message `re`
    CHALLENGE = "CHALLENGE"    # disagree with message `re`
    ASK = "ASK"                # a question to one agent
    ANSWER = "ANSWER"          # the reply to an ASK
    WATCH = "WATCH"            # propose a watch
    IDEA = "IDEA"              # strategist: a conditional trade idea (posted by Python from its reply)
    BRIEF = "BRIEF"            # desk lead: the briefing for the head trader
    ESCALATE = "ESCALATE"      # desk lead: this needs the head trader now
    ORDER = "ORDER"            # head trader only
    DECISION = "DECISION"      # head trader only


# Kinds an analyst may post from its own reply; the rest belong to the lead, the head trader or Python.
ANALYST_KINDS = {Kind.OBS, Kind.CLAIM, Kind.SUPPORT, Kind.CHALLENGE, Kind.ASK, Kind.ANSWER}


class Note(Strict):
    """A message an analyst posts to the board. Python adds id, time and snapshot."""
    k: Kind
    to: str | None = Field(default=None, description="agent addressed (price, chain, vol, breadth, strategist, risk, manager, devil, lead, "
                                                               "opus), or null for the whole desk")
    re: str | None = Field(default=None, description="id of the board message this replies to, e.g. 'm38'")
    refs: list[str] = Field(default_factory=list, max_length=6, description="feature ids the point rests on")
    say: Text400 = Field(description="the point and its reason; numbers only if copied from the packet")


class Hypothesis(Strict):
    text: Text200 = Field(description="what you expect; numbers only if copied")
    kill_ref: str = Field(description="feature id whose change would prove it wrong")


class WatchOp(str, Enum):
    BELOW = "<"
    ABOVE = ">"
    CROSSES = "crosses"
    MOVES_BY = "moves_by"


class OnFire(str, Enum):
    OWNER = "OWNER"              # wake me
    OWNER_LEAD = "OWNER_LEAD"    # wake me and the desk lead
    ASK = "ASK"                  # wake me and ask `ask`


class WatchProposal(Strict):
    """A tripwire for Python to check every minute (desk.watches). The threshold is another feature
    on the same scale, read live (PX.SPOT < PX.VWAP), or a number copied from the packet
    (OC.PCR_OI < 1.32, PX.SPOT > 23000.0); moves_by takes a number, the size of the move."""
    feature: str = Field(description="numeric feature id to watch")
    op: WatchOp
    threshold_ref: str = Field(description="feature id on the same scale as `feature`, or a number copied from "
                                           "the packet (for moves_by: a number, the size of the move)")
    on_fire: OnFire = OnFire.OWNER
    ask: str | None = Field(default=None, description="agent to ask when on_fire is ASK")
    note: Text120 = Field(default="", description="why this matters")


class AnalystBase(Strict):
    conviction: Conviction
    evidence: list[str] = Field(description="feature ids from the packet that support the view", min_length=1)
    rationale: Text600 = Field(description="Plain words. Any number must be copied from the packet.")
    # Optional: kept in the agent's notebook (DESK.NOTEBOOK) and on the desk board.
    hypotheses: list[Hypothesis] | None = Field(default=None, max_length=3,
                                                description="replaces your notebook hypotheses; omit to keep them")
    post: list[Note] = Field(default_factory=list, max_length=2,
                             description="messages to other agents: ANSWER every ASK or CHALLENGE addressed to you, "
                                         "ASK, SUPPORT, CHALLENGE; OBS only for news your review does not say")
    watches: list[WatchProposal] = Field(default_factory=list, max_length=2,
                                         description="tripwires that should wake you; at most 3 live per agent")


class PriceView(AnalystBase):
    bias: Bias


class ChainView(AnalystBase):
    bias: Bias
    support_strike_ref: str | None = Field(description="a key under OC.PUT_WALLS in the packet, e.g. 'PUT_WALL_1'")
    resistance_strike_ref: str | None = Field(description="a key under OC.CALL_WALLS in the packet, e.g. 'CALL_WALL_1'")
    positioning: str = Field(description="echo the packet's REGIME.POSITIONING label or DISAGREE")


class VolStance(str, Enum):
    SELL_PREMIUM = "SELL_PREMIUM"
    BUY_PREMIUM = "BUY_PREMIUM"
    NEUTRAL = "NEUTRAL"


class Confirms(str, Enum):
    YES = "YES"
    NO = "NO"
    MIXED = "MIXED"


class BreadthView(AnalystBase):
    confirms_trend: Confirms
    leaders: list[str] = Field(description="symbols from the packet's BR.CONTRIBUTIONS table", max_length=5)


class Size(str, Enum):
    ONE = "ONE"                # normal conviction: 1 lot
    TWO = "TWO"                # decent: 2 lots
    THREE = "THREE"            # very confident: 3 lots
    NONE = "NONE"


class VolEventView(AnalystBase):
    """The volatility seat, which also covers scheduled events and size."""
    vol_view: VolStance
    event_flags: list[str] = Field(description="event ids from the packet's EV.* features")
    recommend_size: Size = Field(description="ONE, TWO or THREE lots for new trades by conviction, or NONE")


class DevilsAdvocate(AnalystBase):
    target_candidate_id: str = Field(description="the id of the idea being argued against (TOP_CANDIDATE.id)")
    strongest_objection_ref: str = Field(description="feature id or TOP_CANDIDATE field that most undermines it")


class ThreadStatus(str, Enum):
    OPEN = "OPEN"
    SETTLED = "SETTLED"
    UNRESOLVED = "UNRESOLVED"
    ESCALATED = "ESCALATED"


class ThreadUpdate(Strict):
    thread: str = Field(description="thread id (the id of its first message)")
    status: ThreadStatus
    state: Text160 = Field(description="one line: where the thread stands; both positions if unresolved")


class PlanStatus(str, Enum):
    OPEN = "OPEN"              # not yet shown either way today
    SUPPORTED = "SUPPORTED"    # today's data backs it
    WEAKENING = "WEAKENING"
    DEAD = "DEAD"


class PlanItem(Strict):
    id: str = Field(max_length=12, description="a DAY_CONTEXT watch id, or a new short upper-case id")
    status: PlanStatus
    note: Text160 = Field(description="what today's data says about it, citing features or message ids")


class DeskPlan(Strict):
    """The desk's working plan, kept by the lead through the day. Seeded from DAY_CONTEXT.watch;
    a guide for the desk, not a rule: nothing is enforced."""
    story: Text400 = Field(description="the day so far on the market and the desk")
    items: list[PlanItem] = Field(default_factory=list, max_length=5,
                                  description="the things the desk is watching, with their status today")


class LeadReport(Strict):
    """The desk lead (chief of staff). It keeps the desk's working plan, settles threads, briefs
    and chases; it does not trade."""
    desk_plan: DeskPlan = Field(description="the working plan (replaces the last)")
    threads: list[ThreadUpdate] = Field(default_factory=list, max_length=6)
    brief: Text400 = Field(description="for the head trader, this request only: the open splits that "
                                                   "matter for a decision now, both sides with message ids, and why "
                                                   "they matter. Python lists ideas, positions, ended ideas, stale "
                                                   "views and unanswered questions: do not repeat them")
    escalate: Text200 | None = Field(default=None, description="why the head trader must look now; null if nothing needs it")
    chase: list[Note] = Field(default_factory=list, max_length=2, description="ASKs chasing unanswered questions")


class LeadLessons(Strict):
    """The lead's lessons at the close, for the next mornings: context, never rules."""
    lessons: list[str] = Field(max_length=3, description="each under 160 characters: what today taught the desk, "
                                                         "citing what happened")


class InvalCondition(Strict):
    feature: str = Field(description="numeric feature id")
    op: str = Field(pattern="^[<>]$")
    threshold: str = Field(description="a numeric feature id, or a number copied from the packet")


class Thesis(str, Enum):
    """The market view a trade idea expresses (desk.ideas)."""
    BREAKOUT_UP = "BREAKOUT_UP"
    BREAKOUT_DOWN = "BREAKOUT_DOWN"
    FADE_UP = "FADE_UP"
    FADE_DOWN = "FADE_DOWN"
    PIN = "PIN"
    VOL_UP = "VOL_UP"
    VOL_DOWN = "VOL_DOWN"


class Family(str, Enum):
    """The structures desk.strategies prices (STRATEGY_NAMES)."""
    S1 = "S1"
    S2 = "S2"
    S3 = "S3"
    S4 = "S4"
    S5 = "S5"
    S6 = "S6"
    S7 = "S7"


class Direction(str, Enum):
    BULL = "BULL"
    BEAR = "BEAR"
    NEUTRAL = "NEUTRAL"
    LONG_VOL = "LONG_VOL"


class LegAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OptionSide(str, Enum):
    CE = "CE"
    PE = "PE"


class LegSpec(Strict):
    """One leg of an idea: Python snaps `at` to the nearest listed strike, then moves `steps` strikes."""
    action: LegAction
    side: OptionSide
    at: str = Field(description="price-level feature id the strike is anchored to, e.g. OC.CALL_WALLS.CALL_WALL_1, "
                                "OC.ATM_STRIKE, PX.OR_HIGH, PLAN_LEVELS.LEVELS[0]")
    steps: int = Field(default=0, ge=-5, le=5, description="listed strikes to move from the anchor: + up, - down")


class IdeaSpec(Strict):
    """A conditional trade idea (docs/TRADE_IDEAS_DESIGN.md). Feature ids and copied numbers only."""
    thesis: Thesis
    family: Family
    direction: Direction = Field(description="S3/S4/S6/S7: BULL or BEAR; S1/S2: NEUTRAL; S5: LONG_VOL")
    legs: list[LegSpec] = Field(min_length=1, max_length=4, description="S6: 1 leg; S3/S4/S5/S7: 2; S1/S2: 4")
    trigger: list[InvalCondition] = Field(default_factory=list, max_length=3,
                                          description="all must hold for 2 minutes to arm it; empty arms it at once")
    invalidation: list[InvalCondition] = Field(min_length=1, max_length=3,
                                               description="all holding for 2 minutes proves it wrong")
    target: list[InvalCondition] = Field(default_factory=list, max_length=3,
                                         description="all holding takes the profit; empty uses the family's rule")
    why: Text300 = Field(description="the case in plain words; numbers only if copied")
    refs: list[str] = Field(default_factory=list, max_length=6, description="feature ids the case rests on")
    revises: str | None = Field(default=None, description="id of your rejected idea this one revises")
    replaces: str | None = Field(default=None, description="id of your live idea this one replaces")


class StrategistReply(AnalystBase):
    """The strategist: an agent of the mesh like the specialists (bias on the tape, notebook
    hypotheses, watches that wake it), plus at most one new idea and the ideas it kills."""
    bias: Bias = Field(description="the way you lean now, your stance on the desk tape")
    idea: IdeaSpec | None = Field(default=None, description="a new idea, or null")
    kill: list[str] = Field(default_factory=list, max_length=3, description="ids of your live ideas to drop")
    post: list[Note] = Field(default_factory=list, max_length=3,
                             description="messages: ANSWER every ASK or CHALLENGE addressed to you (each challenge "
                                         "on your idea), ASK an agent; OBS only for news your review does not say")


class Verdict(str, Enum):
    GO = "GO"
    NO_GO = "NO_GO"


class CardSpec(Strict):
    """The Risk Officer's Trade Card for one idea (docs/RISK_DESIGN.md). Levels are price-level
    feature ids from the idea's LEVELS (or a number copied from the packet); left out, Python's
    drafted level stays."""
    idea: str = Field(description="the idea's id, e.g. 'i3'")
    verdict: Verdict = Field(description="GO: the card makes sense; NO_GO: no sensible stop or the risk is not worth it")
    stop: str | None = Field(default=None, description="the spot level where the thesis is wrong (BULL: below spot; "
                                                       "BEAR: above); for NEUTRAL use stop_below and stop_above")
    stop_below: str | None = Field(default=None, description="NEUTRAL only: the lower stop")
    stop_above: str | None = Field(default=None, description="NEUTRAL only: the upper stop")
    t1: str | None = Field(default=None, description="BULL / BEAR: the first target, a spot level (half is booked there)")
    t2: str | None = Field(default=None, description="BULL / BEAR: the stretch target, beyond T1")
    time_limit_min: int | None = Field(default=None, ge=10, le=240, description="minutes the trade gets to work")
    lots: Size = Field(description="the size you recommend: ONE, TWO or THREE (NONE with NO_GO)")
    why: Text300 = Field(description="the card in plain words; numbers only if copied")


class RiskOfficerReply(AnalystBase):
    """The risk officer: its read, its appetite (on the tape) and a card for each idea it was given."""
    appetite: Size = Field(description="the size the desk's state and the market allow now: your stance on the tape")
    cards: list[CardSpec] = Field(default_factory=list, max_length=3)
    post: list[Note] = Field(default_factory=list, max_length=3,
                             description="messages: ANSWER a challenge on a card, ASK an agent, OBS")


class Health(str, Enum):
    """The trade manager's read of the open trades' theses."""
    GREEN = "GREEN"            # the thesis is working or intact
    AMBER = "AMBER"            # weakening: watch it
    RED = "RED"                # broken: get out or cut


class RecAction(str, Enum):
    HOLD = "HOLD"
    TIGHTEN = "TIGHTEN"            # move the stop closer to spot (never further)
    BOOK = "BOOK"                  # book part of the lots now
    EXIT = "EXIT"                  # close the whole trade now
    RAISE_TARGET = "RAISE_TARGET"  # move the next target further in the trade's favour


class Rec(Strict):
    """A recommendation on one open trade, for the head trader to approve or reject."""
    position: str = Field(description="the open trade's id, a key of POSITIONS")
    action: RecAction
    level: str | None = Field(default=None, description="TIGHTEN: the new stop; RAISE_TARGET: the new target; a "
                                                        "price-level feature id or a number copied from the packet")
    lots: int | None = Field(default=None, ge=1, le=2, description="BOOK: how many lots to book now")
    why: Text300 = Field(description="the case in plain words; numbers only if copied")


class ManagerReply(AnalystBase):
    """The trade manager: its read of the open trades (health, on the tape) and its recommendations."""
    rationale: Text400 = Field(description="whether each thesis is alive and why, citing the features "
                                                       "that decide it; Python prints the position's numbers next to "
                                                       "it, so do not restate them")
    health: Health = Field(description="GREEN, AMBER or RED: the open trades' theses as you read them now")
    recs: list[Rec] = Field(default_factory=list, max_length=2)
    post: list[Note] = Field(default_factory=list, max_length=3,
                             description="messages: ASK a specialist whether a thesis is alive, ANSWER, OBS")


class ObjectionReply(Strict):
    """The strategist's answers to the objections on its armed idea, just before the head trader decides."""
    post: list[Note] = Field(default_factory=list, max_length=6,
                             description="one ANSWER for each objection: k ANSWER, re its id, to its author")


class Action(str, Enum):
    ENTER = "ENTER"
    NO_TRADE = "NO_TRADE"
    EXIT_REQUEST = "EXIT_REQUEST"


class TraderDecision(Strict):
    action: Action
    candidate_id: str | None = Field(default=None, description="EXIT_REQUEST: the open position's candidate id")
    idea_id: str | None = Field(default=None, description="ENTER: the id of an enterable idea in IDEAS, e.g. 'i3'")
    size_choice: Size = Field(description="ENTER: ONE, TWO or THREE lots by conviction; NONE otherwise")
    thesis: Text800 = Field(description="why, citing analyst views and feature ids; numbers only if copied")
    invalidation: Text400 = Field(description="what observation would make this trade wrong")
    # Carried to later rounds in TRADER_STATE (desk.agents.daycontext); optional.
    working_view: Text300 | None = Field(default=None, description="your current read of the day, replaces the previous one")
    watch: Text200 | None = Field(default=None, description="what to check next round")
    plan_item: str | None = Field(default=None, max_length=12,
                                  description="the DESK_PLAN or DAY_CONTEXT watch id you act on, if any")
    # Mesh desk: the invalidation as up to 3 conditions Python checks every minute (desk.watches).
    inval: list[InvalCondition] = Field(default_factory=list, max_length=3,
                                        description="on ENTER: conditions that, when they hold, put an exit review to you")
    approve: list[str] = Field(default_factory=list, max_length=4,
                               description="ids of the trade manager's RECS to carry out (the rest shown are rejected)")


ANALYST_SCHEMAS: dict[str, type[AnalystBase]] = {
    "price": PriceView,
    "chain": ChainView,
    "vol": VolEventView,
    "breadth": BreadthView,
    "devil": DevilsAdvocate,
}
