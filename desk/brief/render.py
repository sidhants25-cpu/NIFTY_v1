"""Markdown rendering of the brief. The appendix tables are printed straight from the packet."""
from __future__ import annotations

from typing import Any

from desk.agents.validator import flatten
from desk.brief.writer import MorningBrief


def _f(v: Any, nd: int = 2) -> str:
    if v is None:
        return "–"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (int, float)):
        return f"{v:,.{nd}f}" if isinstance(v, float) else f"{v:,}"
    return str(v)


def _table(header: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(_f(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def render(packet: dict, brief: MorningBrief | None, error: str | None = None) -> str:
    cal, meta = packet["CALENDAR"], packet["META"]
    lines = [f"# Nifty morning brief for {cal['WEEKDAY'].title()} {cal['BRIEF_FOR']}",
             f"_Data through the {meta['LAST_SESSION']} close; generated {meta['GENERATED_AT']} IST._", ""]
    if brief:
        keys = flatten(packet)
        lines += [f"## {brief.headline}", "",
                  f"**Lean:** {brief.lean.value} · **Conviction:** {brief.conviction.value}", "",
                  brief.summary, "",
                  "## Price and volatility", "", brief.price_and_volatility, "",
                  "## Futures and options", "", brief.futures_and_options, "",
                  "## FII / DII flows and positioning", "", brief.institutional_flows, "",
                  "## Breadth and leaders", "", brief.breadth_and_leaders, "",
                  "## Levels", "",
                  _table(["Level", "Value", "Type", "Why"],
                         [[lv.ref, keys.get(lv.ref), lv.kind, lv.why] for lv in brief.levels]), "",
                  "## Scenarios", ""]
        for s in brief.scenarios:
            lines += [f"**{s.name}**", "", f"- Trigger: {s.trigger}", f"- For the desk: {s.implication}", ""]
        lines += ["## Risks", "", brief.risks, "", "## Data caveats", "", brief.data_caveats, ""]
    else:
        lines += ["> The written brief could not be produced"
                  + (f": {error}" if error else "") + ". The data tables below are complete.", ""]
    lines += ["---", "", "## Data appendix (computed by Python)", ""] + appendix(packet)
    return "\n".join(lines) + "\n"


def appendix(p: dict) -> list[str]:
    out: list[str] = []
    sp, vx = p["SPOT"]["DAYS"], p["VIX"]["DAYS"]
    out += ["### Nifty spot and India VIX", "",
            _table(["Date", "Open", "High", "Low", "Close", "Chg", "Chg %", "Range", "VIX", "VIX chg %"],
                   [[d, r["OPEN"], r["HIGH"], r["LOW"], r["CLOSE"], r["CHG_PTS"], r["CHG_PCT"], r["RANGE_PTS"],
                     vx.get(d, {}).get("CLOSE"), vx.get(d, {}).get("CHG_PCT")] for d, r in sp.items()]), ""]
    last, cpr = p["SPOT"]["LAST"], p["SPOT"]["NEXT_SESSION_CPR"]
    out += [f"SMA20 {_f(last['SMA20'])} · SMA50 {_f(last['SMA50'])} · 52w high {_f(last['HIGH_52W'])} · "
            f"RV10 {_f(last['RV_10D'])}% · RV20 {_f(last['RV_20D'])}% · VIX 1y percentile "
            f"{_f(p['VIX']['LAST']['PCTL_1Y'])} · CPR {_f(cpr['BC'])} / {_f(cpr['PIVOT'])} / {_f(cpr['TC'])}", ""]

    allm, near = p["FUT"].get("ALL_MONTHS") or {}, p["FUT"].get("NEAR")
    if allm:
        out += ["### Nifty futures (front month price, all-month OI)", "",
                _table(["Date", "Front", "Chg %", "Total OI (contracts)", "OI chg %", "Build-up", "Expiry day"],
                       [[d, r["FRONT_CONTRACT"], r["FRONT_CHG_PCT"], r["TOTAL_OI_CONTRACTS"], r["TOTAL_OI_CHG_PCT"],
                         r["BUILDUP"], r["IS_MONTHLY_EXPIRY"]] for d, r in allm.items()]), ""]
    if near:
        out += [f"{near['CONTRACT']}: basis {_f(near['BASIS_PTS'])} pts "
                f"({_f(near['BASIS_ANNUALISED_PCT'])}% annualised), {near['DAYS_TO_EXPIRY']} days to expiry.", ""]

    snap = p.get("OPTIONS_SNAPSHOT")
    if snap:
        walls = [[n, w["STRIKE"], w["OI_CONTRACTS"], w["OI_CHG_CONTRACTS"]]
                 for n, w in {**snap["CALL_WALLS"], **snap["PUT_WALLS"]}.items()]
        out += [f"### Options, weekly expiry {snap['EXPIRY']}", "",
                f"PCR {_f(snap['PCR_OI'])} (change-in-OI PCR {_f(snap['PCR_OI_CHANGE'])}) · max pain "
                f"{_f(snap['MAX_PAIN'])} · ATM {_f(snap['ATM_STRIKE'])} IV {_f(snap['ATM_IV'])}% · straddle "
                f"{_f(snap['ATM_STRADDLE'])} ({_f(snap['EXPECTED_LOWER'])} to {_f(snap['EXPECTED_UPPER'])}) · "
                f"25d skew {_f(snap['SKEW_25D'])}", "",
                _table(["Wall", "Strike", "OI (contracts)", "OI chg"], walls), ""]
    hist = (p.get("OPTIONS_HISTORY") or {}).get("DAYS")
    if hist:
        out += [_table(["Date", "PCR (near ATM)", "CE OI chg", "PE OI chg", "Top call OI", "Top put OI",
                        "ATM", "Straddle", "ATM IV %"],
                       [[d, r.get("PCR_OI_NEAR"), r.get("CE_OI_CHG_CONTRACTS"), r.get("PE_OI_CHG_CONTRACTS"),
                         r.get("TOP_CALL_OI_STRIKE"), r.get("TOP_PUT_OI_STRIKE"), r.get("ATM_STRIKE"),
                         r.get("ATM_STRADDLE"), r.get("ATM_IV")] for d, r in hist.items()]), ""]

    cash = p.get("FLOWS_CASH")
    if cash:
        out += ["### FII / DII cash (Rs crore)", "",
                _table(["Date", "FII buy", "FII sell", "FII net", "DII buy", "DII sell", "DII net"],
                       [[d, r["FII_BUY"], r["FII_SELL"], r["FII_NET"], r["DII_BUY"], r["DII_SELL"], r["DII_NET"]]
                        for d, r in cash["DAYS"].items()]), ""]
    fno = p.get("FLOWS_FNO")
    if fno:
        out += ["### Participant-wise open interest (contracts)", ""]
        for seg, title in (("INDEX_FUTURES", "Index futures"), ("STOCK_FUTURES", "Stock futures")):
            rows = [[who, d, r["LONG"], r["SHORT"], r["NET"], r.get("NET_CHG"), r["LONG_PCT"]]
                    for who, days in fno[seg].items() for d, r in list(days.items())[-2:]]
            out += [f"**{title}**", "", _table(["Who", "Date", "Long", "Short", "Net", "Net chg", "Long %"], rows), ""]
        for seg, title in (("INDEX_OPTIONS", "Index options"), ("STOCK_OPTIONS", "Stock options")):
            rows = [[who, d, r["CALL"]["NET"], r["CALL"].get("NET_CHG"), r["PUT"]["NET"], r["PUT"].get("NET_CHG")]
                    for who, days in fno[seg].items() for d, r in list(days.items())[-2:]]
            out += [f"**{title}** (net = long − short)", "",
                    _table(["Who", "Date", "Net calls", "Net calls chg", "Net puts", "Net puts chg"], rows), ""]

    st = p.get("STOCKS")
    if st:
        w = st["WINDOW"]
        rows = [[s, "leader", r["CHG_PCT"], r["CONTRIBUTION_PTS"]] for s, r in w["LEADERS"].items()]
        rows += [[s, "laggard", r["CHG_PCT"], r["CONTRIBUTION_PTS"]] for s, r in w["LAGGARDS"].items()]
        out += [f"### Constituents since the {w['FROM_CLOSE_OF']} close", "",
                _table(["Stock", "", "Chg %", "Index pts"], rows), ""]
    if p.get("DATA_GAPS"):
        out += ["### Data gaps", ""] + [f"- {g}" for g in p["DATA_GAPS"]] + [""]
    return out
