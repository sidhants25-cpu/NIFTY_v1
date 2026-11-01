import json
from dataclasses import asdict
from datetime import datetime

import pytest

from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.llm import api_schema
from desk.agents.mesh import Mesh
from desk.agents.schemas import PriceView, TraderDecision
from desk.agents.validator import AgentOutputError, flatten, foreign_numbers, packet_numbers, validate
from desk.board import Board
from desk.ideas import IdeaBook
from desk.strategies import Candidate, Leg, candidate_from_dict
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
CID = "S4:2026-11-03:S25350PE/B25250PE"
# A built candidate as desk.ideas stores it, priced by Python.
CAND = asdict(Candidate(
    CID, "S4", "Credit spread", "BULL", "2026-11-03",
    [Leg("K25350PE", 25350.0, "PE", "SELL", 60.1, -0.3, 13.0, 1e6, 0.5, 0.3),
     Leg("K25250PE", 25250.0, "PE", "BUY", 41.2, -0.2, 13.2, 1e6, 0.5, 0.2)],
    lots=1, lot_size=75, net_premium=-18.9, max_profit=1189.73, max_loss=6310.27, pop_pct=78.5, costs=230.5,
    reward_risk=0.19, today={"FLAT_AT": "15:15", "PNL_PER_PT": 7.5, "SD_PTS": 120.0, "PNL_SPOT_UNCHANGED": 310.2,
                             "PNL_UP_1SD": 690.1, "PNL_DOWN_1SD": -880.4, "POP_PCT": 61.5, "TARGET": 637.9,
                             "TARGET_MOVE_PTS": 40.0, "STOP": -2126.2, "STOP_MOVE_PTS": -150.0}))
# The strategist's idea behind it: sell the put wall while spot holds above VWAP.
IDEA = {"thesis": "FADE_DOWN", "family": "S4", "direction": "BULL",
        "legs": [{"action": "SELL", "side": "PE", "at": "OC.PUT_WALLS.PUT_WALL_1", "steps": -1},
                 {"action": "BUY", "side": "PE", "at": "OC.PUT_WALLS.PUT_WALL_1", "steps": -3}],
        "trigger": [{"feature": "PX.SPOT", "op": ">", "threshold": "PX.VWAP"}],
        "invalidation": [{"feature": "PX.SPOT", "op": "<", "threshold": "OC.PUT_WALLS.PUT_WALL_1"}],
        "target": [], "why": "Put writers defend PUT_WALL_1 while spot holds VWAP.", "refs": ["OC.PCR_OI"],
        "revises": None, "replaces": None}
IID = "i1"
NOW = datetime(2026, 10, 28, 11, 0)


def armed(book: IdeaBook, now: datetime, spec: dict = IDEA, cand: dict = CAND, market: dict = MARKET):
    """An idea the strategist proposed, built by Python and armed by its trigger (two snapshots)."""
    idea = book.propose("strategist", spec, now)
    book.built(idea.id, candidate_from_dict(cand), None, now)
    for _ in range(book.arm_min):
        book.evaluate(flatten(market), now)
    return book.get(idea.id)


def offers(book: IdeaBook) -> dict:
    """What desk.runner.Desk.idea_offers would say: armed ideas can be entered."""
    return {i.id: {"enterable": True if i.status == "ARMED" else "tracked: its trigger has not held", "matrix": "IN"}
            for i in book.live()}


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


def test_validator_keeps_long_text_whole_and_drops_null_extras():
    """A length in a schema is guidance shown to the agent: Python never rejects or cuts for it."""
    ok = {"bias": "BULL", "conviction": "MED", "evidence": ["PX.VWAP"],
          "rationale": "Spot holds above VWAP. " * 40 + "Long build-up."}
    v = validate({**ok, "evidence_note": None}, PriceView, MARKET)
    assert v.rationale == ok["rationale"] and len(v.rationale) > 600
    d = validate({"action": "NO_TRADE", "size_choice": "NONE", "thesis": "Flat. " * 300, "invalidation": "n/a",
                  "watch": "PX.SPOT against PX.VWAP " * 20}, TraderDecision, MARKET)
    assert len(d.thesis) == 1800 and len(d.watch) > 200                       # the head trader too
    assert '"maxLength": 800' in json.dumps(TraderDecision.model_json_schema())  # still shown to the agent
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
    "vol": {"vol_view": "SELL_PREMIUM", "event_flags": [], "recommend_size": "ONE", "conviction": "MED",
            "evidence": ["VOL.VRP"], "rationale": "IV rich."},
    "breadth": {"confirms_trend": "YES", "leaders": ["HDFCBANK"], "conviction": "MED",
                "evidence": ["BR.PCT_ADVANCING"], "rationale": "Heavyweights lead."},
    "devil": {"target_candidate_id": IID, "strongest_objection_ref": "TOP_CANDIDATE.cand.max_loss",
              "conviction": "LOW", "evidence": ["OC.PUT_WALLS"], "rationale": "Loss is large vs credit."},
}


