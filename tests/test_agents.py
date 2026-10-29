import json
from datetime import datetime

import pytest

from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.llm import api_schema
from desk.agents.mesh import Mesh
from desk.agents.schemas import PriceView, TraderDecision
from desk.agents.validator import AgentOutputError, flatten, foreign_numbers, packet_numbers, validate
from desk.board import Board
from desk.watches import Watches

MARKET = {
    "SPOT": {"PX.SPOT": 25512.35},
    "PX": {"SPOT": 25512.35, "VWAP": 25480.1, "ADX_15M": 31.4, "FUT_BUILDUP": "LONG_BUILDUP"},
    "OC": {"PCR_OI": 1.18, "MAX_PAIN": 25500.0,
           "CALL_WALLS": {"CALL_WALL_1": 25700.0}, "PUT_WALLS": {"PUT_WALL_1": 25400.0}},
    "VOL": {"VIX": 13.2, "IV_PCTL_1Y": 64.0, "VRP": 1.9},
    "BR": {"PCT_ADVANCING": 66.7, "CONTRIBUTIONS": {"HDFCBANK": {"contribution_pts": 21.4}}},
    "BR_SUMMARY": {"PCT_ADVANCING": 66.7},
    "OC_EXPECTED": {"EXPECTED_MOVE": 148.5},
    "EV": {"HOURS_TO_EXPIRY": 30.0, "EVENTS": []},
    "REGIME": {"TREND": "UP", "VOL": "RICH", "POSITIONING": "PUT_SUPPORTED", "EVENT_RISK": False},
}
CANDS = [{"candidate_id": "S4:2026-11-03:S25350PE/B25250PE", "strategy": "S4", "lots": 1,
          "max_loss": 6310.27, "max_profit": 1189.73, "pop_pct": 78.5, "rejected": []}]
CID = CANDS[0]["candidate_id"]
NOW = datetime(2026, 10, 28, 11, 0)


def test_numbers_must_come_from_packet():
    allowed = packet_numbers(MARKET)
    assert foreign_numbers("PCR at 1.18 and spot 25,512.35 above VWAP 25480.1", allowed) == []
    assert foreign_numbers("I estimate a 0.6% move to 25650", allowed) == ["0.6", "25650"]
    assert foreign_numbers("two of 3 walls, S1 and S4", allowed) == []  # small ints and ids are fine


def test_validator_rejects_invented_numbers_and_ids():
    ok = {"bias": "BULL", "conviction": "MED", "evidence": ["PX.VWAP", "PX.FUT_BUILDUP"],
          "rationale": "Spot 25512.35 holds above VWAP with long build-up."}
    assert validate(json.dumps(ok), PriceView, MARKET).bias.value == "BULL"
    with pytest.raises(AgentOutputError, match="numbers"):
        validate({**ok, "rationale": "Target 25800 by close."}, PriceView, MARKET)
    with pytest.raises(AgentOutputError, match="unknown feature"):
        validate({**ok, "evidence": ["PX.RSI"]}, PriceView, MARKET)
    with pytest.raises(AgentOutputError, match="schema"):
        validate({**ok, "bias": "VERY_BULL"}, PriceView, MARKET)
    with pytest.raises(AgentOutputError, match="schema"):
        validate({**ok, "price_target": 25800}, PriceView, MARKET)  # extra fields forbidden


def test_validator_trims_long_text_and_drops_null_extras():
    ok = {"bias": "BULL", "conviction": "MED", "evidence": ["PX.VWAP"],
          "rationale": "Spot holds above VWAP. " * 40 + "Long build-up."}
    v = validate({**ok, "evidence_note": None}, PriceView, MARKET)
    assert len(v.rationale) <= 600 and v.rationale.endswith("VWAP.")
    with pytest.raises(AgentOutputError, match="schema"):  # a long text does not excuse a real error
        validate({**ok, "bias": "VERY_BULL"}, PriceView, MARKET)


def test_api_schema_strips_length_constraints():
    s = api_schema(TraderDecision.model_json_schema())
    assert "maxLength" not in json.dumps(s) and s["additionalProperties"] is False


VIEWS = {
    "price": {"bias": "BULL", "conviction": "MED", "evidence": ["PX.VWAP"], "rationale": "Above VWAP."},
    "chain": {"bias": "BULL", "conviction": "MED", "evidence": ["OC.PCR_OI"], "rationale": "Puts defended.",
              "support_strike_ref": "PUT_WALL_1", "resistance_strike_ref": "CALL_WALL_1",
              "positioning": "PUT_SUPPORTED"},
    "vol": {"vol_view": "SELL_PREMIUM", "event_flags": [], "recommend_size": "FULL", "conviction": "MED",
            "evidence": ["VOL.VRP"], "rationale": "IV rich."},
    "breadth": {"confirms_trend": "YES", "leaders": ["HDFCBANK"], "conviction": "MED",
                "evidence": ["BR.PCT_ADVANCING"], "rationale": "Heavyweights lead."},
    "devil": {"target_candidate_id": CID, "strongest_objection_ref": "TOP_CANDIDATE.max_loss",
              "conviction": "LOW", "evidence": ["OC.PUT_WALLS"], "rationale": "Loss is large vs credit."},
}


