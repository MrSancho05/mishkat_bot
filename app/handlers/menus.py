"""
Simplified role menus (Admin / Ustoz) and their small report screens.

Admin: the main reply keyboard shows the essential buttons, and "➕ Boshqa" /
"💳 To‘lovlar & Qarzdorlar" open reply sub-menus whose buttons are the original
menu buttons (handled by their own routers exactly as before).
Ustoz: exactly 4 buttons (Yo‘qlama, Dars mavzusi, Uyga vazifa, To‘lovni
tasdiqlash) — there is no teacher "➕ Boshqa". "🏠 Asosiy menyu" returns home.
"""

import asyncio
import html
import logging
from datetime import date
from typing import Any, Optional

import aiosqlite
from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.config import DB_PATH
from app.database import count_unreachable_users
from app.database import (
    AUDIT_PAYMENT_CONFIRMED,
    AUDIT_PAYMENT_PARTIAL,
    AUDIT_PAYMENT_REVERTED,
    get_user,
    get_user_lang,
)
from app.debt_view import format_uzs
from app.keyboards import (
    admin_money_menu_kb,
    admin_more_menu_kb,
    get_main_menu_kb,
    teacher_menu_kb,
    year_rollover_kb,
)
from app.locales import MONTHS_UZ, button_texts, t
from app.sheets import RESERVE_GROUP_NAME, get_sheets_manager, parse_weekdays
from app.utils import today_tashkent

logger = logging.getLogger(__name__)

router = Router(name="menus")
router.message.filter(F.chat.type == ChatType.PRIVATE)

MORE_TEXTS = button_texts("menu_more")
HOME_TEXTS = button_texts("btn_home")
MONEY_TEXTS = button_texts("menu_admin_money")
REPORT_TEXTS = button_texts("menu_admin_reports")
SALARY_TEXTS = button_texts("menu_teacher_salary")
ROLLOVER_TEXTS = button_texts("menu_year_rollover")


async def _active_role(user_id: int) -> str:
    db_user = await get_user(user_id)
    return str((db_user or {}).get("active_role") or (db_user or {}).get("role") or "")


async def _is_admin(user_id: int) -> bool:
    from app.handlers.attendance import _is_admin as attendance_is_admin

    return await attendance_is_admin(user_id)


def _parse_int(raw: Any) -> int:
    try:
        return int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return 0


# ----------------------------------------------------------------------
# Report builders (pure data -> text; unit-tested)
# ----------------------------------------------------------------------


def lesson_groups_for_day(groups: list[dict[str, Any]], day: date) -> list[dict[str, Any]]:
    """Groups (Zaxira excluded) whose Dars_Kunlari include `day` and already started."""
    result: list[dict[str, Any]] = []
    for grp in groups:
        name = str(grp.get("Guruh_Nomi") or "").strip()
        if not name or name.lower() == RESERVE_GROUP_NAME.lower():
            continue
        if day.weekday() not in parse_weekdays(str(grp.get("Dars_Kunlari") or "")):
            continue
        start_raw = str(grp.get("Boshlanish_Sanasi") or "").strip().lstrip("'")
        try:
            d, m, y = (int(p) for p in start_raw.split("."))
            if date(y, m, d) > day:
                continue
        except ValueError:
            pass
        result.append(grp)
    return result


