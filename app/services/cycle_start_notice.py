"""
📅 New-month (cycle) start announcement.

Sent once per (group, year, cycle number) ONLY after the new cycle's 1st
lesson attendance is saved (manual, AI or stage 3 auto-attendance) — never
pre-announced from the schedule:

    📅 Yangi o'quv oyi boshlandi!
    📚 Guruh: {group_name}
    🗓 Davr: {start_date} – {end_date} ({lesson_count} ta dars)
    💵 Oylik to'lov: {amount} so'm

    Mishkat NTM Ma'muriyati

* start = the date of that 1st lesson; end = its 8th / 12th lesson;
* a private DM to every active student, parent and linked relative (frozen
  groups and reserve students are skipped) and ONE post in the group chat;
* Kuzatuvchi gets ONE digest copy (not one per student).

Re-saving / editing attendance never repeats it (SQLite claim).
"""

from __future__ import annotations

import html
import logging
import re
from datetime import date
from typing import Any, Optional

from app import database
from app.services.period_span import (
    compute_lesson_period_span,
    fmt_date,
    spanned_months_label,
    to_date,
)

logger = logging.getLogger(__name__)

ACTIVE_STATUS = "O'qiyapti"

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "announcement": (
            "📅 <b>Yangi o'quv oyi boshlandi!</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 Davr: <b>{start} – {end}</b> ({count} ta dars)\n"
            "💵 Oylik to'lov: <b>{amount} so'm</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "family_details": "🗓 Davr: <b>{start} – {end}</b> ({count} ta dars)",
    },
    "cyrl": {
        "announcement": (
            "📅 <b>Янги ўқув ойи бошланди!</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Давр: <b>{start} – {end}</b> ({count} та дарс)\n"
            "💵 Ойлик тўлов: <b>{amount} сўм</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "family_details": "🗓 Давр: <b>{start} – {end}</b> ({count} та дарс)",
    },
}


def _tx(key: str, lang: str, **kwargs: Any) -> str:
    table = TEXTS.get(lang) or TEXTS["latn"]
    return (table.get(key) or TEXTS["latn"][key]).format(**kwargs)


def cycle_number_from_title(title: Any) -> int:
    m = re.search(r"#\s*(\d+)", str(title or ""))
    return int(m.group(1)) if m else 0


def _chat_id(val: Any) -> Optional[int]:
    try:
        cid = int(str(val or "").strip().split(".")[0])
    except (TypeError, ValueError):
        return None
    return cid if cid > 0 else None


async def resolve_cycle_period(
    group: dict[str, Any],
    group_name: str,
    cycle_title: str,
    first_lesson_date: Optional[date] = None,
    lesson_count: Optional[int] = None,
) -> dict[str, Any]:
    """{"start", "end", "count"}. With ``first_lesson_date`` (the actual 1st
    lesson whose attendance was just saved) the period ALWAYS starts there and
    ends after the group's 8 / 12 lessons; any pre-computed record is replaced.
    Without it: the stored active-cycle record, else computed from the group."""
    rec = None
    if first_lesson_date is None:
        try:
            rec = await database.get_cycle_period(group_name, cycle_title)
        except Exception:
            logger.debug("cycle_periods lookup failed", exc_info=True)
    if rec and to_date(rec.get("period_start_date")):
        start = to_date(rec["period_start_date"])
        end = to_date(rec.get("period_end_date")) or start
        return {"start": start, "end": end, "count": int(rec.get("lesson_count") or 0) or int(lesson_count or 0)}
    span = compute_lesson_period_span(group, first_lesson_date, lesson_count=lesson_count)
    if not span:
        return {}
    try:
        await database.upsert_cycle_period(
            group_name, cycle_title, span["start_date"], span["end_date"],
            span["spanned_months_label"], cycle_number_from_title(cycle_title), span["lesson_count"],
        )
    except Exception:
        logger.debug("cycle_periods upsert failed", exc_info=True)
    return {"start": span["start"], "end": span["end"], "count": span["lesson_count"]}


def _monthly_fee(group: dict[str, Any]) -> int:
    from app.handlers import payments as P

    try:
        fee = int(P._parse_group_fee(group) or 0)
    except Exception:
        fee = 0
    return fee if fee > 0 else int(P._get_default_monthly_fee())


async def _lang_of(chat_id: Optional[int]) -> str:
    if not chat_id:
        return "latn"
    try:
        lang = await database.get_user_lang(int(chat_id))
    except Exception:
        return "latn"
    return "cyrl" if lang == "cyrl" else "latn"


