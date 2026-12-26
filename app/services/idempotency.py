"""One operation_id = one execution, for buttons and Mini App requests alike."""

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app import database
from app.db_conn import connect

_SQL = """
CREATE TABLE IF NOT EXISTS operations (
    operation_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    user_id INTEGER,
    status TEXT NOT NULL DEFAULT 'processing',
    result_json TEXT,
    created_at TEXT NOT NULL
);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def claim(operation_id: str, kind: str, user_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    """None = go ahead (nobody ran it yet); a dict = it was started before:
    {"status": "processing" | "done", "result": ...}."""
    async with connect(database.DB_PATH) as db:
        await db.execute(_SQL)
        cur = await db.execute(
            "INSERT OR IGNORE INTO operations (operation_id, kind, user_id, created_at) VALUES (?,?,?,?);",
            (operation_id, kind, user_id, _now().isoformat()),
        )
        await db.commit()
        if cur.rowcount > 0:
            return None
        async with db.execute(
            "SELECT status, result_json FROM operations WHERE operation_id = ?;", (operation_id,)
        ) as got:
            row = await got.fetchone()
    return {"status": row[0], "result": json.loads(row[1]) if row and row[1] else None} if row else None


async def peek(operation_id: str) -> Optional[dict[str, Any]]:
    """The state of an operation without starting it; None = never started."""
    async with connect(database.DB_PATH) as db:
        await db.execute(_SQL)
        async with db.execute(
            "SELECT status, result_json FROM operations WHERE operation_id = ?;", (operation_id,)
        ) as got:
            row = await got.fetchone()
    return {"status": row[0], "result": json.loads(row[1]) if row[1] else None} if row else None


async def finish(operation_id: str, result: Any = None) -> None:
    async with connect(database.DB_PATH) as db:
        await db.execute(
            "UPDATE operations SET status = 'done', result_json = ? WHERE operation_id = ?;",
            (json.dumps(result, ensure_ascii=False, default=str), operation_id),
        )
        await db.commit()


async def release(operation_id: str) -> None:
    """The action failed before changing anything: it may be tried again."""
    async with connect(database.DB_PATH) as db:
        await db.execute("DELETE FROM operations WHERE operation_id = ?;", (operation_id,))
        await db.commit()


async def prune(days: int = 14) -> None:
    async with connect(database.DB_PATH) as db:
        await db.execute(_SQL)
        await db.execute(
            "DELETE FROM operations WHERE created_at < ?;", ((_now() - timedelta(days=days)).isoformat(),)
        )
        await db.commit()
