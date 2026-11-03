"""Head-trader CLI for the interactive Claude Code session.

  python -m scripts.trader pending                 # show the open decision round
  python -m scripts.trader decide <request_id> --action ENTER --idea i3 --size FULL \
         --thesis "..." --invalidation "..." [--inval "PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; ..."]
  python -m scripts.trader decide <request_id> --action EXIT_REQUEST --candidate <open position id> ...
  python -m scripts.trader status                  # positions, P&L, kill-switch state

Mesh desk (read-only drill-down, and orders to the desk):
  python -m scripts.trader show agent chain        # notebook, latest read, watches
  python -m scripts.trader show thread m41         # the whole thread, refs as value then / now
  python -m scripts.trader show feature OC.PCR_OI  # the feature through the day
  python -m scripts.trader show board --since 10:30
  python -m scripts.trader show watches
  python -m scripts.trader show ideas              # every idea today: status, candidate, history
  python -m scripts.trader order chain --task "Is PUT_WALL_1 still being added to?"
  python -m scripts.trader order strategist --idea "An up-break only with fresh longs"
  python -m scripts.trader order vol --mandate "..." | --pause | --resume | --reset
  python -m scripts.trader order devil --challenge <idea id>
  python -m scripts.trader approve w1 w3 | all     # watches proposed before the open
  python -m scripts.trader drop w2
  python -m scripts.trader kill i3                 # drop an idea
  python -m scripts.trader arm i3                  # be asked about an idea now, before its trigger

`decide` and `order` validate exactly like the desk does (schema, ids, no invented
numbers) and only write if they pass.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from desk.agents.handoff import DESK_DIR, pending_requests, write_decision
from desk.agents.roles import AGENTS
from desk.agents.schemas import TraderDecision
from desk.agents.validator import AgentOutputError, foreign_numbers, packet_numbers, validate
from desk.board import Board
from desk.history import SnapshotLog
from desk.ideas import IdeaBook
from desk.watches import Watches

ORDERS = ("task", "mandate", "pause", "resume", "reset", "challenge", "idea", "plan")


def _now() -> datetime:
    return datetime.now()


def _board() -> Board:
    return Board(DESK_DIR / "desk.db", _now().date())


def _snapshots() -> SnapshotLog:
    return SnapshotLog(DESK_DIR / "snapshots" / f"{_now():%Y-%m-%d}.jsonl")


def _book(b: dict | None) -> None:
    if not b:
        return
    print(f"BOOK     day {b['DAY_PNL']} (realised {b['REALISED_TODAY']}, open {b['UNREALISED']})   "
          f"room to stop {b['ROOM_TO_STOP']} of {b['DAILY_STOP']}   risk room {b.get('RISK_ROOM')}   "
          f"max lots now {b.get('MAX_LOTS_NOW')}   losses in a row {b['CONSECUTIVE_LOSSES']}   "
          f"quotes {b.get('QUOTES', 'FEED')}"
          + (f"   HALTED: {b['HALTED']}" if b.get("HALTED") else ""))
    for cid, o in (b.get("OPEN") or {}).items():
        print(f"  open {cid} x{o['LOTS']} since {o['OPENED']}  net {o['NET_MTM']}  at stop {o.get('AT_STOP')}  "
              f"worst case {o['WORST_CASE']}"
              + ("" if o["QUOTED"] else "  (no two-sided quote)"))

def _mesh_view(r: dict, left: float) -> None:
    p = r["packet"]
    h = p["HEADER"]
    print(f"REQUEST {r['request_id']}   {h['KIND']}   time {h['TIME']}   snapshot {h['SNAP']}   {left:.0f}s left")
    print(f"TRIGGER  {'; '.join(h['TRIGGER'])}")
    print(f"DATA     {h['DATA_HEALTH']}")
    print(f"ENTRIES  {h.get('ENTRIES', 'OPEN')}")
    _book(p.get("BOOK"))
    if r.get("rejected_previous_reply"):
        print(f"!! previous reply rejected: {r['rejected_previous_reply']}")
    print("SINCE YOU LOOKED")
    for line in p.get("SINCE_YOU_LOOKED") or ["  nothing new"]:
        print(f"  {line}")
    d = p["DESK"]
    print(f"DESK  (coverage {d['COVERAGE']} of 4; an ENTER needs 3)")
    for s in ("price", "chain", "vol", "breadth"):
        v = d.get(s) or {}
        flag = "changed" if v.get("changed") else "same"
        extra = " PAUSED" if v.get("paused") else ""
        print(f"  {s:<8} {v.get('stance') or '-':<13} {v.get('c') or '-':<4} {v.get('t') or '--:--'} {flag:<7}{extra} | {v.get('view') or ''}")
    st = d.get("strategist")
    if st:
        print(f"  strategist {st.get('c') or '-':<4} {st.get('t')} {'changed' if st.get('changed') else 'same':<7} | {st.get('view')}")
    print(f"DESK_PLAN (the lead's working plan)  {_compact(p.get('DESK_PLAN'))}")
    b = p.get("BRIEF")
    print(f"BRIEF ({b['t']} {b['id']})  {b['text']}" if b else "BRIEF  none yet")
    f = p.get("DESK_FACTS")
    if f:
        print("DESK_FACTS  " + "  ".join(f"{k}: {json.dumps(v)}" for k, v in f.items()))
    print("DEVIL  " + (json.dumps(p["DEVIL"]) if p.get("DEVIL") else "none"))
    for w in p.get("WATCHES") or []:
        print(f"WATCH  {' '.join(str(x) for x in w)}")
    print(f"REGIME  {json.dumps(p.get('REGIME'))}")
    print(f"OPEN POSITIONS  {p.get('OPEN_POSITIONS') or 'none'}")


def cmd_pending(_args) -> int:
    reqs = pending_requests(DESK_DIR)
    if not reqs:
        print("No open decision round.")
        return 0
    r = reqs[-1]
    left = (datetime.fromisoformat(r["deadline"]) - datetime.now()).total_seconds()
    _mesh_view(r, left)
    _plan_and_candidates(r)
    return 0


def _compact(x) -> str:
    return json.dumps(x, separators=(",", ":"))


def _plan_and_candidates(r: dict) -> None:
    p = r["packet"]
    if p.get("DAY_CONTEXT"):
        print(f"DAY_CONTEXT (guidance, not rules)  {_compact(p['DAY_CONTEXT'])}")
    else:
        print("DAY_CONTEXT  none (no morning brief today)")
    if p.get("MOVE"):
        print(f"MOVE  {_compact(p['MOVE'])}")
    print(f"TRADER_STATE  {_compact(p.get('TRADER_STATE'))}")
    print("IDEAS (Python-built and priced; ENTER --idea takes an id whose enterable is true)")
    for i in p.get("IDEAS", []):
        print(f"  {i['id']} {i['thesis']} {i['family']} {i['direction']}  {i['status']} since {i.get('since')}  "
              f"enterable={i.get('enterable')}  matrix={i.get('matrix')}  by {i.get('by')} "
              f"thread {i.get('thread')}")
        print(f"     legs {_compact(i['legs'])}  why: {i['why']}")
        print(f"     trigger {_compact(i['trigger'])}  invalidation {_compact(i['invalidation'])}  "
              f"target {_compact(i['target'])}")
        print(f"     support {i.get('support', [])}  challenge {i.get('challenge', [])}  "
              f"unanswered {i.get('unanswered', [])}  devil {_compact(i.get('devil'))}")
        for t in i.get("discussion", []):
            print(f"       {t['t']} {t['from']} {t['kind']}: {t['say']}")
            if t.get("answer"):
                print(f"         {t['answer']['t']} {t['answer']['from']} answered: {t['answer']['say']}")
        print(f"     cand {_compact(i['cand'])}" if i.get("cand") else f"     no candidate: {i.get('issue')}")
    if not any(i.get("enterable") is True for i in p.get("IDEAS", [])):
        print("  no idea can be entered -> NO_TRADE unless you request an exit")
    print(f"full packet: {DESK_DIR / 'requests' / (r['request_id'] + '.json')}")


def parse_inval(text: str | None) -> list[dict]:
    """'PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 14.2' -> [{feature, op, threshold}, ...]"""
    out = []
    for part in (text or "").split(";"):
        part = part.strip()
        if not part:
            continue
        for op in ("<", ">"):
            if op in part:
                feature, _, threshold = part.partition(op)
                out.append({"feature": feature.strip(), "op": op, "threshold": threshold.strip()})
                break
        else:
            raise ValueError(f"cannot read {part!r}: use FEATURE < THRESHOLD or FEATURE > THRESHOLD")
    return out


def cmd_decide(args) -> int:
    path = DESK_DIR / "requests" / f"{args.request_id}.json"
    if not path.exists():
        print(f"unknown request {args.request_id}")
        return 1
    req = json.loads(path.read_text(encoding="utf-8"))
    if datetime.fromisoformat(req["deadline"]) < datetime.now():
        print("deadline passed; the desk already treated this round as NO_TRADE")
        return 1
    packet = req["packet"]
    ids = {i["id"] for i in packet.get("IDEAS", []) if i.get("enterable") is True} | set(packet.get("OPEN_POSITIONS", []))
    try:
        inval = parse_inval(args.inval)
    except ValueError as exc:
        print(f"REJECTED: {exc}")
        return 1
    decision = {"action": args.action, "candidate_id": args.candidate, "idea_id": args.idea, "size_choice": args.size,
                "thesis": args.thesis, "invalidation": args.invalidation,
                "working_view": args.view, "watch": args.watch, "plan_item": args.plan_item,
                "inval": inval or None, "approve": [r.strip() for r in args.approve.split(",") if r.strip()] or None}
    unknown = set(decision["approve"] or []) - {r["id"] for r in packet.get("RECS", [])}
    if unknown:
        print(f"REJECTED: no such recommendation in this round: {', '.join(sorted(unknown))}")
        return 1
    decision = {k: v for k, v in decision.items() if v is not None or k == "candidate_id"}
    raw = json.loads(json.dumps(decision))
    try:
        validate(decision, TraderDecision, packet, ids)
    except AgentOutputError as exc:
        print(f"REJECTED: {exc}")
        _keep_fault(args.request_id, str(exc), raw)
        return 1
    write_decision(args.request_id, decision, DESK_DIR)
    print(f"decision written for {args.request_id}: {args.action} {args.idea or args.candidate or ''}")
    return 0


def _keep_fault(request_id: str, fault: str, decision: dict) -> None:
    """A rejected decision, whole, next to the agents' faults (the packet is the request file)."""
    try:
        path = DESK_DIR / "faults" / f"{datetime.now():%Y-%m-%d}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {"ts": datetime.now().isoformat(timespec="seconds"), "schema": "TraderDecision (decide)",
               "request": request_id, "fault": fault, "reply": decision}
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
    except OSError:
        pass


