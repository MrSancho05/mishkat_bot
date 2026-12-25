"""
Group announcements, holiday / skipped-lesson shifts, homework broadcasts and
targeted debt reminders — shared by the "📢 E'lon berish" / "📚 Uyga vazifa"
menus and the AI assistant's confirmation cards.

Audience rules (same as every other notice of the bot):
* group Telegram chat (Guruh_TG_Chat_ID) — Latin script;
* each active student and each linked parent in their own language;
* parents are deduplicated per chat (siblings in one group -> one message);
* debt reminders go ONLY to the targeted students and their parents.
"""

import asyncio
import html
import logging
from datetime import date
from typing import Any, Optional

from app.services import delivery
from app.database import (
    AUDIT_ANNOUNCEMENT,
    AUDIT_DEBT_NOTICE,
    AUDIT_HOLIDAY,
    get_user_lang,
    log_audit_event,
    save_homework,
)
from app.locales import format_uz_date_long
from app.sheets import get_group_daily_lessons, get_sheets_manager
from app.utils import today_tashkent
from app.notify_dedupe import send_once

logger = logging.getLogger(__name__)

CENTER_SIGNATURE = {
    "latn": "Mishkat NTM Ma'muriyati",
    "cyrl": "Мишкат НТМ Маъмурияти",
}
TEACHER_SIGNATURE = {
    "latn": "Guruh ustozi: {teacher_name}",
    "cyrl": "Гуруҳ устози: {teacher_name}",
}

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "general": "📢 <b>E'lon</b>\n📚 Guruh: <b>{group}</b>\n\n{text}\n\n<i>{signature}</i>",
        "holiday": (
            "🎉 <b>Dars qoldiriladi</b>\n📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>\n\n{text}\n\n"
            "➡️ Ushbu dars o‘quv oyi oxiriga ko‘chirildi: <b>{new_date}</b>\n"
            "Talabalar o‘z darslarini to‘liq oladi, bu kun uchun to‘lov olinmaydi.\n\n"
            "<i>{signature}</i>"
        ),
        "homework": "📚 <b>Uyga vazifa:</b>\n📚 Guruh: <b>{group}</b>{date_line}\n\n{text}\n\n<i>{signature}</i>",
        "date_line": "\n📅 Sana: <b>{date}</b>",
    },
    "cyrl": {
        "general": "📢 <b>Эълон</b>\n📚 Гуруҳ: <b>{group}</b>\n\n{text}\n\n<i>{signature}</i>",
        "holiday": (
            "🎉 <b>Дарс қолдирилади</b>\n📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>\n\n{text}\n\n"
            "➡️ Ушбу дарс ўқув ойи охирига кўчирилди: <b>{new_date}</b>\n"
            "Талабалар ўз дарсларини тўлиқ олади, бу кун учун тўлов олинмайди.\n\n"
            "<i>{signature}</i>"
        ),
        "homework": "📚 <b>Уйга вазифа:</b>\n📚 Гуруҳ: <b>{group}</b>{date_line}\n\n{text}\n\n<i>{signature}</i>",
        "date_line": "\n📅 Сана: <b>{date}</b>",
    },
}


def _t(key: str, lang: str, **kwargs: Any) -> str:
    table = TEXTS.get(lang) or TEXTS["latn"]
    return (table.get(key) or TEXTS["latn"][key]).format(**kwargs)


def signature_for(lang: str, teacher_name: str = "") -> str:
    """Teacher actors sign as the group teacher; admins with the center name."""
    safe = lang if lang in CENTER_SIGNATURE else "latn"
    if teacher_name.strip():
        return TEACHER_SIGNATURE[safe].format(teacher_name=html.escape(teacher_name.strip()))
    return CENTER_SIGNATURE[safe]


