"""
🧪 Demo rejim: what a real Admin sees after switching to Talaba / Ota-ona while
their own Telegram ID is not linked to any student.

The sample people live only in memory. Nothing here writes to SQLite or Google
Sheets, and the Admin's Telegram ID is never tied to a student or parent row.
``get_effective_viewer_context`` is the one place that decides who is looked at;
app.handlers.demo answers everything a demo viewer sends.
"""

from __future__ import annotations

import asyncio
import html
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from app import config, database
from app.keyboards import parent_menu_kb, student_menu_kb
from app.locales import MONTHS_UZ, t
from app.services import role_switch
from app.services.fin_texts import money
from app.utils import today_tashkent

DEMO_ROLES = ("student", "parent")
CALLBACK = "demo:"
_WEEKDAYS = {"latn": ("Du", "Se", "Chor", "Pay", "Ju", "Shan", "Yak"),
             "cyrl": ("Ду", "Се", "Чор", "Пай", "Жу", "Шан", "Як")}
_MARKS = ("✅", "✅", "❌", "✅", "🟡", "✅")  # attended / absent / excused
_PHONE = "+998 90 000 00 00"

TEXTS = {
    "latn": {
        "banner": "🧪 <b>Demo rejim: {role}</b>",
        "student": "Talaba", "parent": "Ota-ona",
        "back_admin": "🔙 Adminga qaytish",
        "no_write": "🧪 Demo rejim: bu amal real bazaga va Google Sheets'ga yozilmadi.",
        "ended": "Demo rejim yakunlangan.",
        "home": "Assalomu alaykum, <b>{name}</b>!\nPastdagi bo‘limlarni sinab ko‘ring. Barcha ma’lumotlar namunaviy.",
        "pay": "💳 <b>To'lov & Chek</b>",
        "paid": "✅ {period}: to‘langan — <b>{amount}</b>",
        "unpaid": "❗️ {period}: to‘lanmagan — <b>{amount}</b>",
        "total": "💰 Umumiy qarz: <b>{amount}</b>",
        "paid_on": "   To‘lov sanasi: {date}",
        "lessons": "   Darslar: {dates}",
        "study": "📊 <b>Davomat & Dars</b>",
        "counts": "✅ Keldi: <b>{came}</b> · ❌ Kelmadi: <b>{missed}</b> · 🟡 Sababli: <b>{excused}</b>",
        "schedule": "📅 <b>Dars jadvali</b>",
        "next": "Keyingi darslar: {dates}",
        "group": "👥 <b>Mening guruhim</b>",
        "teacher": "👨‍🏫 Ustoz: {name}",
        "profile": "👤 <b>Profil</b>",
        "me": "⚙️ <b>Ma'lumotlarim</b>",
        "card": "👤 {name}\n📱 {phone}\n🎭 {role}",
        "child": "👦 {name} — {group}",
        "roles": "🔄 Qaysi rejimga o‘tasiz?",
        "teacher_name": "Sinov Ustoz",
        "group_a": "Sinov guruhi (Ingliz tili)", "group_b": "Sinov guruhi (Matematika)",
        "name_student": "Sinov Talaba", "name_parent": "Sinov Ota-ona",
        "child_a": "Sinov Farzand 1", "child_b": "Sinov Farzand 2",
        "b_full": "📄 Batafsil", "b_short": "🔼 Qisqacha", "b_receipt": "📎 Chek yuborish",
        "b_schedule": "📅 Dars jadvali", "b_group": "👥 Mening guruhim", "b_back": "⬅️ Orqaga",
        "b_me": "👤 Ma'lumotlarim", "b_lang": "🌐 Til", "b_role": "🔄 Rolni almashtirish",
        "b_name": "✏️ Ismni o‘zgartirish", "b_phone": "📱 Telefonni o‘zgartirish",
    },
    "cyrl": {
        "banner": "🧪 <b>Демо режим: {role}</b>",
        "student": "Талаба", "parent": "Ота-она",
        "back_admin": "🔙 Админга қайтиш",
        "no_write": "🧪 Демо режим: бу амал реал базага ва Гугл жадвалга ёзилмади.",
        "ended": "Демо режим якунланган.",
        "home": "Ассалому алайкум, <b>{name}</b>!\nПастдаги бўлимларни синаб кўринг. Барча маълумотлар намунавий.",
        "pay": "💳 <b>Тўлов & Чек</b>",
        "paid": "✅ {period}: тўланган — <b>{amount}</b>",
        "unpaid": "❗️ {period}: тўланмаган — <b>{amount}</b>",
        "total": "💰 Умумий қарз: <b>{amount}</b>",
        "paid_on": "   Тўлов санаси: {date}",
        "lessons": "   Дарслар: {dates}",
        "study": "📊 <b>Давомат & Дарс</b>",
        "counts": "✅ Келди: <b>{came}</b> · ❌ Келмади: <b>{missed}</b> · 🟡 Сабабли: <b>{excused}</b>",
        "schedule": "📅 <b>Дарс жадвали</b>",
        "next": "Кейинги дарслар: {dates}",
        "group": "👥 <b>Менинг гуруҳим</b>",
        "teacher": "👨‍🏫 Устоз: {name}",
        "profile": "👤 <b>Профил</b>",
        "me": "⚙️ <b>Маълумотларим</b>",
        "card": "👤 {name}\n📱 {phone}\n🎭 {role}",
        "child": "👦 {name} — {group}",
        "roles": "🔄 Қайси режимга ўтасиз?",
        "teacher_name": "Синов Устоз",
        "group_a": "Синов гуруҳи (Инглиз тили)", "group_b": "Синов гуруҳи (Математика)",
        "name_student": "Синов Талаба", "name_parent": "Синов Ота-она",
        "child_a": "Синов Фарзанд 1", "child_b": "Синов Фарзанд 2",
        "b_full": "📄 Батафсил", "b_short": "🔼 Қисқача", "b_receipt": "📎 Чек юбориш",
        "b_schedule": "📅 Дарс жадвали", "b_group": "👥 Менинг гуруҳим", "b_back": "⬅️ Орқага",
        "b_me": "👤 Маълумотларим", "b_lang": "🌐 Тил", "b_role": "🔄 Ролни алмаштириш",
        "b_name": "✏️ Исмни ўзгартириш", "b_phone": "📱 Телефонни ўзгартириш",
    },
}
BACK_ADMIN_TEXTS = frozenset(TEXTS[lang]["back_admin"] for lang in TEXTS)