# --- mesh desk: drill-down -------------------------------------------------------------

def _latest_packet() -> dict:
    """The newest request's packet (answered or not), else the latest snapshot: what an order's
    numbers are checked against."""
    reqs = sorted((DESK_DIR / "requests").glob("*.json"))
    if reqs:
        return json.loads(reqs[-1].read_text(encoding="utf-8"))["packet"]
    latest = _snapshots().latest
    return latest["v"] if latest else {}


def _fmt_msg(m: dict, now_values: dict) -> str:
    refs = ", ".join(f"{f}={v} (now {now_values.get(f)})" for f, v in m["refs"].items())
    head = f"{m['id']} {m['t'][11:16]} {m['f']}->{m['to'] or 'desk'} {m['k']}" + (f" re {m['re']}" if m["re"] else "")
    return f"{head}: {m['say']}" + (f"  [{refs}]" if refs else "")


def cmd_show(args) -> int:
    b = _board()
    latest = _snapshots().latest
    now_values = latest["v"] if latest else {}
    if args.what == "agent":
        nb = b.notebook(args.name)
        print(json.dumps(nb, indent=2) if nb else f"no notebook for {args.name} today")
        for w in Watches(DESK_DIR / "desk.db", _now().date()).all(owner=args.name):
            print(f"watch {w.describe()} {w.status} {w.note}")
        mine = [m for m in b.messages() if m["f"] == args.name][-3:]
        for m in mine:
            print(_fmt_msg(m, now_values))
    elif args.what == "thread":
        msg = b.message(args.name)
        if msg is None:
            print(f"unknown message {args.name}")
            return 1
        th = next((t for t in b.threads() if t["id"] == msg["thread"]), {})
        print(f"thread {msg['thread']} [{th.get('status')}] {th.get('state') or th.get('topic')}")
        for m in b.messages(thread=msg["thread"]):
            print("  " + _fmt_msg(m, now_values))
    elif args.what == "feature":
        log = _snapshots()
        for r in log.items:
            if args.name in r["v"]:
                print(f"{r['t']:%H:%M}  {r['v'][args.name]}")
    elif args.what == "board":
        since = None
        if args.since:
            h, m = map(int, args.since.split(":"))
            since = _now().replace(hour=h, minute=m, second=0, microsecond=0)
        for m in b.messages(since=since):
            print(_fmt_msg(m, now_values))
    elif args.what == "watches":
        for w in Watches(DESK_DIR / "desk.db", _now().date()).all():
            print(f"{w.describe():<50} {w.owner:<8} {w.status:<8} {w.priority:<8} fired {w.fired or '-'}  {w.note}")
    elif args.what == "ideas":
        for i in IdeaBook(DESK_DIR / "desk.db", _now().date()).all():
            s = i.spec
            print(f"{i.id} {s['thesis']} {s['family']} {i.status} since {i.since} (born {i.born[11:16]}, thread {i.thread})"
                  f"  {s['why']}")
            c = i.cand
            if c:
                print(f"   cand {c['candidate_id']} x{c['lots']} max loss {c['max_loss']} today {_compact(c['today'])}")
            for t, st, note in i.history:
                print(f"   {t} {st}: {note}")
            if i.pnl is not None:
                print(f"   entered as {i.position}: net {i.pnl}")
    return 0


