"""Output contracts for every agent. Enums and references only; numbers are never produced here."""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class Conviction(str, Enum):
    LOW = "LOW"
    MED = "MED"
    HIGH = "HIGH"


class Bias(str, Enum):
    BULL = "BULL"
    BEAR = "BEAR"
    NEUTRAL = "NEUTRAL"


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
    BRIEF = "BRIEF"            # desk lead: the briefing for the head trader
    ESCALATE = "ESCALATE"      # desk lead: this needs the head trader now
    ORDER = "ORDER"            # head trader only
    DECISION = "DECISION"      # head trader only


# Kinds an analyst may post from its own reply; the rest belong to the lead, the head trader or Python.
ANALYST_KINDS = {Kind.OBS, Kind.CLAIM, Kind.SUPPORT, Kind.CHALLENGE, Kind.ASK, Kind.ANSWER}


class Note(Strict):
    """A message an analyst posts to the board. Python adds id, time and snapshot."""
    k: Kind
    to: str | None = Field(default=None, description="agent addressed (price, chain, vol, breadth, devil, lead, opus), or null for the whole desk")
    re: str | None = Field(default=None, description="id of the board message this replies to, e.g. 'm38'")
    refs: list[str] = Field(default_factory=list, max_length=6, description="feature ids the point rests on")
    say: str = Field(max_length=400, description="the point and its reason; numbers only if copied from the packet")


class Hypothesis(Strict):
    text: str = Field(max_length=200, description="what you expect; numbers only if copied")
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
    """A tripwire for Python to check every minute (desk.watches). No numbers: the threshold is
    another feature, read live (e.g. PX.SPOT < PX.VWAP, or OC.PCR_OI crosses ...)."""
    feature: str = Field(description="numeric feature id to watch")
    op: WatchOp
    threshold_ref: str = Field(description="numeric feature id to compare with (for moves_by: the size of the move)")
    on_fire: OnFire = OnFire.OWNER
    ask: str | None = Field(default=None, description="agent to ask when on_fire is ASK")
    note: str = Field(default="", max_length=120, description="why this matters")


class Structure(str, Enum):
    """The playbook's structures (docs/STRATEGY_PLAYBOOK.md section 3); Python builds and prices them."""
    S1 = "S1"    # iron condor
    S2 = "S2"    # iron butterfly
    S3 = "S3"    # debit spread
    S4 = "S4"    # credit spread
    S5 = "S5"    # long straddle / strangle
    S7 = "S7"    # opening-range breakout debit spread (half risk)


class LegAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OptionSide(str, Enum):
    CE = "CE"
    PE = "PE"


class LegSpec(Strict):
    action: LegAction
    side: OptionSide
    at: str = Field(description="strike reference, never a strike price: ATM, ATM+1 / ATM-2 (listed strikes, + is "
                                "higher), D20 (|delta| nearest 0.20 on this side), a feature id such as "
                                "OC.PUT_WALLS.PUT_WALL_1 or PX.OR_LOW (nearest listed strike, optional +1 / -1), "
                                "or W2 on a BUY: two strikes further out than the SELL on its side")


class TradeTicket(Strict):
    """The head trader's trade. Python resolves the strikes, prices the legs at executable quotes,
    sizes the lots against the per-trade limit and checks the result (desk.ticket)."""
    structure: Structure
    direction: Bias = Field(default=Bias.NEUTRAL, description="BULL or BEAR for S3, S4, S7; NEUTRAL otherwise")
    legs: list[LegSpec] = Field(default_factory=list, max_length=4,
                                description="every leg, or empty for the playbook's default construction")


class AnalystBase(Strict):
    """What every specialist returns. The head trader reads only the structured part (stance,
    conviction, headline, favour/avoid, levels); rationale and posts are for the other agents."""
    conviction: Conviction
    headline: str = Field(max_length=200, description="the one line the head trader reads: your read and what it "
                                                      "means for a trade; numbers only if copied")
    evidence: list[str] = Field(description="feature ids from the packet that support the view", min_length=1,
                                max_length=6)
    favour: list[Structure] = Field(default_factory=list, max_length=3,
                                    description="structures your read supports (codes as in the playbook)")
    avoid: list[Structure] = Field(default_factory=list, max_length=3, description="structures your read argues against")
    rationale: str = Field(max_length=800, description="the reasoning behind the headline, for the head trader and "
                                                       "the desk. Plain words; any number must be copied from the packet.")
    # Optional: kept in the agent's notebook (DESK.NOTEBOOK) and on the desk board.
    hypotheses: list[Hypothesis] | None = Field(default=None, max_length=3,
                                                description="replaces your notebook hypotheses; omit to keep them")
    post: list[Note] = Field(default_factory=list, max_length=2,
                             description="messages to other agents: ASK, ANSWER, SUPPORT, CHALLENGE, OBS")
    watches: list[WatchProposal] = Field(default_factory=list, max_length=2,
                                         description="tripwires that should wake you; at most 3 live per agent")