ROLE_MARKERS = {"price": "price and futures analyst", "chain": "options-chain analyst",
                "vol": "volatility and event analyst", "breadth": "breadth analyst",
                "devil": "devil's advocate"}


def fake_analyst(bad_role=None):
    def t(system, user, schema):
        role = next(r for r, marker in ROLE_MARKERS.items() if f"Role: {marker}" in system)
        if role == bad_role:
            return json.dumps({**VIEWS[role], "rationale": "Spot will hit 26000."})
        return json.dumps(VIEWS[role])
    return t


def fake_trader(reply):
    return lambda system, user, schema: json.dumps(reply)


ENTER = {"action": "ENTER", "candidate_id": CID, "size_choice": "FULL",
         "thesis": "Trend UP with puts defended at PUT_WALL_1; IV rich favours selling.",
         "invalidation": "Spot closes below PUT_WALL_1."}


def ask_desk(tmp_path, analyst, trader, cands=CANDS, journal_dir=None):
    """One head-trader request on a fresh desk: every specialist refreshes, the devil attacks
    the top candidate, then the head trader decides."""
    b = Board(tmp_path / "desk.db", NOW.date())
    b.put("opening_opus", NOW.isoformat())
    c = Conductor(b, Mesh(b), Watches(tmp_path / "desk.db", NOW.date()), analyst, trader, None, MeshConfig(),
                  journal_dir=journal_dir)
    return c.decide(Trigger("DECISION", ["TEST"]), MARKET, cands, set(), NOW)


def test_request_enters_valid_candidate(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(), fake_trader(ENTER), journal_dir=tmp_path / "journal")
    assert r.decision.action.value == "ENTER" and r.overridden is None
    assert set(r.views) == {"price", "chain", "vol", "breadth", "devil"}
    line = json.loads((tmp_path / "journal" / "2026-10-28.jsonl").read_text().splitlines()[0])
    assert line["decision"]["candidate_id"] == CID and "trader" in line["hashes"]


def test_analyst_inventing_numbers_abstains(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(bad_role="price"), fake_trader(ENTER))
    assert "price" not in r.views and "chain" in r.views


def test_trader_cannot_pick_unknown_candidate_or_invent_numbers(tmp_path):
    r = ask_desk(tmp_path / "a", fake_analyst(), fake_trader({**ENTER, "candidate_id": "S1:made-up"}))
    assert r.decision.action.value == "NO_TRADE" and "invalid" in r.overridden
    r = ask_desk(tmp_path / "b", fake_analyst(), fake_trader({**ENTER, "thesis": "Expect 0.7% rally."}))
    assert r.decision.action.value == "NO_TRADE"


def test_no_candidates_means_no_devil_and_no_entry(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(), fake_trader(ENTER), cands=[])
    assert "devil" not in r.views and r.decision.action.value == "NO_TRADE"


def test_chat_transport_json_mode_fallback_and_env(monkeypatch):
    import httpx
    from desk.agents import llm

    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.headers["Authorization"] == "Bearer k"
        assert request.url.path == "/v1/chat/completions"
        if "response_format" in body:
            return httpx.Response(400, text="response_format not supported")
        return httpx.Response(200, json={"choices": [{"message": {"content": '```json\n{"a": 1}\n```'}}]})

    monkeypatch.setenv("DESK_LLM_BACKEND", "opencode")
    monkeypatch.setenv("DESK_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setenv("LLM_BASE_URL", "https://gw.example/v1")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "k")
    t = llm.analyst_transport_from_env()
    t._http = httpx.Client(base_url="https://gw.example/v1", transport=httpx.MockTransport(handler),
                           headers={"Authorization": "Bearer k"})
    assert json.loads(t("sys", "user", {})) == {"a": 1}
    assert calls[-1]["reasoning_effort"] == "high" and calls[-1]["model"] == "deepseek-v4.1-flash"
    assert len(calls) == 2  # retried once without JSON mode


def test_claude_code_transport_builds_headless_call():
    from types import SimpleNamespace
    from desk.agents.llm import ClaudeCodeTransport

    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw["input"]
        out = {"type": "result", "is_error": False, "result": "ignored", "structured_output": ENTER}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    t = ClaudeCodeTransport(executable="claude", run=fake_run)
    reply = t("SYSTEM", '{"packet": 1}', TraderDecision.model_json_schema())
    assert json.loads(reply) == ENTER
    cmd = seen["cmd"]
    assert cmd[:2] == ["claude", "-p"] and seen["input"] == '{"packet": 1}'
    assert cmd[cmd.index("--model") + 1] == "claude-opus-5-5" and cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[cmd.index("--tools") + 1] == "" and "--no-session-persistence" in cmd
    assert "maxLength" not in cmd[cmd.index("--json-schema") + 1]


def test_claude_code_transport_surfaces_errors():
    from types import SimpleNamespace
    from desk.agents.llm import ClaudeCodeTransport

    t = ClaudeCodeTransport(executable="claude",
                            run=lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="not logged in"))
    with pytest.raises(RuntimeError, match="not logged in"):
        t("s", "u", {})


