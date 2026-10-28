"""Head-trader CLI for the interactive Claude Code session.

  python -m scripts.trader pending                 # show the open decision round
  python -m scripts.trader decide <request_id> --action ENTER --candidate <id> --size FULL \
         --thesis "..." --invalidation "..." [--inval "PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; ..."]
  python -m scripts.trader status                  # positions, P&L, kill-switch state

Mesh desk (read-only drill-down, and orders to the desk):
  python -m scripts.trader show agent chain        # notebook, latest read, watches
  python -m scripts.trader show thread m41         # the whole thread, refs as value then / now
  python -m scripts.trader show feature OC.PCR_OI  # the feature through the day
  python -m scripts.trader show board --since 10:30
  python -m scripts.trader show watches
  python -m scripts.trader order chain --task "Is PUT_WALL_1 still being added to?"
  python -m scripts.trader order vol --mandate "..." | --pause | --resume | --reset
  python -m scripts.trader order devil --challenge <candidate_id>
  python -m scripts.trader approve w1 w3 | all     # watches proposed before the open
  python -m scripts.trader drop w2

`decide` and `order` validate exactly like the desk does (schema, ids, no invented
numbers) and only write if they pass.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from desk.agents.handoff import DESK_DIR, pending_requests, write_decision
from desk.agents.schemas import AGENTS, TraderDecision
from desk.agents.validator import AgentOutputError, foreign_numbers, packet_numbers, validate
from desk.board import Board
from desk.history import SnapshotLog
from desk.watches import Watches

CAND_COLS = ["candidate_id", "strategy", "direction", "legs", "lots", "max_loss", "max_profit",
             "pop_pct", "ev_after_costs", "reward_risk", "score", "fits"]
ORDERS = ("task", "mandate", "pause", "resume", "reset", "challenge")


def _now() -> datetime:
    return datetime.now()


def _board() -> Board:
    return Board(DESK_DIR / "desk.db", _now().date())


def _snapshots() -> SnapshotLog:
    return SnapshotLog(DESK_DIR / "snapshots" / f"{_now():%Y-%m-%d}.jsonl")


def _views(views: dict) -> list[str]:
    lines = []
    for role, v in views.items():
        if isinstance(v, str):
            lines.append(f"  {role:<8} {v[:120]}")
            continue
        stance = next((v[k] for k in ("bias", "vol_view", "confirms_trend", "recommend_size") if k in v), "")
        extra = v.get("target_candidate_id") or v.get("support_strike_ref") or ""
        lines.append(f"  {role:<8} {stance:<13} {v['conviction']:<4} {extra} | {v['rationale']}"
                     f"  [evidence: {', '.join(v['evidence'])}]")
    return lines


def _mesh_view(r: dict, left: float) -> None:
    p = r["packet"]
    h = p["HEADER"]
    print(f"REQUEST {r['request_id']}   {h['KIND']}   time {h['TIME']}   snapshot {h['SNAP']}   {left:.0f}s left")
    print(f"TRIGGER  {'; '.join(h['TRIGGER'])}")
    print(f"DATA     {h['DATA_HEALTH']}")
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
    b = p.get("BRIEF")
    print(f"BRIEF ({b['t']} {b['id']})  {b['text']}" if b else "BRIEF  none yet")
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
    p = r["packet"]
    left = (datetime.fromisoformat(r["deadline"]) - datetime.now()).total_seconds()
    if "HEADER" in p:
        _mesh_view(r, left)
        _plan_and_candidates(r)
        return 0
    print(f"REQUEST {r['request_id']}   time {p.get('TIME')}   {left:.0f}s left")
    if r.get("rejected_previous_reply"):
        print(f"!! previous reply rejected: {r['rejected_previous_reply']}")
    print(f"REGIME  {json.dumps(p.get('REGIME'))}")
    print("ANALYSTS")
    print("\n".join(_views(p.get("ANALYSTS", {}))))
    print(f"OPEN POSITIONS  {p.get('OPEN_POSITIONS') or 'none'}")
    _plan_and_candidates(r)
    return 0


def _plan_and_candidates(r: dict) -> None:
    p = r["packet"]
    if p.get("DAY_PLAN"):
        print(f"DAY_PLAN  {json.dumps(p['DAY_PLAN'], separators=(',', ':'))}")
    else:
        print("DAY_PLAN  none (no morning brief today)")
    print(f"TRADER_STATE  {json.dumps(p.get('TRADER_STATE'), separators=(',', ':'))}")
    print("CANDIDATES (eligible; Python-computed)")
    for c in p.get("CANDIDATES", []):
        print("  " + "  ".join(f"{k}={c.get(k)}" for k in CAND_COLS))
    if not p.get("CANDIDATES"):
        print("  none -> NO_TRADE unless you request an exit")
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
    ids = {c["candidate_id"] for c in packet.get("CANDIDATES", [])} | set(packet.get("OPEN_POSITIONS", []))
    try:
        inval = parse_inval(args.inval)
    except ValueError as exc:
        print(f"REJECTED: {exc}")
        return 1
    decision = {"action": args.action, "candidate_id": args.candidate, "size_choice": args.size,
                "thesis": args.thesis, "invalidation": args.invalidation,
                "working_view": args.view, "watch": args.watch, "scenario_id": args.scenario,
                "inval": inval or None}
    decision = {k: v for k, v in decision.items() if v is not None or k == "candidate_id"}
    try:
        validate(decision, TraderDecision, packet, ids)
    except AgentOutputError as exc:
        print(f"REJECTED: {exc}")
        return 1
    write_decision(args.request_id, decision, DESK_DIR)
    print(f"decision written for {args.request_id}: {args.action} {args.candidate or ''}")
    return 0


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
    value = getattr(args, o)
    return _post_order(args.agent, o.upper() + (f": {value}" if isinstance(value, str) else ""))


def cmd_watch(args) -> int:
    return _post_order(None, f"{args.cmd.upper()}: {' '.join(args.ids)}")


def cmd_status(_args) -> int:
    path = DESK_DIR / "status.json"
    print(path.read_text(encoding="utf-8") if path.exists() else "desk not running (no status.json)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.trader")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pending").set_defaults(fn=cmd_pending)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    d = sub.add_parser("decide")
    d.add_argument("request_id")
    d.add_argument("--action", required=True, choices=["ENTER", "NO_TRADE", "EXIT_REQUEST"])
    d.add_argument("--candidate", default=None)
    d.add_argument("--size", default="NONE", choices=["FULL", "HALF", "NONE"])
    d.add_argument("--thesis", required=True)
    d.add_argument("--invalidation", required=True)
    d.add_argument("--view", default=None, help="working view carried to later rounds")
    d.add_argument("--watch", default=None, help="what to check next round")
    d.add_argument("--scenario", default=None, help="DAY_PLAN scenario id acted under")
    d.add_argument("--inval", default=None,
                   help="mesh desk: up to 3 conditions Python watches, e.g. 'PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 14.2'")
    d.set_defaults(fn=cmd_decide)
    sh = sub.add_parser("show")
    sh.add_argument("what", choices=["agent", "thread", "feature", "board", "watches"])
    sh.add_argument("name", nargs="?", default=None)
    sh.add_argument("--since", default=None, help="HH:MM, for show board")
    sh.add_argument("--history", action="store_true", help="accepted for show feature (always the day's series)")
    sh.set_defaults(fn=cmd_show)
    o = sub.add_parser("order")
    o.add_argument("agent")
    for name in ("task", "mandate", "challenge"):
        o.add_argument(f"--{name}", default=None)
    for name in ("pause", "resume", "reset"):
        o.add_argument(f"--{name}", action="store_true")
    o.set_defaults(fn=cmd_order)
    for name in ("approve", "drop"):
        w = sub.add_parser(name)
        w.add_argument("ids", nargs="+", help="watch ids, or 'all' (approve)")
        w.set_defaults(fn=cmd_watch)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
