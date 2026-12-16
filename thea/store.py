"""SQLite: what THEA has learned and what it has done. One file on the hub."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL,
    room TEXT, person TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self._lock = threading.Lock()
        if path != ":memory:":
            # WAL survives a power cut mid-write and syncs far less often, which an SD
            # card needs when meters write every few seconds.
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)

    def log(self, ts: float, kind: str, room: str = "", person: str = "", **data) -> None:
        with self._lock:
            self._db.execute("INSERT INTO events(ts, kind, room, person, data) VALUES (?,?,?,?,?)",
                             (ts, kind, room, person, json.dumps(data)))
            self._db.commit()

    def events(self, since: float = 0.0, kind: str | None = None, limit: int = 500) -> list[dict]:
        q = "SELECT ts, kind, room, person, data FROM events WHERE ts >= ?"
        args: list = [since]
        if kind:
            q += " AND kind = ?"
            args.append(kind)
        q += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(q, args).fetchall()
        return [{"ts": t, "kind": k, "room": r, "person": p, **json.loads(d or "{}")}
                for t, k, r, p, d in rows]

    def get(self, key: str, default=None):
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value) -> None:
        with self._lock:
            self._db.execute("INSERT INTO kv(key, value) VALUES (?, ?) ON CONFLICT(key) "
                             "DO UPDATE SET value = excluded.value", (key, json.dumps(value)))
            self._db.commit()

    def prune(self, before: float) -> int:
        """Delete raw events older than `before`. Learned averages are kept."""
        with self._lock:
            n = self._db.execute("DELETE FROM events WHERE ts < ?", (before,)).rowcount
            self._db.commit()
        return n

    def forget_person(self, person: str) -> int:
        """Right to be forgotten: drop a person's events and learned data."""
        with self._lock:
            n = self._db.execute("DELETE FROM events WHERE person = ?", (person,)).rowcount
            p = person.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            n += self._db.execute("DELETE FROM kv WHERE key LIKE ? ESCAPE '\\'",
                                  (f"%:{p}:%",)).rowcount
            n += self._db.execute("DELETE FROM kv WHERE key LIKE ? ESCAPE '\\'",
                                  (f"%:{p}",)).rowcount
            self._db.commit()
        return n