# Language picked inside demo mode: in memory only, forgotten on exit.
_LANG: dict[int, str] = {}


def tx(key: str, lang: str = "latn", **kw: object) -> str:
    template = TEXTS["cyrl" if lang == "cyrl" else "latn"][key]
    return template.format(**kw) if kw else template


@dataclass(frozen=True)
class DemoStudent:
    name: str
    group: str
    weekdays: tuple[int, ...]
    time: str


@dataclass(frozen=True)
class ViewerContext:
    user_id: int
    role: str  # active role from SQLite
    lang: str
    demo: bool = False


def set_lang(user_id: int, lang: str) -> None:
    _LANG[int(user_id)] = lang


def forget(user_id: int) -> None:
    _LANG.pop(int(user_id), None)


async def _is_linked(user_id: int, linked_student_id: object) -> bool:
    from app.handlers.payments import _find_role_linked_students_sync
    from app.sheets import get_sheets_manager

    if await database.get_family_links_for_target(user_id):
        return True
    own, children = await asyncio.to_thread(_find_role_linked_students_sync, user_id, linked_student_id)
    if own or children:
        return True
    return bool(await get_sheets_manager().a_get_student_by_chat_id(user_id))


async def get_effective_viewer_context(user_id: int) -> ViewerContext:
    """Who the family screens are shown for. ``demo`` is True only for a real
    Admin switched to Talaba / Ota-ona whose own account has no student; every
    other account is resolved from SQLite by its own ID, as before."""
    uid = int(user_id)
    user = await database.get_user(uid) or {}
    role = str(user.get("active_role") or user.get("role") or "")
    lang = str(user.get("lang") or "latn")
    if (
        role not in DEMO_ROLES
        or not await role_switch.is_real_admin(uid)
        or await _is_linked(uid, user.get("linked_student_id"))
    ):
        return ViewerContext(uid, role, lang)
    return ViewerContext(uid, role, _LANG.get(uid, lang), demo=True)


