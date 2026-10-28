"""FII/DII cash flows and participant-wise F&O open interest.

Source: the JSON API behind https://scanx.trade/insight/fii-dii-data (every tab of the
page). The four F&O tabs are NSE's participant-wise open interest (number of contracts,
long = "bgt", short = "sld"), published each evening; NSE's own CSV is the fallback for
a day scanx has not picked up yet.
"""
from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from typing import Any

import httpx

SCANX_URL = "https://ow-static-scanx.dhan.co/staticscanx/fiidiidata"
NSE_PARTICIPANT_OI = "https://archives.nseindia.com/content/nsccl/fao_participant_oi_{d:%d%m%Y}.csv"

FNO_SEGMENTS = ("futidx", "optidx", "futstk", "optstk")
PARTICIPANTS = {"FII": "FII", "DII": "DII", "Pro": "PRO", "Client": "CLIENT"}
FIELDS = ("tot_contr_bgt", "tot_contr_sld", "ce_contr_bgt", "ce_contr_sld", "pe_contr_bgt", "pe_contr_sld")

# NSE CSV column -> (segment, scanx field)
_NSE_COLUMNS = {
    "Future Index Long": ("futidx", "tot_contr_bgt"), "Future Index Short": ("futidx", "tot_contr_sld"),
    "Future Stock Long": ("futstk", "tot_contr_bgt"), "Future Stock Short": ("futstk", "tot_contr_sld"),
    "Option Index Call Long": ("optidx", "ce_contr_bgt"), "Option Index Put Long": ("optidx", "pe_contr_bgt"),
    "Option Index Call Short": ("optidx", "ce_contr_sld"), "Option Index Put Short": ("optidx", "pe_contr_sld"),
    "Option Stock Call Long": ("optstk", "ce_contr_bgt"), "Option Stock Put Long": ("optstk", "pe_contr_bgt"),
    "Option Stock Call Short": ("optstk", "ce_contr_sld"), "Option Stock Put Short": ("optstk", "pe_contr_sld"),
}


def fetch_scanx(segment: str, start: date, end: date, http: httpx.Client | None = None) -> dict[str, Any]:
    body = {"data": {"startdate": f"{start:%d-%m-%Y}", "enddate": f"{end:%d-%m-%Y}", "defaultpage": "N",
                     "segment": segment, "TimeFrame": "D"}}
    resp = (http or httpx).post(SCANX_URL, json=body, timeout=20)
    resp.raise_for_status()
    out = resp.json()
    if out.get("code") != 0 or "data" not in out:
        raise RuntimeError(f"scanx {segment}: unexpected reply {str(out)[:200]}")
    return out["data"]


def fetch_all(start: date, end: date) -> dict[str, dict]:
    """Raw scanx data for the cash tab ("equity") and the four F&O tabs."""
    with httpx.Client() as http:
        return {seg: fetch_scanx(seg, start, end, http) for seg in ("equity", *FNO_SEGMENTS)}


def parse_nse_participant_oi(text: str, day: date) -> dict[str, dict[str, dict]]:
    """NSE fao_participant_oi CSV -> {segment: {scanx participant: row}} in scanx's shape."""
    lines = text.strip().splitlines()
    reader = csv.DictReader(io.StringIO("\n".join(lines[1:])))  # line 0 is a title
    out: dict[str, dict[str, dict]] = {seg: {} for seg in FNO_SEGMENTS}
    names = {v: k for k, v in PARTICIPANTS.items()} | {"TOTAL": "TOTAL"}
    for row in reader:
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        who = names.get(row.get("Client Type", "").upper())
        if not who:
            continue
        for seg in FNO_SEGMENTS:
            out[seg][who] = {"date": day.isoformat(), **{f: 0 for f in FIELDS}}
        for col, (seg, field) in _NSE_COLUMNS.items():
            out[seg][who][field] = int(float(row[col].replace(",", "")))
        for seg in ("optidx", "optstk"):
            r = out[seg][who]
            r["tot_contr_bgt"] = r["ce_contr_bgt"] + r["pe_contr_bgt"]
            r["tot_contr_sld"] = r["ce_contr_sld"] + r["pe_contr_sld"]
    return out


def fetch_nse_participant_oi(day: date) -> dict[str, dict[str, dict]] | None:
    """None when NSE has not published the file for that day (yet)."""
    try:
        resp = httpx.get(NSE_PARTICIPANT_OI.format(d=day), timeout=20, follow_redirects=True)
    except httpx.HTTPError:
        return None
    if resp.status_code != 200 or "Client Type" not in resp.text:
        return None
    return parse_nse_participant_oi(resp.text, day)


def fill_from_nse(raw: dict[str, dict], sessions: list[date], fetch=fetch_nse_participant_oi) -> list[str]:
    """Add NSE rows for sessions scanx does not have yet. Returns the dates added."""
    have = {r["date"] for r in raw["futidx"].get("FII", [])}
    added = []
    for day in sessions:
        if day.isoformat() in have:
            continue
        rows = fetch(day)
        if not rows:
            continue
        for seg in FNO_SEGMENTS:
            for who, row in rows[seg].items():
                raw[seg].setdefault(who, []).append(row)
        added.append(day.isoformat())
    return added


