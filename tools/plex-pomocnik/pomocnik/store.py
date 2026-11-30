"""SQLite store: settings, items, runs and an HTTP cache.

One shared connection (check_same_thread=False) guarded by a lock, because the
web server thread and the scheduler thread use it concurrently.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable, Literal

STATUSES = (
    "nove", "jiste", "ke_kontrole", "nenalezeno",
    "nelze_automaticky", "chyba_zdroje", "hotovo", "preskoceno",
)


@dataclass
class Item:
    book_id: str
    kind: Literal["book", "author"]
    status: str
    match_url: str | None
    manual: bool
    candidates_json: str
    originals_json: str | None
    message: str | None
    updated_at: float


_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
    book_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    match_url TEXT,
    manual INTEGER NOT NULL DEFAULT 0,
    candidates_json TEXT NOT NULL DEFAULT '[]',
    originals_json TEXT,
    message TEXT,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS items_status ON items(status);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at REAL NOT NULL,
    finished_at REAL,
    ok INTEGER,
    message TEXT
);
CREATE TABLE IF NOT EXISTS http_cache (
    url TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
"""

_COLS = ("book_id, kind, status, match_url, manual, candidates_json, "
         "originals_json, message, updated_at")


def _row_to_item(r: tuple) -> Item:
    return Item(r[0], r[1], r[2], r[3], bool(r[4]), r[5], r[6], r[7], r[8])


class Store:
    def __init__(self, path: str):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(_SCHEMA)
            self._db.commit()

    def _exec(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self._lock:
            cur = self._db.execute(sql, params)
            rows = cur.fetchall()
            self._db.commit()
            return rows

    # settings
    def get_setting(self, key: str) -> str | None:
        rows = self._exec("SELECT value FROM settings WHERE key=?", (key,))
        return rows[0][0] if rows else None

    def set_setting(self, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # items
    def upsert_item(self, item: Item) -> None:
        self._exec(
            f"INSERT OR REPLACE INTO items({_COLS}) VALUES(?,?,?,?,?,?,?,?,?)",
            (item.book_id, item.kind, item.status, item.match_url,
             int(item.manual), item.candidates_json, item.originals_json,
             item.message, item.updated_at),
        )

    def items(self, status: str | None = None) -> list[Item]:
        if status is None:
            rows = self._exec(f"SELECT {_COLS} FROM items ORDER BY updated_at, book_id")
        else:
            rows = self._exec(
                f"SELECT {_COLS} FROM items WHERE status=? ORDER BY updated_at, book_id",
                (status,),
            )
        return [_row_to_item(r) for r in rows]

    def item(self, book_id: str) -> Item | None:
        rows = self._exec(f"SELECT {_COLS} FROM items WHERE book_id=?", (book_id,))
        return _row_to_item(rows[0]) if rows else None

    # runs
    def start_run(self) -> int:
        with self._lock:
            cur = self._db.execute("INSERT INTO runs(started_at) VALUES(?)", (time.time(),))
            self._db.commit()
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, ok: bool, message: str) -> None:
        self._exec(
            "UPDATE runs SET finished_at=?, ok=?, message=? WHERE id=?",
            (time.time(), int(ok), message, run_id),
        )

    def last_run(self) -> dict | None:
        rows = self._exec(
            "SELECT id, started_at, finished_at, ok, message FROM runs "
            "ORDER BY id DESC LIMIT 1"
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "id": r[0], "started_at": r[1], "finished_at": r[2],
            "ok": None if r[3] is None else bool(r[3]), "message": r[4],
        }

    # http cache (used by HttpCache)
    def cache_get(self, url: str) -> tuple[str, float] | None:
        rows = self._exec("SELECT body, fetched_at FROM http_cache WHERE url=?", (url,))
        return (rows[0][0], rows[0][1]) if rows else None

    def cache_put(self, url: str, body: str, fetched_at: float) -> None:
        self._exec(
            "INSERT OR REPLACE INTO http_cache(url, body, fetched_at) VALUES(?,?,?)",
            (url, body, fetched_at),
        )


class HttpCache:
    """Duck-typed cache for Dbk: get(url) -> str | None, put(url, body)."""

    def __init__(self, store: Store, ttl_days: int = 30,
                 now: Callable[[], float] = time.time):
        self._store = store
        self._ttl = ttl_days * 86400
        self._now = now

    def get(self, url: str) -> str | None:
        hit = self._store.cache_get(url)
        if hit is None:
            return None
        body, fetched_at = hit
        return body if self._now() - fetched_at <= self._ttl else None

    def put(self, url: str, body: str) -> None:
        self._store.cache_put(url, body, self._now())
