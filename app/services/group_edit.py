"""✏️ Several fields of a group saved at once, with at most ONE notice about it."""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import date
from typing import Any, Optional

from app import database
from app.database import AUDIT_GROUP_EDITED, log_audit_event
from app.sheets import get_group_daily_lessons, get_sheets_manager, parse_weekdays
from app.utils import is_agreed_lesson_time, normalize_session_times, parse_lesson_sessions, today_tashkent

logger = logging.getLogger(__name__)

FIELDS = ("name", "days", "time", "lessons", "daily", "fee", "teacher", "start", "chat_id")


def clean_time(raw: str, days: list[int], daily: int) -> Optional[str]:
    """The canonical Dars_Vaqti: one time, «Kelishilgan vaqtda», or one per
    lesson day ("Dush 14:00, Chor 15:30"); None when it does not fit."""
    if is_agreed_lesson_time(raw):
        from app.utils import AGREED_LESSON_TIME

        return AGREED_LESSON_TIME
    uniform = normalize_session_times(raw, daily)
    if uniform:
        return uniform
    from app.locales import WEEKDAYS_SHORT

    _one, per_day = parse_lesson_sessions(raw)
    if sorted(per_day) != sorted(days):
        return None
    parts = []
    for day in sorted(days):
        value = normalize_session_times(" / ".join(per_day[day]), daily)
        if not value:
            return None
        parts.append(f"{WEEKDAYS_SHORT['latn'][day]} {value}")
    return ", ".join(parts)


