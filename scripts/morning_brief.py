"""Write the pre-market brief for the next session.

Usage:  python -m scripts.morning_brief [--days 4] [--no-llm] [--packet data/briefs/2026-10-29.json]
Best run around 08:45 IST, after NSE's evening participant-wise OI file is out.
Writes data/briefs/<brief date>.json (the packet) and data/briefs/<brief date>.md (the brief).
Opus is reached through BRIEF_BACKEND (default claude_code: headless `claude -p`).
"""
from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime
from pathlib import Path

import yaml

from desk.agents.validator import AgentOutputError
from desk.brief.collect import collect
from desk.brief.features import build_packet
from desk.brief.render import render
from desk.brief.writer import brief_transport_from_env, write_brief
from desk.config import ROOT, access_token, load_free_float_shares, load_settings
from desk.regime import load_regime_config
from desk.upstox.client import UpstoxClient
from desk.upstox.instruments import IST, download_master, resolve_universe

log = logging.getLogger("morning_brief")


def all_events() -> list[dict]:
    with open(ROOT / "config" / "events.yaml") as fh:
        return yaml.safe_load(fh).get("events") or []


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=4, help="sessions to look back over")
    ap.add_argument("--no-llm", action="store_true", help="write the data packet and tables only")
    ap.add_argument("--packet", help="reuse a saved packet instead of fetching data")
    args = ap.parse_args()

    cfg = load_settings()
    out_dir = Path(cfg["storage"]["dir"]) / "briefs"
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

    stem = packet["CALENDAR"]["BRIEF_FOR"]
    (out_dir / f"{stem}.json").write_text(json.dumps(packet, indent=1))

    brief, error = None, None
    if not args.no_llm:
        try:
            brief = write_brief(packet, brief_transport_from_env())
        except (AgentOutputError, RuntimeError) as exc:
            error = str(exc)
            log.error("brief not written: %s", exc)
    md = out_dir / f"{stem}.md"
    md.write_text(render(packet, brief, error), encoding="utf-8")
    if brief:
        (out_dir / f"{stem}.brief.json").write_text(brief.model_dump_json(indent=1))
    print(md)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    main()
