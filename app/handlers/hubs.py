"""
📱 The app-like navigation: every bottom tab opens ONE inline card, and every
screen of that card is an in-place edit with a breadcrumb and "⬅️ Orqaga".

    hub:<screen>            a hub screen (today, pay, study, manage, ...)
    hub:go:<section>        an existing feature drawn inside the card
    hub:att:/attg:/paygrp:  one-tap attendance / payment of a group
    hub:req: / hub:rcpt:    one pending request / receipt
    hub:obs...              the read-only Kuzatuvchi screens
    qs:...                  student / group action cards (also: typed search)

The features themselves are the existing handlers, called through
``HubMessage`` — nothing is reimplemented here.
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any, Optional

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatType
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import database
from app.database import get_user_lang
from app.keyboards import join_approval_kb, pair_buttons
from app.locales import button_texts, t
from app.services import debtors_report
from app.services import group_freeze, hub_nav, join_requests, quick_search, role_switch, teacher_contacts
from app.services import observers as observer_copies
from app.services.hub_nav import HubCallback, HubMessage
from app.sheets import RESERVE_GROUP_NAME, get_sheets_manager
from app.states import AttendanceStates, PaymentStates, StudentManageStates
from app.utils import format_clickable_person, format_clickable_phone, today_tashkent
from app.webapp import menu as webapp_menu

logger = logging.getLogger(__name__)
router = Router(name="hubs")
search_router = Router(name="quick_search")

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "loading": "⏳ Yuklanmoqda...",
        "forbidden": "⛔️ Bu bo‘lim siz uchun yopiq.",
        "today": "📋 Bugun", "pay": "💳 To'lovlar", "study": "📚 O'quv", "manage": "⚙️ Boshqaruv",
        "ann": "📢 E'lonlar", "people": "👥 Odamlar & Ruxsatlar", "settings": "⚙️ Sozlamalar",
        "tasks": "📚 Vazifa", "teach": "👥 Guruhlarim", "family": "📊 Davomat & Dars", "profile": "👤 Profil",
        "requests": "🆕 So'rovlar", "receipts": "🧾 Kutilayotgan cheklar",
        "today_hint": "Hozir e’tibor kerak bo‘lgan ishlar. Tugmani bosing — darhol ochiladi.",
        "today_done": "✅ Bugungi muhim vazifalar bajarilgan",
        "today_lessons": "📚 Bugungi darslar: <b>{done}/{total}</b> yo‘qlama qilingan",
        "today_no_lessons": "📚 Bugun dars yo‘q",
        "pay_hint": "Chekni (rasm yoki PDF) shu chatga yuborsangiz ham bo‘ladi.",
        "study_hint": "Darslar, talabalar va guruhlar shu yerda.",
        "manage_hint": "E’lonlar, odamlar, hisobot va sozlamalar.",
        "ann_hint": "Kimga nima yozamiz?",
        "settings_hint": "Umumiy sozlamalar: til, ma’lumotlaringiz va yil almashuvi.",
        "tasks_hint": "Uyga vazifa yoki dars mavzusini yuboring.",
        "profile_hint": "Ma’lumotlaringiz va til shu yerda.",
        "b_receipts": "🧾 Cheklar", "b_requests": "🆕 So'rovlar", "b_debtors": "💸 Qarzdorlar",
        "b_refresh": "🔄 Yangilash",
        "b_wait_receipts": "🧾 Kutilayotgan cheklar", "b_debtors_all": "💸 Qarzdorlar (guruhma-guruh)",
        "b_pay_new": "💵 To'lov kiritish", "b_history": "📋 To'lovlar tarixi",
        "b_att": "📋 Yo'qlama", "b_students": "🎓 Talabalar", "b_groups": "📚 Guruhlar & Kurslar",
        "b_teachers": "👨‍🏫 Ustozlar", "b_homework": "📝 Uyga vazifa", "b_topic": "📖 Dars mavzusi",
        "b_courses": "🎯 Kurslar", "b_active": "Faol", "b_reserve": "⏳ Zaxira",
        "b_ann_free": "📢 Erkin e'lon", "b_ann_receipt": "📎 Chek haqida e'lon",
        "b_reports": "📊 Hisobotlar",
        "b_users": "Foydalanuvchilar", "b_admins": "Adminlar", "b_observers": "Kuzatuvchilar",
        "b_blocked": "🚫 Bloklaganlar",
        "b_lang": "🌐 Til", "b_me": "👤 Ma'lumotlarim", "b_role": "🔄 Rolni almashtirish",
        "b_year": "📅 Yil almashuvi",
        "b_pay_confirm": "💳 To‘lovni tasdiqlash",
        "b_schedule": "📅 Dars jadvali", "b_mygroup": "👥 Mening guruhim",
        "b_obs_status": "👁 Kuzatuv holati",
        "receipts_empty": "✅ Kutilayotgan chek yo‘q.",
        "receipts_list": "Chekni ko‘rish uchun bosing. Tasdiqlashni faqat karta egasi qiladi.",
        "requests_empty": "✅ Yangi so‘rov yo‘q.",
        "requests_list": "Ko‘rish va javob berish uchun bosing.",
        "gone": "ℹ️ Bu allaqachon ko‘rib chiqilgan.",
        "history_pick_group": "Qaysi guruh?", "history_pick_student": "📚 <b>{group}</b>\nQaysi talaba?",
        "lead_card": "🆕 <b>Kursga yozilish arizasi</b>\n\n👤 {name}\n📱 {phone}\n🎯 {course}",
        "lead_done": "✅ Bog‘landim",
        "teach_empty": "Sizga hali guruh biriktirilmagan.",
        "teach_row": "📚 <b>{group}</b>\n🗓 {days} · ⏰ {time}\n👥 {count} ta talaba",
        "family_empty": "Hali davomat yo‘q.",
        "family_child": "👤 <b>{name}</b> · {group}\n✅ Keldi: <b>{came}</b> · ❌ Kelmadi: <b>{missed}</b>\n{marks}",
        "obs_today": "📊 Bugun", "obs_reports": "📈 Hisobotlar",
        "found_many": "🔎 <b>{count} ta</b> talaba topildi. Qaysi biri?",
        "found_groups": "🔎 Qaysi guruh?",
        "a_pay": "💵 To'lov", "a_edit": "✏️ Tahrirlash", "a_remind": "🔔 Eslatma",
        "a_more": "👤 Barcha amallar", "a_info": "👥 Talabalar & ma'lumot",
        "group_card": "📚 <b>{group}</b>\n🗓 {days} · ⏰ {time}\n👥 {count} ta talaba",
        "no_debt": "✅ Bu talabaning qarzi yo‘q, eslatma yuborilmadi.",
        "group_empty": "Guruhda talaba yo‘q.",
    },
    "cyrl": {
        "loading": "⏳ Юкланмоқда...",
        "forbidden": "⛔️ Бу бўлим сиз учун ёпиқ.",
        "today": "📋 Бугун", "pay": "💳 Тўловлар", "study": "📚 Ўқув", "manage": "⚙️ Бошқарув",
        "ann": "📢 Эълонлар", "people": "👥 Одамлар & Рухсатлар", "settings": "⚙️ Созламалар",
        "tasks": "📚 Вазифа", "teach": "👥 Гуруҳларим", "family": "📊 Давомат & Дарс", "profile": "👤 Профил",
        "requests": "🆕 Сўровлар", "receipts": "🧾 Кутилаётган чеклар",
        "today_hint": "Ҳозир эътибор керак бўлган ишлар. Тугмани босинг — дарҳол очилади.",
        "today_done": "✅ Бугунги муҳим вазифалар бажарилган",
        "today_lessons": "📚 Бугунги дарслар: <b>{done}/{total}</b> йўқлама қилинган",
        "today_no_lessons": "📚 Бугун дарс йўқ",
        "pay_hint": "Чекни (расм ёки ПДФ) шу чатга юборсангиз ҳам бўлади.",
        "study_hint": "Дарслар, талабалар ва гуруҳлар шу ерда.",
        "manage_hint": "Эълонлар, одамлар, ҳисобот ва созламалар.",
        "ann_hint": "Кимга нима ёзамиз?",
        "settings_hint": "Умумий созламалар: тил, маълумотларингиз ва йил алмашуви.",
        "tasks_hint": "Уйга вазифа ёки дарс мавзусини юборинг.",
        "profile_hint": "Маълумотларингиз ва тил шу ерда.",
        "b_receipts": "🧾 Чеклар", "b_requests": "🆕 Сўровлар", "b_debtors": "💸 Қарздорлар",
        "b_refresh": "🔄 Янгилаш",
        "b_wait_receipts": "🧾 Кутилаётган чеклар", "b_debtors_all": "💸 Қарздорлар (гуруҳма-гуруҳ)",
        "b_pay_new": "💵 Тўлов киритиш", "b_history": "📋 Тўловлар тарихи",
        "b_att": "📋 Йўқлама", "b_students": "🎓 Талабалар", "b_groups": "📚 Гуруҳлар & Курслар",
        "b_teachers": "👨‍🏫 Устозлар", "b_homework": "📝 Уйга вазифа", "b_topic": "📖 Дарс мавзуси",
        "b_courses": "🎯 Курслар", "b_active": "Фаол", "b_reserve": "⏳ Захира",
        "b_ann_free": "📢 Эркин эълон", "b_ann_receipt": "📎 Чек ҳақида эълон",
        "b_reports": "📊 Ҳисоботлар",
        "b_users": "Фойдаланувчилар", "b_admins": "Админлар", "b_observers": "Кузатувчилар",
        "b_blocked": "🚫 Блоклаганлар",
        "b_lang": "🌐 Тил", "b_me": "👤 Маълумотларим", "b_role": "🔄 Ролни алмаштириш",
        "b_year": "📅 Йил алмашуви",
        "b_pay_confirm": "💳 Тўловни тасдиқлаш",
        "b_schedule": "📅 Дарс жадвали", "b_mygroup": "👥 Менинг гуруҳим",
        "b_obs_status": "👁 Кузатув ҳолати",
        "receipts_empty": "✅ Кутилаётган чек йўқ.",
        "receipts_list": "Чекни кўриш учун босинг. Тасдиқлашни фақат карта эгаси қилади.",
        "requests_empty": "✅ Янги сўров йўқ.",
        "requests_list": "Кўриш ва жавоб бериш учун босинг.",
        "gone": "ℹ️ Бу аллақачон кўриб чиқилган.",
        "history_pick_group": "Қайси гуруҳ?", "history_pick_student": "📚 <b>{group}</b>\nҚайси талаба?",
        "lead_card": "🆕 <b>Курсга ёзилиш аризаси</b>\n\n👤 {name}\n📱 {phone}\n🎯 {course}",
        "lead_done": "✅ Боғландим",
        "teach_empty": "Сизга ҳали гуруҳ бириктирилмаган.",
        "teach_row": "📚 <b>{group}</b>\n🗓 {days} · ⏰ {time}\n👥 {count} та талаба",
        "family_empty": "Ҳали давомат йўқ.",
        "family_child": "👤 <b>{name}</b> · {group}\n✅ Келди: <b>{came}</b> · ❌ Келмади: <b>{missed}</b>\n{marks}",
        "obs_today": "📊 Бугун", "obs_reports": "📈 Ҳисоботлар",
        "found_many": "🔎 <b>{count} та</b> талаба топилди. Қайси бири?",
        "found_groups": "🔎 Қайси гуруҳ?",
        "a_pay": "💵 Тўлов", "a_edit": "✏️ Таҳрирлаш", "a_remind": "🔔 Эслатма",
        "a_more": "👤 Барча амаллар", "a_info": "👥 Талабалар & маълумот",
        "group_card": "📚 <b>{group}</b>\n🗓 {days} · ⏰ {time}\n👥 {count} та талаба",
        "no_debt": "✅ Бу талабанинг қарзи йўқ, эслатма юборилмади.",
        "group_empty": "Гуруҳда талаба йўқ.",
    },
}

# screen -> its parent hub ("" = a tab root).
PARENT = {
    "today": "", "pay": "", "study": "", "manage": "", "tasks": "", "teach": "", "family": "", "profile": "",
    "ann": "manage", "people": "manage", "settings": "manage",
    "receipts": "pay", "requests": "today", "history": "pay",
}
ADMIN_SCREENS = {
    "today", "pay", "study", "manage", "ann", "people", "settings", "receipts", "requests", "history",
}


def tx(key: str, lang: str = "latn", **kw: Any) -> str:
    template = TEXTS["cyrl" if lang == "cyrl" else "latn"][key]
    return template.format(**kw) if kw else template


def crumb(lang: str, *keys: str) -> str:
    return "<b>" + " › ".join(html.escape(tx(k, lang), quote=False) for k in keys) + "</b>"


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _b(key: str, lang: str, data: str, count: Optional[int] = None) -> InlineKeyboardButton:
    return _btn(tx(key, lang) + (f" ({count})" if count else ""), data)


def _kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


async def _is_admin(user_id: int) -> bool:
    from app.handlers.attendance import _is_admin as check

    return await check(user_id)


async def _is_teacher(user_id: int) -> bool:
    return "teacher" in set(await database.get_user_roles(user_id))


async def _role_row(user_id: int, lang: str, data: str) -> list[InlineKeyboardButton]:
    return [_b("b_role", lang, data)] if await role_switch.switchable_roles(user_id) else []


# ----------------------------------------------------------------------
# Badges
# ----------------------------------------------------------------------


async def _safe(coro: Any, default: Any) -> Any:
    """One unavailable source never hides the rest of the card."""
    try:
        return await coro
    except Exception:
        logger.exception("Hub data unavailable")
        return default


async def pending_requests() -> list[tuple[str, dict[str, Any]]]:
    from app.handlers.parent_join import list_pending_parent_join_requests

    out: list[tuple[str, dict[str, Any]]] = []
    for kind, coro in (
        ("join", database.list_pending_join_requests()),
        ("pjoin", list_pending_parent_join_requests()),
        ("role", database.list_pending_role_change_requests()),
        ("lead", database.list_new_leads()),
    ):
        out += [(kind, row) for row in await _safe(coro, [])]
    return out


async def today_lessons() -> list[dict[str, Any]]:
    """[{group, time, session, marked}] of today's running groups."""
    from app.handlers.menus import lesson_groups_for_day

    sheets = get_sheets_manager()
    day = today_tashkent()
    groups = await asyncio.to_thread(sheets.get_all_groups)
    out: list[dict[str, Any]] = []
    for group in lesson_groups_for_day(groups, day):
        name = str(group["Guruh_Nomi"]).strip()
        if await _safe(group_freeze.is_group_frozen(name, group), False):
            continue
        info = await _safe(
            asyncio.to_thread(
                sheets.get_group_lesson_dates_categorized, name, today_str=day.strftime("%d.%m.%Y"), lang="latn"
            ),
            {},
        )
        lessons = list(info.get("today_lessons") or [])
        if lessons and all(e.get("is_cancelled") for e in lessons):
            continue
        waiting = [e for e in lessons if not e.get("is_cancelled") and not e.get("is_marked")]
        out.append(
            {
                "group": name,
                "time": str(group.get("Dars_Vaqti") or "").strip(),
                "session": int((waiting[0].get("session") if waiting else 0) or 0),
                "marked": bool(lessons) and not waiting,
            }
        )
    return out


