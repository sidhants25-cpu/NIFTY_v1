import json
from datetime import datetime

import pytest

from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.llm import api_schema
from desk.agents.mesh import Mesh
from desk.agents.schemas import ChainView, LeadReport, PriceView, TraderDecision
from desk.agents.validator import AgentOutputError, foreign_numbers, packet_numbers, validate
from desk.board import Board
from desk.strategies import Candidate
from desk.ticket import TicketError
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
CID = "S4:2026-11-03:B25250PE/S25350PE"
TICKET = {"structure": "S4", "direction": "BULL",
          "legs": [{"action": "SELL", "side": "PE", "at": "OC.PUT_WALLS.PUT_WALL_1"},
                   {"action": "BUY", "side": "PE", "at": "W2"}]}


def fake_builder(fail: str | None = None):
    """Stands in for desk.ticket.build on the request's snapshot."""
    def build(t):
        if fail:
            raise TicketError(fail)
        return Candidate(CID, t.structure.value, "Credit spread", t.direction.value, "2026-11-03", [], lots=1,
                         lot_size=65, max_loss=6310.27, max_profit=1189.73, pop_pct=78.5)
    return build
NOW = datetime(2026, 10, 28, 11, 0)


def test_numbers_must_come_from_packet():
    allowed = packet_numbers(MARKET)
    assert foreign_numbers("PCR at 1.18 and spot 25,512.35 above VWAP 25480.1", allowed) == []
    assert foreign_numbers("I estimate a 0.6% move to 25650", allowed) == ["0.6", "25650"]
    assert foreign_numbers("two of 3 walls, S1 and S4", allowed) == []  # small ints and ids are fine


