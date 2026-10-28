"""Head-trader CLI for the interactive Claude Code session.

  python -m scripts.trader pending                 # show the open decision round
  python -m scripts.trader build "S4 BULL: SELL PE OC.PUT_WALLS.PUT_WALL_1; BUY PE W2"   # price a ticket
  python -m scripts.trader decide <request_id> --action ENTER --trade "<ticket>" --size FULL \
         --thesis "..." --invalidation "..." [--inval "PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; ..."]
  python -m scripts.trader decide <request_id> --action EXIT_REQUEST --candidate <open id> ...
  python -m scripts.trader status                  # positions, P&L, kill-switch state

A ticket names the structure, direction and each leg's strike by reference (desk.ticket):
  "S3 BULL: BUY CE ATM; SELL CE OC.CALL_WALLS.CALL_WALL_1"    "S1" (default construction)
Python builds it on the request's snapshot (strikes, executable prices, lots, costs, POP, EV)
and refuses one it may not enter; the desk builds the same package when it executes.

Mesh desk (read-only drill-down, and orders to the desk):
  python -m scripts.trader show agent chain        # notebook, latest read, watches
  python -m scripts.trader show thread m41         # the whole thread, refs as value then / now
  python -m scripts.trader show feature OC.PCR_OI  # the feature through the day
  python -m scripts.trader show market OC          # a section of the request's snapshot (all: no section)
  python -m scripts.trader show board --since 10:30
  python -m scripts.trader show watches
  python -m scripts.trader order chain --task "Is PUT_WALL_1 still being added to?"
  python -m scripts.trader order vol --mandate "..." | --pause | --resume | --reset
  python -m scripts.trader order devil --challenge "<ticket>"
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

from desk import ticket as tk
from desk.agents.handoff import DESK_DIR, pending_requests, write_decision
from desk.agents.roles import AGENTS, SPECIALISTS
from desk.agents.schemas import TraderDecision
from desk.agents.validator import AgentOutputError, check_ticket, flatten, foreign_numbers, packet_numbers, validate
from desk.board import Board
from desk.costs import load_costs
from desk.history import SnapshotLog
from desk.watches import Watches

ORDERS = ("task", "mandate", "pause", "resume", "reset", "challenge")


def _now() -> datetime:
    return datetime.now()


def _board() -> Board:
    return Board(DESK_DIR / "desk.db", _now().date())


def _snapshots() -> SnapshotLog:
    return SnapshotLog(DESK_DIR / "snapshots" / f"{_now():%Y-%m-%d}.jsonl")


def _j(x) -> str:
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False)


def _view(r: dict, left: float) -> None:
    """The head trader's packet, one line per item. Every number is the desk's."""
    p = r["packet"]
    h = p["HEADER"]
    print(f"REQUEST {r['request_id']}   {h['KIND']}   {h['TIME']}   {left:.0f}s left   data {h['DATA']}")
    print(f"TRIGGER  {'; '.join(h['TRIGGER'])}")
    print(f"ENTRIES  {h['ENTRIES']}")
    if r.get("rejected_previous_reply"):
        print(f"!! previous reply rejected: {r['rejected_previous_reply']}")
    b = p.get("BOOK")
    if b:
        print(f"BOOK     day {b.get('DAY_PNL')} (realised {b.get('REALISED_TODAY')})   room to stop {b.get('ROOM_TO_STOP')}"
              f"   to target {b.get('TO_TARGET')}   losses in a row {b.get('CONSECUTIVE_LOSSES')}"
              + (f"   quotes {b['QUOTES']}" if b.get("QUOTES", "FEED") != "FEED" else "")
              + (f"   HALTED: {b['HALTED']}" if b.get("HALTED") else ""))
    for cid, o in (p.get("POSITIONS") or {}).items():
        print(f"  open {cid} x{o.get('LOTS')} since {o.get('OPENED')}  net {o.get('NET_MTM')}  worst {o.get('WORST_CASE')}"
              + ("" if o.get("QUOTED", True) else "  (no two-sided quote)")
              + f"\n       thesis: {o.get('thesis')}  | inval: {o.get('inval')}")
    print(f"TAPE     {'  '.join(f'{k}={v}' for k, v in (p.get('TAPE') or {}).items())}")
    print(f"REGIME   {_j(p.get('REGIME'))}")
    d = p.get("DESK") or {}
    print(f"DESK     coverage {d.get('COVERAGE')} of 4 (ENTER needs 3)   size {d.get('SIZE', '-')}")
    for s in SPECIALISTS:
        r = d.get(s)
        if not r:
            print(f"  {s:<8} no read yet")
            continue
        flags = ("new " if r.get("new") else "") + ("" if r.get("fresh") else "STALE ") + ("PAUSED" if r.get("paused") else "")
        print(f"  {s:<8} {r.get('stance') or '-':<13} {r.get('c') or '-':<4} {r.get('t') or '--:--'} {r.get('msg') or ''} "
              f"{flags.strip()}\n           {r.get('headline') or ''}")
        if r.get("why"):
            print(f"           why: {r['why']}")
        extra = {k: r[k] for k in ("evidence", "hyp", "fav", "avoid", "sup", "res", "positioning", "leaders",
                                   "event_flags", "recommend_size", "mandate") if r.get(k)}
        if extra:
            print(f"           {_j(extra)}")
    if d.get("TALLY"):
        print(f"  tally   {'   '.join(f'{k}: {v}' for k, v in d['TALLY'].items())}")
    for kind, rows in (d.get("LEVELS") or {}).items():
        print(f"  {'support' if kind == 'S' else 'resist.'} " + "   ".join(f"{f}={v} ({who})" for f, v, who in rows))
    br = p.get("BRIEF")
    if br:
        print(f"BRIEF    ({br.get('t')}) {br.get('agree', '')}")
        if br.get("desk_so_far"):
            print(f"  so far {br['desk_so_far']}")
        for topic, yes, no, msgs in br.get("splits", []):
            print(f"  split  {topic}: {', '.join(yes)} vs {', '.join(no)}  {' '.join(msgs)}")
        if br.get("open"):
            print(f"  unanswered {' '.join(br['open'])}")
    idea = p.get("IDEA")
    if idea:
        print(f"IDEA     ({idea.get('t')}) {idea['ticket']}   {idea.get('why') or ''}")
        if idea.get("error"):
            print(f"  cannot build: {idea['error']}")
        else:
            print(f"  {idea['id']}  {'; '.join(idea['legs'])}  lots {idea['lots']}  net {idea['net']}  max loss "
                  f"{idea['max_loss']}  max profit {idea['max_profit']}  rr {idea['rr']}  pop {idea['pop']}  ev {idea['ev']}")
            for why in idea.get("cannot", []):
                print(f"  CANNOT ENTER: {why}")
            for n in idea.get("notes", []):
                print(f"  note: {n}")
    dv = p.get("DEVIL")
    if isinstance(dv, dict):
        print(f"DEVIL    on {dv.get('on')} ({dv.get('c')}): {dv.get('says')}   weak point {dv.get('ref')} = {dv.get('ref_now')}")
        if dv.get("why"):
            print(f"         why: {dv['why']}")
    else:
        print(f"DEVIL    {dv or 'none'}")
    for line in p.get("SINCE_YOU_LOOKED") or []:
        print(f"SINCE    {line}")
    for w in p.get("WATCHES") or []:
        print(f"WATCH    {' '.join(str(x) for x in w)}")
    print(f"PLAN     {_j(p['PLAN']) if p.get('PLAN') else 'none (no morning brief today)'}")
    print(f"ME       {_j(p.get('ME'))}")
    print("drill down: show market <SECTION> | show feature <id> | show agent <name> | show thread <m id>")


def cmd_pending(_args) -> int:
    reqs = pending_requests(DESK_DIR)
    if not reqs:
        print("No open decision round.")
        return 0
    r = reqs[-1]
    left = (datetime.fromisoformat(r["deadline"]) - datetime.now()).total_seconds()
    _view(r, left)
    return 0


def _request(request_id: str | None) -> dict | None:
    """A request by id, else the open one."""
    if request_id:
        path = DESK_DIR / "requests" / f"{request_id}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    reqs = pending_requests(DESK_DIR)
    return reqs[-1] if reqs else None


def _against(req: dict) -> dict:
    """What a reply is checked against: the packet plus the snapshot it was built from."""
    return {**((req.get("context") or {}).get("MARKET") or {}), **req["packet"]}


def _build(req: dict, text: str):
    """The package the desk would build for this ticket on the request's snapshot."""
    ctx = req.get("context") or {}
    if not ctx.get("CHAIN") or not ctx.get("BUILD"):
        raise tk.TicketError("this request carries no chain (no entry is possible in it)")
    chain, live = tk.chain_from_records(ctx["CHAIN"])
    against = _against(req)
    t = check_ticket(tk.parse(text), set(flatten(against)), flatten(against))
    return t, tk.build(t, chain, flatten(against), tk.BuildContext.from_dict(ctx["BUILD"]), load_costs(),
                       live=live, open_ids=set(req["packet"].get("POSITIONS") or {}))


