"""
👥 Guruhlarim -> one group's student contacts, for its Ustoz (or an Admin).

Each student looks exactly like in the student's own «Mening guruhim» view.
Contacts and ➕ add-student only: no debts, no admin controls. Data comes from the local SQLite
copy of the sheets.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
from typing import Any, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.sheets import RESERVE_GROUP_NAME, get_sheets_manager
from app.utils import contact_missing_text

PREFIX = "tch_grp:"
BACK = "hub:teach"
PAGE_STUDENTS = 10
PAGE_CHARS = 3900  # header + blocks, safely below Telegram's 4096
TWO_COLUMN_LABEL = 18  # longer labels get a row of their own

TEXTS = {
    "latn": {
        "count": "{n} ta talaba",
        "empty": "Bu guruhda hozircha faol talaba yo'q.",
        "denied": "Bu guruh sizga biriktirilmagan.",
        "tg_profile": "Telegram profil",
        "no_tg": "Ulanmagan",
        "prev": "⬅️ Oldingi",
        "next": "Keyingi ➡️",
        "back": "⬅️ Guruhlarim",
        "add": "➕ Talaba qo'shish",
        "add_here": "➕ Shu guruhga talaba qo'shish",
        "requests": "🆕 So'rovlar ({n})",
        "no_requests": "Yangi so'rovlar yo'q.",
        "to_requests": "⬅️ So'rovlar",
    },
    "cyrl": {
        "count": "{n} та талаба",
        "empty": "Бу гуруҳда ҳозирча фаол талаба йўқ.",
        "denied": "Бу гуруҳ сизга бириктирилмаган.",
        "tg_profile": "Телеграм профил",
        "no_tg": "Уланмаган",
        "prev": "⬅️ Олдинги",
        "next": "Кейинги ➡️",
        "back": "⬅️ Гуруҳларим",
        "add": "➕ Талаба қўшиш",
        "add_here": "➕ Шу гуруҳга талаба қўшиш",
        "requests": "🆕 Сўровлар ({n})",
        "no_requests": "Янги сўровлар йўқ.",
        "to_requests": "⬅️ Сўровлар",
    },
}


def tx(key: str, lang: str = "latn", **kw: Any) -> str:
    text = TEXTS["cyrl" if lang == "cyrl" else "latn"][key]
    return text.format(**kw) if kw else text


def group_key(name: str) -> str:
    """Short stable id of a group (the sheet has no id column)."""
    return hashlib.sha1(str(name).strip().lower().encode("utf-8")).hexdigest()[:12]


def is_listed(group: dict[str, Any]) -> bool:
    name = str(group.get("Guruh_Nomi") or "").strip()
    return bool(name) and name.lower() != RESERVE_GROUP_NAME.lower()


async def active_students(group_name: str) -> list[dict[str, Any]]:
    students = await asyncio.to_thread(get_sheets_manager().get_all_students, group_name, True)
    return sorted(students, key=lambda s: str(s.get("F.I.O.") or "").strip().casefold())


def group_buttons(groups: list[tuple[str, int]]) -> list[list[InlineKeyboardButton]]:
    """One button per group; two short ones share a row."""
    rows: list[list[InlineKeyboardButton]] = []
    short_open = False
    for name, count in groups:
        label = f"📚 {name} ({count})"
        button = InlineKeyboardButton(text=label, callback_data=f"{PREFIX}{group_key(name)}")
        short = len(label) <= TWO_COLUMN_LABEL
        if short and short_open:
            rows[-1].append(button)
            short_open = False
        else:
            rows.append([button])
            short_open = short
    return rows


def _pages(header: str, blocks: list[str]) -> list[list[str]]:
    pages: list[list[str]] = [[]]
    size = len(header)
    for block in blocks:
        if pages[-1] and (len(pages[-1]) >= PAGE_STUDENTS or size + len(block) + 2 > PAGE_CHARS):
            pages.append([])
            size = len(header)
        pages[-1].append(block)
        size += len(block) + 2
    return pages


def _short(student: dict[str, Any]) -> dict[str, Any]:
    """Absurdly long names must not push one student over a whole message."""
    out = dict(student)
    for field in ("F.I.O.", "Otasi_FIO", "Onasi_FIO"):
        out[field] = str(out.get(field) or "")[:120]
    return out


async def group_card(
    group: dict[str, Any], lang: str, page: int = 0, can_add: bool = False
) -> tuple[str, InlineKeyboardMarkup]:
    from app.handlers.groups_info import _format_days, _format_student_contact_block, format_lesson_time_display

    name = str(group.get("Guruh_Nomi") or "").strip()
    students = await active_students(name)
    header = (
        f"📚 <b>{html.escape(name)}</b> · {_format_days(group.get('Dars_Kunlari', ''), lang)} · "
        f"{html.escape(format_lesson_time_display(group.get('Dars_Vaqti', ''), lang) or '—')} · "
        f"{tx('count', lang, n=len(students))}"
    )
    blocks = [
        _format_student_contact_block(
            index, _short(student), lang,
            missing_phone=contact_missing_text(lang), missing_tg=tx("no_tg", lang),
            tg_label=tx("tg_profile", lang), show_linked_parents=True,
        )
        for index, student in enumerate(students, start=1)
    ]
    pages = _pages(header, blocks) if blocks else [[tx("empty", lang)]]
    page = min(max(page, 0), len(pages) - 1)
    rows: list[list[InlineKeyboardButton]] = []
    nav = []
    key = group_key(name)
    if page > 0:
        nav.append(InlineKeyboardButton(text=tx("prev", lang), callback_data=f"{PREFIX}{key}:{page - 1}"))
    if page < len(pages) - 1:
        nav.append(InlineKeyboardButton(text=tx("next", lang), callback_data=f"{PREFIX}{key}:{page + 1}"))
    if nav:
        rows.append(nav)
    if can_add:
        rows.append([InlineKeyboardButton(text=tx("add_here", lang), callback_data=f"tch_add:{key}")])
    rows.append([InlineKeyboardButton(text=tx("back", lang), callback_data=BACK)])
    text = "\n\n".join([header, *pages[page]])
    if len(pages) > 1:
        text += f"\n\n📄 {page + 1}/{len(pages)}"
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def find_group(groups: list[dict[str, Any]], key: str) -> Optional[dict[str, Any]]:
    return next(
        (g for g in groups if is_listed(g) and group_key(str(g.get("Guruh_Nomi") or "")) == key), None
    )
