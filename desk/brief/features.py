"""Build the morning-brief packet from fetched data. Pure functions; every number the
brief may cite is computed here.

Day series are dicts keyed by ISO date, so the writer can cite any value by its dotted
feature id (e.g. "FUT.DAYS.2026-10-27.OI_CHG_PCT").
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from typing import Any

import numpy as np
import pandas as pd

from desk.brief import flows
from desk.brief.collect import BriefInputs
from desk.features import breadth as br
from desk.features import futures as fu
from desk.features import options as op
from desk.features.baseline import daily_baseline, pctl_rank

CLOSE = time(15, 30)
OPEN = time(9, 15)
SCALE_SESSIONS = 10       # sessions behind LIVE_SCALE
ROLLOVER_AFTER = 2        # sessions after a monthly expiry whose OI change is rollover, not positioning


def _iso(d: date) -> str:
    return d.isoformat()


def _by_date(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    if "date" not in d:
        d["date"] = pd.to_datetime(d["ts"]).dt.date
    return d.set_index("date")


def sessions_of(spot_daily: pd.DataFrame, days: int) -> list[date]:
    return list(_by_date(spot_daily).index[-days:])


def brief_date(now: datetime, last_session: date) -> date:
    """The session the brief is for: today if run before the open on a day that has not
    traded yet, else the next weekday (exchange holidays are not known here)."""
    if now.date() > last_session and now.time() < OPEN and now.weekday() < 5:
        return now.date()
    d = max(now.date(), last_session) + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


# --- spot / VIX ------------------------------------------------------------------

def spot_section(spot_daily: pd.DataFrame, spot_5m: pd.DataFrame, sessions: list[date]) -> dict[str, Any]:
    sd = _by_date(spot_daily)
    dates = list(sd.index)
    days = {}
    for d in sessions:
        r, p = sd.loc[d], sd.iloc[dates.index(d) - 1]
        rng = r["high"] - r["low"]
        days[_iso(d)] = {"OPEN": r["open"], "HIGH": r["high"], "LOW": r["low"], "CLOSE": r["close"],
                         "CHG_PTS": r["close"] - p["close"], "CHG_PCT": (r["close"] / p["close"] - 1) * 100,
                         "GAP_PTS": r["open"] - p["close"], "RANGE_PTS": rng,
                         "CLOSE_LOCATION_PCT": (r["close"] - r["low"]) / rng * 100 if rng else None}
    closes = sd["close"].astype(float)
    last = sd.iloc[-1]
    before = sd.iloc[dates.index(sessions[0]) - 1]
    window = sd.loc[sessions]
    year = sd.iloc[-252:]
    sma20, sma50 = closes.rolling(20).mean().iloc[-1], closes.rolling(50).mean().iloc[-1]
    # The same session numbers the live desk starts from (desk.features.baseline).
    base = daily_baseline(spot_daily)
    cpr = base.cpr
    out = {
        "DAYS": days,
        "LAST": {
            "DATE": _iso(dates[-1]), "CLOSE": last["close"], "HIGH": last["high"], "LOW": last["low"],
            "WINDOW_HIGH": window["high"].max(), "WINDOW_LOW": window["low"].min(),
            "WINDOW_CHG_PTS": last["close"] - before["close"],
            "WINDOW_CHG_PCT": (last["close"] / before["close"] - 1) * 100,
            "SMA20": sma20, "SMA50": sma50,
            "CLOSE_VS_SMA20_PCT": (last["close"] / sma20 - 1) * 100,
            "CLOSE_VS_SMA50_PCT": (last["close"] / sma50 - 1) * 100,
            "HIGH_52W": year["high"].max(), "LOW_52W": year["low"].min(),
            "FROM_52W_HIGH_PCT": (last["close"] / year["high"].max() - 1) * 100,
            "RV_10D": base.rv10 * 100,
            "RV_20D": base.rv20 * 100,
        },
        "NEXT_SESSION_CPR": {"PIVOT": cpr["pivot"], "BC": cpr["bc"], "TC": cpr["tc"],
                             "WIDTH_PCT": cpr["width_pct"]},
    }
    out["LAST_SESSION_INTRADAY"] = intraday_shape(spot_5m, dates[-1])
    return out


def intraday_shape(spot_5m: pd.DataFrame, day: date) -> dict[str, Any] | None:
    """How the last session traded: first hour, last hour, and when the high and low printed."""
    if spot_5m is None or spot_5m.empty:
        return None
    ts = pd.to_datetime(spot_5m["ts"])
    s = spot_5m[ts.dt.date == day].copy()
    if s.empty:
        return None
    s["t"] = pd.to_datetime(s["ts"]).dt.time
    first = s[s["t"] < time(10, 15)]
    last = s[s["t"] >= time(14, 30)]
    open_ = float(s["open"].iloc[0])
    return {
        "FIRST_HOUR_CHG_PTS": float(first["close"].iloc[-1]) - open_ if not first.empty else None,
        "LAST_HOUR_CHG_PTS": float(s["close"].iloc[-1] - last["open"].iloc[0]) if not last.empty else None,
        "HIGH_TIME": s.loc[s["high"].idxmax(), "t"].strftime("%H:%M"),
        "LOW_TIME": s.loc[s["low"].idxmin(), "t"].strftime("%H:%M"),
    }


def vix_section(vix_daily: pd.DataFrame, spot_close: float, sessions: list[date]) -> dict[str, Any]:
    vd = _by_date(vix_daily)
    dates = list(vd.index)
    days = {}
    for d in sessions:
        if d not in vd.index:
            continue
        r, p = vd.loc[d], vd.iloc[dates.index(d) - 1]
        days[_iso(d)] = {"CLOSE": r["close"], "HIGH": r["high"], "LOW": r["low"],
                         "CHG_PCT": (r["close"] / p["close"] - 1) * 100}
    closes = vd["close"].astype(float)
    now = float(closes.iloc[-1])
    year = closes.iloc[-252:]
    return {
        "DAYS": days,
        "LAST": {"DATE": _iso(dates[-1]), "CLOSE": now, "PCTL_1Y": pctl_rank(year, now),
                 "AVG_20D": closes.iloc[-20:].mean(), "HIGH_1Y": year.max(), "LOW_1Y": year.min(),
                 # one standard deviation for a single session implied by VIX (annualised over 252 days)
                 "IMPLIED_1D_MOVE_PTS": spot_close * now / 100 / math.sqrt(252),
                 "IMPLIED_1D_MOVE_PCT": now / math.sqrt(252)},
    }


# --- futures ---------------------------------------------------------------------

def futures_section(x: BriefInputs, sessions: list[date]) -> dict[str, Any]:
    spot = _by_date(x.spot_daily)["close"]
    frames = {sym: _by_date(df) for sym, df in x.futures.items()}
    last_day = spot.index[-1]
    live = sorted((s for s in frames if x.fut_expiries[s] >= last_day), key=lambda s: x.fut_expiries[s])
    out: dict[str, Any] = {}
    for i, sym in enumerate(live):
        fd = frames[sym]
        dates = list(fd.index)
        days = {}
        for d in sessions:
            if d not in fd.index or dates.index(d) == 0:
                continue
            r, p = fd.loc[d], fd.iloc[dates.index(d) - 1]
            price_chg = (r["close"] / p["close"] - 1) * 100
            oi_chg = (r["oi"] / p["oi"] - 1) * 100 if p["oi"] else 0.0
            days[_iso(d)] = {
                "CLOSE": r["close"], "CHG_PCT": price_chg,
                "OI_CONTRACTS": r["oi"] / x.lot_size, "OI_CHG_CONTRACTS": (r["oi"] - p["oi"]) / x.lot_size,
                "OI_CHG_PCT": oi_chg, "VOLUME_CONTRACTS": r["volume"] / x.lot_size,
                "BASIS_PTS": r["close"] - spot.get(d, np.nan),
                # Before the previous monthly expiry this contract was the next month and its OI
                # grew from rollover, so its own build-up label is not meaningful then.
                "FRONT_MONTH": front_month(frames, x.fut_expiries, d) == sym,
            }
        last = fd.iloc[-1]
        exp = x.fut_expiries[sym]
        b = fu.basis(float(last["close"]), float(spot.iloc[-1]), max((exp - fd.index[-1]).days, 1))
        out["NEAR" if i == 0 else "NEXT" if i == 1 else f"FAR_{i}"] = {
            "CONTRACT": sym, "EXPIRY": _iso(exp), "DAYS_TO_EXPIRY": (exp - fd.index[-1]).days, "DAYS": days,
            "BASIS_PTS": b["basis_pts"], "BASIS_ANNUALISED_PCT": b["basis_annualised_pct"],
        }
    out["ALL_MONTHS"] = all_months(frames, x.fut_expiries, sessions, x.lot_size)
    return out


def front_month(frames: dict[str, pd.DataFrame], expiries: dict[str, date], d: date) -> str | None:
    live = [s for s, fd in frames.items() if d in fd.index and expiries[s] >= d]
    return min(live, key=lambda s: expiries[s]) if live else None


def all_months(frames: dict[str, pd.DataFrame], expiries: dict[str, date], sessions: list[date],
               lot_size: int) -> dict[str, Any]:
    """Front-month price change against the total OI of every Nifty future, so build-up reads
    correctly across a rollover. OI change compares the same contracts on both days, so the
    contract that expired the day before does not show up as unwinding."""
    out = {}
    for d in sessions:
        front = front_month(frames, expiries, d)
        if front is None:
            continue
        fd = frames[front]
        i = list(fd.index).index(d)
        if i == 0:
            continue
        price_chg = (fd.iloc[i]["close"] / fd.iloc[i - 1]["close"] - 1) * 100
        live = [s for s, f in frames.items() if d in f.index]
        prev_day = fd.index[i - 1]
        total = sum(frames[s].at[d, "oi"] for s in live)
        prev = sum(frames[s].at[prev_day, "oi"] for s in live if prev_day in frames[s].index)
        oi_chg = (total / prev - 1) * 100 if prev else 0.0
        out[_iso(d)] = {"FRONT_CONTRACT": front, "FRONT_CHG_PCT": price_chg,
                        "TOTAL_OI_CONTRACTS": total / lot_size, "TOTAL_OI_CHG_CONTRACTS": (total - prev) / lot_size,
                        "TOTAL_OI_CHG_PCT": oi_chg, "BUILDUP": fu.classify_buildup(price_chg, oi_chg).value,
                        "IS_MONTHLY_EXPIRY": expiries[front] == d}
    return out


def _scale(values: dict[str, float], excluded: list[str]) -> dict[str, Any] | None:
    if not values:
        return None
    a = sorted(abs(v) for v in values.values())
    return {"DAY_SO_FAR": True, "SESSIONS": len(a), "MEDIAN_ABS": float(np.median(a)), "MAX_ABS": a[-1],
            "BY_DAY": values, **({"EXCLUDED_ROLLOVER": excluded} if excluded else {})}


def live_scale(x: BriefInputs, sessions: list[date]) -> dict[str, Any]:
    """How large the live packet's day-cumulative features get by the close, over recent sessions.
    Intraday each starts near zero and grows: run5 (29 Oct) watched PX.FUT_OI_CHG_PCT > 3.07, the
    previous day's full-day change inflated by the monthly rollover, while the live value ran
    -1.53 to -0.84. OI uses every Nifty future's total (rollover-neutral) and leaves out each
    monthly expiry day and the ROLLOVER_AFTER sessions after it."""
    months = all_months({s: _by_date(df) for s, df in x.futures.items()}, x.fut_expiries, sessions, x.lot_size)
    rolled, excluded, oi, px = 0, [], {}, {}
    for d, r in months.items():
        if r["IS_MONTHLY_EXPIRY"]:
            rolled = ROLLOVER_AFTER + 1
        if rolled:
            excluded.append(d)
            rolled -= 1
        else:
            oi[d] = r["TOTAL_OI_CHG_PCT"]
        px[d] = r["FRONT_CHG_PCT"]
    vd = _by_date(x.vix_daily)["close"].astype(float)
    vix = {_iso(d): (vd.iloc[i] / vd.iloc[i - 1] - 1) * 100
           for i, d in enumerate(vd.index) if i and d in set(sessions)}
    out = {"PX.FUT_OI_CHG_PCT": _scale(oi, excluded), "PX.FUT_PRICE_CHG_PCT": _scale(px, []),
           "VOL.VIX_CHG_PCT": _scale(vix, [])}
    return {k: v for k, v in out.items() if v}


# --- options ---------------------------------------------------------------------

def options_snapshot(x: BriefInputs, regime_cfg: dict) -> dict[str, Any]:
    """Chain analytics as of the last close (OI change is the last session's)."""
    spot = float(x.spot_daily["close"].iloc[-1])
    last_day = _by_date(x.spot_daily).index[-1]
    rate = regime_cfg["pricing"]["risk_free_rate"]
    t = op.year_fraction(datetime.combine(last_day, CLOSE), datetime.combine(x.expiry, CLOSE))
    cs = op.chain_summary(x.chain.assign(oi=x.chain["oi"].fillna(0), prev_oi=x.chain["prev_oi"].fillna(0)),
                          spot, t, rate, regime_cfg["positioning"]["wall_window_em_mult"])
    ch, pcr, em, window = cs["chain"], cs["pcr"], cs["em"], cs["wall_window"]
    walls = {"call_walls": cs["call_walls"], "put_walls": cs["put_walls"]}
    oi = ch.pivot_table(index="strike", columns="side", values="oi", aggfunc="sum").fillna(0) / x.lot_size
    chg = (ch.assign(c=ch["oi"] - ch["prev_oi"])
           .pivot_table(index="strike", columns="side", values="c", aggfunc="sum").fillna(0) / x.lot_size)
    inside = chg[(chg.index >= spot - window) & (chg.index <= spot + window)]

    def wall(side: str, ks: list[float], name: str) -> dict:
        return {f"{name}_{i + 1}": {"STRIKE": k, "OI_CONTRACTS": oi.at[k, side], "OI_CHG_CONTRACTS": chg.at[k, side]}
                for i, k in enumerate(ks)}

    def added(side: str) -> list[dict]:
        s = inside[side].sort_values(ascending=False).head(3)
        return [{"STRIKE": k, "OI_CHG_CONTRACTS": v} for k, v in s.items()]

    return {
        "EXPIRY": _iso(x.expiry), "AS_OF_CLOSE": _iso(last_day),
        "CALENDAR_DAYS_TO_EXPIRY": (x.expiry - last_day).days,
        "TOTAL_CE_OI_CONTRACTS": oi["CE"].sum(), "TOTAL_PE_OI_CONTRACTS": oi["PE"].sum(),
        "PCR_OI": pcr["pcr_oi"], "PCR_OI_CHANGE": pcr["pcr_oi_change"],
        "MAX_PAIN": cs["max_pain"], "ATM_STRIKE": em["atm_strike"],
        "ATM_IV": cs["atm_iv"], "ATM_STRADDLE": em["expected_move"],
        "EXPECTED_UPPER": em["upper"], "EXPECTED_LOWER": em["lower"], "EXPECTED_MOVE_PCT": em["expected_move_pct"],
        "SKEW_25D": cs["skew"], "FORWARD": cs["forward"], "IV_SOURCE": "LOCAL_BLACK76",
        "CALL_WALLS": wall("CE", walls["call_walls"], "CALL_WALL"),
        "PUT_WALLS": wall("PE", walls["put_walls"], "PUT_WALL"),
        "BIGGEST_CALL_OI_ADDS": added("CE"), "BIGGEST_PUT_OI_ADDS": added("PE"),
    }


def options_history(x: BriefInputs, sessions: list[date], regime_cfg: dict) -> dict[str, Any]:
    """Per-session OI and ATM IV for the strikes near the current ATM, nearest expiry."""
    od = x.option_daily
    if od is None or od.empty:
        return {}
    od = od.assign(date=pd.to_datetime(od["ts"]).dt.date)
    spot = _by_date(x.spot_daily)["close"]
    rate = regime_cfg["pricing"]["risk_free_rate"]
    all_dates = sorted(od["date"].unique())
    out: dict[str, Any] = {"EXPIRY": _iso(x.expiry),
                           "STRIKES_FROM": od["strike"].min(), "STRIKES_TO": od["strike"].max(), "DAYS": {}}
    for d in sessions:
        cur = od[od["date"] == d]
        if cur.empty or d not in spot.index:
            continue
        oi = cur.pivot_table(index="strike", columns="side", values="oi", aggfunc="sum").fillna(0) / x.lot_size
        px = cur.pivot_table(index="strike", columns="side", values="close", aggfunc="first")
        if not {"CE", "PE"} <= set(oi.columns):
            continue
        row: dict[str, Any] = {"CE_OI_CONTRACTS": oi["CE"].sum(), "PE_OI_CONTRACTS": oi["PE"].sum(),
                               "PCR_OI_NEAR": oi["PE"].sum() / oi["CE"].sum() if oi["CE"].sum() else None,
                               "TOP_CALL_OI_STRIKE": oi["CE"].idxmax(), "TOP_PUT_OI_STRIKE": oi["PE"].idxmax()}
        i = all_dates.index(d)
        if i > 0:
            prev = od[od["date"] == all_dates[i - 1]]
            poi = prev.pivot_table(index="strike", columns="side", values="oi", aggfunc="sum").fillna(0) / x.lot_size
            common = oi.index.intersection(poi.index)
            if {"CE", "PE"} <= set(poi.columns):
                row["CE_OI_CHG_CONTRACTS"] = (oi.loc[common, "CE"] - poi.loc[common, "CE"]).sum()
                row["PE_OI_CHG_CONTRACTS"] = (oi.loc[common, "PE"] - poi.loc[common, "PE"]).sum()
        s = float(spot[d])
        priced = px.dropna()
        if not priced.empty:
            k = float(min(priced.index, key=lambda v: abs(v - s)))
            c, p = float(priced.at[k, "CE"]), float(priced.at[k, "PE"])
            t = op.year_fraction(datetime.combine(d, CLOSE), datetime.combine(x.expiry, CLOSE))
            fwd = k + (c - p) * math.exp(rate * t)
            ivs = [v for v in (op.implied_vol(c, fwd, k, t, rate, "CE"), op.implied_vol(p, fwd, k, t, rate, "PE")) if v]
            row.update({"ATM_STRIKE": k, "ATM_STRADDLE": c + p,
                        "ATM_IV": float(np.mean(ivs)) * 100 if ivs else None})
        out["DAYS"][_iso(d)] = row
    return out


# --- constituents ----------------------------------------------------------------

def stocks_section(x: BriefInputs, sessions: list[date]) -> dict[str, Any]:
    closes = pd.DataFrame({s: _by_date(df)["close"] for s, df in x.stocks_daily.items()}).sort_index()
    spot = _by_date(x.spot_daily)["close"]
    shares = pd.Series(x.shares)
    syms = [s for s in closes.columns if s in shares.index]
    closes = closes[syms]
    dates = list(spot.index)
    days, contrib_sum = {}, pd.Series(0.0, index=syms)
    for d in sessions:
        p = dates[dates.index(d) - 1]
        if d not in closes.index or p not in closes.index:
            continue
        frame = pd.DataFrame({"symbol": syms, "ltp": closes.loc[d].values, "prev_close": closes.loc[p].values})
        frame = frame.dropna()
        caps = shares[frame["symbol"]].values * frame["prev_close"].values
        frame["weight"] = frame["previous_weight"] = caps / caps.sum() * 100
        frame["vwap"] = frame["ltp"]
        b = br.breadth(frame, float(spot[p]))
        c = br.contributions(frame, float(spot[p])).set_index("symbol")
        contrib_sum = contrib_sum.add(c["contribution_pts"], fill_value=0)
        top = c.sort_values("contribution_pts", ascending=False)
        days[_iso(d)] = {
            "ADVANCES": b["advances"], "DECLINES": b["declines"],
            "PCT_ADVANCING_WEIGHTED": b["pct_advancing"], "CONTRIBUTION_SUM_PTS": b["weighted_contribution_pts"],
            "INDEX_CHG_PTS": float(spot[d] - spot[p]),
            "TOP_GAINERS": _rows(top.head(3)), "TOP_DRAGS": _rows(top.tail(3).iloc[::-1]),
        }
    last, before = sessions[-1], dates[dates.index(sessions[0]) - 1]
    window_chg = (closes.loc[last] / closes.loc[before] - 1) * 100
    caps_now = shares[syms] * closes.loc[last]
    weights = caps_now / caps_now.sum() * 100
    ranked = contrib_sum.sort_values(ascending=False)

    def window_rows(idx) -> dict:
        return {s: {"CHG_PCT": window_chg[s], "CONTRIBUTION_PTS": contrib_sum[s]} for s in idx}

    heavy = weights.sort_values(ascending=False).head(10)
    last_chg = (closes.loc[last] / closes.loc[dates[dates.index(last) - 1]] - 1) * 100
    return {
        "WEIGHTS_SOURCE": "FREE_FLOAT_PREV_CLOSE", "DAYS": days,
        "WINDOW": {"FROM_CLOSE_OF": _iso(before), "TO": _iso(last),
                   "LEADERS": window_rows(ranked.head(5).index), "LAGGARDS": window_rows(ranked.tail(5).index[::-1])},
        "HEAVYWEIGHTS": {s: {"WEIGHT_PCT": heavy[s], "LAST_CHG_PCT": last_chg[s], "WINDOW_CHG_PCT": window_chg[s]}
                         for s in heavy.index},
    }


def _rows(df: pd.DataFrame) -> dict:
    return {s: {"CHG_PCT": r.chg_pct, "CONTRIBUTION_PTS": r.contribution_pts} for s, r in df.iterrows()}


# --- packet ----------------------------------------------------------------------

def calendar_section(x: BriefInputs, for_day: date) -> dict[str, Any]:
    near_fut = min(e for e in x.fut_expiries.values() if e >= for_day)
    upcoming = [e for e in x.events if for_day <= date.fromisoformat(str(e["date"])) <= for_day + timedelta(days=7)]
    return {"BRIEF_FOR": _iso(for_day), "WEEKDAY": for_day.strftime("%A").upper(),
            "WEEKLY_EXPIRY": _iso(x.expiry), "IS_WEEKLY_EXPIRY_DAY": x.expiry == for_day,
            "SESSIONS_TO_WEEKLY_EXPIRY": int(np.busday_count(for_day, x.expiry)),
            "MONTHLY_FUT_EXPIRY": _iso(near_fut),
            "EXPIRIES_IN_WINDOW": {_iso(d): k for d, k in sorted(x.recent_expiries.items())
                                   if d >= for_day - timedelta(days=7)},
            "EVENTS_NEXT_7_DAYS": [{"DATE": str(e["date"]), "TIME": e.get("time"), "NAME": e["name"]} for e in upcoming],
            "HOLIDAYS_KNOWN": False}


def build_packet(x: BriefInputs, regime_cfg: dict, days: int = 4) -> dict[str, Any]:
    sessions = sessions_of(x.spot_daily, days)
    gaps = list(x.gaps)
    spot_close = float(x.spot_daily["close"].iloc[-1])
    for_day = brief_date(x.now, sessions[-1])
    packet: dict[str, Any] = {
        "META": {"GENERATED_AT": x.now.strftime("%Y-%m-%d %H:%M"), "SESSIONS": [_iso(d) for d in sessions],
                 "LAST_SESSION": _iso(sessions[-1]), "LOT_SIZE": x.lot_size},
        "CALENDAR": calendar_section(x, for_day),
        "SPOT": spot_section(x.spot_daily, x.spot_5m, sessions),
        "VIX": vix_section(x.vix_daily, spot_close, sessions),
        "FUT": futures_section(x, sessions),
    }
    try:
        packet["LIVE_SCALE"] = live_scale(x, sessions_of(x.spot_daily, SCALE_SESSIONS))
    except Exception as exc:
        gaps.append(f"LIVE_SCALE could not be computed: {exc}")
    for name, fn in (("OPTIONS_SNAPSHOT", lambda: options_snapshot(x, regime_cfg)),
                     ("OPTIONS_HISTORY", lambda: options_history(x, sessions, regime_cfg)),
                     ("STOCKS", lambda: stocks_section(x, sessions))):
        try:
            packet[name] = fn()
        except Exception as exc:
            gaps.append(f"{name} could not be computed: {exc}")
    if x.flows_raw:
        packet["FLOWS_CASH"] = flows.cash_features(x.flows_raw["equity"], days + 1)
        packet["FLOWS_FNO"] = flows.participant_features(x.flows_raw, days)
        fno_asof = packet["FLOWS_FNO"]["AS_OF"]
        if fno_asof and fno_asof < _iso(sessions[-1]):
            gaps.append(f"Participant-wise F&O OI is published in the evening; latest available is {fno_asof}, "
                        f"one session behind {_iso(sessions[-1])}.")
    # The desk's DESK_LOG of its last sessions; filled by the caller from the trader state.
    packet["DESK_HISTORY"] = None
    packet["DATA_GAPS"] = gaps
    return clean(packet)


def clean(x: Any, nd: int = 2) -> Any:
    """Plain JSON types, NaN -> None, floats rounded once so the writer sees fixed values."""
    if isinstance(x, dict):
        return {str(k): clean(v, nd) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v, nd) for v in x]
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, (np.integer, int)):
        return int(x)
    if isinstance(x, (np.floating, float)):
        v = float(x)
        if not math.isfinite(v):
            return None
        return int(v) if v.is_integer() else round(v, nd)
    return x