# --- mesh desk: orders --------------------------------------------------------------------

def _post_order(to: str | None, say: str) -> int:
    bad = foreign_numbers(say, packet_numbers(_latest_packet()))
    if bad:
        print(f"REJECTED: numbers not present in the packet: {bad}")
        return 1
    mid = _board().post("opus", "ORDER", say, _now(), to=to)
    print(f"order {mid} posted: {say}")
    return 0


def cmd_order(args) -> int:
    if args.agent not in AGENTS or args.agent == "opus":
        print(f"unknown agent {args.agent}")
        return 1
    given = [o for o in ORDERS if getattr(args, o) not in (None, False)]
    if len(given) != 1:
        print(f"give exactly one of --{', --'.join(ORDERS)}")
        return 1
    o = given[0]
    if o == "challenge" and args.agent != "devil":
        print("--challenge goes to the devil")
        return 1
    if o == "idea" and args.agent != "strategist":
        print("--idea goes to the strategist")
        return 1
    if o == "plan" and args.agent != "lead":
        print("--plan goes to the lead, who keeps the desk plan")
        return 1
    value = getattr(args, o)
    return _post_order(args.agent, o.upper() + (f": {value}" if isinstance(value, str) else ""))


def cmd_watch(args) -> int:
    """approve / drop (watches), kill / arm (ideas): applied by the desk at its next minute."""
    return _post_order(None, f"{args.cmd.upper()}: {' '.join(args.ids)}")