def test_opencode_prefix_stripped_and_effort_fallback():
    import httpx
    from desk.agents.llm import ChatCompletionsTransport

    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, text="unknown field reasoning_effort")
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    t = ChatCompletionsTransport("https://opencode.ai/zen/go/v1", "k", "opencode-go/deepseek-v4.1-flash", "high")
    t._http = httpx.Client(base_url="https://opencode.ai/zen/go/v1", transport=httpx.MockTransport(handler))
    assert json.loads(t("s", "u", {})) == {"ok": True}
    assert bodies[0]["model"] == "deepseek-v4.1-flash" and "reasoning_effort" not in bodies[-1]


def test_opencode_transport_sends_session_header_and_checks_effort():
    from desk.agents.llm import ChatCompletionsTransport

    t = ChatCompletionsTransport("https://opencode.ai/zen/go/v1", "k", "deepseek-v4.1-flash", "high")
    assert len(t._http.headers["x-opencode-session"]) == 32
    with pytest.raises(ValueError):
        ChatCompletionsTransport("https://x/v1", "k", "m", "extreme")


def test_evidence_may_cite_a_nested_key_by_its_tail():
    packet = {"REGIME": {"TREND": "RANGE", "TREND_VOTES": {"BR.PCT_ADVANCING": 0}}}
    view = {"bias": "NEUTRAL", "conviction": "LOW", "evidence": ["BR.PCT_ADVANCING", "REGIME.TREND"],
            "rationale": "Range day."}
    assert validate(json.dumps(view), PriceView, packet).bias.value == "NEUTRAL"
    with pytest.raises(AgentOutputError, match="unknown feature"):
        validate(json.dumps({**view, "evidence": ["PX.MADE_UP"]}), PriceView, packet)


def _view(**kw):
    return json.dumps({"conviction": "LOW", "evidence": ["PX.SPOT"], "rationale": "ok", "bias": "BULL", **kw})


def test_watch_threshold_is_a_packet_number_or_a_feature_on_the_same_scale():
    from desk.agents.schemas import PriceView
    w = lambda f, op, thr: _view(watches=[{"feature": f, "op": op, "threshold_ref": thr}])
    ok = validate(w("OC.PCR_OI", "<", "1.18"), PriceView, MARKET)
    assert ok.watches[0].threshold_ref == "1.18"
    assert validate(w("PX.SPOT", "<", "PX.VWAP"), PriceView, MARKET).watches[0].threshold_ref == "PX.VWAP"
    with pytest.raises(AgentOutputError, match="not a number in the packet"):
        validate(w("OC.PCR_OI", "<", "1.25"), PriceView, MARKET)
    with pytest.raises(AgentOutputError, match="same scale"):
        validate(w("OC.PCR_OI", ">", "VOL.VIX"), PriceView, MARKET)
    with pytest.raises(AgentOutputError, match="moves_by needs a number"):
        validate(w("OC.PCR_OI", "moves_by", "VOL.VRP"), PriceView, MARKET)


def test_a_ref_copied_from_the_desk_view_resolves_to_the_feature():
    from desk.agents.validator import resolve
    keys = set(flatten({**MARKET, "DESK": {"INBOX": [{"msgs": [{"refs": {"OC.PCR_OI": 1.18}}]}]}}))
    assert resolve("DESK.INBOX[0].msgs[0].refs.OC.PCR_OI", keys) == "OC.PCR_OI"


def test_a_history_feature_cited_under_its_section_name_resolves():
    from desk.agents.validator import resolve
    keys = set(flatten({**MARKET, "HIST_OC": {"WALL_OI": {"PUT_WALL_1": {"OI_CHG_DAY": 1.0}}}}))
    assert resolve("OC.WALL_OI.PUT_WALL_1.OI_CHG_DAY", keys) == "HIST_OC.WALL_OI.PUT_WALL_1.OI_CHG_DAY"


def test_an_extra_field_copied_from_the_board_is_dropped_not_fatal():
    reply = _view(rationale="x " * 400, post=[{"k": "OBS", "to": None, "re": None, "refs": ["PX.SPOT"], "say": "ok",
                                               "c": "LOW"}])
    v = validate(reply, PriceView, MARKET)
    assert len(v.rationale) <= 600 and v.post[0].say == "ok"
