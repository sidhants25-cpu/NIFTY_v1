import json
from datetime import datetime

import pytest

from desk.agents.conductor import Conductor, MeshConfig, Trigger
from desk.agents.mesh import EMPTY, Mesh
from desk.agents.schemas import PriceView
from desk.agents.validator import AgentOutputError, validate
from desk.board import Board, ThreadLimit
from desk.history import SnapshotLog
from desk.watches import Watches
from desk.ideas import IdeaBook
from tests.test_agents import ENTER, MARKET, NOW, ROLE_MARKERS, VIEWS, armed, fake_trader, offers


def board(tmp_path, day=NOW.date()):
    return Board(tmp_path / "desk.db", day, export_dir=tmp_path / "board")


def at(hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return NOW.replace(hour=h, minute=m)


def test_threads_replies_and_export(tmp_path):
    b = board(tmp_path)
    m1 = b.post("chain", "CLAIM", "Puts defended.", at("10:00"), refs={"OC.PCR_OI": 1.18}, c="MED")
    m2 = b.post("price", "CHALLENGE", "Spot is below VWAP.", at("10:05"), to="chain", re=m1)
    m3 = b.post("breadth", "OBS", "Banks lead.", at("10:06"))
    assert (m1, m2, m3) == ("m1", "m2", "m3")
    assert b.message(m2)["thread"] == m1 and b.message(m3)["thread"] == m3
    assert b.threads(member="price")[0]["members"] == ["chain", "price"]
    assert b.message(m1)["refs"] == {"OC.PCR_OI": 1.18}
    lines = (tmp_path / "board" / "2026-10-28.jsonl").read_text().splitlines()
    assert [json.loads(l)["id"] for l in lines] == ["m1", "m2", "m3"]
    with pytest.raises(KeyError):
        b.post("price", "ANSWER", "x", at("10:07"), re="m99")
    b.set_thread(m1, status="SETTLED", state="Puts held.")
    assert b.threads(status="SETTLED")[0]["state"] == "Puts held."


def test_question_limit_per_thread_per_hour(tmp_path):
    b = board(tmp_path)
    root = b.post("price", "ASK", "Do banks confirm?", at("10:00"), to="breadth")
    b.post("breadth", "ANSWER", "Yes.", at("10:02"), to="price", re=root)
    b.post("price", "ASK", "Still?", at("10:20"), to="breadth", re=root)
    b.post("price", "ASK", "And now?", at("10:40"), to="breadth", re=root)
    with pytest.raises(ThreadLimit):
        b.post("price", "ASK", "Again?", at("10:50"), to="breadth", re=root)
    b.post("price", "ASK", "An hour on?", at("11:01"), to="breadth", re=root)  # the first ask fell out of the hour


def test_inbox_skips_unanswered_claims_and_keeps_last_messages(tmp_path):
    b = board(tmp_path)
    b.post("chain", "CLAIM", "Puts defended.", at("10:00"))
    assert b.inbox("chain") == [] and b.inbox("price") == []
    obs = b.post("vol", "OBS", "VIX turning up.", at("10:01"))
    assert [t["thread"] for t in b.inbox("price")] == [obs]          # desk-wide OBS reaches everyone
    b.post("price", "CHALLENGE", "Spot below VWAP.", at("10:02"), to="chain", re="m1")
    assert {t["thread"] for t in b.inbox("chain")} == {"m1", obs}
    for i in range(7):
        b.post("vol", "OBS", f"note {i}", at("10:10"), re=obs)
    box = {t["thread"]: t for t in b.inbox("price", keep=6)}
    assert "msgs" not in box["m1"] and len(box[obs]["msgs"]) == 6   # older thread shown by its summary
    assert box["m1"]["topic"] == "Puts defended." and "topic" not in box[obs]
    box = {t["thread"]: t for t in b.inbox("chain", keep=6)}
    assert [m["k"] for m in box["m1"]["msgs"]] == ["CHALLENGE"]     # what is addressed to it stays in


def test_inbox_drops_threads_already_read_unless_a_question_is_owed(tmp_path):
    b = board(tmp_path)
    obs = b.post("vol", "OBS", "VIX turning up.", at("10:00"))
    ask = b.post("price", "ASK", "Do puts hold?", at("10:01"), to="chain")
    assert {t["thread"] for t in b.inbox("chain", read={obs, ask})} == {ask}   # read, but still owes an answer
    ans = b.post("chain", "ANSWER", "Yes.", at("10:02"), to="price", re=ask)
    assert b.inbox("chain", read={obs, ask}) == []
    assert [t["thread"] for t in b.inbox("price", read={obs, ask})] == [ask]   # the asker sees the answer once
    assert b.inbox("price", read={obs, ask, ans}) == []
    assert [t["thread"] for t in b.inbox("price")] == [obs, ask]


def test_inbox_shows_a_named_message_whatever_else_is_waiting(tmp_path):
    b = board(tmp_path)
    ch = b.post("devil", "CHALLENGE", "The stop is noise.", at("10:00"), to="strategist")
    for i in range(10):
        b.post("vol", "OBS", f"note {i}", at("10:01"), to="strategist")
    shown = [m["id"] for t in b.inbox("strategist", keep=6, wanted=[ch]) for m in t.get("msgs", [])]
    assert ch in shown and len(shown) == 6
    b.set_thread(ch, status="SETTLED")                                # even on a thread the lead settled
    assert ch in [m["id"] for t in b.inbox("strategist", wanted=[ch], read=[ch]) for m in t.get("msgs", [])]


def test_settling_a_thread_does_not_hide_what_was_sent_to_the_agent(tmp_path):
    b = board(tmp_path)
    ask = b.post("strategist", "ASK", "Does the wall hold?", at("10:00"), to="chain")
    ans = b.post("chain", "ANSWER", "It holds.", at("10:01"), to="strategist", re=ask)
    other = b.post("vol", "SUPPORT", "Agreed, chain.", at("10:02"), to="chain", re=ans)
    b.set_thread(ask, status="SETTLED")
    assert [m["id"] for t in b.inbox("strategist") for m in t.get("msgs", [])] == [ans]   # not vol's note to chain
    assert b.inbox("strategist", read=[ans]) == []                    # once read, a settled thread stays quiet
    assert b.inbox("price") == []                                     # and nobody else is pulled in
    assert [m["id"] for t in b.inbox("chain", read=[ask]) for m in t.get("msgs", [])] == [other]
    assert b.inbox("strategist", closed=[ask]) == []                  # an ended idea's thread stays out


def test_inbox_puts_what_is_addressed_to_the_agent_before_noise(tmp_path):
    b = board(tmp_path)
    ask = b.post("chain", "ASK", "Does the VWAP break hold?", at("10:00"), to="price")
    for i in range(8):
        b.post("python", "OBS", f"i1 note {i}", at("10:01"))
    agent = b.post("vol", "OBS", "VIX turning up.", at("10:02"))
    shown = [m["id"] for t in b.inbox("price", keep=2) for m in t.get("msgs", [])]
    assert shown == [ask, agent]                                      # Python's notes wait


def test_inbox_keeps_a_message_unread_until_it_has_been_shown(tmp_path):
    b = board(tmp_path)
    notes = [b.post("vol", "OBS", f"note {i}", at("10:00"), to="price") for i in range(8)]
    first = [m["id"] for t in b.inbox("price", keep=6) for m in t.get("msgs", [])]
    assert len(first) == 6
    second = [m["id"] for t in b.inbox("price", keep=6, read=first) for m in t.get("msgs", [])]
    assert set(notes) - set(first) <= set(second)                     # the other two come next


def test_inbox_leaves_out_threads_of_ended_ideas(tmp_path):
    b = board(tmp_path)
    idea = b.post("strategist", "IDEA", "i1 BREAKOUT_UP", at("10:00"))
    assert [t["thread"] for t in b.inbox("price")] == [idea]
    assert b.inbox("price", closed={idea}) == []



def test_a_watch_notice_stays_out_of_its_owners_inbox(tmp_path):
    b = board(tmp_path)
    w = b.post("python", "OBS", "Watch PX.SPOT < PX.VWAP fired. Bull view wrong below VWAP.", at("10:00"), to="price")
    assert b.inbox("price") == []                                    # the owner reads it in its WAKE
    assert [m["id"] for m in b.messages()] == [w]                     # still on the board
    idea = b.post("python", "OBS", "i1 ARMED.", at("10:01"))          # other Python notes still reach it
    assert [t["thread"] for t in b.inbox("price")] == [idea]
    b.post("chain", "ASK", "Does the VWAP break hold?", at("10:02"), to="price", re=w)
    box = {t["thread"]: t for t in b.inbox("price")}
    assert [m["k"] for m in box[w]["msgs"]] == ["ASK"]                # a reply on its thread still shows
    late = b.post("python", "OBS", "Watch OC.PCR_OI < 0.9 fired.", at("10:03"))   # a desk-wide one is not the owner's
    assert late in {t["thread"] for t in b.inbox("price")}

def test_notebooks_and_summary_survive_a_restart(tmp_path):
    b = board(tmp_path)
    b.save_notebook("price", {"stance": "BULL", "c": "MED"}, at("10:00"))
    b.set_desk_plan({"story": "Quiet open.", "items": []}, at("10:00"))
    b.reject("vol", "numbers not present in packet", at("10:00"))
    b.close()
    b = board(tmp_path)
    assert b.notebook("price") == {"stance": "BULL", "c": "MED"} and b.desk_plan()["story"] == "Quiet open."
    assert b.rejects()[0]["agent"] == "vol" and b.notebook("chain") == {}
    assert board(tmp_path / "other", day=NOW.date().replace(day=29)).notebook("price") == {}


def test_short_form_ids_resolve_to_full_paths():
    price_packet = {k: MARKET[k] for k in ("PX", "BR_SUMMARY")}
    price_packet["REGIME"] = {**MARKET["REGIME"], "TREND_VOTES": {"BR": {"PCT_ADVANCING": 1}}}
    view = {"bias": "BULL", "conviction": "MED", "evidence": ["BR.PCT_ADVANCING", "VWAP"], "rationale": "Broad."}
    out = validate(view, PriceView, price_packet)
    assert out.evidence == ["BR_SUMMARY.PCT_ADVANCING", "PX.VWAP"]
    with pytest.raises(AgentOutputError, match="unknown feature"):
        validate({**view, "evidence": ["OC.PCR_OI"]}, PriceView, price_packet)


def test_posts_are_validated_like_the_view():
    view = {"bias": "BULL", "conviction": "MED", "evidence": ["PX.VWAP"], "rationale": "Above VWAP.",
            "hypotheses": [{"text": "Holds above VWAP", "kill_ref": "VWAP"}],
            "post": [{"k": "CHALLENGE", "to": "chain", "re": "m4", "refs": ["PCR_OI"], "say": "PCR 1.18 is stale."}]}
    out = validate(view, PriceView, MARKET, message_ids={"m4"})
    assert out.post[0].refs == ["OC.PCR_OI"] and out.hypotheses[0].kill_ref == "PX.VWAP"
    with pytest.raises(AgentOutputError, match="unknown message"):
        validate(view, PriceView, MARKET, message_ids=set())
    bad = {**view, "post": [{**view["post"][0], "say": "PCR will hit 1.4."}]}
    with pytest.raises(AgentOutputError, match="numbers"):
        validate(bad, PriceView, MARKET, message_ids={"m4"})
    for note, err in (({"k": "ASK", "say": "?"}, "needs to"), ({"k": "SUPPORT", "say": "yes"}, "needs re"),
                      ({"k": "ORDER", "say": "go"}, "not allowed"), ({"k": "OBS", "to": "boss", "say": "hi"}, "recipient")):
        with pytest.raises(AgentOutputError, match=err):
            validate({**view, "post": [note]}, PriceView, MARKET, message_ids={"m4"})


def analyst_with(extra: dict, seen: dict):
    def t(system, user, schema):
        role = next(r for r, marker in ROLE_MARKERS.items() if f"Role: {marker}" in system)
        seen[role] = json.loads(user.split("\n\nYour previous reply")[0])
        return json.dumps({**VIEWS[role], **extra.get(role, {})})
    return t


def request(b, mesh, analyst, market, t, tmp_path):
    """One head-trader request: stale specialists refresh, the devil attacks, the head trader decides."""
    b.put("opening_opus", t.isoformat())
    book = IdeaBook(tmp_path / "desk.db", t.date())         # no board: the idea has no thread here
    if not book.all():
        armed(book, t)
    c = Conductor(b, mesh, Watches(tmp_path / "desk.db", t.date()), analyst, fake_trader(ENTER), None, MeshConfig(),
                  ideas=book)
    return c.decide(Trigger("DECISION", ["TEST"]), market, offers(book), set(), t)


def test_requests_keep_reviews_notebooks_and_messages(tmp_path):
    b = board(tmp_path)
    snaps = SnapshotLog()
    snaps.append(at("10:44"), MARKET)
    mesh = Mesh(b, snaps)
    seen: dict = {}
    first = {"price": {"hypotheses": [{"text": "Trend holds", "kill_ref": "PX.VWAP"}]}}
    request(b, mesh, analyst_with(first, seen), MARKET, at("10:45"), tmp_path)
    # Nothing yet, and each empty section says so rather than being left out.
    assert seen["price"]["DESK"] == {"WAKE": ["REFRESH: the head trader is about to decide"], **EMPTY}
    nb = b.notebook("price")
    assert nb["stance"] == "BULL" and nb["review"] == "S1044" and nb["hyp"] == [["Trend holds", "PX.VWAP"]]
    assert b.notebook("devil")["stance"] == "OBJECTS"
    kinds = [(m["f"], m["k"]) for m in b.messages()]
    assert kinds[-1] == ("opus", "DECISION") and kinds.count(("chain", "CLAIM")) == 1
    chain_claim = b.notebook("chain")["msg"]

    moved = json.loads(json.dumps(MARKET))
    moved["OC"]["PCR_OI"], moved["PX"]["VWAP"] = 0.92, 25530.0
    snaps.append(at("10:59"), moved)
    second = {"price": {"post": [{"k": "CHALLENGE", "to": "chain", "re": chain_claim, "refs": ["VWAP"],
                                  "say": "Spot 25512.35 is now below VWAP 25530.0; buyers are not there."}]}}
    request(b, mesh, analyst_with(second, seen), moved, at("11:00"), tmp_path)
    desk = seen["chain"]["DESK"]
    assert desk["NOTEBOOK"]["stance"] == "BULL" and desk["SINCE_LAST_REVIEW"]["OC.PCR_OI"] == [1.18, 0.92, -0.26]
    assert desk["TAPE"]["price"][:3] == ["BULL", "MED", "10:45"] and "chain" not in desk["TAPE"]
    assert seen["price"]["DESK"]["NOTEBOOK"]["hyp"] == [["Trend holds", "PX.VWAP"]]   # kept when not resent
    challenge = [m for m in b.messages() if m["k"] == "CHALLENGE"][0]
    assert challenge["re"] == chain_claim and challenge["refs"] == {"PX.VWAP": 25530.0}

    request(b, mesh, analyst_with({}, seen), moved, at("11:15"), tmp_path)
    thread = seen["chain"]["DESK"]["INBOX"][0]
    assert thread["thread"] == chain_claim and thread["msgs"][-1]["refs"] == {"PX.VWAP": 25530.0}  # unchanged: one value
    assert thread["msgs"][0]["refs"]["OC.PCR_OI"] == [1.18, 0.92, -0.26]   # value then, value now, change
    assert [t["thread"] for t in seen["price"]["DESK"]["INBOX"]] == [chain_claim]


def test_bad_post_is_dropped_the_read_kept_and_the_drop_logged(tmp_path):
    b = board(tmp_path)
    mesh = Mesh(b)
    bad = {"vol": {"post": [{"k": "ANSWER", "re": "m77", "say": "Yes."}]}}
    r = request(b, mesh, analyst_with(bad, {}), MARKET, at("10:45"), tmp_path)
    assert "vol" in r.views and "unknown message" in b.rejects()[0]["error"]
    assert b.rejects()[0]["error"].startswith("kept; dropped")
    assert b.notebook("vol").get("stance") and not b.notebook("vol").get("failure")


def test_unusable_reply_still_abstains_and_is_logged(tmp_path):
    b = board(tmp_path)
    mesh = Mesh(b)
    bad = {"vol": {"evidence": ["VOL.MADE_UP"]}}
    r = request(b, mesh, analyst_with(bad, {}), MARKET, at("10:45"), tmp_path)
    assert "vol" not in r.views and "no known feature id" in b.notebook("vol")["failure"]["reason"]
    assert not b.notebook("vol").get("stance") and "price" in b.notebooks()


def test_two_processes_posting_never_reuse_an_id(tmp_path):
    # The desk and scripts.trader each open the board; posts at the same moment must not clash.
    import threading

    boards = [Board(tmp_path / "desk.db", NOW.date()) for _ in range(2)]
    ids, errors = [], []

    def post(b, who):
        for i in range(40):
            try:
                ids.append(b.post(who, "OBS", f"note {i}", at("10:00")))
            except Exception as exc:          # noqa: BLE001
                errors.append(exc)

    threads = [threading.Thread(target=post, args=(b, w)) for b, w in zip(boards, ("price", "opus"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(ids) == 80 and len(set(ids)) == 80


def test_board_and_watches_share_one_connection(tmp_path):
    from desk.db import DeskDB

    db = DeskDB(tmp_path / "desk.db")
    b, w = Board(db, NOW.date()), Watches(db, NOW.date())
    b.post("price", "OBS", "Spot above VWAP.", at("10:00"))
    w.add("price", "PX.SPOT", "<", {"PX.SPOT": 25500.0, "PX.VWAP": 25480.0}, at("10:00"), thr_ref="PX.VWAP")
    b.close(), w.close()                      # neither closes the shared connection
    assert b.messages()[0]["say"] == "Spot above VWAP." and w.all()[0].feature == "PX.SPOT"
    db.close()


def test_then_now_carries_the_change_for_numbers_only():
    from desk.agents.mesh import then_now
    assert then_now(1.18, 0.92) == [1.18, 0.92, -0.26]
    assert then_now(1200, 1500) == [1200, 1500, 300]
    assert then_now("RANGE", "UP") == ["RANGE", "UP"] and then_now(None, 3.0) == [None, 3.0]
