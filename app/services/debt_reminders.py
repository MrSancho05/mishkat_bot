"""
🔔 ONE debt reminder per chat.

A chat can owe for several enrollments at once: the account's own studies, their
children (parent columns, matching phone) and linked relatives
(student_family_links). All of them go into a single message with a combined
total, shown by month names and exact dates (never by cycle number), with a
📄 Batafsil / 🔼 Qisqacha toggle whose two texts are stored in SQLite.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Awaitable, Callable, Iterable, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app import database
from app.services import family_links, group_freeze, receipt_hint
from app.services.fin_texts import RELATIONS
from app.services.learner_text import clean_cycle_labels
from app.services.period_span import (
    MONTHS,
    fmt_date,
    span_from_row,
    spanned_months_label,
    to_date,
)
from app.services.uz_script import cyrillic_to_latin, enforce_script

logger = logging.getLogger(__name__)

CALLBACK_PREFIX = "debt_rem_view:"

SELF = "self"
CHILD = "child"
OTHER = "other"

_PARENT_COLUMNS = (
    ("Otasi_Chat_ID", "Otasi_Tel", "Otasi_FIO"),
    ("Onasi_Chat_ID", "Onasi_Tel", "Onasi_FIO"),
    ("OtaOna_Chat_ID", "OtaOna_Tel", "Otasi_FIO"),
)

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "currency": "so'm",
        "btn_full": "📄 Batafsil",
        "btn_short": "🔼 Qisqacha",
        "title": "🔔 <b>To‘lov bo‘yicha eslatma</b>",
        "title_full": "📄 <b>Qarzdorlik tafsilotlari</b>",
        "intro_self": (
            "Hurmatli <b>{name}</b>, sizning quyidagi o‘quv oylari bo‘yicha qarzingiz mavjud:"
        ),
        "intro_relative": (
            "Hurmatli <b>{name}</b>, {who} bo‘yicha quyidagi o‘quv oylari uchun qarz mavjud:"
        ),
        "intro_both": (
            "Hurmatli <b>{name}</b>, o‘zingiz va {who} bo‘yicha quyidagi o‘quv oylari "
            "uchun qarz mavjud:"
        ),
        "one_child": "farzandingiz <b>{child}</b>",
        "children": "farzandlaringiz",
        "one_relative": "{relation} <b>{child}</b>",
        "relatives": "yaqinlaringiz",
        "parent_fallback": "ota-ona",
        "user_fallback": "foydalanuvchi",
        "head_self": "👤 <b>Sizning to‘lovingiz</b> ({group})",
        "head_child": "👦 <b>Farzandingiz {name}</b> ({group})",
        "head_relative": "👥 <b>{relation} {name}</b> ({group})",
        "other_relative": "Yaqiningiz",
        "month": "🗓 {label}",
        "more_months": "🗓 … yana {count} ta oy",
        "debt": "❗️ Qarz: <b>{amount} so'm</b>",
        "paid": "✅ To‘langan: <b>{amount} so'm</b>",
        "total": "💰 Umumiy jami: <b>{amount} so'm</b>",
        "tip": "💡 To‘lov qilgan bo‘lsangiz, chekni (rasm yoki PDF) shu botga yuborishingiz kifoya.",
        "fee": "💵 Oylik to‘lov: <b>{amount} so'm</b>",
        "period": "{n}) <b>{months}</b>",
        "dates": "   📅 {dates}",
        "lessons": "   📝 Dars kunlari: {dates}",
        "amounts": "   ✅ To‘langan: {paid} so'm | ❗️ Qolgan: <b>{due} so'm</b>",
        "subtotal": "❗️ Jami qarz: <b>{amount} so'm</b>",
        "unlisted": "Boshqa to‘lanmagan oylar",
        "legacy": "Avvalgi o‘quv oyi",
    },
    "cyrl": {
        "currency": "сўм",
        "btn_full": "📄 Батафсил",
        "btn_short": "🔼 Қисқача",
        "title": "🔔 <b>Тўлов бўйича эслатма</b>",
        "title_full": "📄 <b>Қарздорлик тафсилотлари</b>",
        "intro_self": (
            "Ҳурматли <b>{name}</b>, сизнинг қуйидаги ўқув ойлари бўйича қарзингиз мавжуд:"
        ),
        "intro_relative": (
            "Ҳурматли <b>{name}</b>, {who} бўйича қуйидаги ўқув ойлари учун қарз мавжуд:"
        ),
        "intro_both": (
            "Ҳурматли <b>{name}</b>, ўзингиз ва {who} бўйича қуйидаги ўқув ойлари "
            "учун қарз мавжуд:"
        ),
        "one_child": "фарзандингиз <b>{child}</b>",
        "children": "фарзандларингиз",
        "one_relative": "{relation} <b>{child}</b>",
        "relatives": "яқинларингиз",
        "parent_fallback": "ота-она",
        "user_fallback": "фойдаланувчи",
        "head_self": "👤 <b>Сизнинг тўловингиз</b> ({group})",
        "head_child": "👦 <b>Фарзандингиз {name}</b> ({group})",
        "head_relative": "👥 <b>{relation} {name}</b> ({group})",
        "other_relative": "Яқинингиз",
        "month": "🗓 {label}",
        "more_months": "🗓 … яна {count} та ой",
        "debt": "❗️ Қарз: <b>{amount} сўм</b>",
        "paid": "✅ Тўланган: <b>{amount} сўм</b>",
        "total": "💰 Умумий жами: <b>{amount} сўм</b>",
        "tip": "💡 Тўлов қилган бўлсангиз, чекни (расм ёки ПДФ) шу ботга юборишингиз кифоя.",
        "fee": "💵 Ойлик тўлов: <b>{amount} сўм</b>",
        "period": "{n}) <b>{months}</b>",
        "dates": "   📅 {dates}",
        "lessons": "   📝 Дарс кунлари: {dates}",
        "amounts": "   ✅ Тўланган: {paid} сўм | ❗️ Қолган: <b>{due} сўм</b>",
        "subtotal": "❗️ Жами қарз: <b>{amount} сўм</b>",
        "unlisted": "Бошқа тўланмаган ойлар",
        "legacy": "Аввалги ўқув ойи",
    },
}

_SHORT_MONTH_LIMIT = 8
_BODY_LIMIT = 3800  # room for an observer header above the longest text


@dataclass
class Enrollment:
    student: dict[str, Any]
    child: dict[str, Any]
    relation: str  # SELF | CHILD | a RELATIONS key | OTHER
    parent_name: str = ""
    parent_phone: str = ""
    periods: list[dict[str, Any]] = field(default_factory=list)

    @property
    def student_id(self) -> str:
        return str(self.student.get("Talaba_ID") or "").strip()

    @property
    def name(self) -> str:
        return str(self.student.get("F.I.O.") or self.student_id).strip()

    @property
    def group(self) -> str:
        return str(self.student.get("Guruh") or "").strip() or "—"

    @property
    def total(self) -> int:
        return int(self.child.get("total_sum") or 0)


def _tx(key: str, lang: str) -> str:
    return (TEXTS.get(lang) or TEXTS["latn"])[key]


def _money(amount: Any) -> str:
    from app.debt_view import format_uzs

    return format_uzs(int(amount or 0))


def _chat_id(raw: Any) -> Optional[int]:
    from app.scheduler import _parse_int_chat_id

    value = _parse_int_chat_id(raw)
    return value if value is not None and value > 0 else None


def relation_of_link(link: dict[str, Any]) -> str:
    """student_family_links row -> what the student is to the linked account."""
    key = str(link.get("relation_key") or "").strip()
    if key in RELATIONS:
        return key
    label = cyrillic_to_latin(str(link.get("relation_label") or "")).casefold()
    label = re.sub(r"[^a-z]", "", label)
    if label.startswith(("ogl", "ogil", "ugl", "ugil", "qiz", "kiz", "farzand", "bola")):
        return CHILD
    return OTHER


# ----------------------------------------------------------------------
# Who owes what, per chat
# ----------------------------------------------------------------------


async def collect(
    debtors: Iterable[dict[str, Any]],
    child_by_sid: dict[str, dict[str, Any]],
    all_students: Iterable[dict[str, Any]],
    exclude_family: Iterable[int] = (),
) -> dict[int, list[Enrollment]]:
    """{chat_id: enrollments with a debt}, each enrollment once per chat.

    Priority when one chat is related to a record in several ways: parent column,
    family link, the record's own Talaba_Chat_ID, a parent's phone number."""
    from app.scheduler import _build_phone_parent_map, _normalize_phone_key

    phone_map = _build_phone_parent_map(list(all_students))
    excluded = {int(c) for c in exclude_family if c is not None}
    chats: dict[int, dict[str, Enrollment]] = {}

    for row in debtors:
        sid = str(row.get("Talaba_ID") or "").strip()
        child = child_by_sid.get(sid)
        if not sid or not child or int(child.get("total_sum") or 0) <= 0:
            continue

        def _add(cid: Optional[int], relation: str, name: str = "", phone: str = "") -> None:
            if cid is None:
                return
            chats.setdefault(cid, {}).setdefault(
                sid, Enrollment(row, child, relation, name.strip(), phone.strip())
            )

        explicit: set[int] = set()
        for chat_col, tel_col, name_col in _PARENT_COLUMNS:
            cid = _chat_id(row.get(chat_col))
            if cid is not None:
                explicit.add(cid)
                _add(cid, CHILD, str(row.get(name_col) or ""), str(row.get(tel_col) or ""))
        for link in await family_links.links_for_student(sid):
            cid = _chat_id(link.get("target_telegram_id"))
            if cid is not None and cid not in excluded:
                _add(cid, relation_of_link(link))
        own = _chat_id(row.get("Talaba_Chat_ID"))
        _add(own, SELF)
        for chat_col, tel_col, name_col in _PARENT_COLUMNS:
            if _chat_id(row.get(chat_col)) is not None:
                continue
            for cid in sorted(phone_map.get(_normalize_phone_key(row.get(tel_col)) or "", ())):
                if cid != own and cid not in explicit and cid > 0:
                    _add(cid, CHILD, str(row.get(name_col) or ""), str(row.get(tel_col) or ""))

    order = {SELF: 0, CHILD: 1}
    return {
        cid: sorted(found.values(), key=lambda e: order.get(e.relation, 2))
        for cid, found in chats.items()
    }


async def load_state(
    sheets: Any, scoped: Iterable[dict[str, Any]] = ()
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]], dict[str, list]]:
    """(debtor rows, {sid: debt}, all students, legacy rows) for a manual
    reminder: every debtor of the center outside frozen groups, plus ``scoped``
    (the records the sender asked to remind)."""
    from app.debt_view import compute_children_debts, load_group_fees

    async def _read(name: str, *args: Any) -> list[dict[str, Any]]:
        try:
            return list(await asyncio.to_thread(getattr(sheets, name), *args))
        except Exception:
            logger.debug("reminder %s read failed", name, exc_info=True)
            return []

    all_students = await _read("get_all_students", None, False)
    if not all_students:
        try:
            all_students = list(await sheets.a_get_all_students())
        except Exception:
            logger.exception("Failed loading students for reminders")
    groups = await _read("get_all_groups")
    frozen = await group_freeze.frozen_keys_for(groups)
    rows: dict[str, dict[str, Any]] = {}
    for row in scoped:
        rows[str(row.get("Talaba_ID") or "").strip()] = row
    for row in await _read("get_debtors"):
        sid = str(row.get("Talaba_ID") or "").strip()
        if group_freeze.group_key(row.get("Guruh")) not in frozen:
            rows.setdefault(sid, row)
    try:
        legacy_map = await database.get_unpaid_legacy_debts_map()
    except Exception:
        logger.exception("Failed loading legacy debts for reminders")
        legacy_map = {}
    for student in all_students:
        sid = str(student.get("Talaba_ID") or "").strip()
        if sid in legacy_map and group_freeze.group_key(student.get("Guruh")) not in frozen:
            rows.setdefault(sid, dict(student))
    rows.pop("", None)
    debtors = list(rows.values())
    try:
        fees, default_fee = await load_group_fees(sheets)
        children = await compute_children_debts(
            sheets, debtors, fees, default_fee, legacy_map=legacy_map
        )
    except Exception:
        logger.exception("Failed computing combined debts for reminders")
        children = []
    return debtors, {c["student_id"]: c for c in children}, all_students, legacy_map


# ----------------------------------------------------------------------
# Months and dates
# ----------------------------------------------------------------------


def _title_month(title: str) -> tuple[int, int]:
    """'DEKABR 2026 (Sikl #2)' -> (12, 2026); (0, 0) when unknown."""
    parts = str(title or "").split()
    if len(parts) >= 2 and parts[1][:4].isdigit():
        for number, name in MONTHS["latn"].items():
            if name.casefold() == parts[0].casefold():
                return number, int(parts[1][:4])
    return 0, 0


def _date_list(raw: Iterable[Any]) -> list[date]:
    return sorted(d for d in (to_date(x) for x in raw) if d is not None)


async def periods_of(child: dict[str, Any], legacy_rows: Iterable[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    """The unpaid months behind a build_child_debt() dict, oldest first:
    {start, end, month, year, label, amount, paid, lessons}."""

    def _period(**values: Any) -> dict[str, Any]:
        base = {"start": None, "end": None, "month": 0, "year": 0, "label": "",
                "amount": 0, "paid": 0, "lessons": [], "months": 1}
        return {**base, **values}

    by_id = {row.get("id"): row for row in legacy_rows}
    out: list[dict[str, Any]] = []
    for item in child.get("legacy") or []:
        span = span_from_row(by_id.get(item.get("id")) or {})
        if not span:
            found = _date_list(re.findall(r"\d{1,2}\.\d{1,2}\.\d{4}", str(item.get("dates") or "")))
            span = {"start": found[0], "end": found[-1]} if found else {}
        out.append(_period(
            start=span.get("start"), end=span.get("end"), label=str(item.get("label") or ""),
            amount=int(item.get("amount") or 0), months=int(item.get("months") or 1),
        ))

    group = str(child.get("group") or "")
    partials = child.get("partials") or {}
    overrides = child.get("overrides") or {}
    current: list[tuple[str, list[date]]] = [
        (str(c.get("title") or "").strip(), _date_list(c.get("dates") or []))
        for c in child.get("cycles") or []
    ]
    current += [(str(t).strip(), []) for t in child.get("extra_titles") or []]
    for title, lessons in current:
        try:
            stored = await database.get_cycle_period(group, title) or {}
        except Exception:
            logger.debug("cycle_periods lookup failed", exc_info=True)
            stored = {}
        start = to_date(stored.get("period_start_date")) or (lessons[0] if lessons else None)
        end = to_date(stored.get("period_end_date")) or (lessons[-1] if lessons else start)
        month, year = _title_month(title)
        override = overrides.get(title)
        amount = int(override["custom_amount"] if override else child.get("fee") or 0)
        out.append(_period(
            start=start, end=end, month=month, year=year, label=clean_cycle_labels(title),
            amount=amount, paid=min(amount, int(partials.get(title, 0))), lessons=lessons,
        ))

    listed = sum(p["amount"] - p["paid"] for p in out)
    rest = int(child.get("total_sum") or 0) - listed
    if rest > 0:
        months = max(1, int(child.get("total_months") or 0) - sum(p["months"] for p in out))
        out.append(_period(label="", amount=rest, months=months, unlisted=True))
    return out


def month_names(period: dict[str, Any], lang: str) -> str:
    """'Noyabr – Dekabr 2026' (from the dates, else from the recorded title)."""
    if period.get("unlisted"):
        return f"{_tx('unlisted', lang)}: {period['months']}"
    if period["start"]:
        return spanned_months_label(period["start"], period["end"], lang)
    if period["month"]:
        return f"{MONTHS['cyrl' if lang == 'cyrl' else 'latn'][period['month']]} {period['year']}"
    label = clean_cycle_labels(period["label"]).strip() or _tx("legacy", lang)
    return html.escape(enforce_script(label, lang), quote=False)


def date_range(period: dict[str, Any]) -> str:
    """'14.11.2026 - 15.12.2026' ('' without dates)."""
    if not period["start"]:
        return ""
    return f"{fmt_date(period['start'])} - {fmt_date(period['end'] or period['start'])}"


def period_label(period: dict[str, Any], lang: str) -> str:
    dates = date_range(period)
    return f"{month_names(period, lang)} ({dates})" if dates else month_names(period, lang)


# ----------------------------------------------------------------------
# Texts
# ----------------------------------------------------------------------


async def recipient_name(chat_id: int, enrollments: list[Enrollment], lang: str) -> str:
    for e in enrollments:
        if e.relation == SELF:
            return e.name
    for e in enrollments:
        if e.parent_name:
            return e.parent_name
    try:
        user = await database.get_user(chat_id) or {}
    except Exception:
        user = {}
    name = str(user.get("full_name") or "").strip()
    if name:
        return name
    is_parent = any(e.relation == CHILD for e in enrollments)
    return _tx("parent_fallback" if is_parent else "user_fallback", lang)


def _relation_word(relation: str, lang: str) -> str:
    preset = RELATIONS.get(relation)
    if not preset:
        return _tx("other_relative", lang)
    return preset[3] if lang == "cyrl" else preset[2]


def _intro(name: str, enrollments: list[Enrollment], lang: str) -> str:
    safe = html.escape(name, quote=False)
    relatives = [e for e in enrollments if e.relation != SELF]
    if not relatives:
        return _tx("intro_self", lang).format(name=safe)
    names = {e.name.casefold() for e in relatives}
    all_children = all(e.relation == CHILD for e in relatives)
    child = html.escape(relatives[0].name, quote=False)
    if all_children:
        who = _tx("one_child" if len(names) == 1 else "children", lang).format(child=child)
    elif len(names) == 1:
        word = _relation_word(relatives[0].relation, lang)
        who = _tx("one_relative", lang).format(relation=word[0].lower() + word[1:], child=child)
    else:
        who = _tx("relatives", lang)
    if len(relatives) < len(enrollments):
        return _tx("intro_both", lang).format(name=safe, who=who)
    if len(names) == 1:
        groups = ", ".join(dict.fromkeys(html.escape(e.group, quote=False) for e in relatives))
        who = f"{who} ({groups})"
    return _tx("intro_relative", lang).format(name=safe, who=who)


def _head(e: Enrollment, lang: str) -> str:
    fields = {"name": html.escape(e.name, quote=False), "group": html.escape(e.group, quote=False)}
    if e.relation == SELF:
        return _tx("head_self", lang).format(**fields)
    if e.relation == CHILD:
        return _tx("head_child", lang).format(**fields)
    return _tx("head_relative", lang).format(relation=_relation_word(e.relation, lang), **fields)


def _short_block(e: Enrollment, lang: str) -> str:
    lines = [_head(e, lang)]
    lines += [_tx("month", lang).format(label=period_label(p, lang)) for p in e.periods[:_SHORT_MONTH_LIMIT]]
    if len(e.periods) > _SHORT_MONTH_LIMIT:
        lines.append(_tx("more_months", lang).format(count=len(e.periods) - _SHORT_MONTH_LIMIT))
    paid = int(e.child.get("paid_sum") or 0)
    if paid > 0:
        lines.append(_tx("paid", lang).format(amount=_money(paid)))
    lines.append(_tx("debt", lang).format(amount=_money(e.total)))
    return "\n".join(lines)


def _full_block(e: Enrollment, lang: str) -> str:
    from app.debt_view import format_lesson_date

    lines = [_head(e, lang)]
    if int(e.child.get("fee") or 0) > 0:
        lines.append(_tx("fee", lang).format(amount=_money(e.child["fee"])))
    for number, p in enumerate(e.periods, start=1):
        lines.append(_tx("period", lang).format(n=number, months=month_names(p, lang)))
        if date_range(p):
            lines.append(_tx("dates", lang).format(dates=date_range(p)))
        if p["lessons"]:
            lines.append(_tx("lessons", lang).format(
                dates=", ".join(format_lesson_date(d.isoformat(), lang) for d in p["lessons"])
            ))
        lines.append(_tx("amounts", lang).format(
            paid=_money(p["paid"]), due=_money(p["amount"] - p["paid"])
        ))
    lines.append(_tx("subtotal", lang).format(amount=_money(e.total)))
    return "\n".join(lines)


async def build_texts(
    chat_id: int,
    enrollments: list[Enrollment],
    lang: str,
    legacy_map: Optional[dict[str, list[dict[str, Any]]]] = None,
    card_number: str = "",
    card_owner: str = "",
) -> tuple[str, str]:
    """(Qisqacha, Batafsil)."""
    from app.debt_view import _dt, safe_html_truncate
    from app.locales import debt_request_line, debt_signature

    lg = "cyrl" if lang == "cyrl" else "latn"
    for e in enrollments:
        e.periods = await periods_of(e.child, (legacy_map or {}).get(e.student_id, []))
    intro = _intro(await recipient_name(chat_id, enrollments, lg), enrollments, lg)
    card = _dt(
        "card_block", lg,
        card_number=html.escape(card_number or "—"), card_owner=html.escape(card_owner or "—"),
    )
    closing = f"{debt_request_line(lg)}\n\n{debt_signature(lg)}"
    total = ""
    if len(enrollments) > 1:
        total = _tx("total", lg).format(amount=_money(sum(e.total for e in enrollments)))

    def _assemble(title: str, blocks: list[str]) -> str:
        head = safe_html_truncate(
            "\n\n".join([title, intro, *blocks]), _BODY_LIMIT - len(card) - len(closing) - 250
        )
        tail = [total, _tx("tip", lg), card, closing]
        return "\n\n".join([head, *[part for part in tail if part]])

    return (
        _assemble(_tx("title", lg), [_short_block(e, lg) for e in enrollments]),
        _assemble(_tx("title_full", lg), [_full_block(e, lg) for e in enrollments]),
    )


# ----------------------------------------------------------------------
# Toggle keyboard and delivery
# ----------------------------------------------------------------------


def toggle_button(reminder_id: str, lang: str, expanded: bool) -> InlineKeyboardButton:
    mode = "short" if expanded else "full"
    return InlineKeyboardButton(
        text=_tx("btn_short" if expanded else "btn_full", lang),
        callback_data=f"{CALLBACK_PREFIX}{reminder_id}:{mode}",
    )


def keyboard(reminder_id: str, lang: str, expanded: bool = False, receipt: bool = True) -> InlineKeyboardMarkup:
    base = InlineKeyboardMarkup(inline_keyboard=[[toggle_button(reminder_id, lang, expanded)]])
    return receipt_hint.keyboard(lang, base) if receipt else base


def observer_keyboard(markup: Any, lang: str) -> Optional[InlineKeyboardMarkup]:
    """The toggle of a reminder, relabeled for an observer's copy (no other button)."""
    for row in getattr(markup, "inline_keyboard", None) or []:
        for button in row:
            data = str(button.callback_data or "")
            if data.startswith(CALLBACK_PREFIX):
                _, reminder_id, mode = data.split(":", 2)
                return keyboard(reminder_id, lang, expanded=mode == "short", receipt=False)
    return None


