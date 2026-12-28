"""
Group join requests (student self-join and parent join):

* who the group's assigned Ustoz is (one place, used for delivery AND access);
* delivery of the approval card to ADMIN_IDS + that Ustoz only;
* after the first decision, every other delivered copy loses its buttons and
  says who handled it.
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any, Optional

from aiogram.types import InlineKeyboardMarkup

from app.config import ADMIN_IDS, DB_PATH
from app.database import get_user_lang
from app.db_conn import connect as db_connect
from app.keyboards import join_approval_kb
from app.locales import t
from app.services import teacher_contacts
from app.sheets import _chat_id_str, get_sheets_manager
from app.utils import format_clickable_person, format_clickable_phone, now_tashkent

logger = logging.getLogger(__name__)

STUDENT = "join"
PARENT = "pjoin"

TEXTS = {
    "latn": {
        "approved": "✅ Tasdiqlandi — {who}",
        "rejected": "❌ Rad etildi — {who}",
        "already": "Bu so'rov allaqachon {who} tomonidan ko'rib chiqilgan!",
        "someone": "boshqa xodim",
        "admin": "Admin",
        "teacher": "Ustoz",
    },
    "cyrl": {
        "approved": "✅ Тасдиқланди — {who}",
        "rejected": "❌ Рад этилди — {who}",
        "already": "Бу сўров аллақачон {who} томонидан кўриб чиқилган!",
        "someone": "бошқа ходим",
        "admin": "Админ",
        "teacher": "Устоз",
    },
}


def tx(key: str, lang: str = "latn", **kw: Any) -> str:
    text = TEXTS["cyrl" if lang == "cyrl" else "latn"][key]
    return text.format(**kw) if kw else text


# ----------------------------------------------------------------------
# Who may act
# ----------------------------------------------------------------------


async def is_full_admin(user_id: int) -> bool:
    if user_id in ADMIN_IDS:
        return True
    from app.handlers.attendance import _is_admin

    try:
        return bool(await _is_admin(user_id))
    except Exception:
        logger.warning("admin check failed for %s", user_id, exc_info=True)
        return False


async def teacher_of_group(group: Optional[dict[str, Any]], sheets: Any = None) -> Optional[int]:
    """
    Telegram chat id of the group's assigned Ustoz: Guruhlar.Ustoz_Chat_ID, else
    the Ustozlar row of Guruhlar.Ustoz_ID. No name / phone guessing: a request
    must never reach (or be approved by) somebody who only looks like the teacher.
    """
    if not group:
        return None
    raw = _chat_id_str(group.get("Ustoz_Chat_ID"))
    teacher_id = str(group.get("Ustoz_ID") or "").strip()
    if not raw and teacher_id:
        sheets = sheets or get_sheets_manager()
        try:
            row = await asyncio.to_thread(sheets.get_teacher_by_id, teacher_id) or {}
        except Exception:
            logger.warning("teacher lookup failed for %r", teacher_id, exc_info=True)
            row = {}
        raw = _chat_id_str(row.get("Chat_ID") or row.get("Ustoz_Chat_ID"))
    return int(raw) if raw and raw.lstrip("-").isdigit() and int(raw) else None


async def teacher_groups(user_id: int, sheets: Any = None) -> list[dict[str, Any]]:
    """Groups assigned to this user as Ustoz (the reserve group never counts)."""
    sheets = sheets or get_sheets_manager()
    groups = await asyncio.to_thread(sheets.get_all_groups)
    return [
        g for g in groups
        if teacher_contacts.is_listed(g) and await teacher_of_group(g, sheets) == user_id
    ]


async def can_process(user_id: int, group_name: str, sheets: Any = None) -> bool:
    """Admin, or the assigned Ustoz of exactly this group."""
    if await is_full_admin(user_id):
        return True
    sheets = sheets or get_sheets_manager()
    group = await sheets.a_get_group(group_name)
    return await teacher_of_group(group, sheets) == user_id


async def recipients(group_name: str, sheets: Any = None) -> list[int]:
    """ADMIN_IDS plus the group's own Ustoz, each exactly once."""
    out = list(dict.fromkeys(ADMIN_IDS))
    sheets = sheets or get_sheets_manager()
    try:
        teacher = await teacher_of_group(await sheets.a_get_group(group_name), sheets)
    except Exception:
        logger.warning("assigned teacher of %r is unknown", group_name, exc_info=True)
        teacher = None
    if teacher and teacher not in out:
        out.append(teacher)
    return out


async def actor_of(user: Any) -> tuple[int, str, str]:
    """(id, name, role) of whoever pressed the button."""
    role = "admin" if await is_full_admin(user.id) else "teacher"
    name = " ".join(str(getattr(user, "full_name", "") or "").split())[:60]
    return int(user.id), name or str(user.id), role


def who_label(decision: Optional[dict[str, Any]], lang: str) -> str:
    if not decision:
        return tx("someone", lang)
    return f"{decision['actor_name']} ({tx(decision['actor_role'], lang)})"


