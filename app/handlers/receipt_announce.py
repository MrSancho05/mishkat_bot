"""
📢 Chek haqida e'lon (Admin only): one friendly message to every active Talaba /
Ota-ona telling them a receipt can be sent straight to the bot. Sent only after
the Admin sees the preview and presses «✅ Ha, yuborish»; never automatically.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import database
from app.locales import button_texts
from app.services import idempotency
from app.services import delivery, observers, receipt_hint
from app.utils import now_tashkent

logger = logging.getLogger(__name__)
router = Router(name="receipt_announce")

MENU_TEXTS = button_texts("menu_receipt_announce")
SENT_KEY = "receipt_announce_sent_at"
_SENDING = asyncio.Lock()

_UI = {
    "latn": {
        "admin_only": "❌ Sizda ushbu buyruqdan foydalanish huquqi yo‘q.",
        "preview": "👀 <b>E’lon namunasi:</b>\n\n{message}\n\n———\n👥 Qabul qiluvchilar: <b>{count} ta</b> "
                   "(faol talaba va ota-onalar, har biriga bir marta).{last}\n\nYuborilsinmi?",
        "last": "\n⚠️ Bu e’lon avval yuborilgan: {when}.",
        "yes": "✅ Ha, yuborish",
        "no": "❌ Bekor qilish",
        "cancelled": "❌ Bekor qilindi. Hech narsa yuborilmadi.",
        "nobody": "Botga ulangan faol talaba yoki ota-ona topilmadi.",
        "busy": "E’lon hozir yuborilmoqda…",
        "sending": "⏳ Yuborilmoqda… ({count} ta)",
        "report": "✅ <b>E’lon yuborildi</b>\n\n📨 Yetkazildi: <b>{ok} ta</b>",
    },
    "cyrl": {
        "admin_only": "❌ Сизда ушбу буйруқдан фойдаланиш ҳуқуқи йўқ.",
        "preview": "👀 <b>Эълон намунаси:</b>\n\n{message}\n\n———\n👥 Қабул қилувчилар: <b>{count} та</b> "
                   "(фаол талаба ва ота-оналар, ҳар бирига бир марта).{last}\n\nЮборилсинми?",
        "last": "\n⚠️ Бу эълон аввал юборилган: {when}.",
        "yes": "✅ Ҳа, юбориш",
        "no": "❌ Бекор қилиш",
        "cancelled": "❌ Бекор қилинди. Ҳеч нарса юборилмади.",
        "nobody": "Ботга уланган фаол талаба ёки ота-она топилмади.",
        "busy": "Эълон ҳозир юборилмоқда…",
        "sending": "⏳ Юборилмоқда… ({count} та)",
        "report": "✅ <b>Эълон юборилди</b>\n\n📨 Етказилди: <b>{ok} та</b>",
    },
}

_MESSAGE = {
    "latn": (
        "📢 <b>Hurmatli talaba va ota-onalar!</b>\n\n"
        "Onlayn to‘lov qilgan bo‘lsangiz, chekni (skrinshot/rasm yoki PDF) to‘g‘ridan-to‘g‘ri shu botga "
        "yuborishingiz mumkin. Chek tekshirilgach, tasdiqlangani yoki rad etilgani haqida sizga xabar "
        "beramiz.\n\nHurmat bilan, Mishkat o‘quv muassasasi"
    ),
    "cyrl": (
        "📢 <b>Ҳурматли талаба ва ота-оналар!</b>\n\n"
        "Онлайн тўлов қилган бўлсангиз, чекни (скриншот/расм ёки ПДФ) тўғридан-тўғри шу ботга "
        "юборишингиз мумкин. Чек текширилгач, тасдиқлангани ёки рад этилгани ҳақида сизга хабар "
        "берамиз.\n\nҲурмат билан, Мишкат ўқув муассасаси"
    ),
}


def ui(key: str, lang: str, **kw: Any) -> str:
    value = _UI["cyrl" if lang == "cyrl" else "latn"][key]
    return value.format(**kw) if kw else value


def announcement(lang: str) -> str:
    return _MESSAGE["cyrl" if lang == "cyrl" else "latn"]


def _chat_id(raw: Any) -> int:
    try:
        value = int(str(raw or "").strip())
    except ValueError:
        return 0
    return value if value > 0 else 0  # groups have negative ids


async def recipients() -> list[int]:
    """Every chat of an active student: own, parents, linked relatives — once."""
    from app.sheets import get_sheets_manager

    students = await asyncio.to_thread(get_sheets_manager().get_all_students, None, True)
    found: set[int] = set()
    sids: set[str] = set()
    for student in students:
        sid = str(student.get("Talaba_ID") or "").strip()
        for column in ("Talaba_Chat_ID", "Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
            found.add(_chat_id(student.get(column)))
        if not sid:
            continue
        sids.add(sid)
        for link in await database.get_family_links_for_student(sid):
            found.add(_chat_id(link.get("target_telegram_id")))
    for user in await database.list_family_link_candidates():
        if str(user.get("linked_student_id") or "").strip() in sids:
            found.add(_chat_id(user.get("telegram_id")))
    found.discard(0)
    return sorted(found)


async def _is_admin(user_id: int) -> bool:
    from app.handlers import payments as P

    return bool(await P._is_admin(int(user_id)))


@router.message(F.chat.type == ChatType.PRIVATE, F.text.in_(MENU_TEXTS), StateFilter("*"))
async def menu_receipt_announce(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await database.get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await message.answer(ui("admin_only", lang))
        return
    await state.clear()
    people = await recipients()
    if not people:
        await message.answer(ui("nobody", lang))
        return
    when = await database.get_bot_state(SENT_KEY)
    preview = ui(
        "preview", lang, message=announcement(lang), count=len(people),
        last=ui("last", lang, when=when) if when else "",
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=ui("yes", lang), callback_data="rcpt_ann:yes"),
        InlineKeyboardButton(text=ui("no", lang), callback_data="rcpt_ann:no"),
    ]])
    await message.answer(preview, reply_markup=kb, parse_mode="HTML")


async def _deliver(bot: Any, chat_id: int) -> bool:
    lang = await database.get_user_lang(chat_id)
    for attempt in (1, 2):
        try:
            await bot.send_message(
                chat_id, announcement(lang), reply_markup=receipt_hint.keyboard(lang), parse_mode="HTML"
            )
            return True
        except TelegramRetryAfter as exc:
            if attempt == 2:
                await delivery.record(chat_id, exc)
                break
            await asyncio.sleep(exc.retry_after)
        except Exception as exc:
            logger.warning("[RECEIPT_ANNOUNCE] delivery to %s failed: %s", chat_id, exc)
            await delivery.record(chat_id, exc)
            break
    return False


async def send_all(bot: Any, actor_id: int, people: list[int]) -> tuple[int, dict[int, str]]:
    """Sends the template to ``people``: (delivered, {chat_id: reason})."""
    await database.set_bot_state(SENT_KEY, now_tashkent().strftime("%d.%m.%Y %H:%M"))
    sent = 0
    # Kuzatuvchi gets one summary copy instead of one per family.
    with delivery.collect() as failed:
        async with observers.digest_scope(bot) as digest:
            bodies = {lg: announcement(lg) for lg in ("latn", "cyrl")}
            for chat_id in people:
                if await _deliver(bot, chat_id):
                    sent += 1
                    digest.add(
                        group="Barcha", kind="receipt_announce", when="", bodies=bodies, recipient=str(chat_id)
                    )
                await asyncio.sleep(0.05)
    logger.info("[RECEIPT_ANNOUNCE] by %s: sent %s, failed %s", actor_id, sent, len(failed))
    return sent, dict(failed)


@router.callback_query(F.data.in_({"rcpt_ann:yes", "rcpt_ann:no"}))
async def cb_receipt_announce(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(ui("admin_only", lang), show_alert=True)
        return
    if callback.data == "rcpt_ann:no":
        await callback.message.edit_text(ui("cancelled", lang))
        await callback.answer()
        return
    if _SENDING.locked():
        await callback.answer(ui("busy", lang), show_alert=True)
        return
    async with _SENDING:
        await callback.answer()
        card = f"rcpt_ann:{callback.message.chat.id}:{callback.message.message_id}"
        if await idempotency.claim(card, "receipt_announce", callback.from_user.id):
            return  # this very card was confirmed before (also across a restart)
        people = await recipients()
        # Removes the buttons first: a second press cannot send again.
        await callback.message.edit_text(ui("sending", lang, count=len(people)))
        sent, failed = await send_all(callback.bot, callback.from_user.id, people)
        await callback.message.answer(ui("report", lang, ok=sent), parse_mode="HTML")
        await delivery.report_actor(callback.bot, callback.from_user.id, failed)
