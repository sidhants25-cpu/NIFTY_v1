import json
from datetime import date, datetime

import pytest

from desk.agents.daycontext import DayContext, desk_history, load_plan
from desk.agents.schemas import TraderDecision
from desk.agents.validator import AgentOutputError, validate
from tests.test_runner import ask, make_desk, picking_trader
from tests.test_snapshot import inputs  # noqa: F401  (fixture)

DAY = date(2026, 10, 28)
PLAN = {"for": "2026-10-28", "asof": "2026-10-27", "lean": "MIXED", "conv": "LOW", "thesis": "pinned",
        "recap": ["three gap-down opens, each bought"], "pos": "FII short index futures",
        "lv": [["S", 22497.7, "prior low", "SPOT.LAST.LOW"], ["R", 22778.05, "prior high", "SPOT.LAST.HIGH"]],
        "watch": [{"id": "DOWN", "look": "break of the prior low", "why": "gap-downs", "support": ["PX.SPOT"],
                   "against": ["BR_SUMMARY.PCT_ADVANCING"], "suits": ["S3"]}],
        "risk": [], "cav": [], "recent": [{"date": "2026-10-27", "net_pnl": 0.0, "lessons": ["sat out a trend"]}]}


def _ctx(tmp_path, plan=PLAN, day=DAY, confirm_min=1):
    return DayContext(tmp_path / "trader_state" / f"{day}.json", day, plan, confirm_min=confirm_min)


def _m(spot, vix=16.0):
    return {"PX": {"SPOT": spot}, "VOL": {"VIX": vix}}


def t(h, m):
    return datetime(2026, 10, 28, h, m)


def test_levels_report_where_spot_is_and_when_it_crossed(tmp_path):
    ctx = _ctx(tmp_path)
    assert ctx.update(_m(22600), t(9, 30)) == []                       # first read sets the side
    assert ctx.level_status() == {"LV.22497.7": "ABOVE", "LV.22778.05": "BELOW"}
    assert ctx.update(_m(22800), t(10, 0)) == ["spot crossed above 22778.05 (R prior high)"]
    lv = ctx.context()["lv"]
    assert lv[1] == ["R", 22778.05, "prior high", "SPOT.LAST.HIGH", "ABOVE", [["10:00", "ABOVE"]]]
    assert lv[0][4] == "ABOVE" and len(lv[0]) == 5                     # never crossed
    assert ctx.describe("LV.22778.05") == "22778.05 (R prior high)"


def test_a_level_crossed_for_one_minute_does_not_count():
    ctx = DayContext(__import__("pathlib").Path("unused.json"), DAY, PLAN, confirm_min=3)
    for m, spot in enumerate([22600, 22800, 22600, 22800, 22800]):
        assert ctx.update(_m(spot), t(11, m)) == []
    assert ctx.level_status()["LV.22778.05"] == "BELOW"
    assert ctx.update(_m(22800), t(11, 5)) == ["spot crossed above 22778.05 (R prior high)"]


def test_the_day_so_far_of_each_live_feature(tmp_path):
    ctx = _ctx(tmp_path)
    for m, (spot, vix) in enumerate([(22600, 16.0), (22450, 17.5), (22700, 15.0)]):
        ctx.update(_m(spot, vix), t(9, 20 + m))
    today = ctx.context()["today"]
    assert today["PX.SPOT"] == [22600, 22450, 22700] and today["VOL.VIX"] == [16.0, 15.0, 17.5]


def test_the_specialists_get_context_without_the_lean_and_with_lessons(tmp_path):
    brief = _ctx(tmp_path).context(brief=True)
    assert "lean" not in brief and "watch" not in brief and "thesis" not in brief
    assert brief["recap"] and brief["lv"] and brief["lessons"] == [["2026-10-27", ["sat out a trend"]]]


