"""🔄 Google Sheets sync: admin alert, /sync status and its three buttons."""

import asyncio
import html
import logging
from datetime import datetime, timezone
from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import database
from app.services import delivery
from app.services.uz_script import latin_to_cyrillic
from app.sheets import get_sheets_manager
from app.utils import to_tashkent

logger = logging.getLogger(__name__)
router = Router(name="sync_admin")

T = {
    "synced": "✅ <b>Google Sheets sinxronlandi</b>",
    "pending": "⏳ <b>Navbatda: {pending} ta yozuv</b>\nBot o‘zi yuboradi, hech narsa qilish shart emas.",
    "failed": (
        "⚠️ <b>Google Sheets'ga yozilmadi: {failed} ta</b>\n"
        "Ma'lumot botda saqlangan, hech narsa yo‘qolmadi."
    ),
    "moved": "Sabab: jadvaldagi qatorlar qo‘lda o‘zgartirilgan.",
    "network": "Sabab: Google javob bermadi.",
    "last": "Oxirgi yangilanish: {when}",
    "retry": "🔁 Qayta yuborish",
    "force": "📤 Botdagini Sheets'ga yozish",
    "pull": "📥 Sheets'dan yangilash",
    "force_q": (
        "Google Sheets'dagi shu varaq <b>botdagi ma'lumot bilan almashtiriladi</b>. "
        "Qo‘lda kiritilgan farqlar o‘chadi. Davom etamizmi?"
    ),
    "yes": "✅ Ha, almashtirish",
    "no": "❌ Yo‘q",
    "working": "⏳ Bajarilmoqda...",
    "unreachable": "⚠️ Google Sheets hozir javob bermadi. Bot ishlashda davom etadi, keyinroq urinib ko‘ring.",
    "pulled": "✅ Yangilandi: {updated} ta varaq",
    "kept": "Yuborilmagan yozuvi bor varaqlar o‘zgartirilmadi: {kept_local} ta",
    "admin_only": "Bu bo‘lim faqat Admin uchun.",
    "off": "Sinxronizatsiya o‘chirilgan (SHEETS_MIRROR=0).",
}


def tx(key: str, lang: str, **kw: Any) -> str:
    text = T[key]
    if lang == "cyrl":
        text = "Google Sheets".join(latin_to_cyrillic(p) for p in text.split("Google Sheets")) if "{" not in text \
            and "<" not in text else _cyr(text)
    return text.format(**kw)


def _cyr(text: str) -> str:
    import re

    parts = re.split(r"(\{\w+\}|</?b>|Google Sheets)", text)
    return "".join(p if i % 2 else latin_to_cyrillic(p) for i, p in enumerate(parts))


def when_text(iso: str) -> str:
    try:
        dt = to_tashkent(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc))
        return dt.strftime("%d.%m.%Y %H:%M") if dt else "—"
    except ValueError:
        return "—"


def status_text(status: dict[str, Any], lang: str) -> str:
    lines = [tx(status["state"], lang, pending=status["pending"], failed=status["failed"])]
    if status["state"] == "failed":
        lines.append(tx("moved" if "Conflict" in status["last_error"] else "network", lang))
    lines.append(tx("last", lang, when=when_text(max(status["last_push"], status["last_pull"]))))
    return "\n".join(lines)


def status_kb(status: dict[str, Any], lang: str) -> InlineKeyboardMarkup:
    rows = []
    if status["state"] != "synced":
        rows.append([InlineKeyboardButton(text=tx("retry", lang), callback_data="sync:retry")])
    if status["state"] == "failed":
        rows.append([InlineKeyboardButton(text=tx("force", lang), callback_data="sync:force")])
    rows.append([InlineKeyboardButton(text=tx("pull", lang), callback_data="sync:pull")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def alert_admins(bot: Any, status: dict[str, Any]) -> None:
    for admin_id in await delivery.admin_ids():
        lang = await database.get_user_lang(admin_id)
        try:
            await bot.send_message(
                admin_id, status_text(status, lang), reply_markup=status_kb(status, lang), parse_mode="HTML"
            )
        except Exception:
            logger.warning("Sync alert to %s failed", admin_id, exc_info=True)


async def is_admin(user_id: int) -> bool:
    return user_id in await delivery.admin_ids()


@router.message(Command("sync"), F.chat.type == "private")
async def cmd_sync(message: Message) -> None:
    lang = await database.get_user_lang(message.from_user.id)
    if not await is_admin(message.from_user.id):
        await message.answer(tx("admin_only", lang))
        return
    sync = get_sheets_manager().sync
    if sync is None:
        await message.answer(tx("off", lang))
        return
    status = sync.status()
    await message.answer(status_text(status, lang), reply_markup=status_kb(status, lang), parse_mode="HTML")


@router.callback_query(F.data.startswith("sync:"))
async def cb_sync(callback: CallbackQuery) -> None:
    lang = await database.get_user_lang(callback.from_user.id)
    if not await is_admin(callback.from_user.id):
        await callback.answer(tx("admin_only", lang), show_alert=True)
        return
    await callback.answer()
    sync = get_sheets_manager().sync
    if sync is None or callback.message is None:
        return
    action = callback.data.split(":", 1)[1]
    if action == "force":
        await callback.message.edit_text(
            tx("force_q", lang), parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=tx("yes", lang), callback_data="sync:force_yes"),
                InlineKeyboardButton(text=tx("no", lang), callback_data="sync:show"),
            ]]),
        )
        return
    extra = ""
    try:
        if action != "show":
            await callback.message.edit_text(tx("working", lang))
        if action == "retry":
            await asyncio.to_thread(sync.retry_failed)
        elif action == "force_yes":
            await asyncio.to_thread(sync.overwrite_remote)
        elif action == "pull":
            result = await asyncio.to_thread(sync.pull, True)
            extra = tx("pulled", lang, **result)
            if result["kept_local"]:
                extra += "\n" + tx("kept", lang, **result)
            extra += "\n\n"
    except TelegramBadRequest:
        logger.debug("sync card not edited", exc_info=True)
    except Exception as exc:
        logger.warning("Manual sync %s failed: %s", action, html.escape(str(exc)))
        extra = tx("unreachable", lang) + "\n\n"
    status = sync.status()
    await callback.message.edit_text(
        extra + status_text(status, lang), reply_markup=status_kb(status, lang), parse_mode="HTML"
    )