def cmd_build(args) -> int:
    req = _request(args.request)
    if req is None:
        print("No open decision round.")
        return 1
    try:
        _, c = _build(req, args.ticket)
    except (tk.TicketError, AgentOutputError) as exc:
        print(f"CANNOT BUILD: {exc}")
        return 1
    print(tk.package_text(c))
    return 0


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
    req = _request(args.request_id)
    if req is None:
        print(f"unknown request {args.request_id}")
        return 1
    if datetime.fromisoformat(req["deadline"]) < datetime.now():
        print("deadline passed; the desk already treated this round as NO_TRADE")
        return 1
    packet = req["packet"]
    try:
        inval = parse_inval(args.inval)
    except ValueError as exc:
        print(f"REJECTED: {exc}")
        return 1
    trade = None
    if args.action == "ENTER":
        if not args.trade:
            print("REJECTED: ENTER needs --trade \"<ticket>\" (e.g. copy IDEA's ticket)")
            return 1
        try:
            t, c = _build(req, args.trade)
        except (tk.TicketError, AgentOutputError) as exc:
            print(f"REJECTED: {exc}")
            return 1
        print(tk.package_text(c))
        if c.rejected:
            print("REJECTED: this trade cannot be entered")
            return 1
        trade = t.model_dump(mode="json")
        args.candidate = c.candidate_id
    decision = {"action": args.action, "trade": trade, "candidate_id": args.candidate, "size_choice": args.size,
                "thesis": args.thesis, "invalidation": args.invalidation,
                "working_view": args.view, "watch": args.watch, "scenario_id": args.scenario,
                "inval": inval or None}
    decision = {k: v for k, v in decision.items() if v is not None}
    if args.action == "EXIT_REQUEST" and args.candidate not in (packet.get("POSITIONS") or {}):
        print(f"REJECTED: {args.candidate!r} is not an open position")
        return 1
    try:
        validate(decision, TraderDecision, _against(req))
    except AgentOutputError as exc:
        print(f"REJECTED: {exc}")
        return 1
    write_decision(req["request_id"], decision, DESK_DIR)
    print(f"decision written for {req['request_id']}: {args.action} {args.candidate or ''}")
    return 0