# ----------------------------------------------------------------------
# Sample data
# ----------------------------------------------------------------------


def students(ctx: ViewerContext) -> list[DemoStudent]:
    """The demo Talaba, or the two children of the demo Ota-ona."""
    a, b = tx("group_a", ctx.lang), tx("group_b", ctx.lang)
    if ctx.role == "student":
        return [DemoStudent(tx("name_student", ctx.lang), a, (0, 2, 4), "15:00–16:30")]
    return [
        DemoStudent(tx("child_a", ctx.lang), a, (0, 2, 4), "15:00–16:30"),
        DemoStudent(tx("child_b", ctx.lang), b, (1, 3, 5), "10:00–11:30"),
    ]


def person_name(ctx: ViewerContext) -> str:
    return tx("name_student" if ctx.role == "student" else "name_parent", ctx.lang)


def _lesson_days(weekdays: tuple[int, ...], start: date, step: int, count: int) -> list[date]:
    days, day = [], start
    while len(days) < count:
        if day.weekday() in weekdays:
            days.append(day)
        day += timedelta(days=step)
    return sorted(days)


def _month_period(first: date, lang: str) -> str:
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    month = MONTHS_UZ["cyrl" if lang == "cyrl" else "latn"][first.month]
    return f"{month} {first.year} ({first:%d.%m.%Y} – {last:%d.%m.%Y})"


def _weekday_names(weekdays: tuple[int, ...], lang: str) -> str:
    return ", ".join(_WEEKDAYS["cyrl" if lang == "cyrl" else "latn"][d] for d in weekdays)


# ----------------------------------------------------------------------
# Screens
# ----------------------------------------------------------------------


def banner(ctx: ViewerContext) -> str:
    return tx("banner", ctx.lang, role=tx(ctx.role, ctx.lang))


def framed(ctx: ViewerContext, *blocks: str) -> str:
    return "\n\n".join([banner(ctx), *[b for b in blocks if b]])


def keyboard(role: str, lang: str) -> ReplyKeyboardMarkup:
    """The role's own tabs plus «🔙 Adminga qaytish»."""
    base = (student_menu_kb if role == "student" else parent_menu_kb)(lang)
    return ReplyKeyboardMarkup(
        keyboard=[*base.keyboard, [KeyboardButton(text=tx("back_admin", lang))]],
        resize_keyboard=True,
        is_persistent=True,
    )


def _btn(ctx: ViewerContext, key: str, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=tx(key, ctx.lang), callback_data=CALLBACK + action)


