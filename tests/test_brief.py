from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from desk.agents.validator import AgentOutputError
from desk.brief import flows
from desk.brief.collect import BriefInputs
from desk.brief.features import all_months, brief_date, build_packet
from desk.brief.writer import resolve, validate_plan, write_plan
from desk.regime import load_regime_config

NSE_CSV = """"Participant wise Open Interest (no. of contracts) in Equity Derivatives as on Oct 27, 2026",,,,,,,,,,,,,,
Client Type,Future Index Long,Future Index Short,Future Stock Long,Future Stock Short       ,Option Index Call Long,Option Index Put Long,Option Index Call Short,Option Index Put Short,Option Stock Call Long,Option Stock Put Long,Option Stock Call Short,Option Stock Put Short,Total Long Contracts      ,Total Short Contracts
Client,251789,57363,3213163,178757,1958249,1625054,1773516,2253953,906169,513554,589888,660117,8467978,5513594
DII,47790,8410,269470,4589766,2738,102061,0,0,290,41606,140160,12483,463955,4750819
FII,33588,254645,3494763,2630311,400767,864775,693842,296849,79146,117498,108749,59357,0,0
Pro,25297,38046,738987,317549,699038,614866,593433,655955,547750,612243,694558,552944,0,0
TOTAL,358464,358464,7716383,7716383,3060791,3206757,3060791,3206757,1533355,1284901,1533355,1284901,0,0
"""


def _fno_row(day, bgt, sld, ce=(0, 0), pe=(0, 0)):
    return {"date": day, "tot_contr_bgt": bgt, "tot_contr_sld": sld, "ce_contr_bgt": ce[0], "ce_contr_sld": ce[1],
            "pe_contr_bgt": pe[0], "pe_contr_sld": pe[1]}


def _raw():
    fut = {w: [_fno_row("2026-10-26", 46522, 323627), _fno_row("2026-10-27", 33588, 254645)]
           for w in ("FII", "DII", "Pro", "Client")}
    opt = {w: [_fno_row("2026-10-26", 0, 0, (100, 300), (500, 200)), _fno_row("2026-10-27", 0, 0, (150, 300), (400, 200))]
           for w in ("FII", "DII", "Pro", "Client")}
    eq = {"FII/FPI": [{"date": "2026-10-27", "buy": 24517.65, "sell": 20277.26, "net": 4240.39},
                      {"date": "2026-10-28", "buy": 16834.53, "sell": 15962.7, "net": 871.83},
                      {"date": "2026-10-26", "buy": 9324.9, "sell": 10787.39, "net": -1462.49}],
          "DII": [{"date": "2026-10-27", "buy": 1, "sell": 2, "net": -1},
                  {"date": "2026-10-28", "buy": 3, "sell": 1, "net": 2},
                  {"date": "2026-10-26", "buy": 3, "sell": 1, "net": 2}],
          "LATEST": {"MONTHLY": {"FII/FPI": [{"date": "2026-10-01", "net": -48688.48}],
                                 "DII": [{"date": "2026-10-01", "net": 60469.86}]}}}
    return {"equity": eq, "futidx": fut, "futstk": fut, "optidx": opt, "optstk": opt}


def test_participant_features_long_short_and_changes():
    out = flows.participant_features(_raw(), days=1)
    fii = out["INDEX_FUTURES"]["FII"]["2026-10-27"]
    assert fii["NET"] == 33588 - 254645
    assert fii["NET_CHG"] == (33588 - 254645) - (46522 - 323627)
    assert fii["LONG_PCT"] == pytest.approx(33588 / (33588 + 254645) * 100)
    assert fii["LONG_SHORT_RATIO"] == pytest.approx(33588 / 254645)
    calls = out["INDEX_OPTIONS"]["CLIENT"]["2026-10-27"]["CALL"]
    assert calls["NET"] == -150 and calls["LONG_CHG"] == 50
    assert out["AS_OF"] == "2026-10-27"