# --- mesh desk: drill-down -------------------------------------------------------------

def _latest_request() -> dict | None:
    reqs = sorted((DESK_DIR / "requests").glob("*.json"))
    return json.loads(reqs[-1].read_text(encoding="utf-8")) if reqs else None


def _latest_packet() -> dict:
    """The newest request's packet and snapshot (answered or not), else the latest snapshot:
    what an order's numbers are checked against."""
    req = _latest_request()
    if req:
        return _against(req)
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
    elif args.what == "market":
        req = _latest_request()
        market = ((req or {}).get("context") or {}).get("MARKET")
        if not market:
            print("no snapshot in the latest request")
            return 1
        sections = [args.name.upper()] if args.name else list(market)
        for sec in sections:
            if sec not in market:
                print(f"unknown section {sec}; sections: {' '.join(market)}")
                return 1
            print(f"{sec}  {_j(market[sec])}")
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
    if o == "challenge":
        try:
            tk.parse(args.challenge)
        except tk.TicketError as exc:
            print(f"REJECTED: {exc}")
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
    bp = sub.add_parser("build")
    bp.add_argument("ticket", help='e.g. "S3 BULL: BUY CE ATM; SELL CE OC.CALL_WALLS.CALL_WALL_1"')
    bp.add_argument("--request", default=None, help="request id (default: the open one)")
    bp.set_defaults(fn=cmd_build)
    d = sub.add_parser("decide")
    d.add_argument("request_id")
    d.add_argument("--action", required=True, choices=["ENTER", "NO_TRADE", "EXIT_REQUEST"])
    d.add_argument("--trade", default=None, help="ENTER: the ticket Python builds")
    d.add_argument("--candidate", default=None, help="EXIT_REQUEST: the open position's id")
    d.add_argument("--size", default="NONE", choices=["FULL", "HALF", "NONE"])
    d.add_argument("--thesis", required=True)
    d.add_argument("--invalidation", required=True)
    d.add_argument("--view", default=None, help="working view carried to later rounds")
    d.add_argument("--watch", default=None, help="what to check next round")
    d.add_argument("--scenario", default=None, help="PLAN scenario id acted under")
    d.add_argument("--inval", default=None,
                   help="mesh desk: up to 3 conditions Python watches, e.g. 'PX.SPOT < OC.PUT_WALLS.PUT_WALL_1; VOL.VIX > 14.2'")
    d.set_defaults(fn=cmd_decide)
    sh = sub.add_parser("show")
    sh.add_argument("what", choices=["agent", "thread", "feature", "board", "watches", "market"])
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
