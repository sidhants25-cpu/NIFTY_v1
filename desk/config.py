"""Settings loader. Secrets come from the environment, everything else from YAML."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: str | Path | None = None) -> None:
    """Read KEY=VALUE lines from .env into os.environ (existing variables win)."""
    path = Path(path) if path else ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def load_settings(path: str | Path | None = None) -> dict[str, Any]:
    load_dotenv()
    path = Path(path) if path else ROOT / "config" / "settings.yaml"
    if not path.exists():
        path = ROOT / "config" / "settings.example.yaml"
    with open(path) as fh:
        settings = yaml.safe_load(fh)
    settings["universe"]["constituents"] = list(load_free_float_shares())
    if settings.get("mode") == "live" and os.environ.get("LIVE_TRADING_APPROVED") != "yes":
        raise RuntimeError("mode=live requires LIVE_TRADING_APPROVED=yes in the environment")
    return settings


def load_free_float_shares(path: str | Path | None = None) -> dict[str, float]:
    """Read the supplied constituent shares, mapping S&P symbols to Upstox symbols."""
    from openpyxl import load_workbook

    workbook = load_workbook(path or ROOT / "NIFTY_FF.xlsx", read_only=True, data_only=True)
    try:
        sheet = workbook["Sheet1"]
        rows = sheet.iter_rows(min_row=4, values_only=True)
        shares = {}
        for _, ticker, _, count in rows:
            if ticker is None:
                continue
            symbol = ticker.removeprefix("NSEI:")
            symbol = {"BAJAJ.AUTO": "BAJAJ-AUTO"}.get(symbol, symbol)
            if symbol in shares or not isinstance(count, (int, float)) or count <= 0:
                raise ValueError(f"Invalid or duplicate free-float shares for {symbol}")
            shares[symbol] = float(count)
        if len(shares) != 50:
            raise ValueError(f"Expected 50 free-float constituents, found {len(shares)}")
        return shares
    finally:
        workbook.close()


def load_events(day: date | None = None) -> list[dict]:
    """Scheduled events (config/events.yaml), all of them or only those on `day`."""
    with open(ROOT / "config" / "events.yaml") as fh:
        events = (yaml.safe_load(fh) or {}).get("events") or []
    return events if day is None else [e for e in events if str(e["date"]) == day.isoformat()]


def load_groups() -> dict[str, list[str]]:
    """Constituent groups for BR.<GROUP> vs BR.REST (config/sectors.yaml)."""
    path = ROOT / "config" / "sectors.yaml"
    if not path.exists():
        return {}
    with open(path) as fh:
        return {k.upper(): list(v) for k, v in (yaml.safe_load(fh) or {}).items()}


def access_token() -> str:
    load_dotenv()
    token = os.environ.get("UPSTOX_ACCESS_TOKEN")
    if not token:
        raise RuntimeError("Set UPSTOX_ACCESS_TOKEN (daily token from the Upstox login flow)")
    return token
