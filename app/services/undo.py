"""
↩️ Bekor qilish for 30 seconds after a quick manual action.

``capture()`` records exactly what the action changed: rows of the local sheet
copy and rows of the bot's own SQLite tables. Undo puts those rows back and
queues the reverse for Google Sheets; it refuses when somebody has changed the
same rows since. Never used for confirmed bank receipts or broadcasts.
"""

import asyncio
import contextlib
import logging
import secrets
import sqlite3
import time
from typing import Any, AsyncIterator, Optional

from app import database
from app.db_conn import connect_sync
from app.sheet_mirror import RECORDER, Recorder

logger = logging.getLogger(__name__)

WINDOW = 30
STUDENT_TABLES = (
    "legacy_debts", "partial_payments", "payment_history", "student_cycle_overrides", "student_reserve_meta",
)
#: Bank receipts and mass messages can never be registered.
FORBIDDEN_KINDS = {"receipt", "broadcast", "announcement"}


class Capture:
    def __init__(self, scopes: list[tuple[str, str, Any]]) -> None:
        self.scopes = scopes
        self.recorder = Recorder()
        self.before: list[Any] = []
        self.after: list[Any] = []
        self.sheets: dict[int, Any] = {}

    @property
    def usable(self) -> bool:
        return not self.recorder.broken and (bool(self.sheets) or self.before != self.after)


_ENTRIES: dict[str, dict[str, Any]] = {}


def _store() -> Any:
    from app.sheets import get_sheets_manager

    mirror = getattr(get_sheets_manager(), "_mirror", None)
    return mirror.store if mirror is not None else None


def _read(scopes: list[tuple[str, str, Any]]) -> list[Any]:
    out = []
    with contextlib.closing(connect_sync(database.DB_PATH)) as db:
        for table, column, value in scopes:
            try:
                out.append(sorted(db.execute(f"SELECT * FROM {table} WHERE {column} = ?", (value,)).fetchall(), key=repr))
            except sqlite3.OperationalError:
                out.append([])  # table not created yet
    return out


def _write(scopes: list[tuple[str, str, Any]], expected: list[Any], old: list[Any]) -> bool:
    with contextlib.closing(connect_sync(database.DB_PATH, isolation_level=None)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            for (table, column, value), now, was in zip(scopes, expected, old):
                if now == was:
                    continue
                current = sorted(db.execute(f"SELECT * FROM {table} WHERE {column} = ?", (value,)).fetchall(), key=repr)
                if current != now:
                    db.execute("ROLLBACK")
                    return False
                db.execute(f"DELETE FROM {table} WHERE {column} = ?", (value,))
                for row in was:
                    db.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", row)
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    return True


@contextlib.asynccontextmanager
async def capture(student_id: str = "", group_name: str = "", lesson_date: str = "") -> AsyncIterator[Capture]:
    scopes: list[tuple[str, str, Any]] = []
    if student_id:
        scopes += [(t, "student_id", str(student_id)) for t in STUDENT_TABLES]
    if group_name:
        scopes.append(("group_counters", "group_name", group_name))
        if lesson_date:
            scopes.append(("attendance_escalations", "group_id", group_name))
            scopes.append(("excused_absences", "group_name", group_name))
    cap = Capture(scopes)
    cap.before = await asyncio.to_thread(_read, scopes)
    token = RECORDER.set(cap.recorder)
    try:
        yield cap
    finally:
        cap.recorder.open = False
        RECORDER.reset(token)
        cap.after = await asyncio.to_thread(_read, scopes)
        store = _store()
        if store is not None:
            for sid, old in cap.recorder.before.items():
                tab = store.tabs.get(sid)
                rows = store.rows_copy(sid)
                if rows is None or tab.version != cap.recorder.last[sid]:
                    cap.recorder.broken = True
                    break
                cap.sheets[sid] = (old, rows, tab.version)


def register(cap: Capture, kind: str, user_id: int, info: Optional[dict[str, Any]] = None) -> Optional[str]:
    """Token for the button, or None when this action cannot be undone safely."""
    now = time.monotonic()
    for key in [k for k, e in _ENTRIES.items() if e["until"] < now]:
        _ENTRIES.pop(key, None)
    if kind in FORBIDDEN_KINDS or not cap.usable:
        return None
    token = secrets.token_hex(6)
    _ENTRIES[token] = {
        "cap": cap, "kind": kind, "user_id": int(user_id), "info": info or {}, "until": now + WINDOW,
    }
    return token


def active(user_id: int, kind: str) -> list[dict[str, Any]]:
    """This user's actions that can still be undone, newest first."""
    now = time.monotonic()
    return [
        {"token": token, "seconds": int(e["until"] - now), "target": str(e["info"].get("target") or "")}
        for token, e in reversed(_ENTRIES.items())
        if e["user_id"] == int(user_id) and e["kind"] == kind and e["until"] > now
    ]


async def run(token: str, user_id: int) -> dict[str, Any]:
    """{"ok", "reason": "" | "expired" | "changed", "kind", "info"}; one use only."""
    entry = _ENTRIES.get(token)
    if entry is None or entry["user_id"] != int(user_id) or entry["until"] < time.monotonic():
        return {"ok": False, "reason": "expired"}
    _ENTRIES.pop(token)
    cap: Capture = entry["cap"]
    store = _store()

    def _go() -> bool:
        if cap.sheets and store is None:
            return False
        # Database first (it can refuse and roll back), then the sheet rows.
        if not _write(cap.scopes, cap.after, cap.before):
            return False
        if cap.sheets and not store.restore(cap.sheets):
            _write(cap.scopes, cap.before, cap.after)
            return False
        return True

    ok = await asyncio.to_thread(_go)
    if ok:
        from app.sheets import get_sheets_manager

        await asyncio.to_thread(get_sheets_manager().invalidate_data_caches)
        await database.log_audit_event(
            actor_id=user_id, action="↩️ Amal bekor qilindi", target=str(entry["info"].get("target") or entry["kind"]),
            details=f"Undo: {entry['kind']}",
        )
    return {"ok": ok, "reason": "" if ok else "changed", "kind": entry["kind"], "info": entry["info"]}
