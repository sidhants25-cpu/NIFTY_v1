from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from desk.agents.validator import AgentOutputError
from desk.brief import flows
from desk.brief.collect import BriefInputs
from desk.brief.features import all_months, brief_date, build_packet, live_scale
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


def test_live_scale_leaves_out_the_rollover_days():
    d = list(pd.bdate_range("2026-10-21", "2026-10-30").date)    # Oct expires on the 27th
    oct_, nov = d[:5], d
    frames = {"OCT": _daily(oct_, [100.0 + i for i in range(5)]).assign(oi=[1000.0, 1010.0, 1030.0, 1020.0, 500.0]),
              "NOV": _daily(nov, [101.0 + i for i in range(8)]).assign(
                  oi=[100.0, 102.0, 104.0, 106.0, 700.0, 980.0, 990.0, 1000.0])}
    x = BriefInputs(now=datetime(2026, 10, 30, 19, 0), lot_size=65, spot_daily=_daily(d, [22000.0] * 8),
                    vix_daily=_daily(d, [15.0, 15.3, 15.0, 14.7, 15.0, 15.0, 15.0, 15.6]),
                    spot_5m=pd.DataFrame(), futures=frames, fut_expiries={"OCT": d[4], "NOV": date(2026, 11, 24)},
                    chain=pd.DataFrame(), expiry=date(2026, 11, 3), option_daily=pd.DataFrame(), stocks_daily={},
                    shares={}, flows_raw={})
    sc = live_scale(x, d[1:])
    oi = sc["PX.FUT_OI_CHG_PCT"]
    assert oi["DAY_SO_FAR"] and oi["EXCLUDED_ROLLOVER"] == ["2026-10-27", "2026-10-28", "2026-10-29"]
    assert set(oi["BY_DAY"]) == {"2026-10-22", "2026-10-23", "2026-10-26", "2026-10-30"}
    assert sc["VOL.VIX_CHG_PCT"]["MAX_ABS"] == pytest.approx(4.0)


def test_build_packet_survives_missing_option_data(inputs):
    p = build_packet(inputs, load_regime_config(), days=4)
    assert p["META"]["SESSIONS"][-1] == "2026-10-28" and len(p["META"]["SESSIONS"]) == 4
    assert p["CALENDAR"]["BRIEF_FOR"] == "2026-10-29"
    assert set(p["STOCKS"]["DAYS"]) == set(p["META"]["SESSIONS"])
    assert any("OPTIONS_SNAPSHOT" in g for g in p["DATA_GAPS"])
    assert p["LIVE_SCALE"]["PX.FUT_PRICE_CHG_PCT"]["SESSIONS"] >= 9 and p["DESK_HISTORY"] is None
    assert any("one session behind" in g for g in p["DATA_GAPS"])
    assert p["FLOWS_FNO"]["INDEX_FUTURES"]["FII"]["2026-10-27"]["NET"] == -221057


def _plan(**over):
    b = {"lean": "MIXED", "conviction": "LOW", "thesis": "Pinned; FII cash buying 871.83 vs futures short build-up.",
         "recap": ["Three gap-down opens, each bought."], "positioning": "FII cash buyers, index futures short.",
         "levels": [{"ref": "SPOT.LAST.LOW", "kind": "S", "note": "prior low, bought"},
                    {"ref": "SPOT.LAST.HIGH", "kind": "R", "note": "prior high"}],
         "watch": [{"id": "DOWN", "look_for": "a break of the prior low", "why": "gap-downs keep coming",
                    "support": ["PX.SPOT"], "against": ["BR_SUMMARY.PCT_ADVANCING"], "suits": ["S3"]},
                   {"id": "RANGE", "look_for": "the prior range holds", "why": "dips were bought",
                    "support": ["OC.PCR_OI"], "against": ["PX.ADX_15M"], "suits": ["S1"]}],
         "risks": ["gap risk"], "caveats": ["F&O OI one session old"]}
    b.update(over)
    return b


PACKET = {"SPOT": {"LAST": {"LOW": 22497.7, "HIGH": 22778.05, "CLOSE": 22698.85, "DATE": "2026-10-28"}},
          "FLOWS_CASH": {"DAYS": {"2026-10-28": {"FII_NET": 871.83, "DII_NET": 120.5}}},
          "FLOWS_FNO": {"INDEX_FUTURES": {"FII": {"2026-10-28": {"NET": -235042, "NET_CHG": -13985, "LONG_PCT": 11.68}}}},
          "FUT": {"DAYS": {"2026-10-28": {"OI_CHG_PCT": 3.07}}},
          "LIVE_SCALE": {"PX.FUT_OI_CHG_PCT": {"DAY_SO_FAR": True, "MEDIAN_ABS": 1.1}},
          "DESK_HISTORY": [{"date": "2026-10-27", "lessons": ["sat out a trend"]}],
          "CALENDAR": {"BRIEF_FOR": "2026-10-29"}, "META": {"LAST_SESSION": "2026-10-28"}}


