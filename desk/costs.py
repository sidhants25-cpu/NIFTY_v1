"""Broker and statutory charges (config/costs.yaml, Dhan schedule).

`order_charges` is the single place charges are computed; strategy evaluation,
risk sizing, paper fills and mark-to-market all go through it.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from desk.config import ROOT


def load_costs(path: str | Path | None = None, segment: str | None = None) -> dict:
    """Charge schedule for one segment, plus slippage settings and the broker name."""
    with open(path or ROOT / "config" / "costs.yaml") as fh:
        raw = yaml.safe_load(fh)
    seg = segment or raw["segment"]
    return {**raw["segments"][seg], "segment": seg, "broker": raw.get("broker"),
            "extra_slippage_ticks": raw["extra_slippage_ticks"], "tick_size": raw["tick_size"]}


def order_charges(turnover: float, buy: bool, c: dict) -> dict[str, float]:
    """Charges for one executed order. turnover = price x quantity (premium for options).

    Contract notes round STT and stamp duty to the rupee per day; this keeps paise,
    which differs by under Rs 1 per charge.
    """
    brokerage = c["brokerage_flat"]
    if c.get("brokerage_pct") is not None:
        brokerage = min(brokerage, turnover * c["brokerage_pct"] / 100)
    exchange = turnover * c["exchange_txn_pct"] / 100
    sebi = turnover * c["sebi_pct"] / 100
    ipft = turnover * c.get("ipft_pct", 0.0) / 100
    gst = (brokerage + exchange + sebi + ipft) * c["gst_pct"] / 100
    stt = turnover * (c["stt_buy_pct"] if buy else c["stt_sell_pct"]) / 100
    stamp = turnover * c["stamp_buy_pct"] / 100 if buy else 0.0
    out = {"brokerage": brokerage, "exchange": exchange, "sebi": sebi, "ipft": ipft, "gst": gst,
           "stt": stt, "stamp": stamp}
    out["total"] = sum(out.values())
    return out


def slippage(qty: int, c: dict) -> float:
    return c["extra_slippage_ticks"] * c["tick_size"] * qty
