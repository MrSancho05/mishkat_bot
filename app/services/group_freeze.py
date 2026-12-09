"""
Admin-only group freeze (❄️ Guruhni muzlatish / Muzlatishdan chiqarish).

State lives in BOTH Google Sheets (Guruhlar.Holat + Muzlatilgan_Sana) and
SQLite (`group_status`), so a restart never loses it. While a group is frozen
the bot suspends everything automatic for it:
  * lesson reminders (group chat, teacher, students, parents),
  * the 3-stage attendance escalation and manual attendance marking,
  * monthly fee accrual (no new cycle is opened) and every debt reminder.
Unfreezing flips the status back to ✅ Faol and everything resumes on the next
scheduler tick, with all previous group data untouched.
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any, Iterable, Optional

from app import database
from app.config import ADMIN_IDS
from app.locales import t
from app.utils import now_tashkent

logger = logging.getLogger(__name__)

FROZEN_BADGE = {"latn": "❄️ Muzlatilgan", "cyrl": "❄️ Музлатилган"}
ACTIVE_BADGE = {"latn": "✅ Faol", "cyrl": "✅ Фаол"}


def group_key(group_name: Any) -> str:
    return " ".join(str(group_name or "").split()).casefold()


def _row_frozen(group: Optional[dict[str, Any]]) -> bool:
    from app.sheets import is_group_row_frozen

    return is_group_row_frozen(group)


async def frozen_group_keys() -> set[str]:
    try:
        return await database.get_frozen_group_keys()
    except Exception:
        logger.exception("[FREEZE] Could not read frozen groups from SQLite")
        return set()


async def is_group_frozen(
    group_name: Any, group_row: Optional[dict[str, Any]] = None, keys: Optional[set[str]] = None
) -> bool:
    """SQLite status OR the Guruhlar row (Holat == Muzlatilgan)."""
    if group_row is not None and _row_frozen(group_row):
        return True
    name = group_name or (group_row or {}).get("Guruh_Nomi")
    if keys is None:
        keys = await frozen_group_keys()
    return group_key(name) in keys


async def active_groups(groups: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drops frozen groups (one SQLite read for the whole list)."""
    keys = await frozen_group_keys()
    return [
        g
        for g in groups
        if not await is_group_frozen(g.get("Guruh_Nomi"), g, keys)
    ]


async def frozen_keys_for(groups: Iterable[dict[str, Any]]) -> set[str]:
    """SQLite frozen keys + every row whose Guruhlar.Holat says Muzlatilgan."""
    keys = set(await frozen_group_keys())
    for g in groups:
        if _row_frozen(g):
            keys.add(group_key(g.get("Guruh_Nomi")))
    return keys


def badge(lang: str = "latn", frozen: bool = True) -> str:
    table = FROZEN_BADGE if frozen else ACTIVE_BADGE
    return table.get(lang, table["latn"])


def label_with_badge(name: str, frozen: bool, lang: str = "latn") -> str:
    """'Kids 2' -> 'Kids 2 · ❄️ Muzlatilgan' for frozen groups (lists, buttons)."""
    return f"{name} · {badge(lang)}" if frozen else name


async def is_admin_user(user_id: int) -> bool:
    if int(user_id) in ADMIN_IDS:
        return True
    try:
        if await database.is_dynamic_admin(int(user_id)):
            return True
    except Exception:
        logger.debug("dynamic admin check failed", exc_info=True)
    user = await database.get_user(int(user_id))
    return bool(user and user.get("role") == "admin")


async def frozen_notice(lang: str, group_name: str = "") -> str:
    return t("group_frozen_notice", lang, guruh_nomi=html.escape(group_name or ""))


