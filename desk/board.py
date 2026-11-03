"""The desk board: messages between agents, their threads, each agent's notebook and the
lead's running summary, in one SQLite file (data/desk/desk.db).

Two processes write it (the desk, and scripts.trader run by the head trader), so it lives
in SQLite rather than loose files: writes are atomic and anything can be queried later.
Every message is also appended to data/desk/board/<date>.jsonl for audit.

A message carries ids, not numbers it typed: `refs` maps each feature id to its value in
the snapshot the author saw, so a reader can be shown the value then and now.

Threads: a message that replies (`re`) joins its parent's thread; any other message starts
one. A thread is OPEN, SETTLED, UNRESOLVED or ESCALATED, with a one-line state. One
question and its answer is an exchange; a thread gets at most MAX_ASKS_PER_HOUR questions
an hour (the first plus two follow-ups).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from desk.db import DeskDB, open_db

MAX_ASKS_PER_HOUR = 3
THREAD_STATUS = ("OPEN", "SETTLED", "UNRESOLVED", "ESCALATED")
INBOX_MESSAGES = 6
TOPIC_CHARS = 80
DESK_WIDE = ("OBS", "ASK", "IDEA")   # kinds that, sent to nobody in particular, reach every inbox

SCHEMA = """
CREATE TABLE IF NOT EXISTS msg (
    day TEXT, id TEXT, n INTEGER, t TEXT, snap TEXT, f TEXT, to_ TEXT, k TEXT, re TEXT,
    thread TEXT, refs TEXT, c TEXT, say TEXT, PRIMARY KEY (day, id));
CREATE TABLE IF NOT EXISTS thread (
    day TEXT, id TEXT, topic TEXT, members TEXT, status TEXT, state TEXT, opened TEXT, updated TEXT,
    PRIMARY KEY (day, id));