def test_validator_rejects_invented_numbers_and_ids():
    ok = {"bias": "BULL", "conviction": "MED", "evidence": ["PX.VWAP", "PX.FUT_BUILDUP"],
          "headline": "Bid above VWAP; supports bull put spreads.", "favour": ["S4"],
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
    with pytest.raises(AgentOutputError, match="numbers"):
        validate({**ok, "headline": "Up to 25800."}, PriceView, MARKET)
    with pytest.raises(AgentOutputError, match="schema"):
        validate({**ok, "favour": ["S9"]}, PriceView, MARKET)


def test_levels_and_ticket_references_resolve_to_full_feature_ids():
    v = validate({**VIEWS["chain"], "support_ref": "PUT_WALL_1"}, ChainView, MARKET)
    assert v.support_ref == "OC.PUT_WALLS.PUT_WALL_1" and v.resistance_ref == "OC.CALL_WALLS.CALL_WALL_1"
    with pytest.raises(AgentOutputError, match="not a numeric feature"):
        validate({**VIEWS["chain"], "support_ref": "REGIME.POSITIONING"}, ChainView, MARKET)
    d = validate({**ENTER, "trade": {**TICKET, "legs": [{"action": "SELL", "side": "PE", "at": "PUT_WALL_1-1"},
                                                        {"action": "BUY", "side": "PE", "at": "W2"}]}},
                 TraderDecision, MARKET)
    assert [l.at for l in d.trade.legs] == ["OC.PUT_WALLS.PUT_WALL_1-1", "W2"]
    with pytest.raises(AgentOutputError, match="strike reference"):
        validate({**ENTER, "trade": {**TICKET, "legs": [{"action": "SELL", "side": "PE", "at": "25350"}]}},
                 TraderDecision, MARKET)


def test_lead_report_is_structured_and_checked():
    rep = {"desk_so_far": "Bid day.", "agree": "Puts defended at PUT_WALL_1.",
           "splits": [{"topic": "breakout", "yes": ["price"], "no": ["chain"], "msgs": ["m3"]}],
           "open_asks": ["m4"], "idea": TICKET, "idea_why": "price, chain, vol back it; breadth mixed"}
    out = validate(rep, LeadReport, MARKET, message_ids={"m3", "m4"})
    assert out.idea.legs[0].at == "OC.PUT_WALLS.PUT_WALL_1"
    with pytest.raises(AgentOutputError, match="unknown agent"):
        validate({**rep, "splits": [{"topic": "x", "yes": ["quant"], "no": []}]}, LeadReport, MARKET, message_ids={"m4"})
    with pytest.raises(AgentOutputError, match="unknown message"):
        validate(rep, LeadReport, MARKET, message_ids={"m3"})


def test_api_schema_strips_length_constraints():
    s = api_schema(TraderDecision.model_json_schema())
    assert "maxLength" not in json.dumps(s) and s["additionalProperties"] is False


VIEWS = {
    "price": {"bias": "BULL", "conviction": "MED", "evidence": ["PX.VWAP"], "headline": "Above VWAP.",
              "rationale": "Above VWAP.", "support_ref": "PX.VWAP", "favour": ["S4", "S3"]},
    "chain": {"bias": "BULL", "conviction": "MED", "evidence": ["OC.PCR_OI"], "headline": "Puts defended.",
              "rationale": "Puts defended.", "support_ref": "OC.PUT_WALLS.PUT_WALL_1",
              "resistance_ref": "OC.CALL_WALLS.CALL_WALL_1", "positioning": "PUT_SUPPORTED", "favour": ["S4"]},
    "vol": {"vol_view": "SELL_PREMIUM", "event_flags": [], "recommend_size": "FULL", "conviction": "MED",
            "evidence": ["VOL.VRP"], "headline": "IV rich: sell premium.", "rationale": "IV rich.",
            "favour": ["S4", "S1"], "avoid": ["S5"]},
    "breadth": {"confirms_trend": "YES", "leaders": ["HDFCBANK"], "conviction": "MED",
                "evidence": ["BR.PCT_ADVANCING"], "headline": "Heavyweights lead.", "rationale": "Heavyweights lead."},
    "devil": {"target": "VIEW", "strongest_objection_ref": "OC.PUT_WALLS.PUT_WALL_1", "conviction": "LOW",
              "evidence": ["OC.PUT_WALLS"], "headline": "A break of the put wall ends it.",
              "rationale": "Loss is large vs credit."},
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


ENTER = {"action": "ENTER", "trade": TICKET, "size_choice": "FULL",
         "thesis": "Trend UP with puts defended at PUT_WALL_1; IV rich favours selling.",
         "invalidation": "Spot closes below PUT_WALL_1."}


def ask_desk(tmp_path, analyst, trader, builder=None, entries=None, journal_dir=None, context=None):
    """One head-trader request on a fresh desk: every specialist refreshes, the devil attacks
    the desk's lean, then the head trader decides."""
    b = Board(tmp_path / "desk.db", NOW.date())
    b.put("opening_opus", NOW.isoformat())
    c = Conductor(b, Mesh(b), Watches(tmp_path / "desk.db", NOW.date()), analyst, trader, None, MeshConfig(),
                  journal_dir=journal_dir)
    return c.decide(Trigger("DECISION", ["TEST"]), MARKET, set(), NOW, entries=entries,
                    builder=None if entries else (builder or fake_builder()), context=context)


def test_request_enters_valid_candidate(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(), fake_trader(ENTER), journal_dir=tmp_path / "journal")
    assert r.decision.action.value == "ENTER" and r.overridden is None
    assert set(r.views) == {"price", "chain", "vol", "breadth", "devil"}
    assert r.decision.candidate_id == CID and r.package.candidate_id == CID
    line = json.loads((tmp_path / "journal" / "2026-10-28.jsonl").read_text().splitlines()[0])
    assert line["decision"]["candidate_id"] == CID and "trader" in line["hashes"]
    assert line["package"]["candidate_id"] == CID and line["decision"]["trade"]["structure"] == "S4"


def test_analyst_inventing_numbers_abstains(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(bad_role="price"), fake_trader(ENTER))
    assert "price" not in r.views and "chain" in r.views


def test_trader_ticket_must_build_and_numbers_must_be_copied(tmp_path):
    r = ask_desk(tmp_path / "a", fake_analyst(), fake_trader(ENTER), builder=fake_builder("no two-sided quote"))
    assert r.decision.action.value == "NO_TRADE" and "no two-sided quote" in r.overridden
    r = ask_desk(tmp_path / "b", fake_analyst(), fake_trader({**ENTER, "thesis": "Expect 0.7% rally."}))
    assert r.decision.action.value == "NO_TRADE"


def test_no_entry_possible_means_no_devil_and_no_entry(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(), fake_trader(ENTER), entries="desk halted: daily loss limit hit")
    assert "devil" not in r.views and r.decision.action.value == "NO_TRADE" and r.package is None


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
            "headline": "Range day.", "rationale": "Range day."}
    assert validate(json.dumps(view), PriceView, packet).bias.value == "NEUTRAL"
    with pytest.raises(AgentOutputError, match="unknown feature"):
        validate(json.dumps({**view, "evidence": ["PX.MADE_UP"]}), PriceView, packet)
