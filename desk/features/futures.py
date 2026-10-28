"""Futures basis and OI build-up classification."""
from __future__ import annotations

from enum import Enum


class Buildup(str, Enum):
    LONG_BUILDUP = "LONG_BUILDUP"          # price up, OI up
    SHORT_BUILDUP = "SHORT_BUILDUP"        # price down, OI up
    SHORT_COVERING = "SHORT_COVERING"      # price up, OI down
    LONG_UNWINDING = "LONG_UNWINDING"      # price down, OI down
    NEUTRAL = "NEUTRAL"


def basis(fut: float, spot: float, days_to_expiry: float) -> dict[str, float]:
    pts = fut - spot
    annualised = (pts / spot) * (365 / days_to_expiry) * 100 if days_to_expiry > 0 else float("nan")
    return {"basis_pts": pts, "basis_pct": pts / spot * 100, "basis_annualised_pct": annualised}


def classify_buildup(price_chg_pct: float, oi_chg_pct: float,
                     price_eps: float = 0.05, oi_eps: float = 0.5) -> Buildup:
    """Thresholds (in %) filter noise; tune in config/backtest."""
    if abs(price_chg_pct) < price_eps or abs(oi_chg_pct) < oi_eps:
        return Buildup.NEUTRAL
    if price_chg_pct > 0:
        return Buildup.LONG_BUILDUP if oi_chg_pct > 0 else Buildup.SHORT_COVERING
    return Buildup.SHORT_BUILDUP if oi_chg_pct > 0 else Buildup.LONG_UNWINDING


def rollover_pct(next_month_oi: float, current_month_oi: float) -> float:
    total = next_month_oi + current_month_oi
    return next_month_oi / total * 100 if total else float("nan")