# ----------------------------------------------------------------------
# Screens: (text, keyboard)
# ----------------------------------------------------------------------


async def screen_today(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    from app.handlers.payments import count_debtors

    lessons = await _safe(today_lessons(), [])
    receipts = len(await _safe(database.list_pending_receipts(100), []))
    requests = len(await pending_requests())
    debtors = await _safe(count_debtors(user_id), 0)
    day = today_tashkent()
    lines = [f"{crumb(lang, 'today')} · {day:%d.%m.%Y}", ""]
    if lessons:
        done = sum(1 for item in lessons if item["marked"])
        lines.append(tx("today_lessons", lang, done=done, total=len(lessons)))
    else:
        lines.append(tx("today_no_lessons", lang))
    rows = [
        [_btn(
            f"{tx('b_att', lang)}: {item['group']}",
            f"hub:att:{item['session']}:{day.isoformat()}:{item['group']}",
        )]
        for item in lessons if not item["marked"]
    ]
    rows += pair_buttons(
        [
            _b(key, lang, data, count)
            for key, data, count in (
                ("b_receipts", "hub:receipts", receipts),
                ("b_requests", "hub:requests", requests),
                ("b_debtors", "hub:go:debtors", debtors),
            )
            if count
        ]
    )
    lines += ["", tx("today_hint" if rows else "today_done", lang)]
    rows.append([_b("b_refresh", lang, "hub:today")])
    app_button = webapp_menu.inline_button(lang)
    if app_button is not None and await role_switch.is_real_admin(user_id):
        rows.insert(0, [app_button])
    return "\n".join(lines), _kb(rows)


async def screen_pay(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    receipts = len(await _safe(database.list_pending_receipts(100), []))
    return f"{crumb(lang, 'pay')}\n\n{tx('pay_hint', lang)}", _kb([
        [_b("b_wait_receipts", lang, "hub:receipts", receipts)],
        [_b("b_debtors_all", lang, "hub:go:debtors")],
        [_b("b_pay_new", lang, "hub:go:payment")],
        [_b("b_history", lang, "hub:history")],
    ])


async def screen_study(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    return f"{crumb(lang, 'study')}\n\n{tx('study_hint', lang)}", _kb([
        [_b("b_att", lang, "hub:go:attendance"), _b("b_students", lang, "hub:go:students")],
        [_b("b_groups", lang, "hub:go:groups")],
        [_b("b_teachers", lang, "hub:go:teachers"), _b("b_homework", lang, "hub:go:homework")],
    ])


async def screen_manage(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    return f"{crumb(lang, 'manage')}\n\n{tx('manage_hint', lang)}", _kb([
        [_b("ann", lang, "hub:ann"), _b("b_reports", lang, "hub:go:report")],
        [_b("people", lang, "hub:go:users")],
        [_b("settings", lang, "hub:settings")],
    ])


async def screen_ann(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    return f"{crumb(lang, 'manage', 'ann')}\n\n{tx('ann_hint', lang)}", _kb([
        [_b("b_ann_free", lang, "hub:go:announce")],
        [_b("b_ann_receipt", lang, "hub:go:receipt_announce")],
    ])


async def screen_settings(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    return f"{crumb(lang, 'manage', 'settings')}\n\n{tx('settings_hint', lang)}", _kb([
        [_b("b_lang", lang, "hub:go:lang"), _b("b_me", lang, "hub:go:me")],
        await _role_row(user_id, lang, "hub:go:role"),
        [_b("b_year", lang, "hub:go:year")],
    ])


async def screen_tasks(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    return f"{crumb(lang, 'tasks')}\n\n{tx('tasks_hint', lang)}", _kb([
        [_b("b_homework", lang, "hub:go:homework")],
        [_b("b_topic", lang, "hub:go:topic")],
    ])


def _group_facts(group: dict[str, Any], count: int, lang: str) -> dict[str, Any]:
    from app.handlers.groups_info import _format_days, format_lesson_time_display

    return {
        "group": html.escape(str(group.get("Guruh_Nomi") or "").strip()),
        "days": _format_days(group.get("Dars_Kunlari", ""), lang),
        "time": html.escape(format_lesson_time_display(group.get("Dars_Vaqti", ""), lang) or "—"),
        "count": count,
    }


async def teacher_requests(user_id: int) -> list[tuple[str, dict[str, Any]]]:
    """Pending join requests of the groups this user may decide on."""
    from app.handlers.parent_join import list_pending_parent_join_requests

    out = [("join", r) for r in await _safe(database.list_pending_join_requests(500), [])]
    out += [("pjoin", r) for r in await _safe(list_pending_parent_join_requests(500), [])]
    if await _is_admin(user_id):
        return out
    own = {str(g.get("Guruh_Nomi") or "").strip().lower() for g in await join_requests.teacher_groups(user_id)}
    return [(k, r) for k, r in out if str(r.get("group_name") or "").strip().lower() in own]


async def screen_teach(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    from app.handlers.attendance import _get_authorized_groups

    _ok, groups = await _get_authorized_groups(user_id)
    blocks, listed = [], []
    for group in groups:
        if not teacher_contacts.is_listed(group):
            continue
        name = str(group.get("Guruh_Nomi") or "").strip()
        students = await teacher_contacts.active_students(name)
        blocks.append(tx("teach_row", lang, **_group_facts(group, len(students), lang)))
        listed.append((name, len(students)))
    body = "\n\n".join(blocks) or tx("teach_empty", lang)
    if len(body) > 3800:
        body = body[:3800].rsplit("\n\n", 1)[0] + "\n\n…"
    own = await join_requests.teacher_groups(user_id)
    add_rows = []
    if own or (listed and await _is_admin(user_id)):
        add_rows.append([_btn(teacher_contacts.tx("add", lang), "tch_add")])
    pending = len(await teacher_requests(user_id))
    if pending:
        add_rows.append([_btn(teacher_contacts.tx("requests", lang, n=pending), "tch_req")])
    return f"{crumb(lang, 'teach')}\n\n{body}", _kb([
        *teacher_contacts.group_buttons(listed),
        *add_rows,
        [_b("b_pay_confirm", lang, "hub:go:payment")],
        await _role_row(user_id, lang, "hub:go:role"),
    ])


async def screen_profile(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    return f"{crumb(lang, 'profile')}\n\n{tx('profile_hint', lang)}", _kb([
        [_b("b_me", lang, "hub:go:me"), _b("b_lang", lang, "hub:go:lang")],
        await _role_row(user_id, lang, "hub:go:role"),
    ])


async def _family_students(user_id: int) -> tuple[str, list[dict[str, Any]]]:
    """(active role, own records of a student / children of a parent)."""
    from app.handlers.payments import _find_role_linked_students_sync

    user = await database.get_user(user_id) or {}
    role = str(user.get("active_role") or user.get("role") or "")
    own, children = await asyncio.to_thread(
        _find_role_linked_students_sync, user_id, user.get("linked_student_id")
    )
    if role == "parent":
        return role, children or own
    return role, own or children


async def screen_family(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    role, students = await _family_students(user_id)
    sheets = get_sheets_manager()
    blocks = []
    for student in students:
        group = str(student.get("Guruh") or "").strip()
        view = await _safe(
            asyncio.to_thread(sheets.get_active_cycle_start_view, group, str(student.get("Talaba_ID") or "")), {}
        )
        marks = [(d, str(m).strip()) for d, m in (view.get("marks") or {}).items() if str(m).strip()]
        shown = [f"{d:%d.%m} {m}" for d, m in marks]
        blocks.append(
            tx(
                "family_child", lang,
                name=html.escape(str(student.get("F.I.O.") or "")), group=html.escape(group or "—"),
                came=sum(1 for _d, m in marks if "✅" in m), missed=sum(1 for _d, m in marks if "❌" in m),
                marks=html.escape(" · ".join(shown)) or tx("family_empty", lang),
            )
        )
    body = "\n\n".join(blocks) if blocks else t("unregistered_user", lang)
    row = [_b("b_schedule", lang, "hub:go:schedule")]
    if role != "parent":
        row.append(_b("b_mygroup", lang, "hub:go:mygroup"))
    return f"{crumb(lang, 'family')}\n\n{body}"[:4000], _kb([row])


async def screen_receipts(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    from app.services.money_input import format_uzs

    rows = await database.list_pending_receipts()
    title = crumb(lang, "pay", "receipts")
    if not rows:
        return f"{title}\n\n{tx('receipts_empty', lang)}", _kb([])
    return f"{title}\n\n{tx('receipts_list', lang)}", _kb([
        [_btn(
            f"🧾 {r['student_name'] or r['student_id']} · {format_uzs(int(r['amount'] or 0), lang)}",
            f"hub:rcpt:{r['id']}",
        )]
        for r in rows
    ])


async def screen_requests(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    rows = await pending_requests()
    title = crumb(lang, "today", "requests")
    if not rows:
        return f"{title}\n\n{tx('requests_empty', lang)}", _kb([])
    icon = {"join": "🎓", "pjoin": "👨‍👩‍👧", "role": "🔄", "lead": "🎯"}
    return f"{title}\n\n{tx('requests_list', lang)}", _kb([
        [_btn(
            " · ".join(
                part for part in (
                    f"{icon[kind]} {row.get('full_name') or row.get('parent_name') or ''}".strip(),
                    str(row.get("group_name") or row.get("course_name") or ""),
                ) if part
            ),
            f"hub:req:{kind}:{row['id']}",
        )]
        for kind, row in rows[:40]
    ])


async def screen_history(user_id: int, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    groups = await asyncio.to_thread(get_sheets_manager().get_all_groups)
    names = [str(g.get("Guruh_Nomi") or "").strip() for g in groups]
    return f"{crumb(lang, 'pay', 'b_history')}\n\n{tx('history_pick_group', lang)}", _kb(
        pair_buttons([_btn(f"📚 {n}", f"hub:hgrp:{n}") for n in names if n])
    )


SCREENS = {
    "today": screen_today, "pay": screen_pay, "study": screen_study, "manage": screen_manage,
    "ann": screen_ann, "settings": screen_settings, "tasks": screen_tasks, "teach": screen_teach,
    "profile": screen_profile, "family": screen_family, "receipts": screen_receipts,
    "requests": screen_requests, "history": screen_history,
}


async def _allowed(user_id: int, screen: str) -> bool:
    if screen in ADMIN_SCREENS:
        return await _is_admin(user_id)
    if screen in {"tasks", "teach"}:
        return await _is_teacher(user_id) or await _is_admin(user_id)
    return True


async def render(user_id: int, screen: str, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    text, kb = await SCREENS[screen](user_id, lang)
    parent = PARENT[screen]
    return text, hub_nav.with_back(kb, f"hub:{parent}", lang) if parent else kb


async def _edit(message: Any, text: str, kb: Optional[InlineKeyboardMarkup]) -> None:
    try:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return
        logger.debug("hub edit failed: sending a new card", exc_info=True)
        await message.answer(text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)


async def _loading(message: Any, lang: str) -> Any:
    # The empty inline keyboard keeps a pending reply-keyboard refresh off this
    # message: Telegram refuses to edit a message that carries one.
    return await message.answer(tx("loading", lang), reply_markup=_kb([]))


# ----------------------------------------------------------------------
# Bottom tabs
# ----------------------------------------------------------------------

TAB_SCREENS = {
    "tab_admin_today": "today", "tab_admin_pay": "pay", "tab_admin_study": "study", "tab_admin_manage": "manage",
    "tab_teacher_tasks": "tasks", "tab_teacher_groups": "teach",
    "tab_family_study": "family", "tab_profile": "profile",
}
_APOSTROPHES = str.maketrans({"‘": "'", "’": "'", "ʻ": "'", "ʼ": "'", "`": "'"})


def _plain(text: Any) -> str:
    return str(text or "").strip().translate(_APOSTROPHES)


_TAB_BY_TEXT = {_plain(label): screen for key, screen in TAB_SCREENS.items() for label in button_texts(key)}
_OBSERVER_TABS = {
    label: screen
    for key, screen in (("tab_observer_today", "obs"), ("tab_observer_reports", "obsrep"))
    for label in button_texts(key)
}


async def open_screen(message: Any, user_id: int, screen: str, lang: str) -> None:
    """Posts a hub card; screens that read Google Sheets show "⏳" first."""
    if screen in {"today", "teach", "family"}:
        card = await _loading(message, lang)
        text, kb = await render(user_id, screen, lang)
        with observer_copies.browsing("note" if screen == "teach" else ""):
            await _edit(card, text, kb)
        return
    text, kb = await render(user_id, screen, lang)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(F.chat.type == ChatType.PRIVATE, F.text.func(lambda s: _plain(s) in _TAB_BY_TEXT))
async def msg_tab(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    screen = _TAB_BY_TEXT[_plain(message.text)]
    if not await _allowed(user_id, screen):
        # An old button with the same label may still belong to this user.
        raise SkipHandler()
    await state.clear()
    await open_screen(message, user_id, screen, await get_user_lang(user_id))


@router.message(F.chat.type == ChatType.PRIVATE, F.text.in_(button_texts("tab_teacher_attendance")))
async def msg_tab_attendance(message: Message, state: FSMContext) -> None:
    from app.handlers.attendance import cmd_attendance_start

    await cmd_attendance_start(message, state)


@router.message(F.chat.type == ChatType.PRIVATE, F.text.in_(button_texts("tab_family_pay")))
async def msg_tab_family_pay(message: Message, state: FSMContext) -> None:
    from app.handlers.payments import cmd_student_parent_payments

    await state.clear()
    await cmd_student_parent_payments(message)


# ----------------------------------------------------------------------
# 👁 Kuzatuvchi (read-only)
# ----------------------------------------------------------------------


async def render_observer(user_id: int, screen: str, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    if screen == "obsrep":
        from app.handlers.menus import today_report_text

        return await today_report_text(lang), _kb([])
    if screen == "obsstat":
        from app.services.observers import status_text

        return await status_text(user_id, lang), hub_nav.with_back(None, "hub:obs", lang)
    lessons = await _safe(today_lessons(), [])
    lines = [f"{crumb(lang, 'obs_today')} · {today_tashkent():%d.%m.%Y}", ""]
    if lessons:
        lines.append(
            tx("today_lessons", lang, done=sum(1 for x in lessons if x["marked"]), total=len(lessons))
        )
        lines += [f"{'✅' if x['marked'] else '⏳'} {html.escape(x['group'])}" for x in lessons]
    else:
        lines.append(tx("today_no_lessons", lang))
    return "\n".join(lines), _kb([
        [_b("b_obs_status", lang, "hub:obsstat"), _b("b_lang", lang, "hub:obslang")],
        await _role_row(user_id, lang, "hub:go:role"),
    ])


async def _is_viewer(user_id: int) -> bool:
    return await database.is_observer(user_id) or await _is_admin(user_id)


@router.message(F.chat.type == ChatType.PRIVATE, F.text.in_(set(_OBSERVER_TABS)))
async def msg_observer_tab(message: Message, state: FSMContext) -> None:
    if not message.from_user or not await _is_viewer(message.from_user.id):
        raise SkipHandler()
    lang = await get_user_lang(message.from_user.id)
    await state.clear()
    card = await _loading(message, lang)
    await _edit(card, *await render_observer(message.from_user.id, _OBSERVER_TABS[message.text.strip()], lang))


@router.callback_query(F.data.startswith("hub:obs"))
async def cb_observer(callback: CallbackQuery) -> None:
    if not callback.message or not await _is_viewer(callback.from_user.id):
        return
    await callback.answer()
    lang = await get_user_lang(callback.from_user.id)
    screen = str(callback.data).split(":")[1]
    if screen == "obslang":
        from app.handlers.start import cmd_change_language

        await cmd_change_language(HubMessage(callback.message, callback.from_user, "hub:obs", lang))
        return
    hub_nav.forget(callback.message)
    await _edit(callback.message, *await render_observer(callback.from_user.id, screen, lang))


# ----------------------------------------------------------------------
# hub:go:<section> — existing features inside the card
# ----------------------------------------------------------------------


def _student_tabs(active: str, lang: str) -> list[list[InlineKeyboardButton]]:
    return [[
        _btn(("✅ " if active == "students" else "") + tx("b_active", lang), "hub:go:students"),
        _btn(("✅ " if active == "reserve" else "") + tx("b_reserve", lang), "hub:go:reserve"),
    ]]


async def _people_tabs(active: str, lang: str) -> list[list[InlineKeyboardButton]]:
    blocked = await _safe(database.count_unreachable_users(), 0)
    return pair_buttons([
        _btn(("✅ " if active == key else "") + tx(f"b_{key}", lang) + (f" ({n})" if n else ""), f"hub:go:{key}")
        for key, n in (("users", 0), ("admins", 0), ("observers", 0), ("blocked", blocked))
    ])


async def _open_section(callback: CallbackQuery, state: FSMContext, section: str, lang: str) -> bool:
    """Draws ``section`` in the card. False = unknown or not allowed."""
    from app.handlers import (
        announcements, attendance, blocked_users, groups_info, guest, menus, observers, payments,
        receipt_announce, schedule, start, students, users_status,
    )

    user = callback.from_user
    admin = await _is_admin(user.id)
    teacher = admin or await _is_teacher(user.id)
    role = str((await database.get_user(user.id) or {}).get("active_role") or "")

    def card(back: str, *path: str, **kw: Any) -> HubMessage:
        return HubMessage(callback.message, user, f"hub:{back}", lang, title=crumb(lang, *path) if path else "", **kw)

    # Teacher tabs reach the same features from their own hubs.
    task_home = ("study", "study") if admin and role != "teacher" else ("tasks", "tasks")
    pay_home = ("pay", "pay") if admin and role != "teacher" else ("teach", "teach")

    if section == "attendance" and teacher:
        await attendance.cmd_attendance_start(card("study", "study", "b_att"), state)
    elif section == "homework" and teacher:
        await announcements.menu_homework(card(task_home[0], task_home[1], "b_homework"), state)
    elif section == "topic" and teacher:
        await schedule.cmd_topic_menu_start(card("tasks", "tasks", "b_topic"), state)
    elif section == "payment" and teacher:
        await payments.cmd_payment_start(card(pay_home[0], pay_home[1], "b_pay_new"), state)
    elif section == "debtors" and admin:
        await payments.cmd_debtors_list(card("pay"))
    elif section == "students" and admin:
        await students.admin_students_menu(card("study", "study", "b_students", top=_student_tabs(section, lang)), state)
    elif section == "reserve" and admin:
        await students.admin_reserve_group_menu(
            card("study", "study", "b_students", top=_student_tabs(section, lang)), state
        )
    elif section == "groups" and admin:
        await groups_info.handle_teacher_groups_menu(
            card("study", "study", "b_groups", bottom=[[_b("b_courses", lang, "hub:go:courses")]]), state
        )
    elif section == "courses" and admin:
        await guest.admin_courses_menu(card("go:groups", "study", "b_groups", "b_courses"), state)
    elif section == "teachers" and admin:
        await groups_info.handle_teachers_manage_menu(card("study", "study", "b_teachers"), state)
    elif section == "announce" and admin:
        await announcements.menu_announcement(card("ann", "manage", "ann"), state)
    elif section == "receipt_announce" and admin:
        await receipt_announce.menu_receipt_announce(card("ann"), state)
    elif section == "report" and admin:
        await menus.cmd_today_report(card("manage"))
    elif section in {"users", "admins", "observers", "blocked"} and admin:
        handler = {
            "users": users_status.cmd_users_status,
            "admins": groups_info.handle_admins_manage_menu,
            "observers": observers.cmd_observers_panel,
            "blocked": blocked_users.menu_blocked_users,
        }[section]
        await handler(card("manage", "manage", "people", top=await _people_tabs(section, lang)), state)
    elif section == "year" and admin:
        await menus.cmd_year_rollover(card("settings"), state)
    elif section in {"lang", "me", "role"}:
        if section != "role" and role == "teacher" and not admin:
            return False
        if role == "observer":
            home = "obs"
        elif role == "teacher":
            home = "teach"
        else:
            home = "settings" if admin and role not in {"student", "parent"} else "profile"
        if section == "lang":
            await start.cmd_change_language(card(home))
        elif section == "me":
            await start.handle_profile_menu(card(home), state)
        else:
            await start.cmd_main_admin_role_switch(card(home), state)
    elif section == "schedule":
        if role == "parent":
            await schedule.parent_schedule_view(card("family"))
        else:
            await schedule._send_student_or_parent_schedule(card("family"), lang)
    elif section == "mygroup":
        await groups_info.handle_student_my_group(card("family"))
    else:
        return False
    return True


@router.callback_query(F.data.startswith(teacher_contacts.PREFIX))
async def cb_teacher_group(callback: CallbackQuery, state: FSMContext) -> None:
    """One group's student contacts, drawn in place of the 👥 Guruhlarim card."""
    from app.handlers.attendance import _get_authorized_groups

    if not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    _, key, *rest = str(callback.data).split(":")
    group = None
    if await _allowed(user_id, "teach"):
        # A teacher's list holds only their own groups, an Admin's every group.
        _ok, groups = await _get_authorized_groups(user_id)
        group = teacher_contacts.find_group(groups, key)
    if group is None:
        await callback.answer(teacher_contacts.tx("denied", lang), show_alert=True)
        return
    await callback.answer()
    await state.clear()
    hub_nav.forget(callback.message)
    page = int(rest[0]) if rest and rest[0].isdigit() else 0
    can_add = await _is_admin(user_id) or (
        await join_requests.teacher_of_group(group) == user_id
    )
    text, kb = await teacher_contacts.group_card(group, lang, page, can_add)
    with observer_copies.browsing():
        await _edit(callback.message, text, kb)


@router.callback_query((F.data == "tch_req") | F.data.startswith("tch_req:"))
async def cb_teacher_requests(callback: CallbackQuery, state: FSMContext) -> None:
    """🆕 So'rovlar of the Ustoz's own groups: the list, then one approval card."""
    if not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _allowed(user_id, "teach"):
        await callback.answer(teacher_contacts.tx("denied", lang), show_alert=True)
        return
    pending = await teacher_requests(user_id)
    _, *rest = str(callback.data).split(":")
    await state.clear()
    hub_nav.forget(callback.message)
    back = [_btn(teacher_contacts.tx("back", lang), teacher_contacts.BACK)]
    if len(rest) == 2:
        row = next((r for k, r in pending if k == rest[0] and str(r["id"]) == rest[1]), None)
        if row is None:
            await callback.answer(tx("gone", lang), show_alert=True)
        else:
            await callback.answer()
            kb = join_requests.keyboard(rest[0], int(rest[1]), lang)
            with observer_copies.browsing():
                await _edit(
                    callback.message, join_requests.card(rest[0], row, lang),
                    _kb([*kb.inline_keyboard, [_btn(teacher_contacts.tx("to_requests", lang), "tch_req")]]),
                )
            return
    else:
        await callback.answer()
    buttons = [
        [_btn(
            f"{'👨‍👩‍👧' if kind == 'pjoin' else '🎓'} "
            f"{row.get('parent_name') or row.get('full_name')} · {row['group_name']}",
            f"tch_req:{kind}:{row['id']}",
        )]
        for kind, row in pending[:40]
    ]
    title = teacher_contacts.tx("requests" if pending else "no_requests", lang, n=len(pending))
    with observer_copies.browsing():
        await _edit(callback.message, title, _kb([*buttons, back]))


@router.callback_query(F.data.startswith("hub:"))
async def cb_hub(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    _, screen, *rest = str(callback.data).split(":")
    arg = str(callback.data).split(":", 2)[2] if rest else ""
    await state.clear()

    if screen == "go":
        if not await _open_section(callback, state, arg, lang):
            await callback.answer(tx("forbidden", lang), show_alert=True)
            return
        await callback.answer()
        return
    if screen in SCREENS:
        if not await _allowed(user_id, screen):
            await callback.answer(tx("forbidden", lang), show_alert=True)
            return
        await callback.answer()
        hub_nav.forget(callback.message)
        text, kb = await render(user_id, screen, lang)
        with observer_copies.browsing("once" if screen == "teach" else ""):
            await _edit(callback.message, text, kb)
        return
    if not await _is_admin(user_id):
        await callback.answer(tx("forbidden", lang), show_alert=True)
        return
    if screen == "att":
        await _attendance_now(callback, state, arg, lang, "hub:today")
    elif screen == "attg":
        await _attendance_of_group(callback, state, arg, lang)
    elif screen == "paygrp":
        await _payment_of_group(callback, state, arg, lang)
    elif screen == "rcpt":
        await _show_receipt(callback, int(arg), lang)
    elif screen == "req":
        kind, _, row_id = arg.partition(":")
        await _show_request(callback, kind, int(row_id), lang)
    elif screen == "hgrp":
        students = await asyncio.to_thread(get_sheets_manager().get_all_students, arg, False)
        kb = _kb(pair_buttons([
            _btn(f"👤 {s.get('F.I.O.') or s['Talaba_ID']}", f"phist:{s['Talaba_ID']}:0:c") for s in students[:90]
        ]))
        text = tx("history_pick_student", lang, group=html.escape(arg)) if students else tx("group_empty", lang)
        hub_nav.remember(callback.message, "hub:history")
        await _edit(
            callback.message, f"{crumb(lang, 'pay', 'b_history')}\n\n{text}",
            hub_nav.with_back(kb, "hub:history", lang),
        )


# ----------------------------------------------------------------------
# One-tap actions
# ----------------------------------------------------------------------


async def _attendance_now(callback: CallbackQuery, state: FSMContext, arg: str, lang: str, back: str) -> None:
    from app.handlers import attendance

    session, day, group = arg.split(":", 2)
    lessons = await get_sheets_manager().a_get_group_lesson_dates_categorized(
        group, today_str=today_tashkent().strftime("%d.%m.%Y"), lang=lang
    )
    if not lessons.get("today_lessons"):
        # The next cycle is not opened yet: the normal flow opens it.
        await _attendance_of_group(callback, state, group, lang, back)
        return
    card = HubMessage(callback.message, callback.from_user, back, lang)
    await attendance.cb_attendance_now_from_alert(
        HubCallback(callback, f"att_now:{session}:{day}:{group}", card), state
    )


async def _attendance_of_group(
    callback: CallbackQuery, state: FSMContext, group: str, lang: str, back: str = "hub:study"
) -> None:
    """Today's lesson when there is one, else the past dates of that group."""
    from app.handlers import attendance

    sheets = get_sheets_manager()
    today = today_tashkent().strftime("%d.%m.%Y")
    row = await sheets.a_get_group(group)
    has_today = bool(row) and bool(await attendance._filter_today_groups(sheets, [row], today, lang))
    await state.set_state(AttendanceStates.selecting_group)
    await state.update_data(att_mode="today" if has_today else "other", att_today_str=today)
    hub_nav.remember(callback.message, back)
    await attendance.cb_attendance_select_group(HubCallback(callback, f"att_grp:{group}"), state)


async def _payment_of_group(callback: CallbackQuery, state: FSMContext, group: str, lang: str) -> None:
    from app.handlers import payments

    await state.set_state(PaymentStates.selecting_group)
    hub_nav.remember(callback.message, "hub:pay")
    await payments.cb_payment_select_group(HubCallback(callback, f"pay_grp:{group}"), state)


async def _show_receipt(callback: CallbackQuery, receipt_id: int, lang: str) -> None:
    """The receipt with its file; ✅ / ❌ only for the card owner."""
    from app.services import payment_receipts as R

    receipt = await database.get_payment_receipt(receipt_id)
    if not receipt or receipt["status"] != "pending":
        await callback.answer(tx("gone", lang), show_alert=True)
        await _edit(callback.message, *await render(callback.from_user.id, "receipts", lang))
        return
    await callback.answer()
    kb = await R.review_kb(receipt) if R.can_decide(callback.from_user.id) else None
    file_id, kind = str(receipt.get("receipt_file_id") or ""), str(receipt.get("receipt_file_type") or "")
    chat_id = callback.message.chat.id
    if file_id and kind == "photo":
        await callback.bot.send_photo(
            chat_id, photo=file_id, caption=R.build_caption(receipt), reply_markup=kb, parse_mode="HTML"
        )
    elif file_id and kind == "document":
        await callback.bot.send_document(
            chat_id, document=file_id, caption=R.build_caption(receipt), reply_markup=kb, parse_mode="HTML"
        )
    else:
        await callback.message.answer(
            R.build_caption(receipt, limit=R.TEXT_LIMIT), reply_markup=kb, parse_mode="HTML"
        )


async def _show_request(callback: CallbackQuery, kind: str, row_id: int, lang: str) -> None:
    from app.handlers import parent_join

    row = next((r for k, r in await pending_requests() if k == kind and int(r["id"]) == row_id), None)
    if row is None:
        await callback.answer(tx("gone", lang), show_alert=True)
        await _edit(callback.message, *await render(callback.from_user.id, "requests", lang))
        return
    await callback.answer()
    username = str(row.get("student_username") or row.get("parent_username") or row.get("username") or "").lstrip("@")
    phone = format_clickable_phone(row.get("phone"), lang, fallback="—")
    if kind == "join":
        uid = int(row["student_telegram_id"])
        text = t(
            "join_approval_card", lang, group=html.escape(str(row["group_name"])),
            full_name=format_clickable_person(row["full_name"], uid), phone=phone,
            tg=f"@{html.escape(username)}" if username else f"<code>{uid}</code>",
        )
        kb = join_approval_kb(row_id, lang)
    elif kind == "pjoin":
        uid = int(row["parent_telegram_id"])
        text = parent_join.pt(
            "approval_card", lang, group=html.escape(str(row["group_name"])),
            parent_role=parent_join.pt("role_mother" if row.get("parent_type") == "mother" else "role_father", lang),
            parent=format_clickable_person(row["parent_name"], uid), phone=phone,
            tg=f"@{html.escape(username)}" if username else f"<code>{uid}</code>",
            children=parent_join._children_lines(row["children"]),
        )
        kb = parent_join.approval_kb(row_id, lang)
    elif kind == "role":
        text, kb = _role_request_card(row, lang)
    else:
        text = tx(
            "lead_card", lang, name=format_clickable_person(row["full_name"], int(row["telegram_id"])), phone=phone,
            course=html.escape(str(row.get("course_name") or "—")),
        )
        kb = _kb([[_b("lead_done", lang, f"lead_contacted:{row_id}")]])
    hub_nav.remember(callback.message, "hub:requests")
    await _edit(callback.message, text, hub_nav.with_back(kb, "hub:requests", lang))


def _role_request_card(row: dict[str, Any], lang: str) -> tuple[str, InlineKeyboardMarkup]:
    from app.keyboards import build_dual_role_approval_kb

    old = str(row.get("existing_role") or row.get("current_role") or "")
    new = str(row.get("requested_role") or "")
    name = html.escape(str(row.get("full_name") or ""))
    if row.get("invite_payload"):
        # Came with an invite link: keep both roles / replace / reject.
        return (
            t("dual_role_admin_prompt", lang, full_name=name, old_role=t(f"role_{old}", lang), new_role=t(f"role_{new}", lang)),
            build_dual_role_approval_kb(str(row["id"]), lang),
        )
    return (
        t(
            "role_change_admin_card", lang, full_name=name, user_id=row.get("user_id"),
            current_role=t(f"role_{old}", lang), requested_role=t(f"role_{new}", lang),
        ),
        _kb([[
            _btn(t("btn_role_change_approve", lang), f"approve_role_change:{row['id']}"),
            _btn(t("btn_role_change_reject", lang), f"reject_role_change:{row['id']}"),
        ]]),
    )


# ----------------------------------------------------------------------
# 🔎 Action cards (typed search, debtors list)
# ----------------------------------------------------------------------


async def student_card(student: dict[str, Any], lang: str, viewer: int) -> tuple[str, InlineKeyboardMarkup]:
    from app.handlers.students import _format_student_card_full

    sid = str(student["Talaba_ID"]).strip()
    group = str(student.get("Guruh") or "").strip()
    return await _format_student_card_full(student, lang, viewer_user_id=viewer), _kb([
        [_b("b_att", lang, f"hub:attg:{group}"), _b("a_pay", lang, f"qs:pay:{sid}")],
        [_b("a_edit", lang, f"qs:edit:{sid}"), _b("a_remind", lang, f"qs:remind:{sid}")],
        [_b("a_more", lang, f"legacy:card:{sid}")],
    ])


async def group_card(group_name: str, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    from app.handlers.payments import debtor_group_key

    sheets = get_sheets_manager()
    group = await sheets.a_get_group(group_name)
    if not group:
        return t("error_generic", lang), _kb([])
    name = str(group["Guruh_Nomi"]).strip()
    students = await asyncio.to_thread(sheets.get_all_students, name, True)
    return tx("group_card", lang, **_group_facts(group, len(students), lang)), _kb([
        [_b("b_att", lang, f"hub:attg:{name}"), _b("a_pay", lang, f"hub:paygrp:{name}")],
        [_b("b_debtors", lang, f"debt_view:compact:0:{debtor_group_key(name)}"),
         _b("a_edit", lang, f"grp_edit:open:{name}")],
        [_b("a_info", lang, f"groups_info:view:all:{name}")],
    ])


@router.callback_query(F.data.startswith("qs:"))
async def cb_action_card(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(tx("forbidden", lang), show_alert=True)
        return
    _, action, value = str(callback.data).split(":", 2)
    if action == "grp":
        await callback.answer()
        await _edit(callback.message, *await group_card(value, lang))
        return
    student = await get_sheets_manager().a_get_student_by_id(value)
    if not student:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    group = str(student.get("Guruh") or "").strip()
    await state.clear()
    if action == "stu":
        await callback.answer()
        text, kb = await student_card(student, lang, user_id)
        hub_nav.remember(callback.message, "hub:go:debtors")
        await _edit(callback.message, text, hub_nav.with_back(kb, "hub:go:debtors", lang))
    elif action == "pay":
        from app.handlers import payments

        fee = payments._parse_group_fee(await get_sheets_manager().a_get_group(group) or {})
        await state.set_state(PaymentStates.selecting_student)
        await state.update_data(group_name=group, monthly_fee=fee)
        await payments.cb_payment_select_student(HubCallback(callback, f"pay_stu:{value}"), state)
    elif action == "edit":
        from app.handlers import students as S

        await callback.answer()
        await state.set_state(StudentManageStates.editing_field)
        await state.update_data(student_id=value, group_name=group)
        await _edit(callback.message, S._st("choose_edit_field", lang), S.student_edit_fields_kb(value, lang))
    elif action == "remind":
        await _remind(callback, student, lang)


async def _remind(callback: CallbackQuery, student: dict[str, Any], lang: str) -> None:
    """🔔 The private debt notice to this student and their parents only."""
    from app import ai_assistant

    sid = str(student["Talaba_ID"]).strip()
    summary = await database.compute_student_debt_summary(sid, sheets=get_sheets_manager())
    if int(summary.get("total_sum") or 0) <= 0:
        await callback.answer(tx("no_debt", lang), show_alert=True)
        return
    await callback.answer("⏳")
    outcome = await ai_assistant.execute_draft(
        callback.bot, callback.from_user.id, callback.from_user.full_name or "",
        {"action": "debt_notice", "payload": {
            "group": "", "student_ids": [sid], "student_names": [str(student.get("F.I.O.") or "")],
        }},
        lang,
    )
    await callback.message.answer(outcome, parse_mode="HTML", disable_web_page_preview=True)


async def _in_admin_mode(user_id: int) -> bool:
    """An Admin who is not trying out another role's menu right now."""
    if not await _is_admin(user_id):
        return False
    user = await database.get_user(user_id) or {}
    return str(user.get("active_role") or user.get("role") or "admin") in {"admin", ""}


async def try_debtors_command(message: Any, user_id: int, text: str) -> bool:
    """«qarzdorlarni ko'rsat» / «… PDF qilib ber»: the list or the PDF at once."""
    if not debtors_report.mentions_debtors(text):
        return False
    if not await _in_admin_mode(user_id):
        return False
    try:
        groups = await asyncio.to_thread(get_sheets_manager().get_all_groups)
        names = [str(g.get("Guruh_Nomi") or "").strip() for g in groups]
    except Exception:
        logger.exception("Debtors command: groups unavailable")
        return False
    intent = debtors_report.parse_intent(text, names)
    return intent is not None and await debtors_report.deliver(message, user_id, intent)


async def try_quick_search(message: Any, state: FSMContext, user_id: int, text: str) -> bool:
    """
    True when ``text`` was a lookup and its card was sent. Admins with no form in
    progress only; an answer to the assistant's own question is left to it.
    """
    from app import ai_assistant

    if await state.get_state() is not None or not await _in_admin_mode(user_id):
        return False
    history = ai_assistant._history(user_id)
    if history and history[-1][1].rstrip().endswith("?"):
        return False
    return await send_lookup(message, state, user_id, text)


async def send_lookup(message: Any, state: FSMContext, user_id: int, text: str) -> bool:
    """Shared by typed search and voice (the assistant's open_action_card tool)."""
    from app import ai_assistant

    sheets = get_sheets_manager()
    try:
        students = await sheets.a_get_all_students()
        groups = await asyncio.to_thread(sheets.get_all_groups)
        found = quick_search.resolve(text, students, groups)
    except Exception:
        logger.exception("Quick search failed")
        return False
    if not found:
        return False
    if found["kind"] == "student" and len(found["students"]) == 1:
        ai_assistant.remember_group(user_id, str(found["students"][0].get("Guruh") or ""))
    lang = await get_user_lang(user_id)
    await _send_result(message, state, user_id, found, lang)
    return True


async def _send_result(message: Any, state: FSMContext, user_id: int, found: dict[str, Any], lang: str) -> None:
    async def send(text: str, kb: InlineKeyboardMarkup) -> None:
        await message.answer(text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)

    if found["kind"] == "group":
        names = found["groups"]
        if len(names) == 1:
            await send(*await group_card(names[0], lang))
        else:
            await send(
                tx("found_groups", lang), _kb(pair_buttons([_btn(f"📚 {n}", f"qs:grp:{n}") for n in names[:30]]))
            )
        return
    if found["kind"] == "student":
        students = found["students"]
        if len(students) == 1:
            await send(*await student_card(students[0], lang, user_id))
            return
        await send(tx("found_many", lang, count=len(students)), _kb([
            [_btn(f"👤 {s.get('F.I.O.')} · {s.get('Guruh') or '—'}", f"qs:stu:{s['Talaba_ID']}")]
            for s in students[: quick_search.MAX_RESULTS]
        ]))
        return

    key, group = found["key"], found.get("group")
    if group:
        from app.handlers import payments

        if key == "debtors":
            views = await payments._get_debtor_views(user_id, lang, refresh=True) or {"empty": True}
            gkey = payments.debtor_group_key(group)
            pages = [] if views.get("empty") else payments._view_pages(views, "compact", gkey, lang)
            if pages:
                await send(
                    pages[0], payments._debtors_view_kb("compact", 0, len(pages), lang, views["groups"], gkey, True)
                )
                return
        await send(*await group_card(group, lang))
        return
    if key == "debtors":
        from app.handlers.payments import cmd_debtors_list

        await cmd_debtors_list(message)
    elif key == "attendance":
        from app.handlers.attendance import cmd_attendance_start

        await cmd_attendance_start(message, state)
    elif key == "report":
        from app.handlers.menus import cmd_today_report

        await cmd_today_report(message)
    elif key in {"groups", "students", "reserve"}:
        await send(*await render(user_id, "study", lang))
    else:
        await open_screen(message, user_id, key, lang)


@search_router.message(StateFilter(None), F.chat.type == ChatType.PRIVATE, F.text, ~F.text.startswith("/"))
async def msg_quick_search(message: Message, state: FSMContext) -> None:
    if message.from_user and await try_debtors_command(message, message.from_user.id, message.text or ""):
        return
    if not message.from_user or not await try_quick_search(
        message, state, message.from_user.id, message.text or ""
    ):
        raise SkipHandler()
