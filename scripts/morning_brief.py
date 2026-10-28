"""Write the day plan the desk's agents carry through the next session.

Usage:  python -m scripts.morning_brief [--days 4] [--no-llm] [--packet data/briefs/2026-10-29.json]
Best run around 08:45 IST, after NSE's evening participant-wise OI file is out.
Writes data/briefs/<date>.json (the full Python packet, for drill-down) and
data/briefs/<date>.plan.json (the compact plan the desk injects into every round).
Opus is reached through BRIEF_BACKEND (default claude_code: headless `claude -p`).
"""
from __future__ import annotations

import argparse
import json
import logging
from datetime import date, datetime
from pathlib import Path

import yaml

from desk.agents.daycontext import yesterday_summary
from desk.agents.validator import AgentOutputError
from desk.brief.collect import collect
from desk.brief.features import build_packet
from desk.brief.writer import brief_transport_from_env, compact, resolve, write_plan
from desk.config import ROOT, access_token, load_free_float_shares, load_settings
from desk.regime import load_regime_config
from desk.upstox.client import UpstoxClient
from desk.upstox.instruments import IST, download_master, resolve_universe

log = logging.getLogger("morning_brief")


def all_events() -> list[dict]:
    with open(ROOT / "config" / "events.yaml") as fh:
        return yaml.safe_load(fh).get("events") or []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=4, help="sessions to look back over")
    ap.add_argument("--no-llm", action="store_true", help="write the data packet only")
    ap.add_argument("--packet", help="reuse a saved packet instead of fetching data")
    args = ap.parse_args()

    cfg = load_settings()
    store = Path(cfg["storage"]["dir"])
    out_dir = store / "briefs"
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.packet:
        packet = json.loads(Path(args.packet).read_text())
    else:
        now = datetime.now(IST).replace(tzinfo=None)
        client = UpstoxClient(access_token())
        try:
            universe = resolve_universe(download_master(cfg["storage"]["dir"]), cfg)
            x = collect(client, universe, load_free_float_shares(), now, days=args.days, events=all_events())
        finally:
            client.close()
        packet = build_packet(x, load_regime_config(), days=args.days)
        packet["DESK_YESTERDAY"] = yesterday_summary(store / "desk" / "trader_state",
                                                     date.fromisoformat(packet["CALENDAR"]["BRIEF_FOR"]))

    stem = packet["CALENDAR"]["BRIEF_FOR"]
    (out_dir / f"{stem}.json").write_text(compact(packet))
    print(out_dir / f"{stem}.json")
    if args.no_llm:
        return 0
    try:
        plan = resolve(write_plan(packet, brief_transport_from_env()), packet)
    except (AgentOutputError, RuntimeError) as exc:
        log.error("day plan not written: %s", exc)
        return 1
    path = out_dir / f"{stem}.plan.json"
    path.write_text(compact(plan), encoding="utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    raise SystemExit(main())
