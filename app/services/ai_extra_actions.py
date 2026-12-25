"""
Executors of the voice / text AI drafts that reach full button parity.

Every function here runs ONLY after the user confirmed the draft card
("✅ Tasdiqlash", "✅ Hammasini tasdiqlash" or a spoken "Tasdiq"). Each one
calls the very same helpers as the reply-keyboard / inline buttons, so the
Sheets rows, SQLite mirrors, Audit_Log entries and notifications are
identical to the button flow. Role / scope checks are repeated here in Python
(never only in the prompt).

Imports of handler modules are lazy to avoid circular imports with
app.ai_assistant.
"""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import date
from types import SimpleNamespace
from typing import Any, Optional

from app.services import delivery
from app import database

logger = logging.getLogger(__name__)


def _l(lang: str, latn: str, cyrl: str) -> str:
    return cyrl if lang == "cyrl" else latn


def _fail(lang: str, reason_latn: str, reason_cyrl: str) -> str:
    return _l(lang, f"⚠️ Amalni bajarib bo‘lmadi: {reason_latn}", f"⚠️ Амални бажариб бўлмади: {reason_cyrl}")


async def _is_admin(user_id: int) -> bool:
    from app.config import ADMIN_IDS

    return int(user_id) in ADMIN_IDS or await database.is_dynamic_admin(int(user_id))


# ----------------------------------------------------------------------
# Callback adapter: runs an existing inline-button handler for the AI
# ----------------------------------------------------------------------


class _ProxyMessage:
    """Stands in for callback.message: edits are collected, answers are sent."""

    def __init__(self, bot: Any, chat_id: int, sink: list[str]) -> None:
        self.bot = bot
        self.chat = SimpleNamespace(id=int(chat_id), type="private")
        self.message_id = 0
        self._sink = sink

    async def edit_text(self, text: str, **_kwargs: Any) -> "_ProxyMessage":
        if text:
            self._sink.append(str(text))
        return self

    async def edit_reply_markup(self, **_kwargs: Any) -> "_ProxyMessage":
        return self

    async def answer(self, text: str, **kwargs: Any) -> Any:
        if self.bot is None:
            self._sink.append(str(text))
            return None
        return await self.bot.send_message(self.chat.id, text, **kwargs)

    async def delete(self) -> bool:
        return True


class _ProxyCallback:
    """Minimal CallbackQuery replacement (from_user, data, bot, message, answer)."""

    def __init__(self, bot: Any, user_id: int, full_name: str, data: str, sink: list[str]) -> None:
        self.bot = bot
        self.data = data
        self.id = f"ai-{user_id}"
        self.from_user = SimpleNamespace(
            id=int(user_id), full_name=full_name, first_name=full_name, username=None
        )
        self.message = _ProxyMessage(bot, user_id, sink)
        self._sink = sink

    async def answer(self, text: Optional[str] = None, show_alert: bool = False, **_kwargs: Any) -> bool:
        if text and text not in {"⏳"}:
            self._sink.append(html.escape(str(text)))
        return True


async def run_callback_handler(
    handler: Any, bot: Any, user_id: int, full_name: str, data: str, **extra: Any
) -> list[str]:
    """Invokes an aiogram callback handler with a proxy query; returns its texts."""
    sink: list[str] = []
    proxy = _ProxyCallback(bot, user_id, full_name, data, sink)
    await handler(proxy, **extra)
    return sink


# ----------------------------------------------------------------------
# 1. Add student (admin: direct create; teacher gets the invite link only)
# ----------------------------------------------------------------------


