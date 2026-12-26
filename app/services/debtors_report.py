"""
💸 «Show me the debtors» / «make the PDF»: one intent parser and one delivery
for typed text, voice and the 📄 buttons. Admins only.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
from typing import Any, Optional

from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile

from app import database
from app.services import debtors_pdf
from app.services.fin_texts import money
from app.services.period_span import _month_from_word, month_name, span_from_row, to_date
from app.services.quick_search import fold
from app.utils import now_tashkent

logger = logging.getLogger(__name__)

TEXTS = {
    "latn": {
        "building": "⏳ PDF tayyorlanmoqda...",
        "caption": "📄 Qarzdorlar hisoboti ({scope}) · {count} ta talaba · Jami: {total}",
        "all": "Barcha guruhlar",
        "empty": "✅ Hozircha qarzdorlar yo‘q.",
        "empty_group": "✅ {group} guruhida qarzdorlar yo‘q.",
        "failed": "⚠️ PDF tayyorlab bo‘lmadi. Birozdan so‘ng qayta urinib ko‘ring.",
        "forbidden": "❌ Bu bo‘lim faqat Administratorlar uchun.",
        "old": "avvalgi qarz",
        "months": "{names} ({count} oy)",
    },
    "cyrl": {
        "building": "⏳ PDF тайёрланмоқда...",
        "caption": "📄 Қарздорлар ҳисоботи ({scope}) · {count} та талаба · Жами: {total}",
        "all": "Барча гуруҳлар",
        "empty": "✅ Ҳозирча қарздорлар йўқ.",
        "empty_group": "✅ {group} гуруҳида қарздорлар йўқ.",
        "failed": "⚠️ PDF тайёрлаб бўлмади. Бироздан сўнг қайта уриниб кўринг.",
        "forbidden": "❌ Бу бўлим фақат Администраторлар учун.",
        "old": "аввалги қарз",
        "months": "{names} ({count} ой)",
    },
}


def tx(key: str, lang: str = "latn", **kw: Any) -> str:
    text = TEXTS["cyrl" if lang == "cyrl" else "latn"][key]
    return text.format(**kw) if kw else text


# ----------------------------------------------------------------------
# Month names of a debt
# ----------------------------------------------------------------------


def _named_months(text: str) -> list[tuple[int, int]]:
    """(year or 0, month) of every month name written in a title / label."""
    year = re.search(r"20\d\d", text)
    out = []
    for word in re.findall(r"[^\W\d_]{3,}", text):
        month = _month_from_word(word)
        if month:
            out.append((int(year.group()) if year else 0, month))
    return out


def months_text(child: Optional[dict[str, Any]], legacy_rows: list[dict[str, Any]], lang: str) -> str:
    """'Oktabr, Noyabr (2 oy)': which months are owed and how many."""
    if not child:
        return "—"
    found: list[tuple[int, int]] = []
    unnamed = False
    for row in legacy_rows:
        names = _named_months(f"{row.get('cycle_label') or ''} {row.get('lesson_dates') or ''}")
        span = span_from_row(row)
        if not names and span:
            names = [(span["start"].year, span["start"].month)]
        found += names
        unnamed = unnamed or not names
    for cycle in child.get("cycles") or []:
        names = _named_months(str(cycle.get("title") or ""))[:1]
        first = to_date((cycle.get("dates") or [None])[0])
        if not names and first:
            names = [(first.year, first.month)]
        found += names
    for title in child.get("extra_titles") or []:
        found += _named_months(str(title))[:1]
    found = sorted(dict.fromkeys(found))
    with_year = len({year for year, _month in found if year}) > 1
    names = [f"{month_name(m, lang)} {y}" if with_year and y else month_name(m, lang) for y, m in found]
    names = list(dict.fromkeys(names))
    if unnamed or not names:
        names.append(tx("old", lang))
    return tx("months", lang, names=", ".join(names), count=int(child.get("total_months") or 0) or len(names))


def phone_text(*phones: Any) -> str:
    """The student's phone, else a parent's ('' when nobody has one)."""
    return next((str(p).strip() for p in phones if str(p or "").strip() not in {"", "-", "—", "0"}), "")


# ----------------------------------------------------------------------
# Intent
# ----------------------------------------------------------------------


def _words(text: str) -> frozenset[str]:
    return frozenset(fold(text).split())


_DEBTORS = _words(
    "qarzdor qarzdorlar qarzdorlarni qarzdorlarning qarzdorlari qarzdorlarini qarzdorlik qarzlar qarzlarni "
    "должник должники должников долги долгов долг"
)
_PDF = _words("pdf pdfni pdfda pdfga pdfini")
# Everything else a request may contain. A word outside these lists (e.g.
# «eslatma», «to'ladi») means it is some other command.
_FILLER = _words(
    "royhat royhati royhatini royhatni royxat royxati royxatini royxatni ruyxat ruyxati ruyxatini "
    "tashla tashlab tashlang ber bering beringchi yubor yuboring yuborib korsat korsating korsatib chiqar "
    "chiqarib chiqaring qil qiling qilib shakllantir shakllantirib shakllantiring tayyorla tayyorlab "
    "tayyorlang hujjat hujjati hujjatini hisobot hisoboti hisobotini fayl faylini faylda format formatda "
    "formatida shaklida kim kimlar kimning bor menga bizga iltimos hamma barcha barchasi barchasini hammasi "
    "hammasini guruh guruhi guruhini guruhning guruhining guruhdagi guruhidagi boyicha uchun kerak "
    "hozir hozirgi hozirda bugun bugungi ayni "
    "сейчас сегодня список списка в пдф отправь отправьте пришли пришлите скинь покажи покажите сделай сделайте "
    "сформируй сформируйте дай дайте мне всех все файл файлом документ формате по группе группы кто "
    "пожалуйста отчет отчёт"
)
_SUFFIXES = ("ning", "dagi", "ni", "da")


def _bare(word: str) -> str:
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def _find_group(tokens: list[str], names: list[str]) -> tuple[Optional[str], list[str]]:
    """(the group written in full inside the sentence, the other words)."""
    for name in sorted(names, key=lambda n: -len(fold(n))):
        parts = fold(name).split()
        for start in range(len(tokens) - len(parts) + 1):
            window = tokens[start:start + len(parts)]
            if parts and window[:-1] == parts[:-1] and parts[-1] in (window[-1], _bare(window[-1])):
                return name, tokens[:start] + tokens[start + len(parts):]
    return None, tokens


def mentions_debtors(text: str) -> bool:
    """Cheap pre-check before the groups are read."""
    tokens = set(fold(str(text or "")[:120]).split())
    return bool(_DEBTORS & tokens) or {"kto", *fold("должен").split()} <= tokens


def parse_intent(text: str, group_names: list[str]) -> Optional[dict[str, Any]]:
    """{"pdf": bool, "group": name | None}, or None for anything else."""
    raw = str(text or "").strip()
    if not raw or len(raw) > 120 or "\n" in raw or raw.startswith("/"):
        return None
    tokens = fold(raw).split()
    asks_who = {"kto", *fold("должен").split()} <= set(tokens)
    if not asks_who and not _DEBTORS.intersection(tokens):
        return None
    group, rest = _find_group(tokens, [n for n in group_names if n])
    known = _DEBTORS | _PDF | _FILLER | (_words("должен") if asks_who else frozenset())
    unknown = [w for w in rest if w not in known]
    if unknown:
        if group:
            return None
        # A misspelled or shortened group name must point at exactly one group.
        typed = " ".join(_bare(w) for w in unknown)
        hits = [
            n for n in group_names
            if difflib.SequenceMatcher(None, typed, fold(n)).ratio() >= 0.82
            or (len(typed) >= 4 and all(any(p.startswith(w) for p in fold(n).split()) for w in typed.split()))
        ]
        if len(hits) != 1:
            return None
        group = hits[0]
    return {"pdf": bool(_PDF.intersection(tokens)), "group": group}


# ----------------------------------------------------------------------
# Delivery
# ----------------------------------------------------------------------


async def build_pdf(user_id: int, lang: str, group_key: str = "") -> Optional[tuple[bytes, str, str]]:
    """(file, name, caption) of all groups or one; None when nobody owes."""
    from app.handlers import payments as P

    views = await P._get_debtor_views(user_id, lang, refresh=True) or {}
    groups = views.get("groups") or []
    if group_key:
        groups = [g for g in groups if g["key"] == group_key]
    if not groups:
        return None
    when = now_tashkent()
    single = (groups[0]["name"] or "—") if group_key else ""
    data = await asyncio.to_thread(debtors_pdf.render, groups, when=when, lang=lang, single=single)
    caption = tx(
        "caption", lang, scope=single or tx("all", lang),
        count=sum(g["count"] for g in groups), total=money(sum(g["total"] for g in groups), lang),
    )
    return data, debtors_pdf.filename(when, single), caption


async def send_pdf(message: Any, user_id: int, group_key: str = "") -> bool:
    """Sends the PDF of all groups (or one) into ``message``'s chat."""
    from app.handlers import payments as P

    lang = await database.get_user_lang(user_id)
    if not await P._is_admin(user_id):
        return False
    status = None
    try:
        status = await message.answer(tx("building", lang))
    except TelegramAPIError:
        logger.debug("[DEBTORS_PDF] progress message not sent", exc_info=True)
    try:
        built = await build_pdf(user_id, lang, group_key)
        if built is None:
            await message.answer(tx("empty", lang))
            return True
        data, name, caption = built
        await message.answer_document(BufferedInputFile(data, filename=name), caption=caption, parse_mode=None)
        return True
    except Exception:
        logger.exception("[DEBTORS_PDF] could not build or send the report")
        try:
            await message.answer(tx("failed", lang))
        except TelegramAPIError:
            logger.warning("[DEBTORS_PDF] failure notice not sent", exc_info=True)
        return True
    finally:
        if status is not None:
            try:
                await status.delete()
            except TelegramAPIError:
                logger.debug("[DEBTORS_PDF] progress message not deleted", exc_info=True)


async def send_list(message: Any, user_id: int, group_name: str = "") -> bool:
    """The group-by-group debtors list (or one group) with its 📄 button."""
    from app.handlers import payments as P

    lang = await database.get_user_lang(user_id)
    if not await P._is_admin(user_id):
        return False
    views = await P._get_debtor_views(user_id, lang, refresh=True) or {"empty": True}
    if views.get("empty"):
        await message.answer(tx("empty", lang))
        return True
    key = P.debtor_group_key(group_name) if group_name else ""
    pages = P._view_pages(views, "compact", key, lang)
    if not pages:
        await message.answer(tx("empty_group", lang, group=group_name), parse_mode=None)
        return True
    await message.answer(
        pages[0],
        reply_markup=P._debtors_view_kb("compact", 0, len(pages), lang, views["groups"], key, True),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    return True


async def deliver(message: Any, user_id: int, intent: dict[str, Any]) -> bool:
    from app.handlers.payments import debtor_group_key

    group = str(intent.get("group") or "")
    if intent.get("pdf"):
        return await send_pdf(message, user_id, debtor_group_key(group) if group else "")
    return await send_list(message, user_id, group)