async def broadcast_to_group(
    bot: Any,
    group: dict[str, Any],
    build_text: Any,
    include_teacher: bool = False,
    actor_id: Optional[int] = None,
    dedupe: Optional[tuple[str, str]] = None,
) -> dict[str, int]:
    """
    Sends build_text(lang) to the group chat (latn), every active student and
    every linked parent (deduplicated), optionally the group teacher.
    Returns delivery counts.
    """
    from app.scheduler import (
        _build_phone_parent_map,
        _collect_parent_chat_ids,
        _parse_int_chat_id,
        _safe_send_message,
        send_group_chat_message,
    )

    sheets = get_sheets_manager()
    group_name = str(group.get("Guruh_Nomi") or "").strip()
    counts = {"group_chat": 0, "students": 0, "parents": 0, "teacher": 0}

    def _key(person: str = "") -> Optional[tuple[str, str, str, str]]:
        # dedupe = (entity_type, date_or_cycle): unchanged repeats are skipped.
        if dedupe is None:
            return None
        return (dedupe[0], group_name, person, dedupe[1])

    if await send_group_chat_message(bot, group, build_text("latn"), dedupe=_key()):
        counts["group_chat"] = 1
    students = await asyncio.to_thread(sheets.get_all_students, group_name, True)
    phone_map = _build_phone_parent_map(students)
    seen: set[int] = set()
    if actor_id:
        seen.add(int(actor_id))
    for stu in students:
        stu_cid = _parse_int_chat_id(stu.get("Talaba_Chat_ID"))
        if stu_cid and stu_cid not in seen:
            seen.add(stu_cid)
            if await _safe_send_message(
                bot, stu_cid, build_text(await get_user_lang(stu_cid)), dedupe=_key(str(stu.get("Talaba_ID") or ""))
            ):
                counts["students"] += 1
        for p_cid in _collect_parent_chat_ids(stu, stu_cid, phone_map):
            if p_cid in seen:
                continue
            seen.add(p_cid)
            if await _safe_send_message(
                bot, p_cid, build_text(await get_user_lang(p_cid)), dedupe=_key(str(stu.get("Talaba_ID") or ""))
            ):
                counts["parents"] += 1
        await asyncio.sleep(0.03)
    if include_teacher:
        t_cid = _parse_int_chat_id(group.get("Ustoz_Chat_ID"))
        if t_cid and t_cid not in seen:
            if await _safe_send_message(
                bot, t_cid, build_text(await get_user_lang(t_cid)), dedupe=_key("teacher")
            ):
                counts["teacher"] = 1
    return counts


async def _resolve_groups(group_names: list[str]) -> list[dict[str, Any]]:
    sheets = get_sheets_manager()
    result = []
    for name in group_names:
        grp = await asyncio.to_thread(sheets.get_group, name)
        if grp:
            result.append(grp)
    return result


def _sum_counts(per_group: list[dict[str, Any]]) -> int:
    return sum(
        int(c.get("students", 0)) + int(c.get("parents", 0)) + int(c.get("group_chat", 0)) + int(c.get("teacher", 0))
        for c in per_group
    )