async def exec_add_student(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    if not await _is_admin(actor_id):
        return _l(lang, "⛔️ Bu amal uchun ruxsatingiz yo‘q.", "⛔️ Бу амал учун рухсатингиз йўқ.")
    from app.debt_view import format_uzs, get_group_monthly_fee
    from app.services import group_start
    from app.handlers.students import _ensure_extended_student_headers_sync
    from app.locales import t
    from app.scheduler import schedule_group_initial_notice
    from app.sheets import get_sheets_manager

    sheets = get_sheets_manager()
    group_name = str(payload.get("group") or "")
    full_name = str(payload.get("student_name") or "").strip()
    parent_phone = str(payload.get("parent_phone") or "")
    try:
        await asyncio.to_thread(_ensure_extended_student_headers_sync)
    except Exception:
        logger.exception("Student header check failed (AI add student)")
    created = await sheets.a_add_student(
        full_name=full_name,
        group_name=group_name,
        student_phone=str(payload.get("phone") or "") or "Yo'q",
        student_tg="",
        parent_phone=parent_phone,
        status="O'qiyapti",
        father_name="",
        father_phone=parent_phone,
    )
    sid = str((created or {}).get("Talaba_ID") or "").strip()
    if not sid:
        return _fail(lang, "talaba yaratilmadi", "талаба яратилмади")
    enroll = await sheets.a_enroll_student_in_active_cycle(
        group_name, sid, full_name, payload.get("enroll_mode") or None
    )
    schedule_group_initial_notice(bot, group_name)
    old_debt_rows: list[dict[str, Any]] = []
    if int(payload.get("old_debt_amount") or 0) > 0:
        # Prior debt at enrollment -> one row per month by the group's fee.
        from app.services import debt_queue

        old_debt_rows = await database.add_legacy_debts_split(
            student_id=sid,
            cycle_label="Avvalgi qarz",
            total_amount=int(payload["old_debt_amount"]),
            student_name=full_name,
            group_name=group_name,
            created_by=actor_id,
            monthly_fee=int(payload.get("old_debt_fee") or 0) or None,
        )
        await debt_queue.sync_legacy_sheet(sid, full_name, group_name)
        await database.sync_student_debt_everywhere(sid, reason="enrollment old debt")
    await database.log_audit_event(
        actor_id=actor_id,
        action="➕ Talaba qo'shildi",
        target=f"{full_name} ({sid}) | {group_name}",
        details="AI: talaba qo'shildi",
        actor_name=actor_name,
    )
    lines = [
        _l(
            lang,
            f"✅ <b>{html.escape(full_name)}</b> (<code>{html.escape(sid)}</code>) — 📚 <b>{html.escape(group_name)}</b> guruhiga qo‘shildi.",
            f"✅ <b>{html.escape(full_name)}</b> (<code>{html.escape(sid)}</code>) — 📚 <b>{html.escape(group_name)}</b> гуруҳига қўшилди.",
        )
    ]
    if old_debt_rows:
        total_old = sum(int(r.get("amount") or 0) for r in old_debt_rows)
        lines.append(
            _l(
                lang,
                f"📜 Eski qarz: <b>{format_uzs(total_old)}</b> — {len(old_debt_rows)} ta alohida oy (1-eski oy … {len(old_debt_rows)}-eski oy).",
                f"📜 Эски қарз: <b>{format_uzs(total_old)}</b> — {len(old_debt_rows)} та алоҳида ой (1-эски ой … {len(old_debt_rows)}-эски ой).",
            )
        )
    if enroll.get("mode") == "full" and group_start.needs_start_choice(enroll):
        lines.append(
            t(
                "enroll_result_full",
                lang,
                marked=int(enroll.get("marked") or 0),
                amount=format_uzs(await get_group_monthly_fee(sheets, group_name)),
            )
        )
    elif enroll.get("mode") == "new" and group_start.needs_start_choice(enroll):
        lines.append(
            t(
                "enroll_result_new",
                lang,
                remaining=int(enroll.get("remaining_lessons") or 0),
                amount=format_uzs(int(enroll.get("custom_amount") or 0)),
            )
        )
    if bot is not None:
        try:
            me = await bot.get_me()
            lines.append(
                _l(lang, "📱 Talabani botga ulash:", "📱 Талабани ботга улаш:")
                + f"\n<code>https://t.me/{me.username}?start=stu_{html.escape(sid)}</code>"
            )
            lines.append(
                _l(lang, "👨‍👩‍👧 Ota-ona havolasi:", "👨‍👩‍👧 Ота-она ҳаволаси:")
                + f"\n<code>https://t.me/{me.username}?start=par_{html.escape(sid)}</code>"
            )
        except Exception:
            logger.debug("bot.get_me failed for add-student links", exc_info=True)
    return "\n\n".join(lines)


# ----------------------------------------------------------------------
# 2. Cancel today's lesson ("🚫 Bugungi dars bo‘lmaydi")
# ----------------------------------------------------------------------


async def exec_cancel_today(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.database import is_lesson_cancelled
    from app.handlers.attendance import _can_manage_group, execute_cancel_today_lesson
    from app.locales import t
    from app.utils import today_tashkent

    group_name = str(payload.get("group") or "")
    if not group_name or not await _can_manage_group(actor_id, group_name):
        return _l(lang, "⛔️ Bu amal uchun ruxsatingiz yo‘q.", "⛔️ Бу амал учун рухсатингиз йўқ.")
    lesson_date = date.fromisoformat(str(payload.get("date")))
    if lesson_date != today_tashkent():
        return t("lesson_not_today_only_today", lang)
    session = int(payload.get("session") or 0) or None
    if await is_lesson_cancelled(group_name, lesson_date.isoformat(), session or 0):
        return t("lesson_not_today_already", lang, group=html.escape(group_name))
    result = await execute_cancel_today_lesson(
        bot, actor_id, actor_name, group_name, lesson_date, session, lang
    )
    return str(result.get("text") or "")


# ----------------------------------------------------------------------
# 3. Extra (makeup) lesson column
# ----------------------------------------------------------------------


async def exec_extra_lesson(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.handlers.attendance import _can_manage_group, ensure_lesson_date_ready

    group_name = str(payload.get("group") or "")
    if not group_name or not await _can_manage_group(actor_id, group_name):
        return _l(lang, "⛔️ Bu amal uchun ruxsatingiz yo‘q.", "⛔️ Бу амал учун рухсатингиз йўқ.")
    lesson_date = date.fromisoformat(str(payload.get("date")))
    result = await ensure_lesson_date_ready(bot, actor_id, group_name, lesson_date, None, allow_extra=True)
    status = str(result.get("status") or "")
    dmy = lesson_date.strftime("%d.%m.%Y")
    g = html.escape(group_name)
    if status == "extra_added":
        return _l(
            lang,
            f"➕ <b>{g}</b> — {dmy} qo‘shimcha dars qo‘shildi. Endi yo‘qlama qilishingiz mumkin («{group_name} hamma keldi»).",
            f"➕ <b>{g}</b> — {dmy} қўшимча дарс қўшилди. Энди йўқлама қилишингиз мумкин.",
        )
    if status == "rolled_over":
        return _l(
            lang,
            f"🔄 <b>{g}</b> — yangi sikl ochildi ({html.escape(str(result.get('cycle_title') or ''))}), {dmy} darsi tayyor.",
            f"🔄 <b>{g}</b> — янги цикл очилди ({html.escape(str(result.get('cycle_title') or ''))}), {dmy} дарси тайёр.",
        )
    if status == "ok":
        return _l(
            lang,
            f"ℹ️ <b>{g}</b> — {dmy} allaqachon dars kuni, yo‘qlama qilishingiz mumkin.",
            f"ℹ️ <b>{g}</b> — {dmy} аллақачон дарс куни, йўқлама қилишингиз мумкин.",
        )
    return _fail(lang, "qo‘shimcha dars qo‘shilmadi", "қўшимча дарс қўшилмади")


# ----------------------------------------------------------------------
# 4. Admin group settings: Guruh_TG_Chat_ID, start date, Kunlik_Dars_Soni
# ----------------------------------------------------------------------


async def exec_group_settings(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    if not await _is_admin(actor_id):
        return _l(lang, "⛔️ Bu amal uchun ruxsatingiz yo‘q.", "⛔️ Бу амал учун рухсатингиз йўқ.")
    field = str(payload.get("field") or "")
    if field == "tg_chat_id":
        return await _exec_group_chat_id(bot, actor_id, actor_name, payload, lang)
    if field == "start_date":
        return await _exec_group_start_date(bot, actor_id, actor_name, payload, lang)
    if field == "lessons_per_day":
        return await _exec_group_daily_lessons(bot, actor_id, actor_name, payload, lang)
    return _fail(lang, "noma’lum maydon", "номаълум майдон")


async def _exec_group_chat_id(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.database import AUDIT_GROUP_EDITED, log_audit_event
    from app.handlers.groups_info import _broadcast_group_update
    from app.scheduler import schedule_group_initial_notice
    from app.sheets import get_sheets_manager

    sheets = get_sheets_manager()
    group = await sheets.a_get_group(str(payload.get("group") or ""))
    if not group:
        return _fail(lang, "guruh topilmadi", "гуруҳ топилмади")
    canonical = str(group["Guruh_Nomi"]).strip()
    raw = str(payload.get("value") or "").strip()
    old_chat = str(group.get("Guruh_TG_Chat_ID") or "").strip()
    if raw != old_chat:
        await asyncio.to_thread(sheets.link_group_tg_chat, canonical, raw)
        await database.set_group_tg_chat_id(canonical, raw)
        await log_audit_event(
            actor_id=actor_id,
            action=AUDIT_GROUP_EDITED,
            target=canonical,
            details=f"AI: Guruh_TG_Chat_ID: {old_chat or '—'} → {raw}",
            actor_name=actor_name,
        )
        schedule_group_initial_notice(bot, canonical)
        await _broadcast_group_update(
            bot,
            sheets,
            canonical,
            change_items=[("Guruh_TG_Chat_ID", old_chat, raw)],
            triggered_by_user_id=actor_id,
        )
    return _l(
        lang,
        f"✅ <b>{html.escape(canonical)}</b> — Telegram guruh ID: <code>{html.escape(raw)}</code>",
        f"✅ <b>{html.escape(canonical)}</b> — Telegram гуруҳ ID: <code>{html.escape(raw)}</code>",
    )


async def _exec_group_start_date(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.database import AUDIT_GROUP_EDITED, log_audit_event, upsert_group_counter
    from app.handlers.groups_info import _broadcast_group_update, _current_group_start_date
    from app.locales import t
    from app.sheets import get_sheets_manager
    from app.utils import today_tashkent

    sheets = get_sheets_manager()
    group = await sheets.a_get_group(str(payload.get("group") or ""))
    if not group:
        return _fail(lang, "guruh topilmadi", "гуруҳ топилмади")
    canonical = str(group["Guruh_Nomi"]).strip()
    picked = date.fromisoformat(str(payload.get("value")))
    old_start = await _current_group_start_date(group)
    result = await sheets.a_reschedule_active_cycle_start(canonical, picked, today_tashkent())
    if not result.get("ok"):
        reason = result.get("reason")
        if reason == "all_past":
            return t("grp_edit_start_all_past", lang)
        if reason == "year_mismatch":
            return t("grp_edit_start_year_mismatch", lang, year=result.get("sheet_year"))
        if reason == "no_days":
            return t("grp_edit_start_no_days", lang)
        return _fail(lang, "guruh topilmadi", "гуруҳ топилмади")
    effective: date = result["start_date"]
    lesson_dates: list[date] = list(result["dates"])
    elapsed = int(result["elapsed"])
    start_str = effective.strftime("%d.%m.%Y")
    await upsert_group_counter(canonical, lesson_count=elapsed)
    await database.set_group_start_date(canonical, start_str)
    from app.services.lesson_backfill import schedule_group_backfill

    schedule_group_backfill(bot, canonical)
    await log_audit_event(
        actor_id=actor_id,
        action=AUDIT_GROUP_EDITED,
        target=canonical,
        details=(
            f"AI: Boshlanish_Sanasi: {old_start.strftime('%d.%m.%Y') if old_start else '—'} → "
            f"{start_str}; Otilgan_Dars_Hisoblagich: {elapsed}"
        ),
        actor_name=actor_name,
    )
    date_strs = list(result.get("date_strs") or [d.strftime("%d.%m") for d in lesson_dates])
    await _broadcast_group_update(
        bot,
        sheets,
        canonical,
        change_items=[("Boshlanish_Sanasi", old_start.strftime("%d.%m.%Y") if old_start else "", start_str)],
        dates_list=date_strs,
        triggered_by_user_id=actor_id,
    )
    return _l(
        lang,
        f"✅ <b>{html.escape(canonical)}</b> — boshlanish sanasi: <b>{start_str}</b> "
        f"(o‘tilgan: {elapsed}/{int(result['total'])}). Sanalar: {', '.join(date_strs)}",
        f"✅ <b>{html.escape(canonical)}</b> — бошланиш санаси: <b>{start_str}</b> "
        f"(ўтилган: {elapsed}/{int(result['total'])}). Саналар: {', '.join(date_strs)}",
    )


async def _exec_group_daily_lessons(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.database import AUDIT_GROUP_EDITED, log_audit_event
    from app.handlers.groups_info import _broadcast_group_update, remaining_schedule_dates
    from app.scheduler import resync_escalations_after_schedule_change
    from app.sheets import get_group_daily_lessons, get_sheets_manager

    sheets = get_sheets_manager()
    old_group = await sheets.a_get_group(str(payload.get("group") or ""))
    if not old_group:
        return _fail(lang, "guruh topilmadi", "гуруҳ топилмади")
    canonical = str(old_group["Guruh_Nomi"]).strip()
    new_daily = 2 if int(payload.get("value") or 1) >= 2 else 1
    old_daily = get_group_daily_lessons(old_group)
    if new_daily == old_daily:
        return _l(
            lang,
            f"ℹ️ <b>{html.escape(canonical)}</b> — kunlik darslar allaqachon {new_daily} ta.",
            f"ℹ️ <b>{html.escape(canonical)}</b> — кунлик дарслар аллақачон {new_daily} та.",
        )
    count = int(old_group.get("Oylik_Dars_Soni") or 12)
    days = str(old_group.get("Dars_Kunlari") or "")
    time_raw = str(old_group.get("Dars_Vaqti") or "")
    await asyncio.to_thread(sheets.update_group, canonical, {"Kunlik_Dars_Soni": str(new_daily)})
    await database.set_group_daily_lessons(canonical, new_daily)
    preserved_n = int(old_group.get("Otilgan_Dars_Hisoblagich") or 0)
    final_dates, rebuilt = await asyncio.to_thread(
        sheets.apply_schedule_change, canonical, count, days, time_raw, daily_changed=True
    )
    try:
        await resync_escalations_after_schedule_change(canonical, old_group)
    except Exception:
        logger.exception("Escalation resync failed for %s", canonical)
    await log_audit_event(
        actor_id=actor_id,
        action=AUDIT_GROUP_EDITED,
        target=canonical,
        details=f"AI: Kunlik_Dars_Soni: {old_daily} → {new_daily}",
        actor_name=actor_name,
    )
    sent = await _broadcast_group_update(
        bot,
        sheets,
        canonical,
        change_items=[("Kunlik_Dars_Soni", str(old_daily), str(new_daily))],
        dates_list=remaining_schedule_dates(final_dates, preserved_n) if rebuilt else None,
        triggered_by_user_id=actor_id,
    )
    return _l(
        lang,
        f"✅ <b>{html.escape(canonical)}</b> — kunlik darslar: {old_daily} → <b>{new_daily}</b>. Xabar yuborildi: {sent} ta.",
        f"✅ <b>{html.escape(canonical)}</b> — кунлик дарслар: {old_daily} → <b>{new_daily}</b>. Хабар юборилди: {sent} та.",
    )


# ----------------------------------------------------------------------
# 5. Legacy debt "✅ To‘landi"
# ----------------------------------------------------------------------


async def exec_legacy_paid(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    if not await _is_admin(actor_id):
        return _l(lang, "⛔️ Bu amal uchun ruxsatingiz yo‘q.", "⛔️ Бу амал учун рухсатингиз йўқ.")
    from app.handlers.students import _legacy_close_fifo, _legacy_unpaid_history

    debt_id = int(payload.get("debt_id") or 0)
    paid = bool(payload.get("paid", True))
    debt = await database.get_legacy_debt(debt_id)
    if not debt:
        return _fail(lang, "avvalgi qarz topilmadi", "аввалги қарз топилмади")
    if paid:
        if int(debt.get("is_paid") or 0):
            return _l(lang, f"ℹ️ Avvalgi qarz #{debt_id} allaqachon to‘langan.", f"ℹ️ Аввалги қарз #{debt_id} аллақачон тўланган.")
        # Strict FIFO: a newer old month is never paid before the oldest one.
        from app.services import debt_queue

        lock = await debt_queue.legacy_fifo_lock(debt)
        if lock:
            return _l(lang, f"🔒 Avval #{lock['head_idx']} to‘lansin", f"🔒 Аввал #{lock['head_idx']} тўлансин")
        res = await _legacy_close_fifo(bot, actor_id, actor_name, debt, debt_id)
        if res.get("reason") == "dates_missing":
            return debt_queue.dates_missing_text(res, lang, str(debt.get("student_name") or ""))
        if not res.get("ok"):
            return _fail(lang, "avvalgi qarz topilmadi", "аввалги қарз топилмади")
        closed = res.get("row") or debt
        debt_id = int(closed.get("id") or debt_id)
        label = html.escape(str(closed.get("cycle_label") or payload.get("label") or ""))
        prefix = f"{res['lock_notice_' + lang]}\n" if res.get("rerouted") else ""
        return prefix + _l(lang, f"✅ Avvalgi qarz #{debt_id} ({label}) to‘landi deb belgilandi.", f"✅ Аввалги қарз #{debt_id} ({label}) тўланди деб белгиланди.")
    await database.set_legacy_debt_paid(debt_id, False)
    await _legacy_unpaid_history(actor_id, actor_name, debt, bot=bot)
    label = html.escape(str(debt.get("cycle_label") or payload.get("label") or ""))
    return _l(lang, f"↩️ Avvalgi qarz #{debt_id} ({label}) qayta to‘lanmagan qilindi.", f"↩️ Аввалги қарз #{debt_id} ({label}) қайта тўланмаган қилинди.")


# ----------------------------------------------------------------------
# 6. Remind ALL debtors (private notices, never the group chat)
# ----------------------------------------------------------------------


async def exec_remind_all_debtors(
    bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str, teacher_name: str
) -> str:
    from app.announcements import send_targeted_debt_notices

    ids = [str(x) for x in payload.get("student_ids") or []]
    if not ids:
        return _fail(lang, "qarzdor topilmadi", "қарздор топилмади")
    result = await send_targeted_debt_notices(bot, actor_id, actor_name, teacher_name, ids)
    await delivery.report_actor(bot, actor_id, result.get("failed") or {})
    students = int(result.get("students_notified") or 0)
    parents = int(result.get("parents_notified") or 0)
    return _l(
        lang,
        f"🔔 Barcha qarzdorlarga eslatma yuborildi: talabalar — <b>{students}</b>, ota-onalar — <b>{parents}</b> (qarzdorlar: {len(ids)}).",
        f"🔔 Барча қарздорларга эслатма юборилди: талабалар — <b>{students}</b>, ота-оналар — <b>{parents}</b> (қарздорлар: {len(ids)}).",
    )


# ----------------------------------------------------------------------
# 7. Approvals (student join / parent join / role change) + main-admin role
# ----------------------------------------------------------------------


async def exec_request_decision(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    kind = str(payload.get("kind") or "")
    req_id = int(payload.get("request_id") or 0)
    approve = str(payload.get("decision") or "") == "approve"
    if kind == "join":
        from app.handlers.start import cb_join_approve, cb_join_reject

        if approve:
            mode = str(payload.get("enroll_mode") or "")
            data = f"join_approve:{req_id}" + (f":{mode}" if mode in {"full", "new"} else ":new")
            texts = await run_callback_handler(cb_join_approve, bot, actor_id, actor_name, data)
        else:
            texts = await run_callback_handler(cb_join_reject, bot, actor_id, actor_name, f"join_reject:{req_id}")
    elif kind == "parent_join":
        from app.handlers.parent_join import cb_pjoin_decision

        mode = str(payload.get("enroll_mode") or "")
        data = f"{'pjoin_ok' if approve else 'pjoin_no'}:{req_id}"
        if approve:
            data += f":{mode}" if mode in {"full", "new"} else ":new"
        texts = await run_callback_handler(cb_pjoin_decision, bot, actor_id, actor_name, data)
    elif kind == "role_change":
        if not await _is_admin(actor_id):
            return _l(lang, "⛔️ Bu amal uchun ruxsatingiz yo‘q.", "⛔️ Бу амал учун рухсатингиз йўқ.")
        from app.handlers.start import cb_approve_role_change, cb_reject_role_change

        if approve:
            texts = await run_callback_handler(
                cb_approve_role_change, bot, actor_id, actor_name, f"approve_role_change:{req_id}"
            )
        else:
            texts = await run_callback_handler(
                cb_reject_role_change, bot, actor_id, actor_name, f"reject_role_change:{req_id}"
            )
    else:
        return _fail(lang, "noma’lum so‘rov", "номаълум сўров")
    return "\n\n".join(texts) or _l(lang, "✅ Bajarildi.", "✅ Бажарилди.")


async def exec_main_role_switch(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.config import is_main_admin
    from app.handlers.start import cb_main_admin_role_switch

    if not is_main_admin(actor_id):
        from app.locales import t

        return t("role_switch_forbidden", lang)
    role = str(payload.get("target_role") or "")
    texts = await run_callback_handler(
        cb_main_admin_role_switch, bot, actor_id, actor_name, f"main_role:{role}"
    )
    return "\n\n".join(texts) or _l(lang, "✅ Rol almashtirildi.", "✅ Рол алмаштирилди.")


# ----------------------------------------------------------------------
# 8. Year rollover (admin) — same as the "🗓 Yangi yil" button
# ----------------------------------------------------------------------


async def exec_year_rollover(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    if not await _is_admin(actor_id):
        return _l(lang, "⛔️ Bu amal uchun ruxsatingiz yo‘q.", "⛔️ Бу амал учун рухсатингиз йўқ.")
    from app.scheduler import format_rollover_report, run_year_rollover

    result = await run_year_rollover(None, int(payload.get("year") or 0) or None, notify=False)
    await database.log_audit_event(
        actor_id=actor_id,
        action="🗓 Yillik o'tish",
        target=str(payload.get("year") or ""),
        details="AI: yillik o'tish",
        actor_name=actor_name,
    )
    return format_rollover_report(result)


async def build_today_report_text(lang: str) -> str:
    """The exact "📊 Bugungi hisobot" text of the admin button."""
    from app.handlers.menus import _load_cash_rows, _marked_today_sync, build_today_report, summarize_cash
    from app.sheets import get_sheets_manager
    from app.utils import today_tashkent

    day = today_tashkent()
    sheets = get_sheets_manager()
    groups = await asyncio.to_thread(sheets.get_all_groups)
    students = await asyncio.to_thread(sheets.get_all_students)
    marked = await asyncio.to_thread(_marked_today_sync, groups, day)
    cash = summarize_cash(await _load_cash_rows(day), day)
    return build_today_report(lang, day, groups, marked, students, cash)


# ----------------------------------------------------------------------
# 9. Own profile edit (name / phone) — Talaba, Ota-ona, Ustoz (and admin)
# ----------------------------------------------------------------------


async def exec_profile_edit(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.handlers.start import (
        _build_profile_card,
        apply_profile_name_change,
        apply_profile_phone_change,
    )
    from app.sheets import get_sheets_manager

    sheets_mgr = get_sheets_manager()
    built = await _build_profile_card(actor_id, None, lang, sheets_mgr)
    if not built:
        return _fail(lang, "profil topilmadi", "профил топилмади")
    role, _card, meta = built
    field = str(payload.get("field") or "")
    value = str(payload.get("value") or "")
    if field == "name":
        await apply_profile_name_change(actor_id, None, role, meta, value, lang, sheets_mgr)
        what = _l(lang, "Ism", "Исм")
    elif field == "phone":
        await apply_profile_phone_change(actor_id, None, actor_name, role, meta, value, sheets_mgr)
        what = _l(lang, "Telefon", "Телефон")
    else:
        return _fail(lang, "noma’lum maydon", "номаълум майдон")
    return _l(
        lang,
        f"✅ Profil yangilandi: {what} → <b>{html.escape(value)}</b>",
        f"✅ Профил янгиланди: {what} → <b>{html.escape(value)}</b>",
    )


# ----------------------------------------------------------------------
# 10. Courses / tuition / address (read-only, for parents & students too)
# ----------------------------------------------------------------------


async def build_courses_info_text(lang: str) -> str:
    """Courses with monthly tuition + the center's address and phones."""
    from app import config
    from app.database import get_courses
    from app.services.money_input import format_amount

    courses = await get_courses(active_only=True)
    lines: list[str] = [_l(lang, "📚 <b>Kurslar va narxlar</b>", "📚 <b>Курслар ва нархлар</b>"), ""]
    if not courses:
        lines.append(_l(lang, "Hozircha faol kurslar yo‘q.", "Ҳозирча фаол курслар йўқ."))
    for idx, course in enumerate(courses, start=1):
        price = int(course.get("price") or 0)
        price_txt = (
            _l(lang, f"{format_amount(price)} so‘m / oy", f"{format_amount(price)} сўм / ой")
            if price > 0
            else _l(lang, "narxini administratordan so‘rang", "нархини администратордан сўранг")
        )
        line = f"{idx}. <b>{html.escape(str(course.get('name') or ''))}</b> — {price_txt}"
        extra = [str(course.get(k) or "").strip() for k in ("duration", "schedule")]
        extra = [x for x in extra if x]
        if extra:
            line += f" ({html.escape(', '.join(extra))})"
        lines.append(line)
    contact: list[str] = []
    if getattr(config, "CENTER_ADDRESS", ""):
        contact.append(_l(lang, "🏢 Manzil: ", "🏢 Манзил: ") + f"<b>{html.escape(config.CENTER_ADDRESS)}</b>")
    if getattr(config, "CENTER_LANDMARK", ""):
        contact.append(_l(lang, "📍 Mo‘ljal: ", "📍 Мўлжал: ") + html.escape(config.CENTER_LANDMARK))
    phones = [p for p in (getattr(config, "CENTER_PHONE", ""), getattr(config, "CENTER_PHONE_2", "")) if p]
    if phones:
        contact.append("📞 " + ", ".join(html.escape(p) for p in phones))
    if contact:
        lines += [""] + contact
    return "\n".join(lines)


# ----------------------------------------------------------------------
# 👁 Kuzatuvchi (observer) management (same service as the admin buttons)
# ----------------------------------------------------------------------


async def exec_observer_invite(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.ai_assistant import tr
    from app.services import observers as observer_service

    if not await _is_admin(actor_id):
        return tr("no_permission", lang)
    link = await observer_service.create_invite_link(bot, actor_id)
    return tr("done_observer_invite", lang, link=html.escape(link))


async def exec_observer_assign(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.ai_assistant import tr
    from app.locales import t
    from app.services import observers as observer_service

    if not await _is_admin(actor_id):
        return tr("no_permission", lang)
    target_id = int(payload["telegram_id"])
    ok, key, name = await observer_service.assign_observer(bot, actor_id, target_id)
    if not ok:
        return t(key, lang)
    return tr("done_observer_assign", lang, name=html.escape(str(payload.get("name") or name)), tg_id=target_id)


async def exec_observer_remove(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    from app.ai_assistant import tr
    from app.locales import t
    from app.services import observers as observer_service

    if not await _is_admin(actor_id):
        return tr("no_permission", lang)
    target_id = int(payload["telegram_id"])
    ok, key, name = await observer_service.remove_observer(bot, actor_id, target_id)
    if not ok:
        return t(key, lang)
    return tr("done_observer_remove", lang, name=html.escape(str(payload.get("name") or name)))


# ----------------------------------------------------------------------
# 🔗 Ota–Bola family link (link / update relation / unlink)
# ----------------------------------------------------------------------


async def exec_family_link(bot: Any, actor_id: int, actor_name: str, payload: dict[str, Any], lang: str) -> str:
    if not await _is_admin(actor_id):
        return _l(lang, "⛔️ Bu amal uchun ruxsatingiz yo‘q.", "⛔️ Бу амал учун рухсатингиз йўқ.")
    from app.handlers.family_history import _link_done_text, create_link
    from app.services.fin_texts import ft as fin_ft

    sid = str(payload.get("student_id") or "")
    target_id = int(payload.get("target_id") or 0)
    mode = str(payload.get("mode") or "link")
    key = str(payload.get("relation_key") or "other")
    custom = str(payload.get("relation_label") or "")
    links = await database.get_family_links_for_student(sid)
    link = next((lk for lk in links if int(lk["target_telegram_id"]) == target_id), None)
    if mode == "unlink":
        if not link:
            return fin_ft("fam_not_found", lang)
        await database.delete_family_link(int(link["id"]))
        return fin_ft(
            "fam_unlinked",
            lang,
            student_name=html.escape(str(link.get("student_name") or sid)),
            target_name=html.escape(str(payload.get("target_name") or target_id)),
        )
    if mode == "update" and link:
        from app.services.fin_texts import relation_label

        await database.update_family_link_relation(
            int(link["id"]), key, custom if key == "other" else relation_label(key, "", "latn")
        )
        fresh = await database.get_family_link(int(link["id"])) or link
        return await _link_done_text(fresh, lang, "fam_updated")
    created = await create_link(bot, actor_id, sid, target_id, key, custom)
    if not created:
        return fin_ft("fam_not_found", lang)
    return await _link_done_text(created, lang)
