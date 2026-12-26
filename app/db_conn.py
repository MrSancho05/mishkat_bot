"""One place that opens SQLite connections, so every one of them is tuned the same."""

import sqlite3
from typing import Any

import aiosqlite

BUSY_TIMEOUT_MS = 5000


def tune(conn: sqlite3.Connection) -> sqlite3.Connection:
    # journal_mode=WAL is stored in the file (init_db sets it); the rest is
    # per connection. busy_timeout goes first: the others may need to wait.
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS};")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def connect_sync(path: Any, **kwargs: Any) -> sqlite3.Connection:
    return tune(sqlite3.connect(str(path), **kwargs))


def connect(path: Any, **kwargs: Any) -> aiosqlite.Connection:
    """Drop-in for aiosqlite.connect()."""
    return aiosqlite.Connection(lambda: connect_sync(path, **kwargs), 64)
