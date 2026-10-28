"""The desk's clock: India time, and the HH:MM strings config files and packets use.

The desk works in naive IST datetimes; REST candles carry +05:30 and are converted here."""
from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")


def now_ist() -> datetime:
    """The current time in India, as a naive datetime."""
    return datetime.now(IST).replace(tzinfo=None)


def naive_ist(ts):
    """A timestamp, or a Series of them, as naive IST (aware values are converted, naive kept)."""
    if isinstance(ts, pd.Series):
        ts = pd.to_datetime(ts)
        return ts.dt.tz_convert(IST).dt.tz_localize(None) if ts.dt.tz is not None else ts
    t = pd.Timestamp(ts)
    return t.tz_convert(IST).tz_localize(None) if t.tzinfo else t


def parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def hhmm(t: datetime | time) -> str:
    return t.strftime("%H:%M")