async def execute_announcement(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """_announce + who did not get it (see its docstring)."""
    with delivery.collect() as failed:
        result = await _announce(*args, **kwargs)
    return {**result, "failed": dict(failed)}


async def _announce(
    bot: Any,
    actor_id: int,
    actor_name: str,
    teacher_name: str,
    group_names: list[str],
    text: str,
    mode: str = "general",
    target_date: Optional[date] = None,
) -> dict[str, Any]:
    """
    mode = "general": broadcast only (schedule untouched).
    mode = "holiday": for each group the lesson(s) of `target_date` become a
      "Bayram" column (muted, never counted, no debt) and ONE makeup lesson is
      appended after the cycle's last date (next Dars_Kunlari weekday) so the
      full 8 / 12 lessons are kept; then the holiday notice + new date is sent
      to the group chat, teacher, students and parents.
    mode = "homework": "📚 Uyga vazifa:" broadcast + homework log.
    Returns {"groups": [...], "delivered": int, "skipped": [...],
    "failed": {chat_id: reason}}.
    """
    sheets = get_sheets_manager()
    groups = await _resolve_groups(group_names)
    clean_text = html.escape(text.strip())
    report: list[dict[str, Any]] = []
    skipped: list[str] = []
    for grp in groups:
        g_name = str(grp.get("Guruh_Nomi") or "").strip()
        if mode == "holiday":
            if target_date is None:
                skipped.append(f"{g_name}: date")
                continue
            sessions = [1, 2] if get_group_daily_lessons(grp) >= 2 else [None]
            new_date: Optional[date] = None
            for session in sessions:
                try:
                    res = await asyncio.to_thread(
                        sheets.cancel_lesson_and_shift_date,
                        g_name,
                        target_date,
                        None,
                        session,
                        True,
                        "Bayram",
                    )
                except ValueError:
                    res = None
                if res and isinstance(res.get("new_lesson_date"), date):
                    new_date = res["new_lesson_date"]
            if new_date is None:
                skipped.append(f"{g_name}: {target_date.strftime('%d.%m.%Y')} dars kuni emas")
                continue
            await log_audit_event(
                actor_id=actor_id,
                action=AUDIT_HOLIDAY,
                target=f"{g_name} | {target_date.strftime('%d.%m.%Y')}",
                details=f"Qo'shimcha dars: {new_date.strftime('%d.%m.%Y')}; Matn: {text[:200]}",
                actor_name=actor_name,
            )

            def build(lang: str, _g=g_name, _new=new_date) -> str:
                return _t(
                    "holiday",
                    lang,
                    group=html.escape(_g),
                    date=format_uz_date_long(target_date, lang),
                    text=clean_text,
                    new_date=format_uz_date_long(_new, lang),
                    signature=signature_for(lang, teacher_name),
                )

            counts = await broadcast_to_group(
                bot, grp, build, include_teacher=True, actor_id=actor_id,
                dedupe=("holiday", target_date.isoformat()),
            )
            counts["group"] = g_name
            counts["new_date"] = new_date.strftime("%d.%m.%Y")
            report.append(counts)
            continue

        if mode == "homework":
            await save_homework(
                g_name, target_date.strftime("%d.%m.%Y") if target_date else "", text, actor_id
            )

            def build(lang: str, _g=g_name) -> str:
                return _t(
                    "homework",
                    lang,
                    group=html.escape(_g),
                    date_line=_t("date_line", lang, date=format_uz_date_long(target_date, lang))
                    if target_date
                    else "",
                    text=clean_text,
                    signature=signature_for(lang, teacher_name),
                )

        else:

            def build(lang: str, _g=g_name) -> str:
                return _t(
                    "general",
                    lang,
                    group=html.escape(_g),
                    text=clean_text,
                    signature=signature_for(lang, teacher_name),
                )

        # Same text again for the same group/date -> nobody gets a duplicate.
        day_key = (target_date or today_tashkent()).isoformat()
        counts = await broadcast_to_group(
            bot, grp, build, include_teacher=False, actor_id=actor_id,
            dedupe=("homework" if mode == "homework" else "announcement", day_key),
        )
        counts["group"] = g_name
        report.append(counts)

    if mode != "holiday" and report:
        await log_audit_event(
            actor_id=actor_id,
            action=AUDIT_ANNOUNCEMENT,
            target=", ".join(r["group"] for r in report)[:200],
            details=f"{mode}: {text[:300]}",
            actor_name=actor_name,
        )
    try:
        sheets.invalidate_all_caches()
    except Exception:
        logger.debug("cache invalidation after announcement failed", exc_info=True)
    return {"groups": report, "delivered": _sum_counts(report), "skipped": skipped}


async def _family_debt_reminder(
    bot: Any, stu: dict[str, Any], child: dict[str, Any], exclude: list[Any]
) -> int:
    """🔗 Linked family bot users get their own titled debt reminder (once a day)."""
    try:
        from app.services import family_links

        sid = str(stu.get("Talaba_ID") or "")
        if not await family_links.links_for_student(sid):
            return 0
        return await family_links.notify_family_links(
            bot,
            sid,
            "reminder",
            student_name=str(stu.get("F.I.O.") or sid),
            group=str(stu.get("Guruh") or ""),
            amount=int(child.get("total_sum") or 0),
            details=family_debt_details(child),
            exclude=[c for c in exclude if c],
        )
    except Exception:
        logger.exception("Family debt reminder failed for %s", stu.get("Talaba_ID"))
        return 0


def family_debt_details(child: dict[str, Any]) -> str:
    """'🗓 Dekabr 2026; 1-eski oy: Sentyabr 2026' style one-liner (may be empty)."""
    parts: list[str] = []
    for row in child.get("legacy") or []:
        parts.append(html.escape(str(row.get("label") or "")))
    for cyc in child.get("cycles") or []:
        parts.append(html.escape(str(cyc.get("title") or cyc.get("cycle_title") or "")))
    for title in child.get("extra_titles") or []:
        parts.append(html.escape(str(title)))
    parts = [p for p in parts if p]
    return ("🗓 " + "; ".join(parts[:6]) + "\n") if parts else ""


async def send_targeted_debt_notices(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """_send_debt_notices + "failed": {chat_id: reason}."""
    with delivery.collect() as failed:
        result = await _send_debt_notices(*args, **kwargs)
    return {**result, "failed": dict(failed)}


async def _send_debt_notices(
    bot: Any,
    actor_id: int,
    actor_name: str,
    teacher_name: str,
    student_ids: list[str],
) -> dict[str, Any]:
    """
    Private debt reminders ONLY to the given students and their linked parents
    (never to the group chat or other students). Students without debt are
    skipped. Returns {"students_notified", "parents_notified", "skipped_no_debt"}.
    """
    from app.debt_view import build_debt_notice, compute_debt_details_map, send_expandable_notice
    from app.scheduler import (
        _collect_parent_chat_ids,
        _get_payment_card_info,
        _parse_int_chat_id,
    )

    sheets = get_sheets_manager()
    students = []
    for sid in student_ids:
        stu = await sheets.a_get_student_by_id(sid)
        if stu:
            students.append(stu)
    details = await compute_debt_details_map(sheets, students)
    card_number, card_owner = _get_payment_card_info()
    result = {"students_notified": 0, "parents_notified": 0, "skipped_no_debt": []}
    parent_children: dict[int, list[dict[str, Any]]] = {}
    for stu in students:
        sid = str(stu.get("Talaba_ID") or "")
        child = details.get(sid)
        if not child or int(child.get("total_sum") or 0) <= 0:
            result["skipped_no_debt"].append(str(stu.get("F.I.O.") or sid))
            continue
        stu_cid = _parse_int_chat_id(stu.get("Talaba_Chat_ID"))
        if stu_cid:
            s_lang = await get_user_lang(stu_cid)
            short, detailed = build_debt_notice(
                [child], s_lang, "student", card_number, card_owner,
                recipient_name=str(stu.get("F.I.O.") or ""), teacher_name=teacher_name,
            )
            if await send_once(
                ("debt_notice", str(stu.get("Guruh") or ""), sid, today_tashkent().isoformat()),
                stu_cid,
                short,
                lambda: send_expandable_notice(bot, stu_cid, short, detailed, s_lang),
            ):
                result["students_notified"] += 1
        parent_ids = list(_collect_parent_chat_ids(stu, stu_cid))
        for p_cid in parent_ids:
            parent_children.setdefault(p_cid, []).append(child)
        await _family_debt_reminder(bot, stu, child, [stu_cid, actor_id, *parent_ids])
    for p_cid, children in parent_children.items():
        p_lang = await get_user_lang(p_cid)
        short, detailed = build_debt_notice(
            children, p_lang, "parent", card_number, card_owner, teacher_name=teacher_name
        )
        child_ids = ",".join(sorted(str(c.get("student_id") or "") for c in children))
        if await send_once(
            ("debt_notice", "", child_ids, today_tashkent().isoformat()),
            p_cid,
            short,
            lambda: send_expandable_notice(bot, p_cid, short, detailed, p_lang),
        ):
            result["parents_notified"] += 1
    await log_audit_event(
        actor_id=actor_id,
        action=AUDIT_DEBT_NOTICE,
        target=", ".join(str(s.get("F.I.O.") or "") for s in students)[:200],
        details=(
            f"Talabalar: {result['students_notified']}; Ota-onalar: {result['parents_notified']}"
        ),
        actor_name=actor_name,
    )
    return result
