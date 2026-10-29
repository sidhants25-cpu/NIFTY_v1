import json
from datetime import date, datetime

import pytest

from desk.agents.daycontext import DayContext, load_plan, yesterday_summary
from desk.agents.schemas import TraderDecision
from desk.agents.validator import AgentOutputError, validate
from tests.test_runner import ask, make_desk, picking_trader
from tests.test_snapshot import inputs  # noqa: F401  (fixture)

DAY = date(2026, 10, 28)
PLAN = {"for": "2026-10-28", "asof": "2026-10-27", "lean": "MIXED", "conv": "LOW", "thesis": "pinned",
        "lv": [["S", 22497.7, "prior low"], ["R", 22778.05, "prior high"]],
        "sc": [{"id": "DOWN", "if": [["PX.SPOT", "<", 22497.7]], "fav": ["S3"], "avoid": ["S1"], "note": "break"},
               {"id": "VOL", "if": [["VOL.VIX", ">", 18], ["PX.SPOT", "<", 22778.05]], "fav": ["S5"],
                "avoid": ["S1", "S4"], "note": "vol up"}],
        "risk": [], "cav": []}


def _ctx(tmp_path, plan=PLAN):
    return DayContext(tmp_path / "trader_state" / "2026-10-28.json", DAY, plan, confirm_min=1)


def _states(ctx):
    return {s["id"]: s for s in ctx.round_context(set())["DAY_PLAN"]["sc"]}


def test_scenarios_go_armed_active_off(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.update_scenarios({"PX": {"SPOT": 22600}, "VOL": {"VIX": 16}}, datetime(2026, 10, 28, 9, 30))
    assert {k: v["st"] for k, v in _states(ctx).items()} == {"DOWN": "ARMED", "VOL": "ARMED"}
    ctx.update_scenarios({"PX": {"SPOT": 22450}, "VOL": {"VIX": 18.5}}, datetime(2026, 10, 28, 10, 45))
    sc = _states(ctx)
    assert sc["DOWN"]["st"] == "ACTIVE" and sc["DOWN"]["since"] == "10:45" and sc["VOL"]["st"] == "ACTIVE"
    ctx.update_scenarios({"PX": {"SPOT": 22600}, "VOL": {"VIX": 17}}, datetime(2026, 10, 28, 11, 0))
    sc = _states(ctx)
    assert sc["DOWN"]["st"] == "OFF" and sc["DOWN"]["since"] == "10:45"


def test_missing_feature_never_activates(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.update_scenarios({"PX": {"SPOT": 22450}}, datetime(2026, 10, 28, 9, 30))
    assert _states(ctx)["VOL"]["st"] == "ARMED"


def test_notes_and_position_theses_persist_across_restart(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.record({"action": "ENTER", "candidate_id": "S3:BULL", "thesis": "breakout", "invalidation": "back below VWAP",
                "working_view": "trend day up", "watch": "VWAP hold", "scenario_id": "NOPE"},
               datetime(2026, 10, 28, 9, 45), entered="S3:BULL")
    again = _ctx(tmp_path)  # restart
    st = again.round_context({"S3:BULL"})["TRADER_STATE"]
    assert st["view"] == {"t": "09:45", "text": "trend day up"}
    # the unknown scenario id is dropped
    assert st["recent"][0] == {"t": "09:45", "act": "ENTER", "cand": "S3:BULL", "view": "trend day up",
                               "watch": "VWAP hold"}
    assert st["pos"]["S3:BULL"]["inval"] == "back below VWAP"
    assert again.round_context(set())["TRADER_STATE"]["pos"] == {}  # closed positions drop out


def test_close_day_feeds_next_morning(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.update_scenarios({"PX": {"SPOT": 22450}, "VOL": {"VIX": 16}}, datetime(2026, 10, 28, 10, 45))
    ctx.record({"action": "NO_TRADE", "working_view": "weak tape"}, datetime(2026, 10, 28, 10, 45))
    ctx.close_day([{"candidate_id": "x", "net_pnl": -500.0}])
    y = yesterday_summary(tmp_path / "trader_state", date(2026, 10, 29))
    assert y["LAST_VIEW"] == "weak tape" and y["EOD"]["net_pnl"] == -500.0
    assert y["EOD"]["scenarios_fired"] == {"DOWN": "10:45"}
    assert yesterday_summary(tmp_path / "trader_state", DAY) is None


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


def test_desk_request_carries_plan_and_notes(inputs, tmp_path):
    inputs.events = []
    seen = []
    base = picking_trader()

    def trader(system, user, schema):
        seen.append(json.loads(user.split("\n\nYour previous reply")[0]))
        out = json.loads(base(system, user, schema))
        return json.dumps({**out, "working_view": "range day", "scenario_id": "DOWN"})

    desk, book = make_desk(inputs, trader)
    desk.day = _ctx(tmp_path, {**PLAN, "for": inputs.now.date().isoformat()})
    out = ask(desk, inputs, set(book))
    assert "DAY_PLAN" in seen[0] and seen[0]["TRADER_STATE"]["view"] is None
    assert out.built.market["PLAN_LEVELS"]["LEVELS"][0] == ["S", 22497.7]
    assert desk.day.state["view"]["text"] == "range day"
    if out.entered:
        assert out.entered.cand.candidate_id in desk.day.state["pos"]
    ask(desk, inputs, set(book))
    assert seen[-1]["TRADER_STATE"]["recent"][0]["view"] == "range day"


def test_a_scenario_flickering_on_its_trigger_does_not_flip():
    ctx = DayContext(__import__("pathlib").Path("unused.json"), DAY, PLAN, confirm_min=3)
    t = lambda m: datetime(2026, 10, 28, 11, m)
    for m, spot in enumerate([22450, 22450, 22500, 22450, 22450, 22450]):   # one minute back above
        ctx.update_scenarios({"PX": {"SPOT": spot}, "VOL": {"VIX": 16}}, t(m))
        if m == 1:
            assert ctx.scenario_status()["DOWN"] == "ARMED"                    # not yet confirmed
    assert ctx.scenario_status()["DOWN"] == "ACTIVE"
    for m, spot in enumerate([22600, 22450, 22600, 22600], start=10):
        ctx.update_scenarios({"PX": {"SPOT": spot}, "VOL": {"VIX": 16}}, t(m))
    assert ctx.scenario_status()["DOWN"] == "ACTIVE"                           # two out of a row is not three
    ctx.update_scenarios({"PX": {"SPOT": 22600}, "VOL": {"VIX": 16}}, t(14))
    assert ctx.scenario_status()["DOWN"] == "OFF"
