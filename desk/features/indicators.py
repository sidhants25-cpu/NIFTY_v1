"""Price/volume indicators on OHLCV DataFrames (columns: ts, open, high, low, close, volume)."""
from __future__ import annotations

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()


def session_vwap(df: pd.DataFrame) -> pd.Series:
    """VWAP resetting each calendar day. Index candles carry no volume, so use
    futures candles (or equal weights) for the index."""
    typical = (df["high"] + df["low"] + df["close"]) / 3
    vol = df["volume"].where(df["volume"] > 0, 1.0)
    day = pd.to_datetime(df["ts"]).dt.date
    return (typical * vol).groupby(day).cumsum() / vol.groupby(day).cumsum()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return true_range(df).ewm(alpha=1 / n, adjust=False).mean()


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = atr(df, n)
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / tr
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / n, adjust=False).mean() / tr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def bollinger_width(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.Series:
    mid = close.rolling(n).mean()
    sd = close.rolling(n).std(ddof=0)
    return (2 * k * sd) / mid


def percentile_rank(s: pd.Series, lookback: int) -> pd.Series:
    """Percent of the last `lookback` values at or below the current value (0-100)."""
    return s.rolling(lookback, min_periods=lookback).apply(lambda w: (w <= w[-1]).mean() * 100, raw=True)


def realized_vol_cc(close: pd.Series, n: int = 20, periods_per_year: int = TRADING_DAYS) -> pd.Series:
    """Annualised close-to-close volatility, as a decimal."""
    r = np.log(close / close.shift())
    return r.rolling(n).std() * np.sqrt(periods_per_year)


def realized_vol_parkinson(df: pd.DataFrame, n: int = 20, periods_per_year: int = TRADING_DAYS) -> pd.Series:
    hl = np.log(df["high"] / df["low"]) ** 2
    return np.sqrt(hl.rolling(n).mean() / (4 * np.log(2)) * periods_per_year)


def opening_range(df: pd.DataFrame, minutes: int = 15) -> tuple[float, float]:
    """High/low of the first `minutes` of the latest session in df."""
    ts = pd.to_datetime(df["ts"])
    today = df[ts.dt.date == ts.iloc[-1].date()]
    start = pd.to_datetime(today["ts"]).iloc[0]
    window = today[pd.to_datetime(today["ts"]) < start + pd.Timedelta(minutes=minutes)]
    return float(window["high"].max()), float(window["low"].min())


def cpr(prev_high: float, prev_low: float, prev_close: float) -> dict[str, float]:
    pivot = (prev_high + prev_low + prev_close) / 3
    bc = (prev_high + prev_low) / 2
    tc = 2 * pivot - bc
    lo, hi = sorted((bc, tc))
    return {"pivot": pivot, "bc": lo, "tc": hi, "width_pct": (hi - lo) / pivot * 100}
