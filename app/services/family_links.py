"""
🔗 Ota–Bola family links: a student record (often without its own bot
account) linked to an active bot user (registered Talaba or Ota-ona).

The linked bot user sees the relative's debts / payment history separately
in "💳 To'lov va qarzlar" and gets a clearly titled copy of every new-month
fee notice, debt reminder and payment confirmation of that relative. The
observer mirror middleware copies those DMs automatically (Talaba / Ota-ona
recipients only).
"""

from __future__ import annotations

import html
import logging
from typing import Any, Iterable, Optional

from app import database
from app.services import receipt_hint
from app.services.fin_texts import ft, money, relation_title
from app.utils import now_tashkent

logger = logging.getLogger(__name__)


def _parse_chat_id(val: Any) -> Optional[int]:
    try:
        cid = int(str(val or "").strip())
    except (TypeError, ValueError):
        return None
    return cid if cid > 0 else None


async def links_for_student(student_id: str) -> list[dict[str, Any]]:
    try:
        return await database.get_family_links_for_student(str(student_id or "").strip())
    except Exception:
        logger.exception("Family links lookup failed for %s", student_id)
        return []


async def links_for_target(target_telegram_id: int) -> list[dict[str, Any]]:
    try:
        return await database.get_family_links_for_target(int(target_telegram_id))
    except Exception:
        logger.exception("Family links lookup failed for target %s", target_telegram_id)
        return []


def link_title(link: dict[str, Any], lang: str, name: str = "") -> str:
    """'Otangiz (Otabek Karimov)' / 'Amakisi (Otabek Karimov)'."""
    who = name or str(link.get("student_name") or link.get("student_id") or "")
    return relation_title(
        str(link.get("relation_key") or "other"),
        str(link.get("relation_label") or ""),
        html.escape(who),
        lang,
    )


def _period_with_span(period: str, span: Optional[dict[str, Any]], lang: str) -> str:
    """'NOYABR 2026 (Sikl #1)</b>\n📅 <b>Oktabr – Noyabr 2026 (15.10.2026 sanadan
    12.11.2026 sanagacha ...)' (sits inside the template's <b>...</b>)."""
    base = html.escape(period or "—")
    if not span or not span.get("start"):
        return base
    from app.services.period_span import period_full

    full = html.escape(period_full(span["start"], span.get("end"), lang), quote=False)
    if not period:
        return full
    return f"{base}</b>\n📅 <b>{full}"


async def notify_family_links(
    bot: Any,
    student_id: str,
    kind: str,
    *,
    student_name: str = "",
    group: str = "",
    period: str = "",
    amount: int = 0,
    details: str = "",
    exclude: Optional[Iterable[int]] = None,
    span: Optional[dict[str, Any]] = None,
    details_by_lang: Optional[dict[str, str]] = None,
    period_by_lang: Optional[dict[str, str]] = None,
) -> int:
    """
    kind = "fee" | "reminder" | "payment": sends ONE clearly titled DM per
    linked bot user ("Otangiz (Otabek): yangi oy to'lovi hisoblandi").
    Chat ids in ``exclude`` (already notified as the student / parent) and
    group chats (negative ids) are skipped. Returns the number of DMs sent.
    """
    if bot is None or not str(student_id or "").strip():
        return 0
    links = await links_for_student(student_id)
    if not links:
        return 0
    skip = {int(c) for c in (exclude or ()) if c is not None}
    key = {
        "fee": "fam_notice_fee",
        "reminder": "fam_notice_reminder",
        "old_closed": "fam_notice_old_closed",
        "revert": "fam_notice_revert",
        "cycle_start": "fam_notice_cycle_start",
    }.get(kind, "fam_notice_payment")
    from app.database import get_user_lang

    sent = 0
    stamp = now_tashkent().strftime("%d.%m.%Y %H:%M")
    for link in links:
        cid = _parse_chat_id(link.get("target_telegram_id"))
        if cid is None or cid in skip:
            continue
        skip.add(cid)
        try:
            lang = await get_user_lang(cid)
            name = student_name or str(link.get("student_name") or student_id)
            text = ft(
                key,
                lang,
                title=link_title(link, lang, name),
                name=html.escape(name),
                group=html.escape(group or str(link.get("group_name") or "—")),
                period=_period_with_span((period_by_lang or {}).get(lang, period), span, lang),
                summa=money(amount, lang),
                details=(details_by_lang or {}).get(lang, details),
                when=stamp,
            )
            if kind in ("fee", "reminder"):
                await bot.send_message(
                    chat_id=cid, text=receipt_hint.with_hint(text, lang),
                    reply_markup=receipt_hint.keyboard(lang), parse_mode="HTML",
                )
            else:
                await bot.send_message(chat_id=cid, text=text, parse_mode="HTML")
            sent += 1
        except Exception:
            logger.exception("Family link notice failed for chat_id=%s", cid)
    return sent


async def notify_link_created(bot: Any, link: dict[str, Any]) -> None:
    """Tells the bot user that a relative was linked to their account."""
    cid = _parse_chat_id(link.get("target_telegram_id"))
    if bot is None or cid is None:
        return
    try:
        from app.database import get_user_lang

        lang = await get_user_lang(cid)
        await bot.send_message(
            chat_id=cid,
            text=ft("fam_target_notice", lang, title=f"<b>{link_title(link, lang)}</b>"),
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Family link created notice failed for chat_id=%s", cid)


async def target_display_name(target_telegram_id: int) -> str:
    """Full name of a bot user (users table), else the bare id."""
    try:
        user = await database.get_user(int(target_telegram_id))
    except Exception:
        user = None
    if user:
        name = str(user.get("full_name") or "").strip()
        if name:
            return name
    return str(target_telegram_id)


async def search_bot_users(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """
    Active bot users that can receive a relative: registered Talaba / Ota-ona
    (users table). Matches name / phone / telegram id (Latin or Cyrillic).
    """
    from app.services.uz_script import cyrillic_to_latin

    raw = str(query or "").strip()
    if not raw:
        return []
    q = cyrillic_to_latin(raw).lower()
    digits = "".join(ch for ch in raw if ch.isdigit())
    try:
        users = await database.list_family_link_candidates()
    except Exception:
        logger.exception("Family link candidate lookup failed")
        return []
    found: list[dict[str, Any]] = []
    for user in users:
        name = cyrillic_to_latin(str(user.get("full_name") or "")).lower()
        phone = "".join(ch for ch in str(user.get("phone") or "") if ch.isdigit())
        tid = str(user.get("telegram_id") or "")
        if (
            (q and q in name)
            or (digits and len(digits) >= 4 and (digits in phone or digits == tid))
            or raw == tid
        ):
            found.append(user)
        if len(found) >= limit:
            break
    return found
