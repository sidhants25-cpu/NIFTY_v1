from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from desk.config import load_settings
from desk.upstox.instruments import master_df

IST = ZoneInfo("Asia/Kolkata")
TODAY = date(2026, 10, 28)


def _ms(d: date) -> int:
    return int(datetime.combine(d, time(15, 30), IST).timestamp() * 1000)


@pytest.fixture(autouse=True)
def no_dotenv(monkeypatch):
    """Tests must not pick up the real .env on the trading machine."""
    import desk.config

    monkeypatch.setattr(desk.config, "load_dotenv", lambda path=None: None)


@pytest.fixture
def cfg():
    return load_settings()


@pytest.fixture
def master(cfg):
    recs = [
        {"segment": "NSE_INDEX", "instrument_type": "INDEX", "instrument_key": "NSE_INDEX|Nifty 50", "trading_symbol": "NIFTY"},
        {"segment": "NSE_INDEX", "instrument_type": "INDEX", "instrument_key": "NSE_INDEX|India VIX", "trading_symbol": "INDIA VIX"},
    ]
    for i, exp in enumerate([date(2026, 10, 27), date(2026, 11, 24), date(2026, 12, 29), date(2027, 1, 26)]):
        recs.append({"segment": "NSE_FO", "instrument_type": "FUT", "underlying_symbol": "NIFTY",
                     "instrument_key": f"NSE_FO|FUT{i}", "trading_symbol": f"NIFTY FUT {exp}",
                     "expiry": _ms(exp), "lot_size": 75})
    for exp in [date(2026, 10, 27), date(2026, 11, 3), date(2026, 11, 10), date(2026, 11, 24)]:
        for k in range(24000, 27050, 50):
            for side in ("CE", "PE"):
                recs.append({"segment": "NSE_FO", "instrument_type": side, "underlying_symbol": "NIFTY",
                             "instrument_key": f"NSE_FO|{exp:%m%d}{k}{side}", "trading_symbol": f"NIFTY {k} {side} {exp}",
                             "expiry": _ms(exp), "strike_price": float(k), "lot_size": 75, "weekly": True})
    for sym in cfg["universe"]["constituents"]:
        recs.append({"segment": "NSE_EQ", "instrument_type": "EQ", "instrument_key": f"NSE_EQ|{sym}", "trading_symbol": sym})
    return master_df(recs)
