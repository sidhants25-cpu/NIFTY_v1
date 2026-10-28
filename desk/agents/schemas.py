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


class AnalystBase(_Strict):
    conviction: Conviction
    evidence: list[str] = Field(description="feature ids from the packet that support the view", min_length=1)
    rationale: str = Field(max_length=600, description="Plain words. Any number must be copied from the packet.")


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


class DevilsAdvocate(AnalystBase):
    target_candidate_id: str = Field(description="the candidate being argued against")
    strongest_objection_ref: str = Field(description="feature id or candidate field that most undermines it")


class Action(str, Enum):
    ENTER = "ENTER"
    NO_TRADE = "NO_TRADE"
    EXIT_REQUEST = "EXIT_REQUEST"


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


ANALYST_SCHEMAS: dict[str, type[AnalystBase]] = {
    "price": PriceView,
    "chain": ChainView,
    "vol": VolView,
    "breadth": BreadthView,
    "event": EventView,
    "devil": DevilsAdvocate,
}
