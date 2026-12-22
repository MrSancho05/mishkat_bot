"""
👥 Foydalanuvchilar holati (Admin only): connected / inactive / not connected
students, parents and teachers with one-tap-copy phone numbers.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.database import get_user_lang
from app.locales import button_texts, t
from app.services import user_status as U

logger = logging.getLogger(__name__)
router = Router(name="users_status")

USERS_STATUS_TEXTS = button_texts("menu_admin_users_status")


async def _is_admin(user_id: int) -> bool:
    from app.handlers.attendance import _is_admin as attendance_is_admin

    return await attendance_is_admin(user_id)


@router.message(F.chat.type == ChatType.PRIVATE, F.text.in_(USERS_STATUS_TEXTS))
async def cmd_users_status(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await message.answer(U.tx("denied", lang))
        return
    await state.clear()
    try:
        people = await U.load_people()
    except Exception:
        logger.exception("[USERS_STATUS] load failed")
        await message.answer(t("error_generic", lang))
        return
    await message.answer(U.summary_text(people, lang), reply_markup=U.tabs_kb(lang), parse_mode="HTML")


@router.callback_query(F.data.startswith("ustat:"))
async def cb_users_status(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(U.tx("denied", lang), show_alert=True)
        return
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else "home"
    if action == "noop":
        await callback.answer()
        return
    try:
        people = await U.load_people()
    except Exception:
        logger.exception("[USERS_STATUS] load failed")
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    if action not in U.FILTERS:
        text, kb = U.summary_text(people, lang), U.tabs_kb(lang)
    else:
        try:
            page = int(parts[2]) if len(parts) > 2 else 0
        except ValueError:
            page = 0
        text, page, pages = U.page_text(people, action, page, lang)
        kb = U.tabs_kb(lang, action, page, pages)
    await callback.answer()
    try:
        await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception as exc:
        if "not modified" in str(exc).lower():
            return
        # Too old to edit: send a fresh one.
        logger.debug("[USERS_STATUS] edit failed", exc_info=True)
        await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")