def test_validate_plan_accepts_refs_and_packet_numbers():
    assert validate_plan(_plan(), PACKET).levels[0].ref == "SPOT.LAST.LOW"


def test_validate_plan_rejects_invented_numbers_bad_refs_and_features():
    with pytest.raises(AgentOutputError, match="numbers not present"):
        validate_plan(_plan(thesis="Target 23,500."), PACKET)
    with pytest.raises(AgentOutputError, match="numbers not present"):
        validate_plan(_plan(recap=["Fell 412 points."]), PACKET)
    with pytest.raises(AgentOutputError, match="not numeric"):
        validate_plan(_plan(levels=[{"ref": "SPOT.LAST.DATE", "kind": "P", "note": "x"}] * 2), PACKET)
    bad = _plan()
    bad["watch"][0]["support"] = ["PX.MADE_UP"]
    with pytest.raises(AgentOutputError, match="unknown live features"):
        validate_plan(bad, PACKET)


def test_a_level_must_be_a_price_near_spot_not_an_oi_change():
    # run5: the plan's breakout needed PX.FUT_OI_CHG_PCT > 3.07, the previous day's full-day change.
    oi = {"ref": "FUT.DAYS.2026-10-28.OI_CHG_PCT", "kind": "R", "note": "OI build"}
    with pytest.raises(AgentOutputError, match="Nifty prices near the last close"):
        validate_plan(_plan(levels=[oi, _plan()["levels"][0]]), PACKET)


def test_the_context_has_no_thresholds_only_things_to_watch():
    with pytest.raises(AgentOutputError, match="schema"):
        validate_plan(_plan(watch=[{"id": "UP", "when": [{"feature": "PX.FUT_OI_CHG_PCT", "op": ">", "ref": "x"}]}] * 2),
                      PACKET)


def test_resolve_fills_values_and_copies_pythons_sections():
    plan = resolve(validate_plan(_plan(), PACKET), PACKET)
    assert plan["lv"][0] == ["S", 22497.7, "prior low, bought", "SPOT.LAST.LOW"]     # the source shows
    assert plan["watch"][0] == {"id": "DOWN", "look": "a break of the prior low", "why": "gap-downs keep coming",
                                "support": ["PX.SPOT"], "against": ["BR_SUMMARY.PCT_ADVANCING"], "suits": ["S3"]}
    assert plan["flows"] == {"FII_IDX_FUT_ASOF": "2026-10-28", "FII_IDX_FUT_NET": -235042, "FII_IDX_FUT_NET_CHG": -13985,
                             "FII_IDX_FUT_LONG_PCT": 11.68, "CASH_ASOF": "2026-10-28", "FII_CASH_NET": 871.83,
                             "DII_CASH_NET": 120.5}
    assert plan["scale"] == PACKET["LIVE_SCALE"] and plan["recent"] == PACKET["DESK_HISTORY"]
    assert plan["for"] == "2026-10-29" and plan["lean"] == "MIXED" and "sc" not in plan


def test_write_plan_retries_with_the_rejection_reason():
    import json

    replies = [json.dumps(_plan(thesis="Nifty may reach 24,000.")), json.dumps(_plan())]
    prompts = []

    def fake(system, user, schema):
        prompts.append(user)
        return replies.pop(0)

    assert write_plan(PACKET, fake).lean.value == "MIXED"
    assert "24,000" in prompts[1] and "rejected" in prompts[1]




def test_the_last_attempt_keeps_what_can_stand():
    raw = _plan(thesis="Pinned at max pain; " + "range holds " * 40, recap=["Fell 412 points from the high."],
                levels=[*_plan()["levels"], {"ref": "OPTIONS_SNAPSHOT.NOPE", "kind": "R", "note": "bad ref"}])
    with pytest.raises(AgentOutputError):
        validate_plan(raw, PACKET)
    dropped = []
    plan = validate_plan(raw, PACKET, dropped)
    assert len(plan.thesis) <= 300 and plan.recap == ["Fell ? points from the high."] and len(plan.levels) == 2
    assert any("OPTIONS_SNAPSHOT.NOPE" in d for d in dropped) and any("412" in d for d in dropped)
    with pytest.raises(AgentOutputError, match="fewer than 2 usable levels"):
        validate_plan(_plan(levels=[_plan()["levels"][0], {"ref": "X.Y", "kind": "S", "note": "n"}]), PACKET, [])
