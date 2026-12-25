"""
👁 Kuzatuvchi (observer) screens.

Observer side:  «📊 Kuzatuv holati» (status). «🌐 Til» reuses the common
language handler of start.py.
Admin side:     «➕ Boshqa» → «👁 Kuzatuvchilar» panel: one-time invite link,
assign an existing bot user by Telegram ID, remove an observer.
"""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import database
from app.database import get_user_lang, is_observer
from app.keyboards import admin_more_menu_kb, observer_menu_kb
from app.locales import button_texts, t
from app.services import observers as observer_service
from app.states import ObserverManageStates

logger = logging.getLogger(__name__)
router = Router(name="observers")

OBSERVER_STATUS_TEXTS = button_texts("menu_observer_status")
ADMIN_OBSERVERS_TEXTS = button_texts("btn_admin_observers")
_CANCEL_TEXTS = button_texts("btn_cancel", "btn_back") | {"/cancel"}


def _back_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t("btn_back", lang), callback_data="obs_adm:open")]]
    )


# ----------------------------------------------------------------------
# Observer: 📊 Kuzatuv holati
# ----------------------------------------------------------------------


@router.message(F.chat.type == ChatType.PRIVATE, F.text.in_(OBSERVER_STATUS_TEXTS))
async def cmd_observer_status(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    # Admins previewing the Kuzatuvchi menu may open the status screen too.
    if not await is_observer(user_id) and not await _is_admin(user_id):
        await message.answer(t("observer_not_found", lang), parse_mode="HTML")
        return
    await state.clear()
    await message.answer(
        await observer_service.status_text(user_id, lang),
        reply_markup=observer_menu_kb(lang),
        parse_mode="HTML",
    )


# ----------------------------------------------------------------------
# Admin: 👁 Kuzatuvchilar panel
# ----------------------------------------------------------------------


async def _is_admin(user_id: int) -> bool:
    return await observer_service.is_admin_account(user_id)


@router.message(F.chat.type == ChatType.PRIVATE, F.text.in_(ADMIN_OBSERVERS_TEXTS))
async def cmd_observers_panel(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await message.answer(t("observer_no_permission", lang), parse_mode="HTML")
        return
    await state.clear()
    text, kb = await observer_service.panel(lang)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "obs_adm:open")
async def cb_observers_open(callback: CallbackQuery, state: FSMContext) -> None:
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(t("observer_no_permission", lang), show_alert=True)
        return
    await state.clear()
    text, kb = await observer_service.panel(lang)
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "obs_adm:invite")
async def cb_observers_invite(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(t("observer_no_permission", lang), show_alert=True)
        return
    link = await observer_service.create_invite_link(callback.bot, user_id)
    text = t("observer_invite_link", lang, link=html.escape(link))
    if callback.message:
        try:
            await callback.message.edit_text(
                text, reply_markup=_back_kb(lang), parse_mode="HTML", disable_web_page_preview=True
            )
        except Exception:
            await callback.message.answer(
                text, reply_markup=_back_kb(lang), parse_mode="HTML", disable_web_page_preview=True
            )
    await callback.answer()


@router.callback_query(F.data == "obs_adm:assign")
async def cb_observers_assign(callback: CallbackQuery, state: FSMContext) -> None:
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(t("observer_no_permission", lang), show_alert=True)
        return
    await state.set_state(ObserverManageStates.entering_telegram_id)
    if callback.message:
        await callback.message.answer(
            t("observer_assign_prompt", lang), reply_markup=_back_kb(lang), parse_mode="HTML"
        )
    await callback.answer()


@router.message(StateFilter(ObserverManageStates.entering_telegram_id), F.text)
async def msg_observer_assign_id(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    raw = (message.text or "").strip()
    if raw in _CANCEL_TEXTS:
        await state.clear()
        await message.answer(t("fsm_cancelled", lang), reply_markup=admin_more_menu_kb(lang, blocked=await database.count_unreachable_users()))
        return
    if not await _is_admin(user_id):
        await state.clear()
        await message.answer(t("observer_no_permission", lang), parse_mode="HTML")
        return
    digits = raw.replace(" ", "")
    if not digits.isdigit():
        await message.answer(t("observer_assign_bad_id", lang), parse_mode="HTML")
        return
    await state.clear()
    ok, key, name = await observer_service.assign_observer(message.bot, user_id, int(digits))
    reply = t(key, lang, name=html.escape(name), tg_id=int(digits)) if ok else t(key, lang)
    text, kb = await observer_service.panel(lang)
    await message.answer(f"{reply}\n\n{text}", reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("obs_adm:del:"))
async def cb_observers_delete(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(t("observer_no_permission", lang), show_alert=True)
        return
    try:
        target_id = int(str(callback.data).rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer()
        return
    ok, key, name = await observer_service.remove_observer(callback.bot, user_id, target_id)
    reply = t(key, lang, name=html.escape(name))
    text, kb = await observer_service.panel(lang)
    if callback.message:
        try:
            await callback.message.edit_text(f"{reply}\n\n{text}", reply_markup=kb, parse_mode="HTML")
        except Exception:
            await callback.message.answer(f"{reply}\n\n{text}", reply_markup=kb, parse_mode="HTML")
    await callback.answer()
