"""The desk database (data/desk/desk.db): one SQLite connection and one lock, shared by the
board (desk.board) and the watches (desk.watches) within a process.

Agents post from worker threads, so every use takes the lock; WAL lets scripts.trader, a
second process, read while the desk writes."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path


class DeskDB:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock, self.conn:
            self.conn.execute("PRAGMA journal_mode=WAL")

    def close(self) -> None:
        self.conn.close()


def open_db(db: str | Path | DeskDB) -> tuple[DeskDB, bool]:
    """(the database, whether the caller opened it and so should close it)."""
    return (db, False) if isinstance(db, DeskDB) else (DeskDB(db), True)
