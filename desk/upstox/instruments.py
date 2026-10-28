"""Upstox instrument master: download, cache daily, and resolve the desk's universe."""
from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
NSE_MASTER_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"


def download_master(cache_dir: str | Path, today: date | None = None) -> pd.DataFrame:
    """Fetch NSE.json.gz once per day and cache it under cache_dir."""
    today = today or datetime.now(IST).date()
    cache = Path(cache_dir) / f"instruments_NSE_{today:%Y%m%d}.json.gz"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        resp = httpx.get(NSE_MASTER_URL, timeout=60, follow_redirects=True)
        resp.raise_for_status()
        cache.write_bytes(resp.content)
    with gzip.open(cache, "rt") as fh:
        return master_df(json.load(fh))


def master_df(records: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(records)
    if "expiry" in df:
        # Upstox ships expiry as epoch milliseconds; keep the IST calendar date.
        ms = pd.to_numeric(df["expiry"], errors="coerce")
        df["expiry_date"] = pd.to_datetime(ms, unit="ms", utc=True).dt.tz_convert(IST).dt.date
    return df


@dataclass
class Universe:
    index_key: str
    vix_key: str
    futures: pd.DataFrame                 # instrument_key, trading_symbol, expiry_date, lot_size
    options: pd.DataFrame                 # every option in the selected expiries
    constituents: pd.DataFrame            # instrument_key, trading_symbol
    option_expiries: list[date] = field(default_factory=list)

    @property
    def lot_size(self) -> int:
        return int(self.futures["lot_size"].iloc[0])

    @property
    def strike_step(self) -> float:
        strikes = sorted(self.options["strike_price"].unique())
        return float(pd.Series(strikes).diff().dropna().mode().iloc[0])

    def atm_strike(self, spot: float) -> float:
        strikes = self.options["strike_price"].unique()
        return float(min(strikes, key=lambda k: abs(k - spot)))

    def strikes_near(self, spot: float, each_side: int) -> pd.DataFrame:
        """Options within +/- each_side strikes of ATM, all selected expiries."""
        strikes = sorted(self.options["strike_price"].unique())
        atm = self.atm_strike(spot)
        i = strikes.index(atm)
        window = strikes[max(0, i - each_side): i + each_side + 1]
        return self.options[self.options["strike_price"].isin(window)]


def resolve_universe(master: pd.DataFrame, cfg: dict, today: date | None = None) -> Universe:
    today = today or datetime.now(IST).date()
    ucfg = cfg["universe"]
    sym = ucfg["underlying_symbol"]

    fo = master[(master["segment"] == "NSE_FO") & (master["underlying_symbol"] == sym)]
    fo = fo[fo["expiry_date"] >= today]

    futures = (
        fo[fo["instrument_type"] == "FUT"]
        .sort_values("expiry_date")
        .head(ucfg["futures_expiries"])
        [["instrument_key", "trading_symbol", "expiry_date", "lot_size"]]
        .reset_index(drop=True)
    )
    if futures.empty:
        raise LookupError(f"No live {sym} futures in instrument master")

    opts = fo[fo["instrument_type"].isin(["CE", "PE"])]
    expiries = sorted(opts["expiry_date"].unique())[: ucfg["option_expiries"]]
    options = (
        opts[opts["expiry_date"].isin(expiries)]
        [["instrument_key", "trading_symbol", "expiry_date", "strike_price", "instrument_type", "lot_size", "weekly"]]
        .reset_index(drop=True)
    )

    eq = master[(master["segment"] == "NSE_EQ") & (master["instrument_type"] == "EQ")]
    constituents = eq[eq["trading_symbol"].isin(ucfg["constituents"])][["instrument_key", "trading_symbol"]]
    missing = set(ucfg["constituents"]) - set(constituents["trading_symbol"])
    if missing:
        raise LookupError(f"Constituents not found in instrument master: {sorted(missing)}")

    return Universe(
        index_key=ucfg["index_key"],
        vix_key=ucfg["vix_key"],
        futures=futures,
        options=options,
        constituents=constituents.reset_index(drop=True),
        option_expiries=list(expiries),
    )
