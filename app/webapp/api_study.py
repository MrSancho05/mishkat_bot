"""📚 O'quv: attendance, students and Zaxira, groups, courses, teachers, homework."""

from __future__ import annotations

import asyncio
import html
from types import SimpleNamespace
from typing import Any, Optional

from app import database
from app.services import group_edit, group_freeze, group_start, start_date, undo
from app.services.quick_search import fold
from app.utils import format_lesson_time_display, parse_lesson_sessions, today_tashkent
from app.webapp.api_home import debts_by_student, matches, student_brief
from app.webapp.core import ApiError, Ctx, clean, group_row, home_group, is_reserve, plain, sheets, student_row

# ----------------------------------------------------------------------
# ✅ Yo'qlama
# ----------------------------------------------------------------------

MARKS = {"present": "✅", "absent": "❌", "excused": "❌"}


async def lessons(ctx: Ctx) -> dict[str, Any]:
    group = str((await group_row(ctx, ctx.query.get("group")))["Guruh_Nomi"]).strip()
    info = await asyncio.to_thread(
        sheets().get_group_lesson_dates_categorized, group,
        today_str=today_tashkent().strftime("%d.%m.%Y"), lang=ctx.lang,
    )
    return {
        "group": group,
        "items": [
            {
                "date": e["full_date"], "session": int(e.get("session") or 0), "weekday": e["weekday"],
                "marked": bool(e["is_marked"]),
            }
            for e in [*(info.get("today_lessons") or []), *(info.get("past_lessons") or [])] if not e["is_cancelled"]
        ],
    }