async def set_group_frozen(
    bot: Any,
    actor_id: int,
    actor_name: str,
    group_name: str,
    frozen: bool,
) -> dict[str, Any]:
    """
    Freeze / unfreeze a group (ADMIN ONLY). Sheets is written first, then SQLite;
    when SQLite fails the Sheets cell is restored, so both always agree.
    """
    from app.sheets import get_sheets_manager

    if not await is_admin_user(actor_id):
        return {"ok": False, "reason": "not_admin"}
    sheets = get_sheets_manager()
    group = await asyncio.to_thread(sheets.get_group, group_name)
    if not group:
        return {"ok": False, "reason": "group_not_found"}
    canonical = str(group.get("Guruh_Nomi") or group_name).strip()
    was_frozen = await is_group_frozen(canonical, group)
    if was_frozen == bool(frozen):
        return {
            "ok": False,
            "reason": "already_frozen" if frozen else "already_active",
            "group_name": canonical,
        }

    frozen_at = now_tashkent().strftime("%d.%m.%Y %H:%M") if frozen else ""
    previous_at = str(group.get("Muzlatilgan_Sana") or "")
    if not await asyncio.to_thread(sheets.set_group_status, canonical, bool(frozen), frozen_at):
        return {"ok": False, "reason": "save_failed", "group_name": canonical}
    try:
        await database.set_group_status_db(
            canonical, bool(frozen), changed_by=int(actor_id), frozen_at=frozen_at or None
        )
    except Exception:
        logger.exception("[FREEZE] SQLite write failed for %r; restoring Sheets", canonical)
        try:
            await asyncio.to_thread(sheets.set_group_status, canonical, was_frozen, previous_at)
        except Exception:
            logger.exception("[FREEZE] Could not restore Guruhlar.Holat for %r", canonical)
        return {"ok": False, "reason": "save_failed", "group_name": canonical}

    try:
        await database.log_audit_event(
            actor_id=int(actor_id),
            action=database.AUDIT_GROUP_FROZEN if frozen else database.AUDIT_GROUP_UNFROZEN,
            target=canonical,
            details=f"Holat: {'Faol → Muzlatilgan' if frozen else 'Muzlatilgan → Faol'}",
            actor_name=actor_name or "",
            actor_role="admin",
        )
    except Exception:
        logger.exception("[FREEZE] Audit log failed for %r", canonical)

    await _notify_teacher(bot, sheets, group, canonical, bool(frozen))
    logger.info("[FREEZE] %r -> %s by %s", canonical, "frozen" if frozen else "active", actor_id)
    return {
        "ok": True,
        "reason": "",
        "group_name": canonical,
        "frozen": bool(frozen),
        "frozen_at": frozen_at,
    }


async def _notify_teacher(
    bot: Any, sheets: Any, group: dict[str, Any], group_name: str, frozen: bool
) -> None:
    if bot is None:
        return
    try:
        from app.scheduler import _group_teacher_chat_id, _safe_send_message

        teacher_cid = await _group_teacher_chat_id(sheets, group)
        if not teacher_cid:
            return
        lang = await database.get_user_lang(teacher_cid)
        await _safe_send_message(
            bot,
            teacher_cid,
            t(
                "group_frozen_teacher_notice" if frozen else "group_unfrozen_teacher_notice",
                lang,
                guruh_nomi=html.escape(group_name),
            ),
        )
    except Exception:
        logger.exception("[FREEZE] Teacher notice failed for %r", group_name)


async def sync_group_status_from_sheets() -> int:
    """
    Startup: Guruhlar.Holat (if filled) is authoritative -> SQLite. A frozen
    group whose Holat cell is empty (column deleted / new) is written back to
    Sheets, so neither store ever forgets a freeze. Returns changed rows.
    """
    from app.sheets import get_sheets_manager

    sheets = get_sheets_manager()
    try:
        groups = await asyncio.to_thread(sheets.get_all_groups)
    except Exception:
        logger.exception("[FREEZE] Startup sync: could not load Guruhlar")
        return 0
    keys = await frozen_group_keys()
    changed = 0
    for group in groups:
        name = str(group.get("Guruh_Nomi") or "").strip()
        if not name:
            continue
        holat = str(group.get("Holat") or "").strip()
        db_frozen = group_key(name) in keys
        try:
            if holat:
                sheet_frozen = _row_frozen(group)
                if sheet_frozen != db_frozen:
                    await database.set_group_status_db(
                        name, sheet_frozen, frozen_at=str(group.get("Muzlatilgan_Sana") or "") or None
                    )
                    changed += 1
            elif db_frozen:
                row = await database.get_group_status_db(name)
                await asyncio.to_thread(
                    sheets.set_group_status, name, True, str((row or {}).get("frozen_at") or "")
                )
                changed += 1
        except Exception:
            logger.exception("[FREEZE] Startup sync failed for %r", name)
    if changed:
        logger.info("[FREEZE] Startup sync updated %d group status row(s)", changed)
    return changed