def risk_go(packet: dict, lots: str = "ONE") -> str:
    """The risk officer's reply that keeps Python's drafted levels and says GO to every idea it is shown."""
    return json.dumps({"conviction": "MED", "evidence": ["REGIME.TREND"], "rationale": "Cards as drafted.",
                       "appetite": lots, "cards": [{"idea": r["id"], "verdict": "GO", "lots": lots,
                                                    "why": "The drafted stop and targets hold."}
                                                   for r in packet.get("IDEAS", [])]})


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


ENTER = {"action": "ENTER", "idea_id": IID, "size_choice": "ONE",
         "thesis": "Trend UP with puts defended at PUT_WALL_1; IV rich favours selling.",
         "invalidation": "Spot closes below PUT_WALL_1."}


def ask_desk(tmp_path, analyst, trader, with_idea=True, journal_dir=None):
    """One head-trader request on a fresh desk with one armed idea: every specialist refreshes,
    the devil attacks the idea, then the head trader decides."""
    b = Board(tmp_path / "desk.db", NOW.date())
    b.put("opening_opus", NOW.isoformat())
    book = IdeaBook(tmp_path / "desk.db", NOW.date(), board=b)
    if with_idea:
        armed(book, NOW)
    c = Conductor(b, Mesh(b), Watches(tmp_path / "desk.db", NOW.date()), analyst, trader, None, MeshConfig(),
                  journal_dir=journal_dir, ideas=book)
    return c.decide(Trigger("DECISION", ["TEST"]), MARKET, offers(book), set(), NOW)


def test_request_enters_valid_candidate(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(), fake_trader(ENTER), journal_dir=tmp_path / "journal")
    assert r.decision.action.value == "ENTER" and r.overridden is None
    assert set(r.views) == {"price", "chain", "vol", "breadth", "devil"}
    line = json.loads((tmp_path / "journal" / "2026-10-28.jsonl").read_text().splitlines()[0])
    assert line["decision"]["idea_id"] == IID and "trader" in line["hashes"]
    row = line["trader_packet"]["IDEAS"][0]
    assert row["enterable"] is True and row["cand"]["candidate_id"] == CID and row["devil"]["c"] == "LOW"


def test_analyst_inventing_numbers_keeps_the_read_with_the_number_redacted(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(bad_role="price"), fake_trader(ENTER))
    assert "price" in r.views and "chain" in r.views
    assert "26000" not in r.views["price"]["view"] and "?" in r.views["price"]["view"]


def test_degrade_drops_only_the_faulty_optional_parts():
    ok = {"bias": "BULL", "conviction": "MED", "evidence": ["PX.SPOT", "PX.MADE_UP"],
          "rationale": "Spot holds above VWAP since 09:30 on the 15-minute ADX; 25800 next.",
          "post": [{"k": "OBS", "to": "python", "say": "Noted."},
                   {"k": "ASK", "to": "chain", "re": "m99", "refs": ["OC.NOPE", "OC.PCR_OI"], "say": "Walls holding?"},
                   {"k": "ANSWER", "re": "m4", "say": "Third post: over the limit of two."}],
          "watches": [{"feature": "OC.PCR_OI", "op": "<", "threshold_ref": 1.18},
                      {"feature": "HIST_PX.SPOT", "op": "<", "threshold_ref": "PX.VWAP"}],
          "hypotheses": ["not an object"]}
    dropped = []
    v = validate(json.dumps(ok), PriceView, {**MARKET, "PX": {**MARKET["PX"], "ADX_15M": 20.0}}, dropped=dropped)
    assert v.evidence == ["PX.SPOT"] and "?" in v.rationale and "09:30" in v.rationale and "15-minute" in v.rationale
    assert [p.k.value for p in v.post] == ["OBS", "ASK"] and v.post[0].to is None
    assert v.post[1].re is None and v.post[1].refs == ["OC.PCR_OI"]
    assert [w.threshold_ref for w in v.watches] == ["1.18"] and v.hypotheses is None
    assert len(dropped) >= 6
    with pytest.raises(AgentOutputError):           # strict without the list (the head trader's mode)
        validate(json.dumps(ok), PriceView, MARKET)