def _kb(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


def home(ctx: ViewerContext) -> str:
    return framed(ctx, tx("home", ctx.lang, name=html.escape(person_name(ctx))))


def payments_screen(ctx: ViewerContext, full: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    lang = ctx.lang
    current = today_tashkent().replace(day=1)
    previous = (current - timedelta(days=1)).replace(day=1)
    fee = money(config.DEFAULT_GROUP_FEE, lang)
    blocks = [tx("pay", lang)]
    for s in students(ctx):
        lines = [f"👤 <b>{s.name}</b> · {s.group}", tx("paid", lang, period=_month_period(previous, lang), amount=fee)]
        if full:
            lines.append(tx("paid_on", lang, date=previous.replace(day=5).strftime("%d.%m.%Y")))
        lines.append(tx("unpaid", lang, period=_month_period(current, lang), amount=fee))
        if full:
            dates = _lesson_days(s.weekdays, current, 1, 12)
            lines.append(tx("lessons", lang, dates=", ".join(f"{d:%d.%m}" for d in dates)))
        blocks.append("\n".join(lines))
    blocks.append(tx("total", lang, amount=money(config.DEFAULT_GROUP_FEE * len(students(ctx)), lang)))
    number, owner = config.get_payment_card()
    if number:
        blocks.append(t("payment_card_block", lang, card_number=html.escape(number),
                        card_owner=html.escape(owner or "—")))
    toggle = _btn(ctx, "b_short", "pay:short") if full else _btn(ctx, "b_full", "pay:full")
    return framed(ctx, *blocks), _kb([toggle], [_btn(ctx, "b_receipt", "write")])


def study_screen(ctx: ViewerContext) -> tuple[str, InlineKeyboardMarkup]:
    lang = ctx.lang
    blocks = [tx("study", lang)]
    for s in students(ctx):
        dates = _lesson_days(s.weekdays, today_tashkent(), -1, len(_MARKS))
        blocks.append("\n".join([
            f"👤 <b>{s.name}</b> · {s.group}",
            f"🗓 {_weekday_names(s.weekdays, lang)} · ⏰ {s.time}",
            tx("counts", lang, came=_MARKS.count("✅"), missed=_MARKS.count("❌"), excused=_MARKS.count("🟡")),
            " · ".join(f"{d:%d.%m} {mark}" for d, mark in zip(dates, _MARKS)),
        ]))
    row = [_btn(ctx, "b_schedule", "schedule")]
    if ctx.role == "student":
        row.append(_btn(ctx, "b_group", "group"))
    return framed(ctx, *blocks), _kb(row)


def schedule_screen(ctx: ViewerContext) -> tuple[str, InlineKeyboardMarkup]:
    blocks = [tx("schedule", ctx.lang)]
    for s in students(ctx):
        upcoming = _lesson_days(s.weekdays, today_tashkent() + timedelta(days=1), 1, 3)
        blocks.append("\n".join([
            f"👤 <b>{s.name}</b> · {s.group}",
            f"🗓 {_weekday_names(s.weekdays, ctx.lang)} · ⏰ {s.time}",
            tx("next", ctx.lang, dates=", ".join(f"{d:%d.%m.%Y}" for d in upcoming)),
        ]))
    return framed(ctx, *blocks), _kb([_btn(ctx, "b_back", "study")])


def group_screen(ctx: ViewerContext) -> tuple[str, InlineKeyboardMarkup]:
    s = students(ctx)[0]
    body = "\n".join([
        f"📚 {s.group}",
        tx("teacher", ctx.lang, name=tx("teacher_name", ctx.lang)),
        f"🗓 {_weekday_names(s.weekdays, ctx.lang)} · ⏰ {s.time}",
    ])
    return framed(ctx, tx("group", ctx.lang), body), _kb([_btn(ctx, "b_back", "study")])


def _person_card(ctx: ViewerContext) -> str:
    lines = [tx("card", ctx.lang, name=person_name(ctx), phone=_PHONE, role=tx(ctx.role, ctx.lang))]
    if ctx.role == "parent":
        lines += [tx("child", ctx.lang, name=s.name, group=s.group) for s in students(ctx)]
    return "\n".join(lines)


def profile_screen(ctx: ViewerContext) -> tuple[str, InlineKeyboardMarkup]:
    back = InlineKeyboardButton(text=tx("back_admin", ctx.lang), callback_data=CALLBACK + "exit")
    return framed(ctx, tx("profile", ctx.lang), _person_card(ctx)), _kb(
        [_btn(ctx, "b_me", "me"), _btn(ctx, "b_lang", "lang")], [_btn(ctx, "b_role", "roles")], [back]
    )


def me_screen(ctx: ViewerContext) -> tuple[str, InlineKeyboardMarkup]:
    return framed(ctx, tx("me", ctx.lang), _person_card(ctx)), _kb(
        [_btn(ctx, "b_name", "write"), _btn(ctx, "b_phone", "write")], [_btn(ctx, "b_back", "profile")]
    )
