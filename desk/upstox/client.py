"""Thin REST client for the Upstox endpoints the desk needs.

Returns pandas DataFrames / plain dicts. No analytics here.
"""
from __future__ import annotations

import time
from datetime import date
from typing import Any
from urllib.parse import quote

import httpx
import pandas as pd

BASE = "https://api.upstox.com"
CANDLE_COLUMNS = ["ts", "open", "high", "low", "close", "volume", "oi"]


class UpstoxError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status

    @property
    def auth(self) -> bool:
        """The token is missing, expired or not allowed: retrying cannot fix it."""
        return self.status in (401, 403)


class UpstoxClient:
    def __init__(self, token: str, timeout: float = 10.0, max_retries: int = 3):
        self._http = httpx.Client(
            base_url=BASE,
            timeout=timeout,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        self._max_retries = max_retries

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        for attempt in range(self._max_retries + 1):
            resp = self._http.get(path, params=params)
            # 429 = rate limited; back off and retry
            if resp.status_code == 429 and attempt < self._max_retries:
                time.sleep(2 ** attempt)
                continue
            break
        body = resp.json() if resp.content else {}
        if resp.status_code != 200 or body.get("status") != "success":
            raise UpstoxError(f"GET {path} -> {resp.status_code}: {body.get('errors') or body}", resp.status_code)
        return body["data"]

    # --- market data feed ---------------------------------------------------

    def feed_authorize_url(self) -> str:
        """One-time wss:// URL for the v3 market data feed."""
        data = self._get("/v3/feed/market-data-feed/authorize")
        return data["authorized_redirect_uri"]

    # --- candles ------------------------------------------------------------

    def historical_candles(
        self,
        instrument_key: str,
        unit: str,
        interval: int,
        to_date: date,
        from_date: date | None = None,
    ) -> pd.DataFrame:
        """v3 historical candles. unit: minutes|hours|days|weeks|months.

        Upstox caps the span per request (1 month for 1-15 minute candles,
        1 quarter above that); use `historical_range` for longer spans.
        """
        path = f"/v3/historical-candle/{quote(instrument_key, safe='')}/{unit}/{interval}/{to_date:%Y-%m-%d}"
        if from_date:
            path += f"/{from_date:%Y-%m-%d}"
        return _candles_df(self._get(path)["candles"])

    def historical_range(
        self, instrument_key: str, unit: str, interval: int, start: date, end: date
    ) -> pd.DataFrame:
        """Pages through `historical_candles` in month-sized chunks."""
        frames = []
        for chunk_start, chunk_end in _month_chunks(start, end):
            frames.append(self.historical_candles(instrument_key, unit, interval, chunk_end, chunk_start))
        if not frames:
            return _candles_df([])
        df = pd.concat(frames, ignore_index=True)
        return df.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)

    def intraday_candles(self, instrument_key: str, unit: str, interval: int) -> pd.DataFrame:
        """Today's candles so far (v3)."""
        path = f"/v3/historical-candle/intraday/{quote(instrument_key, safe='')}/{unit}/{interval}"
        return _candles_df(self._get(path)["candles"])

    # --- quotes ---------------------------------------------------------------

    def ltp(self, instrument_keys: list[str]) -> dict[str, float]:
        """Last traded price per instrument key (v3 market quote, up to 500 keys)."""
        data = self._get("/v3/market-quote/ltp", {"instrument_key": ",".join(instrument_keys)})
        # Response is keyed "NSE_INDEX:Nifty 50"; instrument_token carries the real key.
        return {q["instrument_token"]: float(q["last_price"]) for q in data.values()}

    def quotes(self, instrument_keys: list[str]) -> dict[str, dict[str, float | None]]:
        """Best bid/ask, LTP and OI per instrument key (v2 full market quote, up to 500 keys).
        The desk's fallback for open positions' legs when the websocket feed is down."""
        data = self._get("/v2/market-quote/quotes", {"instrument_key": ",".join(instrument_keys)})
        out = {}
        for q in data.values():
            depth = q.get("depth") or {}
            bid = next((d.get("price") for d in depth.get("buy") or [] if d.get("price")), None)
            ask = next((d.get("price") for d in depth.get("sell") or [] if d.get("price")), None)
            out[q["instrument_token"]] = {"bid": bid, "ask": ask, "ltp": q.get("last_price"), "oi": q.get("oi")}
        return out

    # --- options --------------------------------------------------------------

    def option_chain(self, underlying_key: str, expiry: str) -> pd.DataFrame:
        """Full option chain snapshot, one row per (strike, side).

        expiry: YYYY-MM-DD, taken from the instrument master. Upstox also accepts
        keywords (current_week, next_week, ...), but they lag the rollover: the day
        after an expiry "current_week" still points at the expired week and comes
        back as an empty chain, so the desk refuses them.
        """
        date.fromisoformat(expiry)  # raises ValueError on keywords like "current_week"
        rows = self._get("/v2/option/chain", {"instrument_key": underlying_key, "expiry_date": expiry})
        return option_chain_df(rows)


def option_chain_df(rows: list[dict[str, Any]]) -> pd.DataFrame:
    out = []
    for row in rows:
        for side, key in (("CE", "call_options"), ("PE", "put_options")):
            leg = row.get(key) or {}
            md = leg.get("market_data") or {}
            gk = leg.get("option_greeks") or {}
            out.append(
                {
                    "expiry": row.get("expiry"),
                    "strike": row.get("strike_price"),
                    "side": side,
                    "instrument_key": leg.get("instrument_key"),
                    "spot": row.get("underlying_spot_price"),
                    "pcr": row.get("pcr"),
                    "ltp": md.get("ltp"),
                    "close": md.get("close_price"),
                    "volume": md.get("volume"),
                    "oi": md.get("oi"),
                    "prev_oi": md.get("prev_oi"),
                    "bid": md.get("bid_price"),
                    "bid_qty": md.get("bid_qty"),
                    "ask": md.get("ask_price"),
                    "ask_qty": md.get("ask_qty"),
                    "iv": gk.get("iv"),
                    "delta": gk.get("delta"),
                    "gamma": gk.get("gamma"),
                    "theta": gk.get("theta"),
                    "vega": gk.get("vega"),
                    "pop": gk.get("pop"),
                }
            )
    return pd.DataFrame(out)


def _candles_df(candles: list[list[Any]]) -> pd.DataFrame:
    df = pd.DataFrame(candles, columns=CANDLE_COLUMNS[: len(candles[0])] if candles else CANDLE_COLUMNS)
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"])
        num = df.columns.drop("ts")
        df[num] = df[num].astype(float)
        df = df.sort_values("ts").reset_index(drop=True)
    return df


def _month_chunks(start: date, end: date):
    cur = start
    while cur <= end:
        nxt = (pd.Timestamp(cur) + pd.DateOffset(months=1) - pd.Timedelta(days=1)).date()
        yield cur, min(nxt, end)
        cur = (pd.Timestamp(nxt) + pd.Timedelta(days=1)).date()
