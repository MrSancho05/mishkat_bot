"""↩️ Bekor qilish button (30 seconds) of quick manual actions."""

import logging
from typing import Any, Optional

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from app import database
from app.services import undo

logger = logging.getLogger(__name__)
router = Router(name="undo")

T = {
    "latn": {
        "btn": "↩️ Bekor qilish",
        "expired": "Bekor qilish vaqti o‘tdi ({sec} soniya).",
        "changed": "Bekor qilib bo‘lmadi: bu ma'lumot keyin yana o‘zgartirilgan.",
        "attendance": "↩️ <b>Yo‘qlama bekor qilindi.</b>\n{target}\nOta-onalarga ketgan xabar qaytmaydi. Yo‘qlamani qayta kiriting.",
        "payment": "↩️ <b>To‘lov bekor qilindi.</b>\n{target}",
        "reserve": "↩️ <b>Bekor qilindi.</b>\n{target}\nTalaba avvalgi holatiga qaytdi.",
        "start": "↩️ <b>Bekor qilindi.</b>\n{target}",
    },
    "cyrl": {
        "btn": "↩️ Бекор қилиш",
        "expired": "Бекор қилиш вақти ўтди ({sec} сония).",
        "changed": "Бекор қилиб бўлмади: бу маълумот кейин яна ўзгартирилган.",
        "attendance": "↩️ <b>Йўқлама бекор қилинди.</b>\n{target}\nОта-оналарга кетган хабар қайтмайди. Йўқламани қайта киритинг.",
        "payment": "↩️ <b>Тўлов бекор қилинди.</b>\n{target}",
        "reserve": "↩️ <b>Бекор қилинди.</b>\n{target}\nТалаба аввалги ҳолатига қайтди.",
        "start": "↩️ <b>Бекор қилинди.</b>\n{target}",
    },
}


def tx(key: str, lang: str, **kw: Any) -> str:
    return (T.get(lang) or T["latn"])[key].format(**kw)


def with_undo(kb: Optional[InlineKeyboardMarkup], token: Optional[str], lang: str) -> Optional[InlineKeyboardMarkup]:
    if not token:
        return kb
    row = [InlineKeyboardButton(text=tx("btn", lang), callback_data=f"undo:{token}")]
    return InlineKeyboardMarkup(inline_keyboard=[row, *(kb.inline_keyboard if kb else [])])


@router.callback_query(F.data.startswith("undo:"))
async def cb_undo(callback: CallbackQuery, state: Optional[FSMContext] = None) -> None:
    lang = await database.get_user_lang(callback.from_user.id)
    result = await undo.run(callback.data.split(":", 1)[1], callback.from_user.id)
    if not result["ok"]:
        await callback.answer(tx(result["reason"], lang, sec=undo.WINDOW), show_alert=True)
        if callback.message and callback.message.reply_markup:
            rows = [
                r for r in callback.message.reply_markup.inline_keyboard
                if not any((b.callback_data or "").startswith("undo:") for b in r)
            ]
            try:
                await callback.message.edit_reply_markup(
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
                )
            except Exception:
                logger.debug("undo button not removed", exc_info=True)
        return
    await callback.answer()
    info = result["info"]
    if callback.message:
        await callback.message.edit_text(
            tx(result["kind"], lang, target=info.get("target_html") or ""), parse_mode="HTML"
        )
    if result["kind"] == "payment" and state is not None:
        await state.clear()  # its list of months is out of date now
    if result["kind"] == "payment" and info.get("notice"):
        # The family already got "to'lov tasdiqlandi": ask whether to tell them.
        from app.handlers.payments import send_revert_notify_prompt

        await send_revert_notify_prompt(callback.bot, callback.from_user.id, info["notice"])