def test_trader_cannot_pick_unknown_idea_or_invent_numbers(tmp_path):
    r = ask_desk(tmp_path / "a", fake_analyst(), fake_trader({**ENTER, "idea_id": "i9"}))
    assert r.decision.action.value == "NO_TRADE" and "invalid" in r.overridden
    r = ask_desk(tmp_path / "b", fake_analyst(), fake_trader({**ENTER, "thesis": "Expect 0.7% rally."}))
    assert r.decision.action.value == "NO_TRADE"


def test_no_ideas_means_no_devil_and_no_entry(tmp_path):
    r = ask_desk(tmp_path, fake_analyst(), fake_trader(ENTER), with_idea=False)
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


def test_opencode_transport_sends_one_session_per_seat_and_checks_effort():
    import httpx
    from desk.agents.llm import ChatCompletionsTransport

    sessions = []

    def handler(request):
        sessions.append(request.headers["x-opencode-session"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    t = ChatCompletionsTransport("https://opencode.ai/inference/go/openai/v1", "k", "deepseek-v4.1-flash", "high")
    t._http = httpx.Client(base_url="https://opencode.ai/inference/go/openai/v1", transport=httpx.MockTransport(handler))
    t("price seat", "u1", {})
    t.with_timeout(5)("price seat", "u2", {})
    t("chain seat", "u1", {})
    assert sessions[0] == sessions[1] != sessions[2]
    assert ChatCompletionsTransport("https://x/v1", "k", "m").session("price seat") != sessions[0]   # a new run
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


def test_a_feature_cited_without_its_middle_level_resolves_within_its_section_only():
    from desk.agents.validator import resolve
    keys = set(flatten(MARKET))
    assert resolve("OC.CALL_WALL_1", keys) == "OC.CALL_WALLS.CALL_WALL_1"
    assert resolve("OC.PUT_WALL_1", keys) == "OC.PUT_WALLS.PUT_WALL_1"
    assert resolve("VOL.PUT_WALL_1", keys) is None                 # never into another section


def test_an_extra_field_copied_from_the_board_is_dropped_not_fatal():
    reply = _view(rationale="x " * 400, post=[{"k": "OBS", "to": None, "re": None, "refs": ["PX.SPOT"], "say": "ok",
                                               "c": "LOW"}])
    v = validate(reply, PriceView, MARKET)
    assert len(v.rationale) == 800 and v.post[0].say == "ok"


def test_the_team_charter_and_the_to_field_name_every_addressable_seat():
    """Q3: the shared rules say who is on the desk and what each owns, and a post's `to` field
    lists every seat the validator accepts."""
    from desk.agents.prompts import RULES
    from desk.agents.roles import AGENTS
    from desk.agents.schemas import Note

    to = Note.model_fields["to"].description
    for a in AGENTS:
        assert f"\n- {a}: " in RULES and a in to


def test_a_number_shortened_from_the_packet_passes_a_worked_out_one_does_not():
    """30 Oct: "my BULL calls at 23088-23107" for spot 23087.5 / 23107.3 was redacted; with 4 or
    more significant digits a copy cut or rounded to the digits written passes."""
    allowed = packet_numbers({"SPOT": [23107.3, 23087.5, 22809.35], "NOISE": 39.43, "SKEW": 1.34})
    assert foreign_numbers("my BULL calls at 23088-23107 were wrong; CPR 22809 held", allowed) == []
    assert foreign_numbers("spot 23109 next", allowed) == ["23109"]          # not within a unit of a value
    assert foreign_numbers("VWAP 1.35 normal moves away, 55 points", allowed) == ["1.35", "55"]  # short: exact only


def test_a_reply_that_fails_a_check_is_kept_whole_with_its_packet(tmp_path):
    from desk.agents.desk import _ask, set_fault_log
    log = tmp_path / "faults.jsonl"
    set_fault_log(log)
    try:
        bad = {"bias": "BULL", "conviction": "MED", "evidence": ["PX.SPOT"], "rationale": "Spot 26000 next."}
        dropped = []
        v = _ask(lambda s, u, j: json.dumps(bad), "sys", MARKET, PriceView, None, dropped=dropped)
        assert "26000" not in v.rationale
        with pytest.raises(AgentOutputError):
            _ask(lambda s, u, j: json.dumps(bad), "sys", MARKET, PriceView, None)   # strict: rejected twice
    finally:
        set_fault_log(None)
    rows = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()]
    assert [r["attempt"] for r in rows] == [1, 1, 2] and all(r["schema"] == "PriceView" for r in rows)
    assert all("26000" in r["reply"] for r in rows) and rows[0]["packet"] == MARKET   # as written, not redacted
    assert "redacted" in rows[0]["fault"][0] and "numbers not present" in rows[1]["fault"]