def summarize_cash(rows: list[tuple[str, str, Optional[int]]], day: date) -> dict[str, int]:
    """
    rows = [(created_at 'DD.MM.YYYY HH:MM:SS', action, amount)] from audit_logs.
    Net sums (confirmed - reverted) for `day` and for its month.
    """
    day_prefix = day.strftime("%d.%m.%Y")
    month_suffix = day.strftime(".%m.%Y")
    out = {"today_count": 0, "today_amount": 0, "month_count": 0, "month_amount": 0}
    for created_at, action, amount in rows:
        stamp = str(created_at or "")
        date_part = stamp.split(" ", 1)[0]
        if not date_part.endswith(month_suffix):
            continue
        if action in (AUDIT_PAYMENT_CONFIRMED, AUDIT_PAYMENT_PARTIAL):
            sign = 1
        elif action == AUDIT_PAYMENT_REVERTED:
            sign = -1
        else:
            sign = 0
        if not sign:
            continue
        value = int(amount or 0) * sign
        out["month_count"] += sign
        out["month_amount"] += value
        if date_part == day_prefix:
            out["today_count"] += sign
            out["today_amount"] += value
    for key in out:
        out[key] = max(out[key], 0)
    return out


def build_today_report(
    lang: str,
    day: date,
    groups: list[dict[str, Any]],
    marked_today: dict[str, bool],
    students: list[dict[str, Any]],
    cash: dict[str, int],
) -> str:
    today_groups = lesson_groups_for_day(groups, day)
    real_groups = [
        g for g in groups
        if str(g.get("Guruh_Nomi") or "").strip()
        and str(g.get("Guruh_Nomi")).strip().lower() != RESERVE_GROUP_NAME.lower()
    ]
    done = [g for g in today_groups if marked_today.get(str(g["Guruh_Nomi"]).strip())]
    pending = [g for g in today_groups if not marked_today.get(str(g["Guruh_Nomi"]).strip())]
    active = sum(1 for s in students if str(s.get("Status") or "").strip() == "O'qiyapti")
    reserve = sum(1 for s in students if str(s.get("Status") or "").strip().lower() == "o'qimayapti")
    month_name = MONTHS_UZ.get(lang if lang in MONTHS_UZ else "latn", {}).get(day.month, str(day.month))
    lines = [
        t("report_today_title", lang, date=day.strftime("%d.%m.%Y")),
        "",
        t("report_groups_line", lang, total=len(real_groups), today=len(today_groups)),
        t("report_att_line", lang, done=len(done), pending=len(pending)),
    ]
    if pending:
        lines.append(
            t(
                "report_pending_groups",
                lang,
                groups=", ".join(html.escape(str(g["Guruh_Nomi"])) for g in pending),
            )
        )
    lines += [
        t("report_students_line", lang, active=active, reserve=reserve),
        "",
        t(
            "report_cash_today",
            lang,
            count=cash.get("today_count", 0),
            amount=format_uzs(cash.get("today_amount", 0)),
        ),
        t(
            "report_cash_month",
            lang,
            month=html.escape(str(month_name)),
            count=cash.get("month_count", 0),
            amount=format_uzs(cash.get("month_amount", 0)),
        ),
    ]
    return "\n".join(lines)


def build_teacher_lessons(
    lang: str,
    groups: list[dict[str, Any]],
    progress: Optional[dict[str, dict[str, Any]]] = None,
) -> str:
    """
    "Oylik / Darslarim": per group "Joriy siklda: X/N dars o'tildi".
    `progress` (group name -> {"done", "total", "found"}) comes from the
    group's active cycle tab in Google Sheets; without it the Guruhlar
    counters are used as a fallback.
    """
    lines = [t("teacher_lessons_title", lang), ""]
    real = [
        g for g in groups
        if str(g.get("Guruh_Nomi") or "").strip()
        and str(g.get("Guruh_Nomi")).strip().lower() != RESERVE_GROUP_NAME.lower()
    ]
    if not real:
        lines.append(t("teacher_lessons_empty", lang))
        return "\n".join(lines)
    progress = progress or {}
    total_done = 0
    for g in real:
        name = str(g["Guruh_Nomi"]).strip()
        info = progress.get(name) or {}
        if info.get("found"):
            done = max(0, int(info.get("done") or 0))
            total = max(0, int(info.get("total") or 0)) or _parse_int(g.get("Oylik_Dars_Soni")) or 12
        else:
            done = _parse_int(g.get("Otilgan_Dars_Hisoblagich"))
            total = _parse_int(g.get("Oylik_Dars_Soni")) or 12
        done = min(done, total)
        total_done += done
        lines.append(
            t(
                "teacher_lessons_row",
                lang,
                group=html.escape(name),
                done=done,
                total=total,
            )
        )
    lines += ["", t("teacher_lessons_total", lang, done=total_done), t("teacher_lessons_note", lang)]
    return "\n".join(lines)


