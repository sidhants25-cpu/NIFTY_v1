"""Rule-based regime classifier. Pure function of a feature snapshot + thresholds.

Each label comes with the evidence (feature id -> value) that produced it, so
analyst agents can cite feature ids instead of restating or computing numbers.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path

import yaml

from desk.config import ROOT


class Trend(str, Enum):
    STRONG_UP = "STRONG_UP"
    UP = "UP"
    RANGE = "RANGE"
    DOWN = "DOWN"
    STRONG_DOWN = "STRONG_DOWN"


class Vol(str, Enum):
    CHEAP = "CHEAP"
    FAIR = "FAIR"
    RICH = "RICH"
    EXPANDING = "EXPANDING"


class Positioning(str, Enum):
    PUT_SUPPORTED = "PUT_SUPPORTED"
    CALL_CAPPED = "CALL_CAPPED"
    PINNED = "PINNED"
    UNANCHORED = "UNANCHORED"


@dataclass
class Snapshot:
    """Feature values the classifier needs. Ids in comments match the playbook."""
    spot: float
    adx: float                    # PX.ADX_15M
    ema_fast: float               # PX.EMA9_5M
    ema_mid: float                # PX.EMA21_5M
    ema_slow: float               # PX.EMA50_5M
    vwap: float                   # PX.VWAP
    or_high: float                # PX.OR_HIGH
    or_low: float                 # PX.OR_LOW
    fut_buildup: str              # PX.FUT_BUILDUP
    pct_advancing: float          # BR.PCT_ADVANCING
    vix_chg_pct: float            # VOL.VIX_CHG_PCT
    iv_pctl: float                # VOL.IV_PCTL_1Y
    vrp: float                    # VOL.VRP (ATM IV - realised vol, vol points)
    max_pain: float               # OC.MAX_PAIN
    pcr_oi: float                 # OC.PCR_OI
    call_walls: list[float]       # OC.CALL_WALLS
    put_walls: list[float]        # OC.PUT_WALLS
    expected_move: float          # OC.EXPECTED_MOVE
    strike_step: float
    event_risk: bool = False      # EV.EVENT_BEFORE_EXPIRY


@dataclass
class Regime:
    trend: Trend
    vol: Vol
    positioning: Positioning
    event_risk: bool
    trend_score: int
    evidence: dict[str, object] = field(default_factory=dict)

    def as_dict(self) -> dict:
        d = asdict(self)
        d.update(trend=self.trend.value, vol=self.vol.value, positioning=self.positioning.value)
        return d


def load_regime_config(path: str | Path | None = None) -> dict:
    with open(path or ROOT / "config" / "regime.yaml") as fh:
        return yaml.safe_load(fh)


def trend_votes(s: Snapshot, cfg: dict) -> dict[str, int]:
    t = cfg["trend"]
    ema = 1 if s.ema_fast > s.ema_mid > s.ema_slow else -1 if s.ema_fast < s.ema_mid < s.ema_slow else 0
    vwap = 1 if s.spot > s.vwap else -1 if s.spot < s.vwap else 0
    orb = 1 if s.spot > s.or_high else -1 if s.spot < s.or_low else 0
    fut = {"LONG_BUILDUP": 1, "SHORT_COVERING": 1, "SHORT_BUILDUP": -1, "LONG_UNWINDING": -1}.get(s.fut_buildup, 0)
    br = 1 if s.pct_advancing >= t["breadth_bull_pct"] else -1 if s.pct_advancing <= t["breadth_bear_pct"] else 0
    # ADX gates strength separately; it has no direction.
    return {"PX.EMA_STACK": ema, "PX.VWAP_SIDE": vwap, "PX.OR_BREAK": orb, "PX.FUT_BUILDUP": fut,
            "BR.PCT_ADVANCING": br}


def classify_trend(s: Snapshot, cfg: dict) -> tuple[Trend, int, dict]:
    t = cfg["trend"]
    votes = trend_votes(s, cfg)
    score = sum(votes.values())
    if abs(score) < t["score_trend_min"] or (s.adx < t["adx_range_max"] and abs(score) < t["score_strong_min"]):
        label = Trend.RANGE
    elif abs(score) >= t["score_strong_min"] and s.adx >= t["adx_strong_min"]:
        label = Trend.STRONG_UP if score > 0 else Trend.STRONG_DOWN
    else:
        label = Trend.UP if score > 0 else Trend.DOWN
    return label, score, votes


def classify_vol(s: Snapshot, cfg: dict) -> Vol:
    v = cfg["volatility"]
    if s.vix_chg_pct >= v["vix_spike_pct"]:
        return Vol.EXPANDING
    if s.iv_pctl <= v["iv_pctl_cheap_max"]:
        return Vol.CHEAP
    if s.iv_pctl >= v["iv_pctl_rich_min"] and s.vrp > 0:
        return Vol.RICH
    return Vol.FAIR


def classify_positioning(s: Snapshot, cfg: dict) -> Positioning:
    p = cfg["positioning"]
    near = p["pin_wall_strikes"] * s.strike_step
    pin_dist_pct = abs(s.spot - s.max_pain) / s.spot * 100
    if (pin_dist_pct <= p["pin_max_pain_dist_pct"]
            and abs(s.call_walls[0] - s.spot) <= near and abs(s.put_walls[0] - s.spot) <= near):
        return Positioning.PINNED
    put_below = [k for k in s.put_walls if s.spot - s.expected_move <= k <= s.spot]
    call_above = [k for k in s.call_walls if s.spot <= k <= s.spot + s.expected_move]
    if s.pcr_oi >= p["pcr_put_supported_min"] and put_below:
        return Positioning.PUT_SUPPORTED
    if s.pcr_oi <= p["pcr_call_capped_max"] and call_above:
        return Positioning.CALL_CAPPED
    return Positioning.UNANCHORED


def classify(s: Snapshot, cfg: dict) -> Regime:
    trend, score, votes = classify_trend(s, cfg)
    return Regime(
        trend=trend,
        vol=classify_vol(s, cfg),
        positioning=classify_positioning(s, cfg),
        event_risk=s.event_risk,
        trend_score=score,
        evidence={"trend_votes": votes, "PX.ADX_15M": s.adx, "VOL.IV_PCTL_1Y": s.iv_pctl,
                  "VOL.VRP": s.vrp, "VOL.VIX_CHG_PCT": s.vix_chg_pct, "OC.PCR_OI": s.pcr_oi,
                  "OC.MAX_PAIN": s.max_pain},
    )


def allowed_strategies(regime: Regime, cfg: dict) -> tuple[list[str], bool]:
    """Strategy ids allowed in this regime, and whether its cell is listed in half_size_cells (none
    since sizing went to 1, 2 or 3 lots by conviction, docs/RISK_DESIGN.md)."""
    allowed = list(cfg["selection"][regime.trend.value][regime.vol.value])
    if regime.event_risk:
        allowed = [x for x in allowed if x not in cfg["short_premium"]]
        if regime.trend == Trend.RANGE and "S5" not in allowed:
            allowed.append("S5")
    half = [regime.trend.value, regime.vol.value] in cfg.get("half_size_cells", [])
    return allowed, half
