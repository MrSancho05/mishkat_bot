"""✏️ Talabani tahrirlash: 📅 start date / 🔄 from the cycle start (Admin only)."""

from __future__ import annotations

import html
import logging
import re
from datetime import date
from typing import Any, Optional

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.database import AUDIT_STUDENT_START, get_user_lang, log_audit_event
from app.keyboards import pair_buttons
from app.locales import t
from app.services import start_date
from app.services.money_input import format_uzs
from app.sheets import get_sheets_manager
from app.states import StudentManageStates

logger = logging.getLogger(__name__)
router = Router(name="student_start")

_DATE_RE = re.compile(r"^\s*(\d{1,2})[.\-/](\d{1,2})(?:[.\-/](\d{2}|\d{4}))?\s*$")


async def _is_admin(user_id: int) -> bool:
    from app.handlers.attendance import _is_admin as check

    return await check(user_id)


def _back_row(sid: str, lang: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=t("btn_back", lang), callback_data=f"stu_start:back:{sid}")]


def parse_date(text: str, near: date) -> Optional[date]:
    """'20.12' / '20.12.2026'; without a year the one closest to ``near``."""
    match = _DATE_RE.match(text or "")
    if not match:
        return None
    day, month, year = int(match[1]), int(match[2]), match[3]
    try:
        if year:
            return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        options = [date(near.year + shift, month, day) for shift in (-1, 0, 1)]
    except ValueError:
        return None
    return min(options, key=lambda d: abs((d - near).days))


async def _apply(sheets: Any, user: Any, sid: str, start: Optional[date], lang: str) -> str:
    student = await sheets.a_get_student_by_id(sid)
    if not student:
        return t("start_err_no_cycle", lang)
    result = await start_date.change(sheets, student, start)
    if not result["ok"]:
        return t(f"start_err_{result['error']}", lang)
    before, after = result["before"], result["after"]
    name = str(student.get("F.I.O.") or sid)
    text = t(
        "start_done", lang,
        name=html.escape(name), group=html.escape(before["group"]),
        old_date=before["start"].strftime("%d.%m.%Y"), new_date=after["start"].strftime("%d.%m.%Y"),
        old_amount=format_uzs(before["amount"], lang), new_amount=format_uzs(after["amount"], lang),
        old_debt=format_uzs(result["debt_before"], lang), new_debt=format_uzs(result["debt_after"], lang),
    )
    if result["marked"]:
        text += "\n" + t("start_marked_dates", lang, dates=", ".join(f"{d:%d.%m}" for d in result["marked"]))
    if result["cleared"]:
        text += "\n" + t("start_cleared", lang, dates=", ".join(f"{d:%d.%m}" for d in result["cleared"]))
    await log_audit_event(
        actor_id=user.id,
        action=AUDIT_STUDENT_START,
        target=f"{name} ({sid}) | {before['group']}",
        amount=after["amount"],
        details=(
            f"Sana: {before['start']:%d.%m.%Y} -> {after['start']:%d.%m.%Y}; "
            f"Summa: {before['amount']} -> {after['amount']}"
        ),
        actor_name=user.full_name or "",
    )
    return text


@router.callback_query(F.data.startswith("stu_start:"))
async def cb_student_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return
    parts = (callback.data or "").split(":")
    action, sid = parts[1], parts[2]
    sheets = get_sheets_manager()
    await callback.answer()

    if action == "back":
        from app.handlers import students as S

        await state.update_data(student_id=sid)
        await state.set_state(StudentManageStates.editing_field)
        await callback.message.edit_text(
            S._st("choose_edit_field", lang), reply_markup=S.student_edit_fields_kb(sid, lang), parse_mode="HTML"
        )
        return

    if action == "pick":
        student = await sheets.a_get_student_by_id(sid)
        view = await start_date.load(sheets, student) if student else {"found": False}
        if not view["found"]:
            await callback.message.edit_text(
                t("start_err_no_cycle", lang),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[_back_row(sid, lang)]),
            )
            return
        buttons = []
        for number, day in enumerate(dict.fromkeys(view["dates"]), 1):
            mark = "✅ " if day == view["start"] else ""
            amount = format_uzs(start_date.amount_from(view, day)[1], lang)
            buttons.append(
                InlineKeyboardButton(
                    text=f"{mark}{number}) {day:%d.%m} · {amount}",
                    callback_data=f"stu_start:set:{sid}:{day.isoformat()}",
                )
            )
        await state.update_data(student_id=sid)
        await state.set_state(StudentManageStates.entering_start_date)
        await callback.message.edit_text(
            t(
                "start_pick", lang,
                name=html.escape(str(student.get("F.I.O.") or sid)), group=html.escape(view["group"]),
                start=view["start"].strftime("%d.%m.%Y"), amount=format_uzs(view["amount"], lang),
            ),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[*pair_buttons(buttons, 1), _back_row(sid, lang)]
            ),
            parse_mode="HTML",
        )
        return

    start = date.fromisoformat(parts[3]) if action == "set" and len(parts) > 3 else None
    try:
        text = await _apply(sheets, callback.from_user, sid, start, lang)
    except Exception:
        logger.exception("Start date change failed for %s", sid)
        text = t("error_friendly", lang)
    await state.set_state(StudentManageStates.editing_field)
    await callback.message.edit_text(
        text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[_back_row(sid, lang)]), parse_mode="HTML"
    )


@router.message(StateFilter(StudentManageStates.entering_start_date), F.text)
async def msg_student_start(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await state.clear()
        return
    from app.utils import today_tashkent

    sid = str((await state.get_data()).get("student_id") or "")
    day = parse_date(message.text or "", today_tashkent())
    if day is None:
        await message.answer(t("start_err_date", lang))
        return
    try:
        text = await _apply(get_sheets_manager(), message.from_user, sid, day, lang)
    except Exception:
        logger.exception("Start date change failed for %s", sid)
        text = t("error_friendly", lang)
    await state.set_state(StudentManageStates.editing_field)
    await message.answer(
        text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[_back_row(sid, lang)]), parse_mode="HTML"
    )
