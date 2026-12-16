"""
📢 New-month (cycle) start announcement.

Sent once per (group, year, cycle number) when the new cycle's 1st lesson is
marked (manual, AI or stage 3 auto-attendance):

* a private DM to every active student, every parent and every linked
  Ota–Bola relative (cycle name, spanned month(s), exact DD.MM.YYYY start and
  end dates, number of lessons, lesson days and time);
* ONE post in the group's shared Telegram chat (Guruh_TG_Chat_ID) in the
  teacher's script. Group chats (negative ids) are never mirrored to
  Kuzatuvchi.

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
        "group": (
            "📢 <b>Yangi o'quv oyi boshlandi!</b> | <b>{group}</b>\n"
            "🗓 Davr: <b>{months} (Sikl #{num})</b>\n"
            "📅 Darslar oralig'i: <b>{start} sanadan {end} sanagacha ({count} ta dars)</b>\n"
            "⏰ Dars kunlari va vaqti: <b>{days} · {time}</b>\n"
            "👨‍🏫 Guruh ustozi: <b>{teacher}</b>\n"
            "— Mishkat NTM Ma'muriyati"
        ),
        "personal": (
            "📢 <b>Yangi o'quv oyi boshlandi!</b>\n\n"
            "{who}\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 Davr: <b>{months} (Sikl #{num})</b>\n"
            "📅 Darslar oralig'i: <b>{start} sanadan {end} sanagacha ({count} ta dars)</b>\n"
            "⏰ Dars kunlari va vaqti: <b>{days} · {time}</b>\n"
            "👨‍🏫 Guruh ustozi: <b>{teacher}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "who_student": "👤 Talaba: <b>{name}</b>",
        "who_parent": "👦 Farzandingiz: <b>{name}</b>",
        "family_details": (
            "📅 Darslar oralig'i: <b>{start} sanadan {end} sanagacha ({count} ta dars)</b>\n"
            "⏰ Dars kunlari va vaqti: <b>{days} · {time}</b>"
        ),
    },
    "cyrl": {
        "group": (
            "📢 <b>Янги ўқув ойи бошланди!</b> | <b>{group}</b>\n"
            "🗓 Давр: <b>{months} (Сикл #{num})</b>\n"
            "📅 Дарслар оралиғи: <b>{start} санадан {end} санагача ({count} та дарс)</b>\n"
            "⏰ Дарс кунлари ва вақти: <b>{days} · {time}</b>\n"
            "👨‍🏫 Гуруҳ устози: <b>{teacher}</b>\n"
            "— Мишкат НТМ Маъмурияти"
        ),
        "personal": (
            "📢 <b>Янги ўқув ойи бошланди!</b>\n\n"
            "{who}\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Давр: <b>{months} (Сикл #{num})</b>\n"
            "📅 Дарслар оралиғи: <b>{start} санадан {end} санагача ({count} та дарс)</b>\n"
            "⏰ Дарс кунлари ва вақти: <b>{days} · {time}</b>\n"
            "👨‍🏫 Гуруҳ устози: <b>{teacher}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "who_student": "👤 Талаба: <b>{name}</b>",
        "who_parent": "👦 Фарзандингиз: <b>{name}</b>",
        "family_details": (
            "📅 Дарслар оралиғи: <b>{start} санадан {end} санагача ({count} та дарс)</b>\n"
            "⏰ Дарс кунлари ва вақти: <b>{days} · {time}</b>"
        ),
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
    """{"start", "end", "count"}: the stored active-cycle record, else computed
    from the group schedule starting at the 1st lesson date."""
    rec = None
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


def _schedule(group: dict[str, Any], lang: str) -> tuple[str, str]:
    from app.locales import format_full_weekdays
    from app.utils import format_lesson_time_display

    days_raw = str(group.get("Dars_Kunlari") or "").strip()
    days = format_full_weekdays(days_raw, lang) or days_raw or "—"
    time_txt = format_lesson_time_display(group.get("Dars_Vaqti"), lang) or "—"
    return days, time_txt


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
    Idempotent new-cycle announcement. Returns {"announced": bool,
    "personal": int, "group_chat": bool, "period_lines": {lang: html}}.

    Students in ``skip_student_ids`` (charged now: their "🆕 Yangi o‘quv oyi
    boshlandi" fee notice carries the same date lines) get no second DM.
    """
    out: dict[str, Any] = {
        "announced": False, "personal": 0, "group_chat": False, "period_lines": {},
    }
    skip_ids = {str(x).strip() for x in (skip_student_ids or set())}
    if bot is None or not str(group_name or "").strip() or not str(cycle_title or "").strip():
        return out
    grp = dict(group or {})
    grp.setdefault("Guruh_Nomi", group_name)
    num = cycle_number_from_title(cycle_title)
    period = await resolve_cycle_period(grp, group_name, cycle_title, first_lesson_date, lesson_count)
    if not period:
        logger.info("[CYCLE_START] %s %r: no dates, not announced", group_name, cycle_title)
        return out
    count = int(period.get("count") or lesson_count or 0) or 12
    teacher = teacher_name or "—"

    def fields(lang: str) -> dict[str, Any]:
        days, time_txt = _schedule(grp, lang)
        return {
            "group": html.escape(group_name),
            "months": html.escape(spanned_months_label(period["start"], period["end"], lang)),
            "num": num,
            "start": fmt_date(period["start"]),
            "end": fmt_date(period["end"]),
            "count": count,
            "days": html.escape(days),
            "time": html.escape(time_txt),
            "teacher": html.escape(teacher),
        }

    out["period_lines"] = {lg: _tx("family_details", lg, **fields(lg)) for lg in ("latn", "cyrl")}
    if not await database.claim_cycle_start_announcement(
        group_name, num, cycle_title, period["start"].year if num else 0
    ):
        return out
    out["announced"] = True

    # 1) Private DMs: students, parents, linked relatives (each chat once).
    notified: set[int] = set()
    for stu in students or []:
        if str(stu.get("Status") or ACTIVE_STATUS).strip() != ACTIVE_STATUS:
            continue
        if str(stu.get("Talaba_ID") or "").strip() in skip_ids:
            continue
        name = str(stu.get("F.I.O.") or stu.get("Talaba_ID") or "").strip()
        targets: list[tuple[Optional[int], str]] = [(_chat_id(stu.get("Talaba_Chat_ID")), "who_student")]
        targets += [
            (_chat_id(stu.get(col)), "who_parent")
            for col in ("Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID")
        ]
        for cid, who_key in targets:
            if cid is None or cid in notified:
                continue
            notified.add(cid)
            lang = await _lang_of(cid)
            try:
                await bot.send_message(
                    chat_id=cid,
                    text=_tx("personal", lang, who=_tx(who_key, lang, name=html.escape(name)), **fields(lang)),
                    parse_mode="HTML",
                )
                out["personal"] += 1
            except Exception:
                logger.warning("[CYCLE_START] DM failed chat_id=%s", cid, exc_info=True)
        sid = str(stu.get("Talaba_ID") or "").strip()
        if sid:
            from app.services import family_links

            details = out["period_lines"]
            try:
                out["personal"] += await family_links.notify_family_links(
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
                    details_by_lang=details,
                    details=details["latn"],
                )
            except Exception:
                logger.warning("[CYCLE_START] family notice failed for %s", sid, exc_info=True)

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
            await bot.send_message(
                chat_id=int(chat_id), text=_tx("group", lang, **fields(lang)), parse_mode="HTML"
            )
            out["group_chat"] = True
        except Exception:
            logger.warning("[CYCLE_START] group chat post failed for %s", group_name, exc_info=True)
    logger.info(
        "[CYCLE_START] %s %r announced: %s DM(s), group chat=%s",
        group_name, cycle_title, out["personal"], out["group_chat"],
    )
    return out