def test_cash_features_sorted_with_streak_and_period_totals():
    out = flows.cash_features(_raw()["equity"], days=3)
    assert list(out["DAYS"]) == ["2026-10-26", "2026-10-27", "2026-10-28"]
    assert out["FII_NET_SUM"] == pytest.approx(-1462.49 + 4240.39 + 871.83)
    assert out["FII_STREAK"] == {"SIDE": "BUYING", "DAYS": 2}
    assert out["MONTHLY_TO_DATE"]["FII_NET"] == -48688.48


def test_nse_csv_parses_into_scanx_shape():
    rows = flows.parse_nse_participant_oi(NSE_CSV, date(2026, 10, 27))
    assert rows["futidx"]["FII"]["tot_contr_bgt"] == 33588
    assert rows["futidx"]["FII"]["tot_contr_sld"] == 254645
    assert rows["optidx"]["Client"]["pe_contr_sld"] == 2253953
    assert rows["optidx"]["Client"]["tot_contr_bgt"] == 1958249 + 1625054
    assert rows["futstk"]["DII"]["tot_contr_sld"] == 4589766


def test_fill_from_nse_adds_only_missing_sessions():
    raw = _raw()
    calls = []

    def fake(day):
        calls.append(day)
        return flows.parse_nse_participant_oi(NSE_CSV, day)

    added = flows.fill_from_nse(raw, [date(2026, 10, 27), date(2026, 10, 28)], fetch=fake)
    assert calls == [date(2026, 10, 28)] and added == ["2026-10-28"]
    assert raw["futidx"]["FII"][-1]["date"] == "2026-10-28"


def test_brief_date_skips_weekend_and_uses_today_before_open():
    assert brief_date(datetime(2026, 10, 28, 19, 40), date(2026, 10, 28)) == date(2026, 10, 29)
    assert brief_date(datetime(2026, 10, 30, 20, 0), date(2026, 10, 30)) == date(2026, 11, 2)
    assert brief_date(datetime(2026, 10, 29, 8, 45), date(2026, 10, 28)) == date(2026, 10, 29)


def _frame(dates, closes, ois):
    return pd.DataFrame({"close": closes, "oi": ois}, index=pd.Index(dates))


def test_all_months_oi_ignores_the_contract_that_expired():
    d = [date(2026, 10, 26), date(2026, 10, 27), date(2026, 10, 28)]
    frames = {"OCT": _frame(d[:2], [100.0, 101.0], [650.0, 325.0]),
              "NOV": _frame(d, [102.0, 103.0, 101.0], [130.0, 390.0, 455.0])}
    exps = {"OCT": d[1], "NOV": date(2026, 11, 23)}
    out = all_months(frames, exps, d[1:], lot_size=65)
    assert out["2026-10-27"]["FRONT_CONTRACT"] == "OCT" and out["2026-10-27"]["IS_MONTHLY_EXPIRY"]
    # 28 Oct compares NOV with NOV only: 455 vs 390, not 455 vs 715.
    assert out["2026-10-28"]["TOTAL_OI_CHG_PCT"] == pytest.approx((455 / 390 - 1) * 100)
    assert out["2026-10-28"]["BUILDUP"] == "SHORT_BUILDUP"


def _daily(dates, closes):
    return pd.DataFrame({"ts": pd.to_datetime(dates), "open": closes, "high": np.array(closes) + 50,
                         "low": np.array(closes) - 50, "close": closes, "volume": 650.0, "oi": 6500.0})


@pytest.fixture
def inputs():
    days = pd.bdate_range("2025-09-01", "2026-10-28")
    spot = 22000 + np.cumsum(np.sin(np.arange(len(days)))) * 20
    stocks = {s: _daily(days[-10:], np.linspace(100, 110, 10) * (i + 1)) for i, s in enumerate(["AAA", "BBB", "CCC"])}
    return BriefInputs(
        now=datetime(2026, 10, 28, 19, 30), lot_size=65,
        spot_daily=_daily(days, spot), vix_daily=_daily(days, np.full(len(days), 15.0)),
        spot_5m=pd.DataFrame(columns=["ts", "open", "high", "low", "close"]),
        futures={"NIFTY FUT 23 NOV 26": _daily(days[-20:], spot[-20:] + 80)},
        fut_expiries={"NIFTY FUT 23 NOV 26": date(2026, 11, 23)},
        chain=pd.DataFrame(), expiry=date(2026, 11, 3), option_daily=pd.DataFrame(),
        stocks_daily=stocks, shares={"AAA": 10.0, "BBB": 20.0, "CCC": 30.0}, flows_raw=_raw())