def _teacher_progress_sync(groups: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    sheets = get_sheets_manager()
    out: dict[str, dict[str, Any]] = {}
    for g in groups:
        name = str(g.get("Guruh_Nomi") or "").strip()
        if not name or name.lower() == RESERVE_GROUP_NAME.lower():
            continue
        try:
            out[name] = sheets.get_active_cycle_progress(name)
        except Exception:
            logger.exception("Cycle progress failed for %s", name)
    return out


# ----------------------------------------------------------------------
# Data loading
# ----------------------------------------------------------------------


async def _load_cash_rows(day: date) -> list[tuple[str, str, Optional[int]]]:
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT created_at, action, amount FROM audit_logs "
                "WHERE action IN (?, ?, ?) AND created_at LIKE ?;",
                (
                    AUDIT_PAYMENT_CONFIRMED,
                    AUDIT_PAYMENT_PARTIAL,
                    AUDIT_PAYMENT_REVERTED,
                    f"%{day.strftime('.%m.%Y')}%",
                ),
            ) as cur:
                return [(str(r[0]), str(r[1]), r[2]) for r in await cur.fetchall()]
    except Exception:
        logger.exception("Could not read payments from audit_logs")
        return []


def _marked_today_sync(groups: list[dict[str, Any]], day: date) -> dict[str, bool]:
    sheets = get_sheets_manager()
    result: dict[str, bool] = {}
    for g in lesson_groups_for_day(groups, day):
        name = str(g["Guruh_Nomi"]).strip()
        try:
            cat = sheets.get_group_lesson_dates_categorized(name, today_str=day.strftime("%d.%m.%Y"), lang="latn")
            lessons = [e for e in cat.get("today_lessons") or [] if not e.get("is_cancelled")]
            result[name] = bool(lessons) and all(e.get("is_marked") for e in lessons)
        except Exception:
            logger.exception("Today status failed for %s", name)
            result[name] = False
    return result


# ----------------------------------------------------------------------
# Handlers
# ----------------------------------------------------------------------


