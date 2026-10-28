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


class _Strict(BaseModel):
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
# Who can be addressed on the board.
AGENTS = ("price", "chain", "vol", "breadth", "event", "devil", "lead", "opus")


class Note(_Strict):
    """A message an analyst posts to the board. Python adds id, time and snapshot."""
    k: Kind
    to: str | None = Field(default=None, description="agent addressed (price, chain, vol, breadth, event, devil, lead, opus), or null for the whole desk")
    re: str | None = Field(default=None, description="id of the board message this replies to, e.g. 'm38'")
    refs: list[str] = Field(default_factory=list, max_length=6, description="feature ids the point rests on")
    say: str = Field(max_length=400, description="the point and its reason; numbers only if copied from the packet")


class Hypothesis(_Strict):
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


class WatchProposal(_Strict):
    """A tripwire for Python to check every minute (desk.watches). No numbers: the threshold is
    another feature, read live (e.g. PX.SPOT < PX.VWAP, or OC.PCR_OI crosses ...)."""
    feature: str = Field(description="numeric feature id to watch")
    op: WatchOp
    threshold_ref: str = Field(description="numeric feature id to compare with (for moves_by: the size of the move)")
    on_fire: OnFire = OnFire.OWNER
    ask: str | None = Field(default=None, description="agent to ask when on_fire is ASK")
    note: str = Field(default="", max_length=120, description="why this matters")


class AnalystBase(_Strict):
    conviction: Conviction
    evidence: list[str] = Field(description="feature ids from the packet that support the view", min_length=1)
    rationale: str = Field(max_length=600, description="Plain words. Any number must be copied from the packet.")
    # Optional: kept in the agent's notebook (DESK.NOTEBOOK) and on the desk board.
    hypotheses: list[Hypothesis] | None = Field(default=None, max_length=3,
                                                description="replaces your notebook hypotheses; omit to keep them")
    post: list[Note] = Field(default_factory=list, max_length=2,
                             description="messages to other agents: ASK, ANSWER, SUPPORT, CHALLENGE, OBS")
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


class VolView(AnalystBase):
    vol_view: VolStance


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


class EventView(AnalystBase):
    event_flags: list[str] = Field(description="event ids from the packet's EV.* features")
    recommend_size: Size


class VolEventView(AnalystBase):
    """The mesh desk's merged vol-and-event seat."""
    vol_view: VolStance
    event_flags: list[str] = Field(description="event ids from the packet's EV.* features")
    recommend_size: Size


class DevilsAdvocate(AnalystBase):
    target_candidate_id: str = Field(description="the candidate being argued against")
    strongest_objection_ref: str = Field(description="feature id or candidate field that most undermines it")


class ThreadStatus(str, Enum):
    OPEN = "OPEN"
    SETTLED = "SETTLED"
    UNRESOLVED = "UNRESOLVED"
    ESCALATED = "ESCALATED"


class ThreadUpdate(_Strict):
    thread: str = Field(description="thread id (the id of its first message)")
    status: ThreadStatus
    state: str = Field(max_length=160, description="one line: where the thread stands; both positions if unresolved")


class LeadReport(_Strict):
    """The desk lead (chief of staff). It summarises and chases; it does not trade or judge the plan."""
    desk_so_far: str = Field(max_length=600, description="one paragraph: the day on the desk so far (replaces the last)")
    threads: list[ThreadUpdate] = Field(default_factory=list, max_length=6)
    brief: str = Field(max_length=800, description="for the head trader: what the desk agrees on, open splits with "
                                                   "both sides and message ids, unanswered questions, stale views")
    escalate: str | None = Field(default=None, max_length=200,
                                 description="why the head trader must look now; null if nothing needs it")
    chase: list[Note] = Field(default_factory=list, max_length=2, description="ASKs chasing unanswered questions")


class Action(str, Enum):
    ENTER = "ENTER"
    NO_TRADE = "NO_TRADE"
    EXIT_REQUEST = "EXIT_REQUEST"


class InvalCondition(_Strict):
    feature: str = Field(description="numeric feature id")
    op: str = Field(pattern="^[<>]$")
    threshold: str = Field(description="a numeric feature id, or a number copied from the packet")


class TraderDecision(_Strict):
    action: Action
    candidate_id: str | None = Field(description="exact id from the candidate table (ENTER) or open position (EXIT_REQUEST)")
    size_choice: Size
    thesis: str = Field(max_length=800, description="why, citing analyst views and feature ids; numbers only if copied")
    invalidation: str = Field(max_length=400, description="what observation would make this trade wrong")
    # Carried to later rounds in TRADER_STATE (desk.agents.daycontext); optional.
    working_view: str | None = Field(default=None, max_length=300,
                                     description="your current read of the day, replaces the previous one")
    watch: str | None = Field(default=None, max_length=200, description="what to check next round")
    scenario_id: str | None = Field(default=None, description="DAY_PLAN scenario id you are trading under, if any")
    # Mesh desk: the invalidation as up to 3 conditions Python checks every minute (desk.watches).
    inval: list[InvalCondition] = Field(default_factory=list, max_length=3,
                                        description="on ENTER: conditions that, when they hold, put an exit review to you")


ANALYST_SCHEMAS: dict[str, type[AnalystBase]] = {
    "price": PriceView,
    "chain": ChainView,
    "vol": VolView,
    "breadth": BreadthView,
    "event": EventView,
    "devil": DevilsAdvocate,
}
# The mesh desk merges event into vol (config/events.yaml is usually empty).
MESH_SCHEMAS: dict[str, type[AnalystBase]] = {**{k: v for k, v in ANALYST_SCHEMAS.items() if k != "event"},
                                              "vol": VolEventView}