CREATE TABLE IF NOT EXISTS notebook (day TEXT, agent TEXT, data TEXT, updated TEXT, PRIMARY KEY (day, agent));
CREATE TABLE IF NOT EXISTS desk_note (day TEXT, t TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS reject (day TEXT, t TEXT, agent TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS kv (day TEXT, k TEXT, v TEXT, PRIMARY KEY (day, k));
"""


class ThreadLimit(ValueError):
    pass


class Board:
    def __init__(self, db: str | Path | DeskDB, day: date, export_dir: str | Path | None = None):
        """db: the desk database, or its path (then the board opens its own connection)."""
        self._dbh, self._owned = open_db(db)
        self.path, self.day = self._dbh.path, day.isoformat()
        self.export = Path(export_dir) / f"{self.day}.jsonl" if export_dir else None
        self._db, self._lock = self._dbh.conn, self._dbh.lock
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        if self._owned:
            self._dbh.close()

    # --- messages --------------------------------------------------------------------

    def post(self, f: str, k: str, say: str, t: datetime, *, snap: str | None = None, to: str | None = None,
             re: str | None = None, refs: dict[str, Any] | None = None, c: str | None = None) -> str:
        """Add a message and return its id ("m1", "m2", ... per day)."""
        with self._lock, self._db:
            # The desk and scripts.trader are separate processes: take the write lock before
            # reading the next id, so two posts can never pick the same one.
            self._db.execute("BEGIN IMMEDIATE")
            parent = self._msg(re) if re else None
            if re and parent is None:
                raise KeyError(f"unknown message {re!r}")
            thread = parent["thread"] if parent else None
            if k == "ASK" and thread and self._asks_since(thread, t - timedelta(hours=1)) >= MAX_ASKS_PER_HOUR:
                raise ThreadLimit(f"thread {thread} has had {MAX_ASKS_PER_HOUR} questions in the last hour")
            n = (self._db.execute("SELECT MAX(n) FROM msg WHERE day=?", (self.day,)).fetchone()[0] or 0) + 1
            mid = f"m{n}"
            thread = thread or mid
            row = {"id": mid, "t": t.isoformat(timespec="seconds"), "snap": snap, "f": f, "to": to, "k": k,
                   "re": re, "thread": thread, "refs": refs or {}, "c": c, "say": say}
            self._db.execute("INSERT INTO msg VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (self.day, mid, n, row["t"], snap, f, to, k, re, thread,
                              json.dumps(row["refs"], default=str), c, say))
            self._touch_thread(thread, row)
        if self.export:
            self.export.parent.mkdir(parents=True, exist_ok=True)
            with open(self.export, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, default=str) + "\n")
        return mid

    def _touch_thread(self, thread: str, row: dict) -> None:
        cur = self._db.execute("SELECT members FROM thread WHERE day=? AND id=?", (self.day, thread)).fetchone()
        members = set(json.loads(cur["members"])) if cur else set()
        members |= {m for m in (row["f"], row["to"]) if m}
        if cur is None:
            self._db.execute("INSERT INTO thread VALUES (?,?,?,?,?,?,?,?)",
                             (self.day, thread, row["say"][:TOPIC_CHARS], json.dumps(sorted(members)), "OPEN",
                              None, row["t"], row["t"]))
        else:
            self._db.execute("UPDATE thread SET members=?, updated=? WHERE day=? AND id=?",
                             (json.dumps(sorted(members)), row["t"], self.day, thread))

    def _asks_since(self, thread: str, since: datetime) -> int:
        return self._db.execute("SELECT COUNT(*) FROM msg WHERE day=? AND thread=? AND k='ASK' AND t>=?",
                                (self.day, thread, since.isoformat(timespec="seconds"))).fetchone()[0]

    def _msg(self, mid: str) -> dict | None:
        r = self._db.execute("SELECT * FROM msg WHERE day=? AND id=?", (self.day, mid)).fetchone()
        return _row(r) if r else None

    def last_n(self) -> int:
        """Number of the day's latest message (0 before the first)."""
        with self._lock:
            return self._db.execute("SELECT MAX(n) FROM msg WHERE day=?", (self.day,)).fetchone()[0] or 0

    def message(self, mid: str) -> dict | None:
        with self._lock:
            return self._msg(mid)

    def messages(self, since: datetime | None = None, thread: str | None = None,
                 after: int | None = None) -> list[dict]:
        """The day's messages in order, optionally from a time, for one thread, or after message number `after`."""
        q, args = "SELECT * FROM msg WHERE day=?", [self.day]
        if after is not None:
            q, args = q + " AND n>?", args + [after]
        if since is not None:
            q, args = q + " AND t>=?", args + [since.isoformat(timespec="seconds")]
        if thread is not None:
            q, args = q + " AND thread=?", args + [thread]
        with self._lock:
            return [_row(r) for r in self._db.execute(q + " ORDER BY n", args)]

    # --- threads ---------------------------------------------------------------------

    def threads(self, member: str | None = None, status: str | None = None) -> list[dict]:
        with self._lock:
            rows = [_thread(r) for r in self._db.execute(
                "SELECT * FROM thread WHERE day=? ORDER BY updated", (self.day,))]
        return [r for r in rows if (member is None or member in r["members"])
                and (status is None or r["status"] == status)]

    def set_thread(self, thread: str, status: str | None = None, state: str | None = None,
                   topic: str | None = None) -> None:
        if status is not None and status not in THREAD_STATUS:
            raise ValueError(f"thread status {status!r} not in {THREAD_STATUS}")
        with self._lock, self._db:
            for col, v in (("status", status), ("state", state), ("topic", topic)):
                if v is not None:
                    self._db.execute(f"UPDATE thread SET {col}=? WHERE day=? AND id=?", (v, self.day, thread))

    def inbox(self, agent: str, keep: int = INBOX_MESSAGES, read: Iterable[str] = (), wanted: Iterable[str] = (),
              closed: Iterable[str] = ()) -> list[dict]:
        """What the agent is shown. `wanted`: messages it is being asked about, always shown in full
        and on top of `keep`. `read`: messages it has already been shown. `closed`: threads that no
        longer matter (ended ideas), left out unless a message on one is wanted.

        Open threads the agent is in, or started by an OBS or ASK to the whole desk, with a message
        it has not read or a question to it still unanswered; on a thread that is no longer open,
        only unread messages addressed to it. `keep` messages across them in full,
        most useful first: unread messages addressed to it, questions it still owes, other unread
        messages from agents, unread notices from Python, then what it has read, newest first.
        Threads with nothing shown appear by their state. A review's CLAIM that nobody has answered
        reaches the others through their tape instead."""
        read, wanted, closed = set(read), set(wanted), set(closed)
        named = {m["thread"] for m in (self.message(i) for i in wanted) if m}
        threads, owed = [], set()
        for t in self.threads():
            if t["id"] not in named and t["id"] in closed:
                continue
            msgs = self.messages(thread=t["id"])
            root = msgs[0]
            if t["id"] not in named:
                if t["status"] != "OPEN":
                    # The lead settling a thread ends the discussion, not the delivery: what was
                    # sent to this agent still reaches it (nine replays: 203 answers were hidden).
                    msgs = [m for m in msgs if m["to"] == agent and m["f"] not in (agent, "python")
                            and m["id"] not in read]
                    if not msgs:
                        continue
                elif root["k"] == "CLAIM" and len(msgs) == 1:
                    continue
                elif not (agent in t["members"] or (root["to"] is None and root["k"] in DESK_WIDE)):
                    continue
            msgs = [m for m in msgs if not _own_watch_notice(m, agent)]
            if not msgs:
                continue
            answered = {m["re"] for m in msgs if m["f"] == agent}
            due = {m["id"] for m in msgs if m["to"] == agent and m["k"] in ("ASK", "CHALLENGE")
                   and m["id"] not in answered}
            unread = any(m["f"] != agent and m["id"] not in read for m in msgs)
            if t["id"] in named or due or unread:
                threads.append((t, msgs))
                owed |= due

        def rank(m: dict) -> int:
            unread = m["f"] != agent and m["id"] not in read
            if unread and m["to"] == agent and m["f"] != "python":
                return 0
            if m["id"] in owed:
                return 1
            if unread:
                return 3 if m["f"] == "python" else 2
            return 4
        pool = [m for _, msgs in threads for m in msgs]
        must = {m["id"] for m in pool if m["id"] in wanted}
        rest = sorted((m for m in pool if m["id"] not in must), key=lambda m: (rank(m), -int(m["id"][1:])))
        shown = must | {m["id"] for m in rest[:max(keep - len(must), 0)]}
        out = []
        for t, msgs in threads:
            entry = {"thread": t["id"], "status": t["status"]}
            if t["state"]:
                entry["state"] = t["state"]
            mine = [m for m in msgs if m["id"] in shown]
            if mine:
                entry["msgs"] = mine
            else:
                entry["topic"] = t["topic"]
            out.append(entry)
        return out

    # --- notebooks and the desk summary -----------------------------------------------

    def notebook(self, agent: str) -> dict:
        with self._lock:
            r = self._db.execute("SELECT data FROM notebook WHERE day=? AND agent=?", (self.day, agent)).fetchone()
        return json.loads(r["data"]) if r else {}

    def notebooks(self) -> dict[str, dict]:
        with self._lock:
            return {r["agent"]: json.loads(r["data"])
                    for r in self._db.execute("SELECT agent, data FROM notebook WHERE day=?", (self.day,))}

    def save_notebook(self, agent: str, data: dict, t: datetime) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO notebook VALUES (?,?,?,?)",
                             (self.day, agent, json.dumps(data, default=str), t.isoformat(timespec="seconds")))

    def desk_plan(self) -> dict | None:
        """The lead's working plan (desk.agents.schemas.DeskPlan), latest version."""
        with self._lock:
            r = self._db.execute("SELECT text FROM desk_note WHERE day=? ORDER BY rowid DESC LIMIT 1",
                                 (self.day,)).fetchone()
        if not r:
            return None
        try:
            return json.loads(r["text"])
        except ValueError:            # a summary written before the plan replaced it
            return {"story": r["text"], "items": []}

    def set_desk_plan(self, plan: dict, t: datetime) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO desk_note VALUES (?,?,?)",
                             (self.day, t.isoformat(timespec="seconds"), json.dumps(plan, separators=(",", ":"))))

    # --- small desk state (e.g. which head-trader orders were handled) ----------------

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            r = self._db.execute("SELECT v FROM kv WHERE day=? AND k=?", (self.day, key)).fetchone()
        return json.loads(r["v"]) if r else default

    def put(self, key: str, value: Any) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO kv VALUES (?,?,?)", (self.day, key, json.dumps(value, default=str)))

    # --- rejected replies -------------------------------------------------------------

    def reject(self, agent: str, error: str, t: datetime) -> None:
        """A reply or message dropped after its one bounce; kept for the day's audit."""
        with self._lock, self._db:
            self._db.execute("INSERT INTO reject VALUES (?,?,?,?)",
                             (self.day, t.isoformat(timespec="seconds"), agent, error[:500]))

    def rejects(self, agent: str | None = None, since: str | None = None) -> list[dict]:
        """The day's reject log; `agent`'s entries only, and only those from `since` (ISO time) on."""
        q, args = "SELECT t, agent, error FROM reject WHERE day=?", [self.day]
        if agent:
            q, args = q + " AND agent=?", [*args, agent]
        if since:
            q, args = q + " AND t>=?", [*args, since]
        with self._lock:
            return [dict(r) for r in self._db.execute(q, args)]


def _row(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "t": r["t"], "snap": r["snap"], "f": r["f"], "to": r["to_"], "k": r["k"],
            "re": r["re"], "thread": r["thread"], "refs": json.loads(r["refs"]), "c": r["c"], "say": r["say"]}


def _thread(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "topic": r["topic"], "members": json.loads(r["members"]), "status": r["status"],
            "state": r["state"], "opened": r["opened"], "updated": r["updated"]}


def _own_watch_notice(m: dict, agent: str) -> bool:
    """Python's "Watch ... fired" post to the watch's owner: the owner already reads it in its
    DESK.WAKE (with the watch's note), so it does not take one of the owner's INBOX slots. It stays
    on the board for the head trader, the lead and the log."""
    return m["f"] == "python" and m["k"] == "OBS" and m["to"] == agent and m["say"].startswith("Watch ")