# --- features (pure) -------------------------------------------------------------

def _by_date(rows: list[dict]) -> dict[str, dict]:
    return {r["date"]: r for r in sorted(rows, key=lambda r: r["date"])}


def _pct(a: float, b: float) -> float | None:
    return a / b * 100 if b else None


def _ratio(a: float, b: float) -> float | None:
    return a / b if b else None


def cash_features(equity: dict, days: int) -> dict[str, Any]:
    """FII and DII cash-market buy/sell/net in Rs crore for the last `days` reported dates."""
    fii, dii = _by_date(equity.get("FII/FPI", [])), _by_date(equity.get("DII", []))
    dates = sorted(set(fii) & set(dii))[-days:]
    per_day = {d: {"FII_BUY": fii[d]["buy"], "FII_SELL": fii[d]["sell"], "FII_NET": fii[d]["net"],
                   "DII_BUY": dii[d]["buy"], "DII_SELL": dii[d]["sell"], "DII_NET": dii[d]["net"],
                   "COMBINED_NET": fii[d]["net"] + dii[d]["net"]} for d in dates}
    out: dict[str, Any] = {
        "UNIT": "RS_CRORE", "AS_OF": dates[-1] if dates else None, "DAYS": per_day,
        "FII_NET_SUM": sum(v["FII_NET"] for v in per_day.values()),
        "DII_NET_SUM": sum(v["DII_NET"] for v in per_day.values()),
        "FII_STREAK": _streak([v["FII_NET"] for v in per_day.values()]),
        "DII_STREAK": _streak([v["DII_NET"] for v in per_day.values()]),
    }
    latest = equity.get("LATEST", {})
    for period in ("WEEKLY", "MONTHLY", "YEARLY"):
        p = latest.get(period, {})
        if p.get("FII/FPI") and p.get("DII"):
            out[f"{period}_TO_DATE"] = {"FROM": p["FII/FPI"][0]["date"], "FII_NET": p["FII/FPI"][0]["net"],
                                        "DII_NET": p["DII"][0]["net"]}
    return out


def _streak(nets: list[float]) -> dict[str, Any]:
    """Consecutive days, counting back from the latest, with the same sign of net flow."""
    if not nets:
        return {"SIDE": None, "DAYS": 0}
    side = "BUYING" if nets[-1] > 0 else "SELLING"
    n = 0
    for v in reversed(nets):
        if (v > 0) != (side == "BUYING"):
            break
        n += 1
    return {"SIDE": side, "DAYS": n}


def _leg(long: float, short: float, prev: tuple[float, float] | None) -> dict[str, Any]:
    d: dict[str, Any] = {"LONG": long, "SHORT": short, "NET": long - short,
                         "LONG_PCT": _pct(long, long + short), "LONG_SHORT_RATIO": _ratio(long, short)}
    if prev:
        d.update({"LONG_CHG": long - prev[0], "SHORT_CHG": short - prev[1],
                  "NET_CHG": (long - short) - (prev[0] - prev[1])})
    return d


def participant_features(raw: dict[str, dict], days: int) -> dict[str, Any]:
    """Participant-wise OI (contracts) per segment, participant and day, with day-on-day changes.

    Futures: LONG/SHORT/NET, long share of the participant's gross position, long/short ratio.
    Options: the same for calls and puts separately (long call = bought calls, etc.).
    """
    out: dict[str, Any] = {"UNIT": "CONTRACTS", "SOURCE": "NSE participant-wise open interest"}
    all_dates: set[str] = set()
    for seg in FNO_SEGMENTS:
        seg_out: dict[str, Any] = {}
        for src, name in PARTICIPANTS.items():
            rows = _by_date(raw.get(seg, {}).get(src, []))
            dates = sorted(rows)
            keep = dates[-days:]
            per_day = {}
            for d in keep:
                i = dates.index(d)
                r, p = rows[d], rows[dates[i - 1]] if i > 0 else None
                if seg.startswith("fut"):
                    per_day[d] = _leg(r["tot_contr_bgt"], r["tot_contr_sld"],
                                      (p["tot_contr_bgt"], p["tot_contr_sld"]) if p else None)
                else:
                    per_day[d] = {
                        "CALL": _leg(r["ce_contr_bgt"], r["ce_contr_sld"],
                                     (p["ce_contr_bgt"], p["ce_contr_sld"]) if p else None),
                        "PUT": _leg(r["pe_contr_bgt"], r["pe_contr_sld"],
                                    (p["pe_contr_bgt"], p["pe_contr_sld"]) if p else None),
                    }
            all_dates.update(keep)
            seg_out[name] = per_day
        out[{"futidx": "INDEX_FUTURES", "optidx": "INDEX_OPTIONS",
             "futstk": "STOCK_FUTURES", "optstk": "STOCK_OPTIONS"}[seg]] = seg_out
    out["AS_OF"] = max(all_dates) if all_dates else None
    return out


def lookback_start(sessions: list[date], pad_days: int = 10) -> date:
    """Start date for the scanx query: a little before the first session, so day-on-day
    changes exist for the first one."""
    return min(sessions) - timedelta(days=pad_days)
