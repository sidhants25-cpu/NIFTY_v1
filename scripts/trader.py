"""Head-trader CLI for the interactive Claude Code session.

  python -m scripts.trader pending                 # show the open decision round
  python -m scripts.trader decide <request_id> --action ENTER --candidate <id> --size FULL \
         --thesis "..." --invalidation "..."
  python -m scripts.trader status                  # positions, P&L, kill-switch state

`decide` validates exactly like the desk does (schema, ids, no invented numbers)
and only writes the decision if it passes.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from desk.agents.handoff import DESK_DIR, pending_requests, write_decision
from desk.agents.schemas import TraderDecision
from desk.agents.validator import AgentOutputError, validate

CAND_COLS = ["candidate_id", "strategy", "direction", "legs", "lots", "max_loss", "max_profit",
             "pop_pct", "ev_after_costs", "reward_risk", "score"]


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


def cmd_pending(_args) -> int:
    reqs = pending_requests(DESK_DIR)
    if not reqs:
        print("No open decision round.")
        return 0
    r = reqs[-1]
    p = r["packet"]
    left = (datetime.fromisoformat(r["deadline"]) - datetime.now()).total_seconds()
    print(f"REQUEST {r['request_id']}   time {p.get('TIME')}   {left:.0f}s left")
    if r.get("rejected_previous_reply"):
        print(f"!! previous reply rejected: {r['rejected_previous_reply']}")
    print(f"REGIME  {json.dumps(p.get('REGIME'))}")
    print("ANALYSTS")
    print("\n".join(_views(p.get("ANALYSTS", {}))))
    print(f"OPEN POSITIONS  {p.get('OPEN_POSITIONS') or 'none'}")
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
    return 0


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
    decision = {"action": args.action, "candidate_id": args.candidate, "size_choice": args.size,
                "thesis": args.thesis, "invalidation": args.invalidation,
                "working_view": args.view, "watch": args.watch, "scenario_id": args.scenario}
    decision = {k: v for k, v in decision.items() if v is not None or k == "candidate_id"}
    try:
        validate(decision, TraderDecision, packet, ids)
    except AgentOutputError as exc:
        print(f"REJECTED: {exc}")
        return 1
    write_decision(args.request_id, decision, DESK_DIR)
    print(f"decision written for {args.request_id}: {args.action} {args.candidate or ''}")
    return 0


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
    d.set_defaults(fn=cmd_decide)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