async def announce_cycle_start(
    bot: Any,
    group: Optional[dict[str, Any]],
    group_name: str,
    cycle_title: str,
    students: list[dict[str, Any]],
    teacher_name: str = "",
    first_lesson_date: Optional[date] = None,
    lesson_count: Optional[int] = None,
    group_chat_id: Optional[int] = None,
    skip_student_ids: Optional[set[str]] = None,
) -> dict[str, Any]:
    """
    Idempotent new-cycle announcement, called ONLY after the new cycle's 1st
    lesson attendance is saved (never pre-announced by a scheduler). Returns
    {"announced": bool, "personal": int, "group_chat": bool,
     "period_lines": {lang: html}, "frozen": bool}.

    * frozen (❄️) groups and reserve / non-active students get nothing;
    * students in ``skip_student_ids`` (charged now: their first-lesson fee
      notice carries the same "🗓 Davr" line + the payment card) get no
      second DM;
    * observers get ONE digest copy instead of one copy per recipient.
    """
    out: dict[str, Any] = {
        "announced": False, "personal": 0, "group_chat": False, "period_lines": {}, "frozen": False,
    }
    skip_ids = {str(x).strip() for x in (skip_student_ids or set())}
    if bot is None or not str(group_name or "").strip() or not str(cycle_title or "").strip():
        return out
    grp = dict(group or {})
    grp.setdefault("Guruh_Nomi", group_name)
    try:
        from app.services import group_freeze

        if await group_freeze.is_group_frozen(group_name, grp):
            out["frozen"] = True
            logger.info("[CYCLE_START] %s is frozen: not announced", group_name)
            return out
    except Exception:
        logger.debug("freeze check failed", exc_info=True)
    num = cycle_number_from_title(cycle_title)
    period = await resolve_cycle_period(grp, group_name, cycle_title, first_lesson_date, lesson_count)
    if not period:
        logger.info("[CYCLE_START] %s %r: no dates, not announced", group_name, cycle_title)
        return out
    count = int(period.get("count") or lesson_count or 0) or 12
    from app.services.money_input import format_amount

    amount = format_amount(_monthly_fee(grp))

    def fields(lang: str) -> dict[str, Any]:
        return {
            "group": html.escape(group_name, quote=False),
            "start": fmt_date(period["start"]),
            "end": fmt_date(period["end"]),
            "count": count,
            "amount": amount,
        }

    texts = {lg: _tx("announcement", lg, **fields(lg)) for lg in ("latn", "cyrl")}
    out["period_lines"] = {lg: _tx("family_details", lg, **fields(lg)) for lg in ("latn", "cyrl")}
    if not await database.claim_cycle_start_announcement(
        group_name, num, cycle_title, period["start"].year if num else 0
    ):
        return out
    out["announced"] = True

    from app.services import observers

    # 1) Private DMs: active students, parents, linked relatives (each chat once);
    #    observers receive a single digest copy when the scope closes.
    async with observers.digest_scope(bot) as digest:
        notified: set[int] = set()
        for stu in students or []:
            if str(stu.get("Status") or ACTIVE_STATUS).strip() != ACTIVE_STATUS:
                continue  # reserve (Zaxira) / left students
            sid = str(stu.get("Talaba_ID") or "").strip()
            if sid in skip_ids:
                continue
            name = str(stu.get("F.I.O.") or sid).strip()
            targets = [_chat_id(stu.get("Talaba_Chat_ID"))] + [
                _chat_id(stu.get(col)) for col in ("Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID")
            ]
            reached = False
            for cid in targets:
                if cid is None or cid in notified:
                    continue
                notified.add(cid)
                lang = await _lang_of(cid)
                try:
                    await bot.send_message(chat_id=cid, text=texts[lang], parse_mode="HTML")
                    out["personal"] += 1
                    reached = True
                except Exception:
                    logger.warning("[CYCLE_START] DM failed chat_id=%s", cid, exc_info=True)
            if sid:
                from app.services import family_links

                try:
                    fam = await family_links.notify_family_links(
                        bot,
                        sid,
                        "cycle_start",
                        student_name=name,
                        group=group_name,
                        period=f"{spanned_months_label(period['start'], period['end'], 'latn')} (Sikl #{num})",
                        period_by_lang={
                            "latn": f"{spanned_months_label(period['start'], period['end'], 'latn')} (Sikl #{num})",
                            "cyrl": f"{spanned_months_label(period['start'], period['end'], 'cyrl')} (Сикл #{num})",
                        },
                        exclude=list(notified),
                        details_by_lang=out["period_lines"],
                        details=out["period_lines"]["latn"],
                    )
                    out["personal"] += fam
                    reached = reached or bool(fam)
                except Exception:
                    logger.warning("[CYCLE_START] family notice failed for %s", sid, exc_info=True)
            if reached:
                digest.add(
                    group=group_name,
                    kind="cycle_start",
                    when=f"{num}:{fmt_date(period['start'])}",
                    bodies=texts,
                    recipient=sid or name,
                )

    # 2) The group's shared Telegram chat (never mirrored: chat_id < 0).
    chat_id = group_chat_id
    if chat_id is None:
        try:
            from app.scheduler import resolve_group_chat_id

            chat_id = await resolve_group_chat_id(grp)
        except Exception:
            logger.warning("[CYCLE_START] group chat lookup failed for %s", group_name, exc_info=True)
            chat_id = None
    if chat_id:
        lang = await _lang_of(_chat_id(grp.get("Ustoz_Chat_ID")))
        try:
            await bot.send_message(chat_id=int(chat_id), text=texts[lang], parse_mode="HTML")
            out["group_chat"] = True
        except Exception:
            logger.warning("[CYCLE_START] group chat post failed for %s", group_name, exc_info=True)
    logger.info(
        "[CYCLE_START] %s %r announced: %s DM(s), group chat=%s",
        group_name, cycle_title, out["personal"], out["group_chat"],
    )
    return out