@router.message(F.text.in_(MORE_TEXTS))
async def cmd_more_menu(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    await state.clear()
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    role = await _active_role(user_id)
    if await _is_admin(user_id):
        markup = admin_more_menu_kb(lang, blocked=await count_unreachable_users())
    elif role == "teacher":
        # Ustoz: no ➕ Boshqa at all — only the 4 core buttons exist.
        await message.answer(
            t("teacher_scope_blocked", lang),
            reply_markup=teacher_menu_kb(lang),
            parse_mode="HTML",
        )
        return
    else:
        return
    await message.answer(t("more_menu_title", lang), reply_markup=markup, parse_mode="HTML")


@router.message(F.text.in_(HOME_TEXTS))
@router.message(Command("menu"), F.chat.type == ChatType.PRIVATE)
async def cmd_home_menu(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    await state.clear()
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    role = await _active_role(user_id)
    if role not in {"admin", "teacher", "student", "parent"}:
        role = "admin" if await _is_admin(user_id) else "guest"
    dual = False
    if role in {"student", "parent"}:
        from app.database import has_dual_student_parent_role

        dual = await has_dual_student_parent_role(user_id)
    await message.answer(
        t("home_menu_title", lang), reply_markup=get_main_menu_kb(role, lang, has_dual_role=dual)
    )


@router.message(F.text.in_(MONEY_TEXTS))
async def cmd_money_menu(message: Message, state: FSMContext) -> None:
    if not message.from_user or not await _is_admin(message.from_user.id):
        return
    await state.clear()
    lang = await get_user_lang(message.from_user.id)
    await message.answer(t("money_menu_title", lang), reply_markup=admin_money_menu_kb(lang), parse_mode="HTML")


def rollover_target_year(day: date) -> int:
    """Manual trigger: in December prepare next year, otherwise the current year."""
    return day.year + 1 if day.month == 12 else day.year


@router.message(F.text.in_(ROLLOVER_TEXTS))
async def cmd_year_rollover(message: Message, state: FSMContext) -> None:
    if not message.from_user or not await _is_admin(message.from_user.id):
        return
    await state.clear()
    lang = await get_user_lang(message.from_user.id)
    new_year = rollover_target_year(today_tashkent())
    await message.answer(
        t("year_rollover_confirm", lang, old=new_year - 1, new=new_year),
        reply_markup=year_rollover_kb(lang, "confirm", new_year),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("yr_roll:"))
async def cb_year_rollover(callback: CallbackQuery) -> None:
    if not callback.from_user or not await _is_admin(callback.from_user.id):
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action == "ask":
        await callback.answer()
        new_year = rollover_target_year(today_tashkent())
        if callback.message:
            await callback.message.answer(
                t("year_rollover_confirm", lang, old=new_year - 1, new=new_year),
                reply_markup=year_rollover_kb(lang, "confirm", new_year),
                parse_mode="HTML",
            )
        return
    if action == "no":
        await callback.answer()
        if callback.message:
            try:
                await callback.message.edit_text(t("year_rollover_cancelled", lang))
            except Exception:
                await callback.message.answer(t("year_rollover_cancelled", lang))
        return
    if action == "go" and len(parts) > 2 and parts[2].isdigit():
        await callback.answer("⏳")
        new_year = int(parts[2])
        if callback.message:
            try:
                await callback.message.edit_text(t("year_rollover_running", lang))
            except Exception:
                logger.debug("rollover running notice edit failed", exc_info=True)
        from app.scheduler import format_rollover_report, run_year_rollover

        try:
            result = await run_year_rollover(None, new_year, notify=False)
            text = format_rollover_report(result)
        except Exception:
            logger.exception("Manual year rollover failed")
            text = t("error_friendly", lang)
        if callback.message:
            await callback.message.answer(text, parse_mode="HTML")
        return
    await callback.answer()


@router.message(F.text.in_(REPORT_TEXTS))
async def cmd_today_report(message: Message) -> None:
    if not message.from_user or not await _is_admin(message.from_user.id):
        return
    lang = await get_user_lang(message.from_user.id)
    wait = await message.answer(t("report_loading", lang))
    day = today_tashkent()
    sheets = get_sheets_manager()
    try:
        groups = await asyncio.to_thread(sheets.get_all_groups)
        students = await asyncio.to_thread(sheets.get_all_students)
        marked = await asyncio.to_thread(_marked_today_sync, groups, day)
        cash = summarize_cash(await _load_cash_rows(day), day)
        text = build_today_report(lang, day, groups, marked, students, cash)
    except Exception:
        logger.exception("Today report failed")
        text = t("error_friendly", lang)
    await wait.edit_text(text, parse_mode="HTML")


@router.message(F.text.in_(SALARY_TEXTS))
async def cmd_teacher_lessons(message: Message) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    from app.handlers.attendance import _get_authorized_groups

    try:
        authorized, groups = await _get_authorized_groups(user_id)
        groups = groups if authorized else []
        progress = await asyncio.to_thread(_teacher_progress_sync, groups)
        text = build_teacher_lessons(lang, groups, progress)
    except Exception:
        logger.exception("Teacher lessons screen failed for %s", user_id)
        text = t("error_friendly", lang)
    await message.answer(text, parse_mode="HTML")