async def attendance(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.attendance import _get_existing_attendance_for_date_sync

    group = str((await group_row(ctx, ctx.query.get("group")))["Guruh_Nomi"]).strip()
    day, session = ctx.day(ctx.query.get("date")), ctx.number(ctx.query.get("session") or "0")
    students = await asyncio.to_thread(sheets().get_all_students, group, True)
    marks = await asyncio.to_thread(_get_existing_attendance_for_date_sync, sheets(), group, day, session or None)
    excused = await database.get_excused(group, day.isoformat(), session)
    items = []
    for row in students:
        sid = str(row.get("Talaba_ID") or "").strip()
        mark = {"✅": "present", "❌": "absent"}.get(marks.get(sid, ""), "")
        items.append({
            "id": sid, "name": clean(row.get("F.I.O.")) or sid,
            "mark": "excused" if mark == "absent" and sid in excused else mark,
        })
    return {"group": group, "date": day.isoformat(), "session": session, "students": items}


async def attendance_save(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.attendance import ensure_lesson_date_ready, submit_attendance

    group = str((await group_row(ctx, ctx.body.get("group")))["Guruh_Nomi"]).strip()
    day, session = ctx.day(ctx.body.get("date")), ctx.number(ctx.body.get("session") or 0)
    if day > today_tashkent():
        raise ctx.fail("Kelajakdagi darsga yo‘qlama qilib bo‘lmaydi.")
    marks = ctx.body.get("marks")
    known = {str(s["Talaba_ID"]).strip() for s in await asyncio.to_thread(sheets().get_all_students, group, True)}
    if not isinstance(marks, dict) or not marks or set(marks) - known or set(marks.values()) - set(MARKS):
        raise ctx.fail("Talabalar ro‘yxati o‘zgargan. Sahifani yangilang.", 409)
    if known - set(marks):
        raise ctx.fail("Hamma talabani belgilang.")
    if ctx.flag("extra"):
        ready = await ensure_lesson_date_ready(ctx.bot, ctx.uid, group, day, session or None, allow_extra=True)
        if ready["status"] not in {"ok", "rolled_over", "extra_added"}:
            raise ctx.fail("Bu sana uchun dars ochib bo‘lmadi.", 409)
    excused = [sid for sid, mark in marks.items() if mark == "excused"]
    message = ctx.say("Yo‘qlama saqlandi.")

    async def saved(_text: str) -> None:
        # Before the first message goes out: the page answers now.
        await database.set_excused(group, day.isoformat(), session, excused, ctx.uid)
        ctx.answer_now({"message": message})

    async with undo.capture(group_name=group, lesson_date=day.isoformat()) as cap:
        result = await submit_attendance(
            ctx.bot, ctx.uid, ctx.name, ctx.lang, group, day, {sid: MARKS[m] for sid, m in marks.items()},
            session=session or None, on_saved=saved,
        )
    if not result.get("ok"):
        raise ApiError(plain(result.get("text")), 409, reason=str(result.get("reason") or ""))
    target = f"{group} | {day:%d.%m.%Y}"
    token = undo.register(cap, "attendance", ctx.uid, {"target": target, "target_html": html.escape(target)})
    return {"message": message, "undo": token}


# ----------------------------------------------------------------------
# 👥 Talabalar va Zaxira
# ----------------------------------------------------------------------

EDITABLE = {
    "name": "F.I.O.", "phone": "Talaba_Tel", "telegram": "Talaba_TG", "father_name": "Otasi_FIO",
    "father_phone": "Otasi_Tel", "mother_name": "Onasi_FIO", "mother_phone": "Onasi_Tel",
}


async def students(ctx: Ctx) -> dict[str, Any]:
    rows = [s for s in await asyncio.to_thread(sheets().get_all_students) if str(s.get("Talaba_ID") or "").strip()]
    reserve = [s for s in rows if is_reserve(s)]
    active = [s for s in rows if not is_reserve(s)]
    shown = reserve if ctx.query.get("tab") == "reserve" else active
    if group := ctx.query.get("group", "").strip():
        shown = [s for s in shown if home_group(s).lower() == group.lower()]
    if query := ctx.query.get("q", "").strip()[:60]:
        shown = [s for s in shown if matches(s, query)]
    debts = await debts_by_student(ctx)
    items = [{**student_brief(s, debts), "group": home_group(s)} for s in shown]
    items.sort(key=lambda i: fold(i["name"]))
    return {"active": len(active), "reserve": len(reserve), "items": items}


def _start_view(view: dict[str, Any]) -> Optional[dict[str, Any]]:
    if not view.get("found"):
        return None
    lessons_left, _amount = start_date.amount_from(view, view["start"])
    return {
        "start": view["start"].isoformat(), "amount": int(view["amount"]), "fee": int(view["fee"]),
        "lessons": lessons_left, "total": int(view["total"]), "paid": bool(view["paid"]),
        "dates": [d.isoformat() for d in view["dates"]],
    }


async def student(ctx: Ctx) -> dict[str, Any]:
    from app.debt_view import compute_debt_details_map
    from app.services import debtors_report, family_links
    from app.services.fin_texts import relation_label

    row = await student_row(ctx, ctx.path["id"])
    sid, group = str(row["Talaba_ID"]).strip(), home_group(row)
    child = (await compute_debt_details_map(sheets(), [row])).get(sid)
    stats = await asyncio.to_thread(sheets().get_student_cycle_lesson_stats, group, sid, str(row.get("F.I.O.") or ""))
    parents = [
        {"who": ctx.say(who), "name": clean(row.get(f"{key}_FIO")), "phone": clean(row.get(f"{key}_Tel")),
         "chat_id": clean(row.get(f"{key}_Chat_ID"))}
        for who, key in (("Otasi", "Otasi"), ("Onasi", "Onasi"))
    ]
    links = [
        {
            "id": int(link["id"]), "target": int(link["target_telegram_id"]),
            "name": await family_links.target_display_name(int(link["target_telegram_id"])),
            "relation": relation_label(str(link.get("relation_key") or ""), str(link.get("relation_label") or ""), ctx.lang),
        }
        for link in await database.get_family_links_for_student(sid)
    ]
    me = await ctx.bot.me()
    return {
        "id": sid, "name": clean(row.get("F.I.O.")) or sid, "group": group, "reserve": is_reserve(row),
        "fields": {key: clean(row.get(column)) for key, column in EDITABLE.items()},
        "chat_id": clean(row.get("Talaba_Chat_ID")), "parents": [p for p in parents if p["name"] or p["phone"] or p["chat_id"]],
        "links": links,
        "attendance": {
            "held": int(stats["total_held_lessons"]), "attended": int(stats["attended_lessons"]),
            "missed": int(stats["missed_lessons"]),
        },
        "debt": int((child or {}).get("total_sum") or 0),
        "debt_months": debtors_report.months_text(child, [], ctx.lang) if child and child.get("total_sum") else "",
        "advance": await database.get_advance_balance(sid),
        "payments": [
            {"when": p["confirmed_at"], "amount": int(p["amount"] or 0),
             "months": p.get("spanned_months_label") or p["target_period_label"]}
            for p in reversed(await database.list_payment_history(sid))
            if p.get("kind") not in ("waive", "waive_revert")  # closed without money
        ][:30],
        "start": None if is_reserve(row) else _start_view(await start_date.load(sheets(), row)),
        "invite": {
            "student": f"https://t.me/{me.username}?start=stu_{sid}", "parent": f"https://t.me/{me.username}?start=par_{sid}",
        },
    }


def _phone(ctx: Ctx, value: str) -> str:
    from app.handlers.students import _normalize_phone_input

    if not value:
        return ""
    phone = _normalize_phone_input(value)
    if not phone:
        raise ctx.fail("Telefon raqami noto‘g‘ri. Masalan: +998901234567")
    return phone


async def student_save(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.students import execute_student_field_update

    row = await student_row(ctx, ctx.path["id"])
    sid = str(row["Talaba_ID"]).strip()
    changes: dict[str, str] = {}
    for key, column in EDITABLE.items():
        if key not in ctx.body:
            continue
        value = ctx.text(key, 120, required="Ism" if key == "name" else "")
        if key.endswith("phone"):
            value = _phone(ctx, value)
        if key == "telegram" and value:
            value = f"@{value.lstrip('@')}"
        if value != clean(row.get(column)):
            changes[column] = value
    for column, value in changes.items():
        await execute_student_field_update(sid, column, value)
    if changes:
        await database.log_audit_event(
            actor_id=ctx.uid, action="✏️ Talaba tahrirlandi", target=f"{clean(row.get('F.I.O.')) or sid} ({sid})",
            details="; ".join(f"{c}: {clean(row.get(c)) or '—'} → {v or '—'}" for c, v in changes.items()),
            actor_name=ctx.name,
        )
    return {"message": ctx.say("Saqlandi.")}


async def student_start_preview(ctx: Ctx) -> dict[str, Any]:
    """What the cycle would cost from ``date``; nothing is changed."""
    view = await start_date.load(sheets(), await student_row(ctx, ctx.path["id"]))
    if not view["found"]:
        raise ctx.fail("Talaba hozirgi siklda topilmadi.", 409)
    wanted = ctx.query.get("date", "")
    dates = view["dates"]
    start = next((d for d in dates if d >= ctx.day(wanted)), None) if wanted else dates[0]
    if start is None:
        raise ctx.fail("Bu sana sikl tugaganidan keyin.", 409)
    left, amount = start_date.amount_from(view, start)
    return {"before": _start_view(view), "after": {"start": start.isoformat(), "amount": amount, "lessons": left}}


async def student_start_save(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.student_start import _apply

    row = await student_row(ctx, ctx.path["id"])
    wanted = ctx.body.get("date")
    text = await _apply(
        sheets(), SimpleNamespace(id=ctx.uid, full_name=ctx.name), str(row["Talaba_ID"]).strip(),
        ctx.day(wanted) if wanted else None, ctx.lang,
    )
    return {"message": plain(text)}


def _mode(ctx: Ctx) -> Optional[str]:
    mode = ctx.body.get("mode")
    return mode if mode in {"full", "new"} else None


async def group_start_info(ctx: Ctx) -> dict[str, Any]:
    """Must the Admin choose «from the cycle start» or «from today»?"""
    group = str((await group_row(ctx, ctx.query.get("group")))["Guruh_Nomi"]).strip()
    info = await group_start.load_start_info(sheets(), group)
    return {"ask": group_start.needs_start_choice(info), "held": group_start.held_count(info)}


async def _checked_start(ctx: Ctx, group: str) -> Optional[str]:
    mode = _mode(ctx)
    if mode is None and group_start.needs_start_choice(await group_start.load_start_info(sheets(), group)):
        raise ctx.fail("Qachondan hisoblanishini tanlang: oy boshidan yoki bugundan.")
    return mode


async def student_transfer(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.students import execute_student_transfer

    row = await student_row(ctx, ctx.path["id"])
    group = str((await group_row(ctx, ctx.body.get("group")))["Guruh_Nomi"]).strip()
    if group.lower() == str(row.get("Guruh") or "").strip().lower():
        raise ctx.fail("Talaba shu guruhda o‘qiydi.")
    if is_reserve(row):
        raise ctx.fail("Avval talabani Zaxiradan guruhga qaytaring.")
    mode = await _checked_start(ctx, group)
    result = await execute_student_transfer(
        ctx.bot, ctx.uid, ctx.lang, str(row["Talaba_ID"]).strip(), group, ctx.flag("keep"), mode
    )
    if not result.get("ok"):
        raise ctx.fail("Talaba ko‘chirilmadi. Qayta urinib ko‘ring.", 409)
    return {"message": plain(result["admin_notice"])}


async def student_reserve(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.students import _notify_reserve_move

    row = await student_row(ctx, ctx.path["id"])
    if is_reserve(row):
        raise ctx.fail("Talaba allaqachon Zaxirada.")
    sid, name = str(row["Talaba_ID"]).strip(), clean(row.get("F.I.O."))
    async with undo.capture(student_id=sid) as cap:
        moved = await sheets().a_move_student_to_reserve(sid)
    old_group = str(moved.get("old_group") or row.get("Guruh") or "—")
    await database.log_audit_event(
        actor_id=ctx.uid, action=database.AUDIT_STUDENT_TO_RESERVE, target=f"{name or sid} ({sid}) | {old_group}",
        details=f"Talaba: {name or sid}; Eski guruh: {old_group}", actor_name=ctx.name,
    )
    token = undo.register(cap, "reserve", ctx.uid, {"target": f"{name or sid} ({sid})", "target_html": html.escape(name or sid)})
    message = ctx.say("{name} Zaxiraga o‘tkazildi.", name=name or sid)
    ctx.answer_now({"message": message, "undo": token})
    await _notify_reserve_move(ctx.bot, moved.get("student") or row, old_group, ctx.uid)
    return {"message": message, "undo": token}


async def student_restore(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.students import _notify_restore_from_reserve, execute_restore

    row = await student_row(ctx, ctx.path["id"])
    if not is_reserve(row):
        raise ctx.fail("Talaba Zaxirada emas.")
    sid, name = str(row["Talaba_ID"]).strip(), clean(row.get("F.I.O."))
    group = str((await group_row(ctx, ctx.body.get("group")))["Guruh_Nomi"]).strip()
    restored, note = await execute_restore(sheets(), sid, group, await _checked_start(ctx, group), ctx.lang)
    await database.log_audit_event(
        actor_id=ctx.uid, action=database.AUDIT_STUDENT_RESTORED, target=f"{name or sid} ({sid}) | {group}",
        details=f"Talaba: {name or sid}; Guruh: {group}", actor_name=ctx.name,
    )
    await _notify_restore_from_reserve(ctx.bot, restored, group, ctx.uid)
    message = ctx.say("{name} «{group}» guruhiga qaytarildi.", name=name or sid, group=group)
    return {"message": f"{message}\n{plain(note)}".strip()}


async def student_add(ctx: Ctx) -> dict[str, Any]:
    from app.services.ai_extra_actions import exec_add_student

    group = str((await group_row(ctx, ctx.body.get("group")))["Guruh_Nomi"]).strip()
    name = ctx.text("name", 120, required="Ism")
    same = [
        s for s in await asyncio.to_thread(sheets().get_all_students, group)
        if fold(s.get("F.I.O.")) == fold(name)
    ]
    if same and not ctx.flag("twin"):
        raise ApiError(ctx.say("Bu guruhda shu ismli talaba bor: {name}.", name=name), 409, reason="twin")
    text = await exec_add_student(ctx.bot, ctx.uid, ctx.name, {
        "group": group, "student_name": name, "phone": _phone(ctx, ctx.text("phone", 30)),
        "parent_phone": _phone(ctx, ctx.text("parent_phone", 30)), "enroll_mode": await _checked_start(ctx, group),
        "old_debt_amount": ctx.money("old_debt", required=False, zero=True),
    }, ctx.lang)
    return {"message": plain(text)}


async def student_delete(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.students import execute_student_delete

    row = await student_row(ctx, ctx.path["id"])
    return {"message": plain(await execute_student_delete(ctx.uid, ctx.name, ctx.lang, str(row["Talaba_ID"]).strip()))}


# ----------------------------------------------------------------------
# 📚 Guruhlar
# ----------------------------------------------------------------------


async def groups(ctx: Ctx) -> dict[str, Any]:
    from app.debt_view import _group_fee_from_row, default_monthly_fee
    from app.handlers.groups_info import _format_days_from_indices
    from app.sheets import RESERVE_GROUP_NAME, get_group_daily_lessons, parse_weekdays

    rows, people, teachers, frozen = await asyncio.gather(
        asyncio.to_thread(sheets().get_all_groups), asyncio.to_thread(sheets().get_all_students, None, True),
        asyncio.to_thread(sheets().get_all_teachers), group_freeze.frozen_group_keys(),
    )
    counts: dict[str, int] = {}
    for row in people:
        key = str(row.get("Guruh") or "").strip().lower()
        counts[key] = counts.get(key, 0) + 1
    by_ref = {
        str(t.get(column) or "").strip(): t for t in teachers for column in ("Ustoz_ID", "Chat_ID")
        if str(t.get(column) or "").strip()
    }
    items = []
    for row in rows:
        name = str(row.get("Guruh_Nomi") or "").strip()
        if not name or name.lower() == RESERVE_GROUP_NAME.lower():
            continue
        teacher = by_ref.get(str(row.get("Ustoz_ID") or "").strip()) or by_ref.get(str(row.get("Ustoz_Chat_ID") or "").strip()) or {}
        days = parse_weekdays(str(row.get("Dars_Kunlari") or ""))
        uniform, per_day = parse_lesson_sessions(row.get("Dars_Vaqti"))
        start = clean(row.get("Boshlanish_Sanasi")) or await database.get_group_start_date(name) or ""
        items.append({
            "name": name, "days": days, "days_text": _format_days_from_indices(days, ctx.lang),
            "time": str(row.get("Dars_Vaqti") or "").strip(), "time_text": format_lesson_time_display(row.get("Dars_Vaqti"), ctx.lang),
            "times": per_day or {d: uniform or [] for d in days}, "same_time": not per_day,
            "teacher": clean(teacher.get("F.I.O.")), "teacher_id": str(teacher.get("Ustoz_ID") or "").strip(),
            "fee": _group_fee_from_row(row, default_monthly_fee()), "lessons": int(clean(row.get("Oylik_Dars_Soni")) or 12),
            "held": int(clean(row.get("Otilgan_Dars_Hisoblagich")) or 0), "daily": get_group_daily_lessons(row),
            "start": start, "chat_id": clean(row.get("Guruh_TG_Chat_ID")), "students": counts.get(name.lower(), 0),
            "frozen": await group_freeze.is_group_frozen(name, row, frozen),
        })
    items.sort(key=lambda g: g["name"].casefold())
    return {"items": items}


def _group_fields(ctx: Ctx, row: dict[str, Any]) -> dict[str, Any]:
    """Validated fields of the form (only those that were sent)."""
    from app.handlers.groups_info import _is_acceptable_group_name
    from app.sheets import get_group_daily_lessons, parse_weekdays

    body, new = ctx.body, {}
    if "name" in body:
        name = ctx.text("name", 60, required="Guruh nomi")
        if not _is_acceptable_group_name(name) or any(c in name for c in "[]*?/\\"):
            raise ctx.fail("Guruh nomi yaroqsiz.")
        new["name"] = name
    if "lessons" in body:
        new["lessons"] = ctx.number(body["lessons"])
        if new["lessons"] not in (8, 12):
            raise ctx.fail("Oylik darslar soni 8 yoki 12 bo‘ladi.")
    if "daily" in body:
        new["daily"] = 2 if ctx.number(body["daily"]) >= 2 else 1
    if "days" in body:
        days = body["days"]
        if not isinstance(days, list) or not days or any(d not in range(7) for d in days):
            raise ctx.fail("Dars kunlarini tanlang.")
        new["days"] = sorted(set(days))
    if {"time", "days", "daily"} & set(body):
        days = new.get("days") or parse_weekdays(str(row.get("Dars_Kunlari") or ""))
        time = group_edit.clean_time(
            ctx.text("time", 200) or str(row.get("Dars_Vaqti") or ""), days, new.get("daily") or get_group_daily_lessons(row)
        )
        if not time:
            raise ctx.fail("Dars vaqtini to‘g‘ri kiriting. Masalan: 14:00")
        new["time"] = time
    if "fee" in body:
        new["fee"] = ctx.money("fee")
    if body.get("teacher"):
        new["teacher"] = ctx.text("teacher", 40)
    if body.get("start"):
        new["start"] = ctx.day(body["start"])
    if body.get("chat_id"):
        new["chat_id"] = str(ctx.number(body["chat_id"]))
        if not new["chat_id"].startswith("-"):
            raise ctx.fail("Guruh chati raqami minus bilan boshlanadi. Masalan: -1001234567890")
    return new


START_ERRORS = {
    "all_past": "Boshlanish sanasi saqlanmadi: barcha darslar o‘tib ketgan bo‘lib qoladi.",
    "year_mismatch": "Boshlanish sanasi saqlanmadi: sana boshqa yilga to‘g‘ri keladi.",
    "no_days": "Boshlanish sanasi saqlanmadi: dars kunlari kiritilmagan.",
}


async def group_save(ctx: Ctx) -> dict[str, Any]:
    row = await group_row(ctx, ctx.body.pop("group", ""))
    new = _group_fields(ctx, row)
    if teacher := new.get("teacher"):
        if not await sheets().a_get_teacher_by_id(teacher):
            raise ctx.fail("Ustoz topilmadi.", 404)
    result = await group_edit.save(
        ctx.bot, ctx.uid, ctx.name, str(row["Guruh_Nomi"]).strip(), new, ctx.flag("announce")
    )
    if not result["ok"]:
        raise ctx.fail("Bunday nomli guruh bor." if result["reason"] == "exists" else "Guruh topilmadi.", 409)
    if not result["changes"]:
        message = ctx.say("O‘zgarish yo‘q.")
    elif result["sent"]:
        message = ctx.say("Saqlandi. Bitta umumiy xabar {n} ta manzilga yuborildi.", n=result["sent"])
    else:
        message = ctx.say("Saqlandi.")
    if result["start_error"]:
        message += "\n" + ctx.say(START_ERRORS.get(result["start_error"], "Boshlanish sanasi saqlanmadi."))
    return {"message": message, "group": result["group"], "sent": result["sent"], "changes": len(result["changes"])}


async def group_add(ctx: Ctx) -> dict[str, Any]:
    from app.config import DEFAULT_GROUP_FEE
    from app.handlers.groups_info import create_group_from_data

    ctx.body = {"lessons": 12, "daily": 1, "days": [], "time": "", "name": "", **ctx.body}
    new = _group_fields(ctx, {})
    teacher = await sheets().a_get_teacher_by_id(new["teacher"]) if new.get("teacher") else None
    data = {
        "group_name": new["name"], "lesson_count": new["lessons"], "selected_days": new["days"], "lesson_time": new["time"],
        "daily_lessons": new["daily"], "monthly_fee": new.get("fee") or DEFAULT_GROUP_FEE,
        "teacher_chat_id": str((teacher or {}).get("Chat_ID") or ""), "teacher_label": str((teacher or {}).get("F.I.O.") or ""),
    }
    if new.get("start"):
        data["start_date"] = new["start"].isoformat()
    result = await create_group_from_data(ctx.bot, ctx.uid, ctx.lang, data)
    if not result.get("ok"):
        raise ApiError(plain(result.get("text")), 409)
    return {"message": plain(result["text"]), "group": new["name"]}


async def group_freeze_set(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.groups_info import freeze_result_text

    group = str((await group_row(ctx, ctx.body.get("group")))["Guruh_Nomi"]).strip()
    freeze = ctx.flag("freeze")
    result = await group_freeze.set_group_frozen(ctx.bot, ctx.uid, ctx.name, group, freeze)
    return {"message": plain(freeze_result_text(result, freeze, ctx.lang, group))}


async def group_delete(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.groups_info import execute_group_delete

    group = str((await group_row(ctx, ctx.body.get("group")))["Guruh_Nomi"]).strip()
    if ctx.text("confirm", 80) != group:
        raise ctx.fail("Tasdiqlash uchun guruh nomini aynan yozing.")
    deleted, name = await execute_group_delete(ctx.uid, ctx.name, group)
    if not deleted:
        raise ctx.fail("Guruh topilmadi.", 404)
    return {"message": ctx.say("«{group}» o‘chirildi. Talabalari Zaxiraga o‘tdi.", group=name)}


# ----------------------------------------------------------------------
# 🎓 Kurslar
# ----------------------------------------------------------------------


async def courses(ctx: Ctx) -> dict[str, Any]:
    return {"items": await database.get_courses(active_only=False)}


def _course(ctx: Ctx) -> dict[str, Any]:
    return {
        "name": ctx.text("name", 80, required="Kurs nomi"), "description": ctx.text("description", 1000),
        "price": ctx.money("price", required=False, zero=True), "duration": ctx.text("duration", 80),
        "schedule": ctx.text("schedule", 120),
    }


async def course_add(ctx: Ctx) -> dict[str, Any]:
    await database.add_course(**_course(ctx))
    return {"message": ctx.say("Saqlandi.")}


async def course_save(ctx: Ctx) -> dict[str, Any]:
    changes = {**_course(ctx), "is_active": 1 if ctx.body.get("active", True) else 0}
    if not await database.update_course(ctx.number(ctx.path["id"]), changes):
        raise ctx.fail("Kurs topilmadi.", 404)
    return {"message": ctx.say("Saqlandi.")}


async def course_delete(ctx: Ctx) -> dict[str, Any]:
    if not await database.delete_course(ctx.number(ctx.path["id"])):
        raise ctx.fail("Kurs topilmadi.", 404)
    return {"message": ctx.say("O‘chirildi.")}


# ----------------------------------------------------------------------
# 👨‍🏫 Ustozlar
# ----------------------------------------------------------------------


async def teachers(ctx: Ctx) -> dict[str, Any]:
    rows = await asyncio.to_thread(sheets().get_all_teachers_detailed)
    return {
        "items": [
            {
                "id": str(t.get("Ustoz_ID") or "").strip(), "name": clean(t.get("F.I.O.")), "phone": clean(t.get("Telefon")),
                "username": clean(t.get("TG_Username")).lstrip("@"), "chat_id": clean(t.get("Chat_ID")),
                "groups": t["assigned_groups"],
            }
            for t in rows
        ],
    }


async def _teacher(ctx: Ctx) -> dict[str, Any]:
    row = await sheets().a_get_teacher_by_id(ctx.path["id"])
    if not row:
        raise ctx.fail("Ustoz topilmadi.", 404)
    return row


async def teacher_save(ctx: Ctx) -> dict[str, Any]:
    row = await _teacher(ctx)
    changes = {"F.I.O.": ctx.text("name", 120, required="Ism"), "Telefon": _phone(ctx, ctx.text("phone", 30))}
    await asyncio.to_thread(sheets().update_teacher, str(row["Ustoz_ID"]).strip(), changes)
    return {"message": ctx.say("Saqlandi.")}


async def teacher_assign(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.groups_info import execute_teacher_assignment

    row = await _teacher(ctx)
    group = str((await group_row(ctx, ctx.body.get("group")))["Guruh_Nomi"]).strip()
    result = await execute_teacher_assignment(ctx.bot, ctx.uid, ctx.name, ctx.lang, str(row["Ustoz_ID"]).strip(), group)
    if result["status"] == "error":
        raise ApiError(plain(result["notice"]), 409)
    return {"message": plain(result["notice"])}


async def teacher_invite(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.groups_info import create_teacher_invite_link

    group = ctx.text("group", 80)
    if group:
        group = str((await group_row(ctx, group))["Guruh_Nomi"]).strip()
    return {"link": await create_teacher_invite_link(ctx.bot, ctx.uid, group or None)}


async def teacher_delete(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.groups_info import execute_teacher_delete

    row = await _teacher(ctx)
    return {"message": plain(await execute_teacher_delete(ctx.bot, ctx.uid, ctx.name, ctx.lang, str(row["Ustoz_ID"]).strip()))}


# ----------------------------------------------------------------------
# 📚 Uyga vazifa
# ----------------------------------------------------------------------


async def homework(ctx: Ctx) -> dict[str, Any]:
    return {"items": [
        {"id": r["id"], "group": r["group_name"], "date": r["lesson_date"], "text": r["text"]}
        for r in await database.list_homework(ctx.query.get("group", "").strip())
    ]}


async def homework_add(ctx: Ctx) -> dict[str, Any]:
    from app.announcements import execute_announcement
    from app.webapp.core import failed_people

    group = str((await group_row(ctx, ctx.body.get("group")))["Guruh_Nomi"]).strip()
    day, text = ctx.day(ctx.body.get("date")), ctx.text("text", 3000, required="Vazifa matni")
    if not ctx.flag("send"):
        await database.save_homework(group, day.strftime("%d.%m.%Y"), text, ctx.uid)
        return {"message": ctx.say("Saqlandi.")}
    result = await execute_announcement(ctx.bot, ctx.uid, ctx.name, "", [group], text, mode="homework", target_date=day)
    return {
        "message": ctx.say("Saqlandi va yuborildi: {n} ta.", n=result["delivered"]),
        "failed": await failed_people(ctx, result["failed"]),
    }


async def homework_delete(ctx: Ctx) -> dict[str, Any]:
    if not await database.delete_homework(ctx.number(ctx.path["id"])):
        raise ctx.fail("Vazifa topilmadi.", 404)
    return {"message": ctx.say("O‘chirildi.")}
