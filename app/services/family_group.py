"""
👨‍👩‍👧‍👦 Which students are one family, for one combined receipt: they share a parent's
Telegram chat, a parent's phone (also while the parent has not started the bot)
or a 🔗 father / mother link.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Iterable

from app import database

logger = logging.getLogger(__name__)

PARENT_CHAT_COLUMNS = ("Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID")
PARENT_PHONE_COLUMNS = ("Otasi_Tel", "Onasi_Tel", "OtaOna_Tel")
PARENT_RELATIONS = ("otasi", "onasi")
MAX_FAMILY = 10  # a contact shared by more students is not a family's


def _sid(student: dict[str, Any]) -> str:
    return str(student.get("Talaba_ID") or "").strip()


def chat_keys(student: dict[str, Any]) -> set[int]:
    """The parents' Telegram chats written on the student."""
    out: set[int] = set()
    for column in PARENT_CHAT_COLUMNS:
        try:
            chat_id = int(str(student.get(column) or "").strip())
        except ValueError:
            continue
        if chat_id > 0:
            out.add(chat_id)
    return out


def phone_keys(student: dict[str, Any]) -> set[str]:
    """The last 9 digits of the parents' phones; dummy numbers are skipped."""
    out: set[str] = set()
    for column in PARENT_PHONE_COLUMNS:
        digits = re.sub(r"\D", "", str(student.get(column) or ""))[-9:]
        if len(digits) == 9 and len(set(digits)) > 1:
            out.add(digits)
    return out


async def parent_links() -> dict[str, set[int]]:
    """Student ID -> accounts linked to them as father or mother."""
    out: dict[str, set[int]] = {}
    for sid, target in await database.list_family_link_pairs(PARENT_RELATIONS):
        out.setdefault(sid, set()).add(target)
    return out


def _keys(student: dict[str, Any], links: dict[str, set[int]]) -> set[str]:
    chats = chat_keys(student) | links.get(_sid(student), set())
    return {f"chat:{c}" for c in chats} | {f"tel:{p}" for p in phone_keys(student)}


async def _all_students() -> list[dict[str, Any]]:
    from app.sheets import get_sheets_manager

    return await asyncio.to_thread(get_sheets_manager().get_all_students)


async def family_of(students: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """``students`` and every payable sibling of any of them, ordered by ID."""
    from app.services import payment_receipts as R

    family = {_sid(s): s for s in students if _sid(s)}
    if not family:
        return []
    try:
        links = await parent_links()
        rows: dict[str, dict[str, Any]] = {}
        for row in await _all_students():
            if _sid(row):
                rows.setdefault(_sid(row), row)
        owners: dict[str, set[str]] = {}
        for sid, row in rows.items():
            for key in _keys(row, links):
                owners.setdefault(key, set()).add(sid)
        wanted = {key for sid, s in family.items() for key in _keys(rows.get(sid, s), links)}
        for key in wanted:
            sids = owners.get(key, set())
            if len(sids) <= MAX_FAMILY:
                for sid in sids:
                    if sid not in family and R.is_payable(rows[sid]):
                        family[sid] = rows[sid]
    except Exception:
        logger.warning("[FAMILY] siblings lookup failed", exc_info=True)
    return [family[sid] for sid in sorted(family)]


def is_parent_of(user_id: int, student: dict[str, Any], links: dict[str, set[int]]) -> bool:
    uid = int(user_id)
    if str(student.get("Talaba_Chat_ID") or "").strip() == str(uid):
        return False
    return uid in chat_keys(student) or uid in links.get(_sid(student), set())