def test_build_packet_survives_missing_option_data(inputs):
    p = build_packet(inputs, load_regime_config(), days=4)
    assert p["META"]["SESSIONS"][-1] == "2026-10-28" and len(p["META"]["SESSIONS"]) == 4
    assert p["CALENDAR"]["BRIEF_FOR"] == "2026-10-29"
    assert set(p["STOCKS"]["DAYS"]) == set(p["META"]["SESSIONS"])
    assert any("OPTIONS_SNAPSHOT" in g for g in p["DATA_GAPS"])
    assert any("one session behind" in g for g in p["DATA_GAPS"])
    assert p["FLOWS_FNO"]["INDEX_FUTURES"]["FII"]["2026-10-27"]["NET"] == -221057


def _plan(**over):
    b = {"lean": "MIXED", "conviction": "LOW", "thesis": "Pinned; FII cash buying 871.83 vs futures short build-up.",
         "levels": [{"ref": "SPOT.LAST.LOW", "kind": "S", "note": "prior low, bought"},
                    {"ref": "SPOT.LAST.HIGH", "kind": "R", "note": "prior high"}],
         "scenarios": [{"id": "DOWN", "when": [{"feature": "PX.SPOT", "op": "<", "ref": "SPOT.LAST.LOW"}],
                        "favour": ["S3"], "avoid": ["S1", "S4"], "note": "break of prior low"},
                       {"id": "RANGE", "when": [{"feature": "PX.SPOT", "op": ">", "ref": "SPOT.LAST.LOW"},
                                                {"feature": "PX.SPOT", "op": "<", "ref": "SPOT.LAST.HIGH"}],
                        "favour": ["S1"], "avoid": ["S5"], "note": "inside prior range"}],
         "risks": ["gap risk"], "caveats": ["F&O OI one session old"]}
    b.update(over)
    return b


PACKET = {"SPOT": {"LAST": {"LOW": 22497.7, "HIGH": 22778.05, "DATE": "2026-10-28"}},
          "FLOWS_CASH": {"DAYS": {"2026-10-28": {"FII_NET": 871.83}}},
          "CALENDAR": {"BRIEF_FOR": "2026-10-29"}, "META": {"LAST_SESSION": "2026-10-28"}}


def test_validate_plan_accepts_refs_and_packet_numbers():
    assert validate_plan(_plan(), PACKET).levels[0].ref == "SPOT.LAST.LOW"


def test_validate_plan_rejects_invented_numbers_bad_refs_and_features():
    with pytest.raises(AgentOutputError, match="numbers not present"):
        validate_plan(_plan(thesis="Target 23,500."), PACKET)
    with pytest.raises(AgentOutputError, match="not numeric"):
        validate_plan(_plan(levels=[{"ref": "SPOT.LAST.DATE", "kind": "P", "note": "x"}] * 2), PACKET)
    bad = _plan()
    bad["scenarios"][0]["when"][0]["feature"] = "PX.MADE_UP"
    with pytest.raises(AgentOutputError, match="unknown live features"):
        validate_plan(bad, PACKET)


def test_resolve_fills_values_with_short_keys():
    plan = resolve(validate_plan(_plan(), PACKET), PACKET)
    assert plan["lv"][0] == ["S", 22497.7, "prior low, bought"]
    assert plan["sc"][0]["if"] == [["PX.SPOT", "<", 22497.7]]
    assert plan["for"] == "2026-10-29" and plan["lean"] == "MIXED"


def test_write_plan_retries_with_the_rejection_reason():
    import json

    replies = [json.dumps(_plan(thesis="Nifty may reach 24,000.")), json.dumps(_plan())]
    prompts = []

    def fake(system, user, schema):
        prompts.append(user)
        return replies.pop(0)

    assert write_plan(PACKET, fake).lean.value == "MIXED"
    assert "24,000" in prompts[1] and "rejected" in prompts[1]