# ----------------------------------------------------------------------
# Decisions (written together with the pending -> decided claim)
# ----------------------------------------------------------------------


async def get_decision(kind: str, request_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT actor_id, actor_name, actor_role, decision FROM join_request_decisions "
            "WHERE kind = ? AND request_id = ?;",
            (kind, int(request_id)),
        ) as cur:
            row = await cur.fetchone()
    if not row:
        return None
    return {"actor_id": row[0], "actor_name": row[1], "actor_role": row[2], "decision": row[3]}


async def release(kind: str, request_id: int) -> None:
    """Back to pending after an approval that saved nothing."""
    table = "parent_join_requests" if kind == PARENT else "join_requests"
    async with db_connect(DB_PATH) as db:
        await db.execute(f"UPDATE {table} SET status = 'pending' WHERE id = ?;", (int(request_id),))
        await db.execute(
            "DELETE FROM join_request_decisions WHERE kind = ? AND request_id = ?;",
            (kind, int(request_id)),
        )
        await db.commit()


async def already_text(kind: str, request_id: int, lang: str) -> str:
    return tx("already", lang, who=who_label(await get_decision(kind, request_id), lang))


# ----------------------------------------------------------------------
# Delivery and cross-recipient sync
# ----------------------------------------------------------------------


def card(kind: str, row: dict[str, Any], lang: str) -> str:
    """The approval card of a stored request, in the reader's script."""
    group = html.escape(str(row["group_name"]))
    phone = format_clickable_phone(row.get("phone"), lang, fallback="—")
    if kind == PARENT:
        from app.handlers import parent_join

        uid = int(row["parent_telegram_id"])
        username = str(row.get("parent_username") or "").lstrip("@")
        return parent_join.pt(
            "approval_card", lang, group=group,
            parent_role=parent_join.pt("role_mother" if row.get("parent_type") == "mother" else "role_father", lang),
            parent=format_clickable_person(row["parent_name"], uid), phone=phone,
            tg=f"@{html.escape(username)}" if username else f"<code>{uid}</code>",
            children=parent_join._children_lines(row.get("children") or []),
        )
    uid = int(row["student_telegram_id"])
    username = str(row.get("student_username") or "").lstrip("@")
    return t(
        "join_approval_card", lang, group=group,
        full_name=format_clickable_person(row["full_name"], uid), phone=phone,
        tg=f"@{html.escape(username)}" if username else f"<code>{uid}</code>",
    )


def keyboard(kind: str, request_id: int, lang: str) -> InlineKeyboardMarkup:
    if kind == PARENT:
        from app.handlers import parent_join

        return parent_join.approval_kb(request_id, lang)
    return join_approval_kb(request_id, lang)


async def deliver(bot: Any, kind: str, request_id: int, row: dict[str, Any], sheets: Any = None) -> None:
    for chat_id in await recipients(str(row["group_name"]), sheets):
        try:
            lang = await get_user_lang(chat_id)
            sent = await bot.send_message(
                chat_id=chat_id, text=card(kind, row, lang),
                reply_markup=keyboard(kind, request_id, lang), parse_mode="HTML",
            )
        except Exception:
            logger.warning("join card %s:%s not delivered to %s", kind, request_id, chat_id, exc_info=True)
            continue
        message_id = getattr(sent, "message_id", None)
        if isinstance(message_id, int):
            async with db_connect(DB_PATH) as db:
                await db.execute(
                    "INSERT OR IGNORE INTO join_request_messages "
                    "(kind, request_id, chat_id, message_id, created_at) VALUES (?, ?, ?, ?, ?);",
                    (kind, int(request_id), int(chat_id), message_id, now_tashkent().isoformat()),
                )
                await db.commit()


async def sync_cards(
    bot: Any, kind: str, request_id: int, row: dict[str, Any], acted_on: Any = None
) -> None:
    """Every delivered copy except the pressed one: no buttons, plus who decided."""
    decision = await get_decision(kind, request_id)
    if not decision:
        return
    skip = (
        getattr(getattr(acted_on, "chat", None), "id", None),
        getattr(acted_on, "message_id", None),
    )
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT chat_id, message_id FROM join_request_messages WHERE kind = ? AND request_id = ?;",
            (kind, int(request_id)),
        ) as cur:
            copies = [(int(c), int(m)) for c, m in await cur.fetchall()]
    for chat_id, message_id in copies:
        if (chat_id, message_id) == skip:
            continue
        try:
            lang = await get_user_lang(chat_id)
            note = tx(decision["decision"], lang, who=html.escape(who_label(decision, lang)))
            await bot.edit_message_text(
                chat_id=chat_id, message_id=message_id,
                text=f"{card(kind, row, lang)}\n\n{note}", parse_mode="HTML", reply_markup=None,
            )
        except Exception:
            # Deleted card, blocked bot...: one copy never stops the others.
            logger.debug("join card %s:%s not synced in %s", kind, request_id, chat_id, exc_info=True)
