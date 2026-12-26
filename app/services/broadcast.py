"""📢 One announcement to an exact, deduplicated list of chats."""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any, Optional

from app import database
from app.announcements import signature_for
from app.database import AUDIT_ANNOUNCEMENT, log_audit_event
from app.services import delivery, observers
from app.sheets import get_sheets_manager

logger = logging.getLogger(__name__)

ROLES = ("student", "parent", "teacher")
_PARENT_COLUMNS = ("Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID")
_TITLES = {"latn": "📢 <b>E'lon</b>", "cyrl": "📢 <b>Эълон</b>"}


async def audience(roles: list[str], groups: Optional[list[str]] = None, group_chats: bool = False) -> dict[str, list[int]]:
    """
    {"people": [...], "chats": [...]}: every chat once, whoever it belongs to.
    ``groups`` None = the whole center; only active students and their families.
    """
    from app.scheduler import _parse_int_chat_id as chat

    sheets = get_sheets_manager()
    wanted = None if groups is None else {g.strip().lower() for g in groups}
    people: dict[int, None] = {}
    chats: dict[int, None] = {}

    def add(target: dict[int, None], raw: Any) -> None:
        value = chat(raw)
        if value:
            target[value] = None

    students = await asyncio.to_thread(sheets.get_all_students, None, True)
    if wanted is not None:
        students = [s for s in students if str(s.get("Guruh") or "").strip().lower() in wanted]
    sids = {str(s.get("Talaba_ID") or "").strip() for s in students} - {""}
    linked = [u for u in await database.list_family_link_candidates() if str(u.get("linked_student_id") or "").strip() in sids]
    for student in students:
        if "student" in roles:
            add(people, student.get("Talaba_Chat_ID"))
        if "parent" in roles:
            for column in _PARENT_COLUMNS:
                add(people, student.get(column))
            for link in await database.get_family_links_for_student(str(student.get("Talaba_ID") or "").strip()):
                add(people, link.get("target_telegram_id"))
    for user in linked:
        if user["roles"] and set(user["roles"]) & set(roles):
            add(people, user["telegram_id"])
    rows = await asyncio.to_thread(sheets.get_all_groups)
    if wanted is not None:
        rows = [g for g in rows if str(g.get("Guruh_Nomi") or "").strip().lower() in wanted]
    if "teacher" in roles:
        for group in rows:
            add(people, group.get("Ustoz_Chat_ID"))
        if wanted is None:
            for teacher in await asyncio.to_thread(sheets.get_all_teachers, True):
                add(people, teacher.get("Chat_ID"))
    if group_chats:
        for group in rows:
            add(chats, group.get("Guruh_TG_Chat_ID") or await database.get_group_tg_chat_id(str(group.get("Guruh_Nomi") or "")))
    return {"people": sorted(c for c in people if c > 0), "chats": sorted(c for c in chats if c < 0)}


def message(text: str, lang: str) -> str:
    return f"{_TITLES['cyrl' if lang == 'cyrl' else 'latn']}\n\n{html.escape(text.strip())}\n\n<i>{signature_for(lang)}</i>"


async def send(bot: Any, actor_id: int, actor_name: str, text: str, target: dict[str, list[int]], label: str) -> dict[str, Any]:
    """-> {"sent": n, "failed": {chat_id: reason}}; every chat gets it once."""
    from app.scheduler import _safe_send_message

    sent = 0
    bodies = {lang: message(text, lang) for lang in ("latn", "cyrl")}
    with delivery.collect() as failed:
        # Kuzatuvchi gets one summary copy instead of one per person.
        async with observers.digest_scope(bot) as digest:
            for chat_id in [*target["people"], *target["chats"]]:
                lang = await database.get_user_lang(chat_id) if chat_id > 0 else "latn"
                if await _safe_send_message(bot, chat_id, bodies[lang if lang in bodies else "latn"]):
                    sent += 1
                    if chat_id > 0:
                        digest.add(group=label, kind="announcement", when="", bodies=bodies, recipient=str(chat_id))
                await asyncio.sleep(0.05)
    await log_audit_event(
        actor_id=actor_id, action=AUDIT_ANNOUNCEMENT, target=label[:200], details=f"general: {text[:300]}", actor_name=actor_name
    )
    logger.info("[BROADCAST] by %s to %s: sent %s, failed %s", actor_id, label, sent, len(failed))
    return {"sent": sent, "failed": dict(failed)}