async def save(
    bot: Any, actor_id: int, actor_name: str, group_name: str, new: dict[str, Any], announce: bool
) -> dict[str, Any]:
    """
    ``new`` holds the fields to change: name, days ([0..6]), time, lessons (8/12),
    daily (1/2), fee, teacher (Ustoz_ID), start (date), chat_id. Values must be
    valid already. Everything is written first; then one message with all the
    changes goes to the group, or none.
    -> {"ok", "reason", "group", "changes": [(field, old, new)], "sent", "start_error"}
    """
    from app.handlers import groups_info as G
    from app.scheduler import resync_escalations_after_schedule_change, schedule_group_initial_notice
    from app.services.lesson_backfill import schedule_group_backfill

    sheets = get_sheets_manager()
    old = await sheets.a_get_group(group_name)
    if not old:
        return {"ok": False, "reason": "not_found"}
    group = str(old["Guruh_Nomi"]).strip()
    changes: list[tuple[str, str, str]] = []
    dates: Optional[list[str]] = None
    start_error = ""  # the other fields are saved even when the calendar refuses this date

    def cell(column: str) -> str:
        return str(old.get(column) or "").strip()

    # Checked before anything is written.
    rename = str(new.get("name") or "").strip()
    if rename == group:
        rename = ""
    if rename:
        twin = await sheets.a_get_group(rename)
        if twin and str(twin["Guruh_Nomi"]).strip().lower() != group.lower():
            return {"ok": False, "reason": "exists"}

    old_start = await G._current_group_start_date(old)
    start: Optional[date] = new.get("start")
    daily_old = get_group_daily_lessons(old)
    daily = int(new.get("daily") or daily_old)
    days = sorted(new["days"]) if new.get("days") else parse_weekdays(cell("Dars_Kunlari"))
    lessons = int(new.get("lessons") or cell("Oylik_Dars_Soni") or 12)
    time = str(new.get("time") or cell("Dars_Vaqti"))
    if str(lessons) != (cell("Oylik_Dars_Soni") or "12"):
        changes.append(("Oylik_Dars_Soni", cell("Oylik_Dars_Soni") or "12", str(lessons)))
    days_text = G._format_days_from_indices(days, "latn")
    if days != parse_weekdays(cell("Dars_Kunlari")):
        changes.append(("Dars_Kunlari", cell("Dars_Kunlari"), days_text))
    if time != cell("Dars_Vaqti"):
        changes.append(("Dars_Vaqti", cell("Dars_Vaqti"), time))
    if daily != daily_old:
        changes.append(("Kunlik_Dars_Soni", str(daily_old), str(daily)))
    if changes:
        if daily != daily_old:
            # Stored first: it decides 1 or 2 columns per day of the new calendar.
            await asyncio.to_thread(sheets.update_group, group, {"Kunlik_Dars_Soni": str(daily)})
            await database.set_group_daily_lessons(group, daily)
        final, rebuilt = await asyncio.to_thread(
            sheets.apply_schedule_change, group, lessons, days_text, time, daily_changed=daily != daily_old
        )
        if rebuilt:
            dates = G.remaining_schedule_dates(final, int(old.get("Otilgan_Dars_Hisoblagich") or 0))
        await database.set_group_lesson_time(group, time)
        try:
            await resync_escalations_after_schedule_change(group, old)
        except Exception:
            logger.exception("Escalation resync failed for %s", group)

    if start and start != old_start:
        moved = await sheets.a_reschedule_active_cycle_start(group, start, today_tashkent())
        if not moved.get("ok"):
            start_error = str(moved.get("reason") or "failed")
        else:
            shown = moved["start_date"].strftime("%d.%m.%Y")
            await database.upsert_group_counter(group, lesson_count=int(moved["elapsed"]))
            await database.set_group_start_date(group, shown)
            schedule_group_backfill(bot, group)
            dates = list(moved.get("date_strs") or [f"{d:%d.%m}" for d in moved["dates"]])
            if moved["start_date"] != old_start:
                changes.append(("Boshlanish_Sanasi", old_start.strftime("%d.%m.%Y") if old_start else "", shown))

    if new.get("fee") and str(new["fee"]) != "".join(c for c in cell("Oylik_Tolov_Summa") if c.isdigit()):
        await asyncio.to_thread(G._sync_update_group_fee, sheets, group, int(new["fee"]))
        changes.append(("Oylik_Tolov_Summa", cell("Oylik_Tolov_Summa"), str(int(new["fee"]))))

    if new.get("teacher"):
        old_chat = cell("Ustoz_Chat_ID")
        old_name = (await G._resolve_group_teacher_info(sheets, old_chat, "latn"))["name"] if old_chat else ""
        assigned = await asyncio.to_thread(sheets.set_group_teacher, group, str(new["teacher"]))
        if assigned["changed"]:
            new_chat = str(assigned["chat_id"] or "")
            await G._clear_group_link_in_teacher_meta(group)
            for chat in {old_chat, new_chat} - {""}:
                await asyncio.to_thread(G._sync_refresh_teacher_groups_column, sheets, chat)
            teacher = await sheets.a_get_teacher_by_id(str(new["teacher"])) or {}
            changes.append(("Ustoz", old_name or old_chat or "—", str(teacher.get("F.I.O.") or new_chat)))
            if new_chat.isdigit() and int(new_chat) != actor_id:
                try:
                    lang = await database.get_user_lang(int(new_chat))
                    await bot.send_message(
                        int(new_chat),
                        G._lt("teacher_reassigned_notify", lang, group=html.escape(rename or group)), parse_mode="HTML",
                    )
                except Exception:
                    logger.warning("Teacher of %s was not told", group, exc_info=True)

    chat_id = str(new.get("chat_id") or "").strip()
    if chat_id and chat_id != cell("Guruh_TG_Chat_ID"):
        await asyncio.to_thread(sheets.link_group_tg_chat, group, chat_id)
        await database.set_group_tg_chat_id(group, chat_id)
        schedule_group_initial_notice(bot, group)
        changes.append(("Guruh_TG_Chat_ID", cell("Guruh_TG_Chat_ID"), chat_id))

    if rename:  # last: everything above used the old name
        await asyncio.to_thread(G._sync_rename_group_everywhere, sheets, group, rename)
        await G._rename_group_in_sqlite(group, rename)
        await database.rename_group_weekly_reminder(group, rename)
        changes.append(("Guruh_Nomi", group, rename))

    current = rename or group
    if not changes:
        return {"ok": True, "group": current, "changes": [], "sent": 0, "start_error": start_error}
    await log_audit_event(
        actor_id=actor_id, action=AUDIT_GROUP_EDITED,
        target=f"{group} → {rename}" if rename else group,
        details="; ".join(f"{f}: {o or '—'} → {n}" for f, o, n in changes), actor_name=actor_name,
    )
    sent = 0
    if announce:
        sent = await G._broadcast_group_update(
            bot, sheets, current, change_items=changes, dates_list=dates, triggered_by_user_id=actor_id
        )
    return {"ok": True, "group": current, "changes": changes, "sent": sent, "start_error": start_error}