class PriceView(AnalystBase):
    bias: Bias
    support_ref: str | None = Field(default=None, description="feature id of the level price should hold, e.g. "
                                                              "PX.VWAP, PX.OR_LOW, PX.PREV_LOW, PX.CPR_BC")
    resistance_ref: str | None = Field(default=None, description="feature id of the level price must clear, e.g. "
                                                                 "PX.OR_HIGH, PX.PREV_HIGH")


class ChainView(AnalystBase):
    bias: Bias
    support_ref: str | None = Field(default=None, description="the put wall writers defend, e.g. OC.PUT_WALLS.PUT_WALL_1")
    resistance_ref: str | None = Field(default=None, description="the call wall writers defend, e.g. "
                                                                 "OC.CALL_WALLS.CALL_WALL_1")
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
    FULL = "FULL"
    HALF = "HALF"
    NONE = "NONE"


class VolEventView(AnalystBase):
    """The volatility seat, which also covers scheduled events and size."""
    vol_view: VolStance
    event_flags: list[str] = Field(description="event ids from the packet's EV.* features")
    recommend_size: Size


class DevilsAdvocate(AnalystBase):
    target: str = Field(description="what you argue against: TARGET.ID (a trade's id, or VIEW for the desk's lean)")
    strongest_objection_ref: str = Field(description="feature id or TARGET field that most undermines it")


class ThreadStatus(str, Enum):
    OPEN = "OPEN"
    SETTLED = "SETTLED"
    UNRESOLVED = "UNRESOLVED"
    ESCALATED = "ESCALATED"


class ThreadUpdate(Strict):
    thread: str = Field(description="thread id (the id of its first message)")
    status: ThreadStatus
    state: str = Field(max_length=160, description="one line: where the thread stands; both positions if unresolved")


class Split(Strict):
    """An open disagreement, both sides named; message ids let the head trader drill down."""
    topic: str = Field(max_length=200, description="what is disputed and what each side argues")
    yes: list[str] = Field(max_length=4, description="agents on one side")
    no: list[str] = Field(max_length=4, description="agents on the other")
    msgs: list[str] = Field(default_factory=list, max_length=4, description="message ids, e.g. m41")


class LeadReport(Strict):
    """The desk lead (chief of staff): distils the specialists for the head trader and puts the
    desk's best trade idea in front of it. It does not decide; the head trader does."""
    desk_so_far: str = Field(max_length=800, description="the day on the desk so far (replaces the last)")
    threads: list[ThreadUpdate] = Field(default_factory=list, max_length=6)
    agree: str = Field(max_length=400, description="what the desk agrees on and why it matters for a trade")
    splits: list[Split] = Field(default_factory=list, max_length=3)
    open_asks: list[str] = Field(default_factory=list, max_length=4, description="ids of questions nobody answered")
    idea: TradeTicket | None = Field(default=None, description="the trade the desk's reads point to, built from "
                                                               "their levels; null when they point to no trade")
    idea_why: str | None = Field(default=None, max_length=500, description="why this trade: which reads back it, "
                                                                           "who opposes and on what, what would kill it")
    escalate: str | None = Field(default=None, max_length=200,
                                 description="why the head trader must look now; null if nothing needs it")
    chase: list[Note] = Field(default_factory=list, max_length=2, description="ASKs chasing unanswered questions")


class Action(str, Enum):
    ENTER = "ENTER"
    NO_TRADE = "NO_TRADE"
    EXIT_REQUEST = "EXIT_REQUEST"


class InvalCondition(Strict):
    feature: str = Field(description="numeric feature id")
    op: str = Field(pattern="^[<>]$")
    threshold: str = Field(description="a numeric feature id, or a number copied from the packet")


class TraderDecision(Strict):
    action: Action
    trade: TradeTicket | None = Field(default=None, description="ENTER: the trade you want; Python builds it")
    candidate_id: str | None = Field(default=None, description="EXIT_REQUEST: the open position's id. On ENTER Python "
                                                               "fills in the id of the trade it built")
    size_choice: Size
    thesis: str = Field(max_length=800, description="why, citing analyst views and feature ids; numbers only if copied")
    invalidation: str = Field(max_length=400, description="what observation would make this trade wrong")
    # Carried to later rounds in ME (desk.agents.daycontext); optional.
    working_view: str | None = Field(default=None, max_length=300,
                                     description="your current read of the day, replaces the previous one")
    watch: str | None = Field(default=None, max_length=200, description="what to check next round")
    scenario_id: str | None = Field(default=None, description="PLAN scenario id you are trading under, if any")
    # Mesh desk: the invalidation as up to 3 conditions Python checks every minute (desk.watches).
    inval: list[InvalCondition] = Field(default_factory=list, max_length=3,
                                        description="on ENTER: conditions that, when they hold, put an exit review to you")


ANALYST_SCHEMAS: dict[str, type[AnalystBase]] = {
    "price": PriceView,
    "chain": ChainView,
    "vol": VolEventView,
    "breadth": BreadthView,
    "devil": DevilsAdvocate,
}