def cmd_status(_args) -> int:
    path = DESK_DIR / "status.json"
    if not path.exists():
        print("desk not running (no status.json)")
        return 1
    from desk.clock import now_ist
    from datetime import datetime
    status = json.loads(path.read_text(encoding="utf-8"))
    age = (now_ist() - datetime.fromisoformat(status["time"])).total_seconds()
    status["heartbeat_age_s"] = round(age, 1)
    status["process_status"] = "RESPONDING" if 0 <= age <= 60 else "STALE_OR_STOPPED"
    print(json.dumps(status, indent=2))
    return 0 if status["process_status"] == "RESPONDING" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.trader")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pending").set_defaults(fn=cmd_pending)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    d = sub.add_parser("decide")
    d.add_argument("request_id")
    d.add_argument("--action", required=True, choices=["ENTER", "NO_TRADE", "EXIT_REQUEST"])
    d.add_argument("--candidate", default=None, help="EXIT_REQUEST: the open position's candidate id")
    d.add_argument("--idea", default=None, help="ENTER: the id of an enterable idea, e.g. i3")
    d.add_argument("--size", default="NONE", choices=["ONE", "TWO", "THREE", "NONE"],
                   help="ENTER: lots by conviction (ONE normal, TWO decent, THREE very confident)")
    d.add_argument("--thesis", required=True)
    d.add_argument("--invalidation", required=True)
    d.add_argument("--view", default=None, help="working view carried to later rounds")
    d.add_argument("--watch", default=None, help="what to check next round")
    d.add_argument("--plan-item", default=None, help="the DESK_PLAN or DAY_CONTEXT watch id acted on")
    d.add_argument("--approve", default="", help="the trade manager's RECS to carry out, e.g. r2,r3 (the rest shown "
                                                 "are rejected)")
    d.add_argument("--inval", default=None,
                   help="mesh desk: up to 3 conditions Python watches, e.g. 'PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 14.2'")
    d.set_defaults(fn=cmd_decide)
    sh = sub.add_parser("show")
    sh.add_argument("what", choices=["agent", "thread", "feature", "board", "watches", "ideas"])
    sh.add_argument("name", nargs="?", default=None)
    sh.add_argument("--since", default=None, help="HH:MM, for show board")
    sh.add_argument("--history", action="store_true", help="accepted for show feature (always the day's series)")
    sh.set_defaults(fn=cmd_show)
    o = sub.add_parser("order")
    o.add_argument("agent")
    for name in ("task", "mandate", "challenge", "idea", "plan"):
        o.add_argument(f"--{name}", default=None)
    for name in ("pause", "resume", "reset"):
        o.add_argument(f"--{name}", action="store_true")
    o.set_defaults(fn=cmd_order)
    for name in ("approve", "drop"):
        w = sub.add_parser(name)
        w.add_argument("ids", nargs="+", help="watch ids, or 'all' (approve)")
        w.set_defaults(fn=cmd_watch)
    for name in ("kill", "arm"):
        w = sub.add_parser(name)
        w.add_argument("ids", nargs="+", help="idea ids, e.g. i3")
        w.set_defaults(fn=cmd_watch)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
