"""Option pricing (Black-76 on futures), implied vol, and option-chain analytics.

Chain DataFrames use the shape of `UpstoxClient.option_chain`:
strike, side (CE/PE), ltp, bid, ask, oi, prev_oi, iv, delta, ...

IV and greeks are always computed here from the latest option prices
(`with_local_greeks`); Upstox's own iv/greeks are kept only as *_vendor columns
for comparison.
"""
from __future__ import annotations

import math
from datetime import datetime

import numpy as np
import pandas as pd

SQRT2 = math.sqrt(2.0)


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT2))


def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def black76(fwd: float, strike: float, t: float, vol: float, r: float, side: str) -> float:
    """Price of a European option on a forward. t in years, vol/r as decimals."""
    if t <= 0 or vol <= 0:
        intrinsic = max(fwd - strike, 0.0) if side == "CE" else max(strike - fwd, 0.0)
        return math.exp(-r * max(t, 0)) * intrinsic
    sd = vol * math.sqrt(t)
    d1 = (math.log(fwd / strike) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    df = math.exp(-r * t)
    if side == "CE":
        return df * (fwd * _ncdf(d1) - strike * _ncdf(d2))
    return df * (strike * _ncdf(-d2) - fwd * _ncdf(-d1))


def greeks(fwd: float, strike: float, t: float, vol: float, r: float, side: str) -> dict[str, float]:
    """Delta (vs forward), gamma, vega per 1 vol point, theta per calendar day."""
    sd = vol * math.sqrt(t)
    d1 = (math.log(fwd / strike) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    df = math.exp(-r * t)
    delta = df * _ncdf(d1) if side == "CE" else -df * _ncdf(-d1)
    gamma = df * _npdf(d1) / (fwd * sd)
    vega = df * fwd * _npdf(d1) * math.sqrt(t) / 100
    price = black76(fwd, strike, t, vol, r, side)
    theta_yr = -df * fwd * _npdf(d1) * vol / (2 * math.sqrt(t)) + r * price
    return {"delta": delta, "gamma": gamma, "vega": vega, "theta": theta_yr / 365}


def implied_vol(price: float, fwd: float, strike: float, t: float, r: float, side: str,
                lo: float = 1e-4, hi: float = 5.0, tol: float = 1e-6) -> float | None:
    """Bisection IV. None if the price is outside no-arbitrage bounds."""
    if t <= 0 or price <= 0:
        return None
    if not (black76(fwd, strike, t, lo, r, side) <= price <= black76(fwd, strike, t, hi, r, side)):
        return None
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if black76(fwd, strike, t, mid, r, side) > price:
            hi = mid
        else:
            lo = mid
        if hi - lo < tol:
            break
    return 0.5 * (lo + hi)


def year_fraction(now: datetime, expiry: datetime) -> float:
    return max((expiry - now).total_seconds(), 0.0) / (365.0 * 24 * 3600)


# --- local IV and greeks --------------------------------------------------------

VENDOR_COLS = ("iv", "delta", "gamma", "theta", "vega")


def option_price(bid: float | None, ask: float | None, ltp: float | None) -> float | None:
    """Price to solve IV from: bid/ask mid when both sides quote, else last traded price."""
    bid, ask, ltp = (float(v) if v is not None and v == v else 0.0 for v in (bid, ask, ltp))
    if bid > 0 and ask >= bid:
        return 0.5 * (bid + ask)
    return ltp if ltp > 0 else None


def parity_forward(chain: pd.DataFrame, spot: float, t: float, r: float, n: int = 5) -> float:
    """Forward implied by put-call parity, F = K + (C - P) e^(rT), median over the n strikes
    nearest spot. Falls back to spot e^(rT) if no strike has both sides priced."""
    px = chain.assign(px=[option_price(b, a, l) for b, a, l in zip(chain["bid"], chain["ask"], chain["ltp"])])
    piv = px.pivot_table(index="strike", columns="side", values="px", aggfunc="first").dropna()
    if piv.empty or not {"CE", "PE"} <= set(piv.columns):
        return spot * math.exp(r * t)
    near = piv.loc[sorted(piv.index, key=lambda k: abs(k - spot))[:n]]
    fwds = near.index.to_numpy(dtype=float) + (near["CE"] - near["PE"]).to_numpy() * math.exp(r * t)
    return float(np.median(fwds))


def with_local_greeks(chain: pd.DataFrame, spot: float, t: float, r: float) -> tuple[pd.DataFrame, float]:
    """Copy of the chain with iv (percent), delta, gamma, theta, vega solved locally (Black-76
    on the parity forward), plus the vendor's values as iv_vendor, delta_vendor, ...
    Rows whose price cannot be solved get NaN and drop out of delta-based selection."""
    out = chain.copy()
    for c in VENDOR_COLS:
        out[f"{c}_vendor"] = out[c] if c in out else np.nan
    fwd = parity_forward(out, spot, t, r)
    rows = []
    for k, side, b, a, l in zip(out["strike"], out["side"], out["bid"], out["ask"], out["ltp"]):
        price = option_price(b, a, l)
        vol = implied_vol(price, fwd, float(k), t, r, side) if price else None
        if vol is None:
            rows.append((np.nan,) * 5)
            continue
        g = greeks(fwd, float(k), t, vol, r, side)
        rows.append((vol * 100, g["delta"], g["gamma"], g["theta"], g["vega"]))
    out[list(VENDOR_COLS)] = pd.DataFrame(rows, index=out.index, columns=list(VENDOR_COLS))
    return out, fwd


def local_delta(price: float | None, fwd: float, strike: float, t: float, r: float, side: str) -> float | None:
    vol = implied_vol(price, fwd, strike, t, r, side) if price else None
    return None if vol is None else greeks(fwd, strike, t, vol, r, side)["delta"]


# --- chain analytics ----------------------------------------------------------

def _pivot(chain: pd.DataFrame, col: str) -> pd.DataFrame:
    return chain.pivot_table(index="strike", columns="side", values=col, aggfunc="sum").fillna(0.0)


def pcr(chain: pd.DataFrame) -> dict[str, float]:
    oi = _pivot(chain, "oi")
    chg = _pivot(chain.assign(oi_chg=chain["oi"] - chain["prev_oi"]), "oi_chg")
    ce_chg, pe_chg = chg["CE"].sum(), chg["PE"].sum()
    return {
        "pcr_oi": float(oi["PE"].sum() / oi["CE"].sum()),
        "pcr_oi_change": float(pe_chg / ce_chg) if ce_chg > 0 else float("nan"),
    }


def max_pain(chain: pd.DataFrame) -> float:
    """Expiry price that minimises total intrinsic value paid to option holders."""
    oi = _pivot(chain, "oi")
    strikes = oi.index.to_numpy(dtype=float)
    ce, pe = oi["CE"].to_numpy(), oi["PE"].to_numpy()
    pain = [np.sum(ce * np.maximum(s - strikes, 0)) + np.sum(pe * np.maximum(strikes - s, 0)) for s in strikes]
    return float(strikes[int(np.argmin(pain))])


def oi_walls(chain: pd.DataFrame, top: int = 3, spot: float | None = None,
             window: float | None = None) -> dict[str, list[float]]:
    """Strikes with the largest call OI (resistance) and put OI (support).

    With spot and window, only strikes within spot +/- window are ranked, so a deep
    far-OTM strike with stale OI cannot become the wall.
    """
    oi = _pivot(chain, "oi")
    if spot is not None and window is not None:
        oi = oi[(oi.index >= spot - window) & (oi.index <= spot + window)]
    return {
        "call_walls": [float(k) for k in oi["CE"].nlargest(top).index],
        "put_walls": [float(k) for k in oi["PE"].nlargest(top).index],
    }


def nearest(strikes, x: float) -> float:
    """The strike closest to x."""
    strikes = np.asarray(strikes, dtype=float)
    return float(strikes[np.argmin(np.abs(strikes - x))])


def strike_step(strikes) -> float:
    """The usual gap between listed strikes (the most common difference)."""
    return float(pd.Series(np.sort(pd.unique(np.asarray(strikes, dtype=float)))).diff().dropna().mode().iloc[0])


def atm_strike(chain: pd.DataFrame, spot: float) -> float:
    return nearest(chain["strike"].unique(), spot)


def straddle_expected_move(chain: pd.DataFrame, spot: float) -> dict[str, float]:
    """ATM straddle mid price is the market's expected move to expiry."""
    k = atm_strike(chain, spot)
    atm = chain[chain["strike"] == k].set_index("side")
    mid = ((atm["bid"] + atm["ask"]) / 2).where((atm["bid"] > 0) & (atm["ask"] > 0), atm["ltp"])
    move = float(mid["CE"] + mid["PE"])
    return {"atm_strike": k, "expected_move": move, "upper": spot + move, "lower": spot - move,
            "expected_move_pct": move / spot * 100}


def strike_by_delta(chain: pd.DataFrame, side: str, target_abs_delta: float) -> float:
    legs = chain[(chain["side"] == side) & chain["delta"].notna()]
    i = (legs["delta"].abs() - target_abs_delta).abs().idxmin()
    return float(legs.loc[i, "strike"])


def skew_25d(chain: pd.DataFrame) -> float:
    """25-delta put IV minus 25-delta call IV, in IV units of the chain."""
    put_k = strike_by_delta(chain, "PE", 0.25)
    call_k = strike_by_delta(chain, "CE", 0.25)
    iv = chain.set_index(["strike", "side"])["iv"]
    return float(iv[(put_k, "PE")] - iv[(call_k, "CE")])


def chain_summary(chain: pd.DataFrame, spot: float, t: float, r: float, wall_mult: float,
                  top: int = 3) -> dict:
    """The chain block the morning brief and the live desk both read, computed one way:
    local IV and greeks on the parity forward, PCR, max pain, the straddle's expected move,
    OI walls ranked only within `wall_mult` x the expected move of spot, ATM IV (local, and
    the vendor's for comparison) and the 25-delta skew (None when it cannot be solved)."""
    ch, fwd = with_local_greeks(chain, spot, t, r)
    em = straddle_expected_move(ch, spot)
    window = wall_mult * em["expected_move"]
    walls = oi_walls(ch, top=top, spot=spot, window=window)
    atm = ch[ch["strike"] == em["atm_strike"]]
    try:
        skew = skew_25d(ch)
    except (KeyError, ValueError, IndexError):
        skew = None
    return {
        "chain": ch, "forward": fwd, "pcr": pcr(ch), "max_pain": max_pain(ch), "em": em,
        "wall_window": window, "call_walls": walls["call_walls"], "put_walls": walls["put_walls"],
        "atm_iv": float(atm["iv"].mean()),
        "atm_iv_vendor": float(atm["iv_vendor"].mean()) if atm["iv_vendor"].notna().any() else None,
        "skew": skew,
    }
