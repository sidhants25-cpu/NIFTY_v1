"""Exercise real analysts on a recorded packet in an isolated board, without a broker.

This is a historical rehearsal, not a live trading session. The head trader is not
called; its availability must be verified separately. Model calls use API quota.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from desk.agents.conductor import Conductor, MeshConfig
from desk.agents.llm import analyst_transport_from_env
from desk.agents.mesh import Mesh
from desk.board import Board
from desk.config import load_settings
from desk.db import DeskDB
from desk.history import SnapshotLog
from desk.ideas import IdeaBook
from desk.watches import Watches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--journal', type=Path, required=True)
    parser.add_argument('--row', type=int, default=0)
    args = parser.parse_args()
    cfg = load_settings()
    record = json.loads(args.journal.read_text(encoding='utf-8').splitlines()[args.row])
    market, now = record['market'], datetime.fromisoformat(record['ts'])
    root = Path(cfg['storage']['dir']) / 'readiness' / ('mesh-' + uuid4().hex[:10])
    root.mkdir(parents=True)
    db = DeskDB(root / 'desk.db')
    try:
        board = Board(db, now.date(), export_dir=root / 'board')
        snapshots = SnapshotLog()
        snapshots.append(now, market)
        ideas = IdeaBook.from_cfg(db, now.date(), cfg, board=board)
        def no_trader(*args):
            raise RuntimeError('No head trader or broker in this historical rehearsal')
        conductor = Conductor(board, Mesh(board, snapshots), Watches(db, now.date()),
                              analyst_transport_from_env(), no_trader,
                              cfg=MeshConfig.from_cfg(cfg), ideas=ideas)
        results = []
        for offset in (0, 1):
            at = now + timedelta(minutes=offset)
            result = conductor.tick(market, at)
            results.append({'replay_time': at.isoformat(), 'woken': result.woken,
                            'reviews': result.reviews, 'strategist': result.strategist, 'lead': result.lead})
            (root / 'results.json').write_text(json.dumps(results, indent=2, default=str), encoding='utf-8')
            print(json.dumps({'round': offset + 1, 'woken': list(result.woken),
                              'accepted': [k for k,v in result.reviews.items() if isinstance(v, dict)],
                              'strategist': isinstance(result.strategist, dict),
                              'ideas': len(ideas.all())}), flush=True)
        (root / 'ideas.json').write_text(json.dumps([asdict(i) for i in ideas.all()], indent=2), encoding='utf-8')
        print(f'Historical rehearsal saved to {root}; no broker or head-trader call was made.')
    finally:
        db.close()


if __name__ == '__main__':
    main()
