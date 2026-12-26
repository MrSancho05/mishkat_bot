"""
System-wide idempotent notifications.

Every outbound broadcast (attendance, homework, lesson topic, announcements,
debt notices, AI-triggered sends) is keyed by
(entity_type, group_id, student_id, date_or_cycle, chat_id) and the SHA-256
of the final rendered text is stored in SQLite `notification_hashes`.
A message is only sent again when its rendered content actually changed, so
pressing "✅ Yakunlash" twice or re-sending the same homework / topic /
announcement never spams students, parents or group chats.
"""

import hashlib
import logging
from typing import Any, Awaitable, Callable, Optional

import aiosqlite

from app.db_conn import connect as db_connect
from app.config import DB_PATH
from app.utils import now_tashkent

logger = logging.getLogger(__name__)

# (entity_type, group_id, student_id, date_or_cycle)
NotifyKey = tuple[str, str, str, str]

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS notification_hashes (
    entity_type TEXT NOT NULL,
    group_id TEXT NOT NULL DEFAULT '',
    student_id TEXT NOT NULL DEFAULT '',
    date_or_cycle TEXT NOT NULL DEFAULT '',
    chat_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (entity_type, group_id, student_id, date_or_cycle, chat_id)
);
"""

_table_ready_for: Optional[str] = None


def content_hash(text: str) -> str:
    """Hash of the rendered text (whitespace-normalized)."""
    normalized = " ".join(str(text or "").split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _norm_key(key: NotifyKey) -> NotifyKey:
    entity, group, student, date_key = key
    return (
        str(entity or "").strip(),
        str(group or "").strip().lower(),
        str(student or "").strip(),
        str(date_key or "").strip(),
    )


async def ensure_table(db: Optional[aiosqlite.Connection] = None) -> None:
    global _table_ready_for
    if db is not None:
        await db.execute(_CREATE_SQL)
        return
    if _table_ready_for == str(DB_PATH):
        return
    async with db_connect(DB_PATH) as conn:
        await conn.execute(_CREATE_SQL)
        await conn.commit()
    _table_ready_for = str(DB_PATH)


async def is_duplicate(key: NotifyKey, chat_id: Any, text: str) -> bool:
    """True when exactly this content was already delivered to chat_id for key."""
    try:
        await ensure_table()
        entity, group, student, date_key = _norm_key(key)
        async with db_connect(DB_PATH) as db:
            async with db.execute(
                "SELECT content_hash FROM notification_hashes WHERE entity_type = ? AND "
                "group_id = ? AND student_id = ? AND date_or_cycle = ? AND chat_id = ?;",
                (entity, group, student, date_key, str(chat_id)),
            ) as cur:
                row = await cur.fetchone()
        return bool(row) and row[0] == content_hash(text)
    except Exception:
        # The tracker must never block a real notification.
        logger.exception("notification dedupe lookup failed")
        return False


async def remember(key: NotifyKey, chat_id: Any, text: str) -> None:
    try:
        await ensure_table()
        entity, group, student, date_key = _norm_key(key)
        async with db_connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO notification_hashes (entity_type, group_id, student_id, "
                "date_or_cycle, chat_id, content_hash, sent_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(entity_type, group_id, student_id, date_or_cycle, chat_id) "
                "DO UPDATE SET content_hash = excluded.content_hash, sent_at = excluded.sent_at;",
                (
                    entity,
                    group,
                    student,
                    date_key,
                    str(chat_id),
                    content_hash(text),
                    now_tashkent().strftime("%d.%m.%Y %H:%M:%S"),
                ),
            )
            await db.commit()
    except Exception:
        logger.exception("notification dedupe write failed")


async def send_once(
    key: Optional[NotifyKey],
    chat_id: Any,
    text: str,
    send: Callable[[], Awaitable[bool]],
) -> bool:
    """
    Runs `send()` only when (key, chat_id) has not received this exact text.
    Returns True when delivered now OR already delivered earlier (unchanged),
    False when the send failed. `key=None` disables deduplication.
    """
    if key is None:
        return bool(await send())
    if await is_duplicate(key, chat_id, text):
        logger.info("[DEDUPE] skip %s -> chat %s (content unchanged)", key[0], chat_id)
        return True
    delivered = bool(await send())
    if delivered:
        await remember(key, chat_id, text)
    return delivered
