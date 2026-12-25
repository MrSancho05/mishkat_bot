"""🚫 Bloklaganlar (Admin only): everyone the bot can no longer write to."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app import database
from app.keyboards import BLOCKED_BUTTON_RE
from app.services import delivery

router = Router(name="blocked_users")

_DENIED = {
    "latn": "❌ Sizda ushbu buyruqdan foydalanish huquqi yo‘q.",
    "cyrl": "❌ Сизда ушбу буйруқдан фойдаланиш ҳуқуқи йўқ.",
}


@router.message(F.chat.type == ChatType.PRIVATE, F.text.regexp(BLOCKED_BUTTON_RE), StateFilter("*"))
async def menu_blocked_users(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    from app.handlers import payments as P

    lang = await database.get_user_lang(message.from_user.id)
    if not await P._is_admin(message.from_user.id):
        await message.answer(_DENIED["cyrl" if lang == "cyrl" else "latn"])
        return
    await state.clear()
    users = await database.list_unreachable_users()
    if not users:
        await message.answer(delivery.tx("none", lang))
        return
    header = delivery.tx("list_title", lang, count=len(users))
    for text in delivery.render(header, users, lang):
        await message.answer(text, parse_mode="HTML", disable_web_page_preview=True)