def test_notes_and_position_theses_persist_across_restart(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.record({"action": "ENTER", "candidate_id": "S3:BULL", "thesis": "breakout", "invalidation": "back below VWAP",
                "working_view": "trend day up", "watch": "VWAP hold", "plan_item": "DOWN"},
               t(9, 45), entered="S3:BULL")
    again = _ctx(tmp_path)  # restart
    st = again.round_context({"S3:BULL"})["TRADER_STATE"]
    assert st["view"] == {"t": "09:45", "text": "trend day up"}
    assert st["recent"][0] == {"t": "09:45", "act": "ENTER", "cand": "S3:BULL", "plan": "DOWN",
                               "view": "trend day up", "watch": "VWAP hold"}
    assert st["pos"]["S3:BULL"]["inval"] == "back below VWAP"
    assert again.round_context(set())["TRADER_STATE"]["pos"] == {}  # closed positions drop out


def test_the_desk_log_feeds_the_next_three_mornings(tmp_path):
    for d, pnl in ((date(2026, 10, 23), 100.0), (date(2026, 10, 26), 200.0), (date(2026, 10, 27), 300.0),
                   (date(2026, 10, 28), -500.0)):
        ctx = _ctx(tmp_path, {**PLAN, "for": d.isoformat()}, day=d)
        ctx.update(_m(22600), datetime.combine(d, t(9, 20).time()))
        ctx.update(_m(22800), datetime.combine(d, t(10, 0).time()))
        ctx.record({"action": "NO_TRADE", "working_view": "weak tape"}, datetime.combine(d, t(10, 45).time()))
        ctx.close_day([{"candidate_id": "x", "net_pnl": pnl}], ideas=["BREAKOUT_UP i1 S3: armed 10:00, not entered; DEAD 10:30: killed by strategist"],
                      calls={"price": {"cols": ["t", "stance", "c", "PX.SPOT"], "calls": [["10:00", "BULL", "LOW", 22800]]}},
                      plan={"story": "trend up", "items": []}, lessons=["price was right at LOW conviction"])
    hist = desk_history(tmp_path / "trader_state", date(2026, 10, 29))
    assert [h["date"] for h in hist] == ["2026-10-26", "2026-10-27", "2026-10-28"]
    last = hist[-1]
    assert last["net_pnl"] == -500.0 and last["day"]["PX.SPOT"] == [22600, 22600, 22800]
    assert last["crossed"] == {"LV.22778.05": [["10:00", "ABOVE"]]} and last["lessons"]
    assert last["calls"]["price"]["calls"][0][1] == "BULL" and last["last_view"]["text"] == "weak tape"
    assert desk_history(tmp_path / "trader_state", date(2026, 10, 23)) is None


def test_load_plan_only_for_its_day(tmp_path):
    (tmp_path / "2026-10-28.plan.json").write_text(json.dumps(PLAN))
    assert load_plan(tmp_path, DAY)["lean"] == "MIXED"
    assert load_plan(tmp_path, date(2026, 10, 29)) is None


def test_trader_carry_fields_are_number_checked():
    packet = {"TRADER_STATE": {}, "X": 22497.7}
    ok = {"action": "NO_TRADE", "candidate_id": None, "size_choice": "NONE", "thesis": "wait",
          "invalidation": "n/a", "working_view": "watching 22497.7"}
    validate(ok, TraderDecision, packet, set())
    with pytest.raises(AgentOutputError):
        validate({**ok, "watch": "target 23999"}, TraderDecision, packet, set())


def test_desk_request_carries_the_context_and_notes(inputs, tmp_path):
    inputs.events = []
    seen = []
    base = picking_trader()

    def trader(system, user, schema):
        seen.append(json.loads(user.split("\n\nYour previous reply")[0]))
        out = json.loads(base(system, user, schema))
        return json.dumps({**out, "working_view": "range day", "plan_item": "DOWN"})

    desk, book = make_desk(inputs, trader)
    desk.day = _ctx(tmp_path, {**PLAN, "for": inputs.now.date().isoformat()})
    out = ask(desk, inputs, set(book))
    assert "DAY_CONTEXT" in seen[0] and seen[0]["TRADER_STATE"]["view"] is None
    assert seen[0]["DAY_CONTEXT"]["today"]["PX.SPOT"]
    assert out.built.market["PLAN_LEVELS"]["LEVELS"][0] == ["S", 22497.7]
    assert desk.day.state["view"]["text"] == "range day"
    if out.entered:
        assert out.entered.cand.candidate_id in desk.day.state["pos"]
    ask(desk, inputs, set(book))
    assert seen[-1]["TRADER_STATE"]["recent"][0]["view"] == "range day"