Sender = Callable[[int, str, InlineKeyboardMarkup], Awaitable[bool]]


def bot_sender(bot: Any) -> Sender:
    async def _send(chat_id: int, text: str, markup: InlineKeyboardMarkup) -> bool:
        try:
            await bot.send_message(
                chat_id=chat_id, text=text, reply_markup=markup,
                parse_mode="HTML", disable_web_page_preview=True,
            )
            return True
        except Exception as exc:
            logger.warning("Debt reminder delivery failed for chat_id=%s: %s", chat_id, exc)
            return False

    return _send


async def deliver(
    send: Sender,
    chat_id: int,
    enrollments: list[Enrollment],
    legacy_map: Optional[dict[str, list[dict[str, Any]]]] = None,
    card_number: str = "",
    card_owner: str = "",
    dedupe: bool = False,
) -> bool:
    """Builds, stores and sends the one reminder of ``chat_id``. With ``dedupe``
    an unchanged reminder of the same day is not sent twice."""
    try:
        lang = await database.get_user_lang(chat_id)
        short, detailed = await build_texts(
            chat_id, enrollments, lang, legacy_map, card_number, card_owner
        )
        reminder_id = uuid.uuid4().hex[:12]
        await database.save_debt_reminder(reminder_id, chat_id, lang, short, detailed)

        async def _send() -> bool:
            return await send(chat_id, short, keyboard(reminder_id, lang))

        if not dedupe:
            return await _send()
        from app.notify_dedupe import send_once
        from app.utils import today_tashkent

        sids = ",".join(sorted(e.student_id for e in enrollments))
        return await send_once(
            ("debt_notice", "", sids, today_tashkent().isoformat()), chat_id, short, _send
        )
    except Exception:
        logger.exception("Debt reminder for chat_id=%s failed", chat_id)
        return False


__all__ = [
    "CALLBACK_PREFIX",
    "CHILD",
    "Enrollment",
    "SELF",
    "bot_sender",
    "build_texts",
    "collect",
    "deliver",
    "keyboard",
    "load_state",
    "observer_keyboard",
    "periods_of",
    "relation_of_link",
    "toggle_button",
]
