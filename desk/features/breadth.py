"""Breadth across Nifty constituents.

`stocks` DataFrame columns: symbol, ltp, prev_close, vwap, weight (index weight in %).
"""
from __future__ import annotations

import pandas as pd
import numpy as np


def _chg_pct(stocks: pd.DataFrame) -> pd.Series:
    return (stocks["ltp"] / stocks["prev_close"] - 1) * 100


def _contribution_pts(stocks: pd.DataFrame, chg_pct: pd.Series, index_prev_close: float) -> pd.Series:
    """Estimated index points per stock. Previous-close weights match changes measured from previous close."""
    return stocks.get("previous_weight", stocks["weight"]) / 100 * chg_pct / 100 * index_prev_close


def breadth(stocks: pd.DataFrame, index_prev_close: float) -> dict[str, float]:
    weights = pd.to_numeric(stocks['weight'], errors='coerce')
    if stocks.empty or not np.isfinite(weights).all() or (weights < 0).any() or weights.sum() <= 0:
        raise ValueError('Breadth requires valid non-negative constituent weights with a positive total')
    weights = weights / weights.sum()
    chg_pct = _chg_pct(stocks)
    contrib = _contribution_pts(stocks, chg_pct, index_prev_close)
    adv = int((chg_pct > 0).sum())
    dec = int((chg_pct < 0).sum())
    return {
        "advances": adv,
        "declines": dec,
        "pct_advancing": float(weights[chg_pct > 0].sum() * 100),
        "pct_above_vwap": float(weights[stocks["ltp"] > stocks["vwap"]].sum() * 100),
        "weighted_contribution_pts": float(contrib.sum()),
    }


def contributions(stocks: pd.DataFrame, index_prev_close: float) -> pd.DataFrame:
    chg_pct = _chg_pct(stocks)
    out = stocks[["symbol"]].copy()
    out["chg_pct"] = chg_pct
    out["contribution_pts"] = _contribution_pts(stocks, chg_pct, index_prev_close)
    return out.sort_values("contribution_pts", key=abs, ascending=False).reset_index(drop=True)


def group_breadth(stocks: pd.DataFrame, index_prev_close: float, members: set[str]) -> dict[str, float] | None:
    """Breadth inside one group (e.g. banks): its share of live weight, weighted % advancing
    within the group, and its estimated index-point contribution. None if no member is quoted."""
    g = stocks[stocks["symbol"].isin(members)]
    if g.empty:
        return None
    b = breadth(g, index_prev_close)
    return {"WEIGHT_PCT": float(g["weight"].sum() / stocks["weight"].sum() * 100),
            "PCT_ADVANCING": b["pct_advancing"], "CONTRIBUTION_PTS": b["weighted_contribution_pts"]}
