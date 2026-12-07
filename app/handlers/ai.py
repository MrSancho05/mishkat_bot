"""
Mishkat AI assistant handlers.

This router is included LAST in main.py, so it only receives private text /
voice messages that no command, menu button or other handler matched, and only
when the user has NO active FSM state. All four roles are served: admins and
teachers get the full data / draft tools (teachers: own groups only, no
announcements), students and parents can open their own menu sections
(schedule, payments, group, profile, role/language switch) by voice or text —
those run the very same handlers as the reply-keyboard buttons. Guests are
ignored silently (zero API calls).
"""

import html
import io
import logging

from aiogram import F, Router
from aiogram.enums import ChatAction, ChatType
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import ai_assistant as ai
from app.config import AI_ENABLED
from app.database import claim_ai_draft, get_user_lang, has_dual_student_parent_role
from app.services import money_input

logger = logging.getLogger(__name__)

router = Router(name="ai_assistant")


AI_MONEY_PREFIX = "ai_mk_amt:"


def _money_choice_kb(draft_id: str, short: int, lang: str) -> InlineKeyboardMarkup:
    """Same [✅ Ha, 300,000 so'm] [🔹 Yo'q, 300 so'm] buttons as every money input."""
    kb = money_input.choice_keyboard(draft_id, short, lang, prefix=AI_MONEY_PREFIX)
    kb.inline_keyboard.append(
        [InlineKeyboardButton(text=ai.tr("btn_cancel", lang), callback_data=f"ai_mk_cancel:{draft_id}")]
    )
    return kb


def _draft_kb(draft_id: str, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=ai.tr("btn_confirm", lang), callback_data=f"ai_mk_confirm:{draft_id}"
                ),
                InlineKeyboardButton(
                    text=ai.tr("btn_cancel", lang), callback_data=f"ai_mk_cancel:{draft_id}"
                ),
            ]
        ]
    )


@router.message(
    F.chat.type == ChatType.PRIVATE,
    F.text | F.voice,
)
async def ai_fallback_message(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    kind = "voice" if message.voice is not None else "text"
    current_state = await state.get_state()
    if current_state is not None:
        # An active flow owns this message (its own handler did not match it).
        logger.info("[AI] skip user=%s kind=%s reason=fsm_state(%s)", user_id, kind, current_state)
        return
    if not AI_ENABLED:
        logger.info("[AI] skip user=%s kind=%s reason=GEMINI_API_KEY_empty", user_id, kind)
        return
    text = (message.text or "").strip()
    if text.startswith("/"):
        logger.info("[AI] skip user=%s kind=%s reason=unknown_command", user_id, kind)
        return
    role = await ai.resolve_ai_role(user_id)
    if role not in ai.AI_ROLES:
        # Guests / unregistered users: unchanged behaviour, zero API calls.
        logger.info("[AI] skip user=%s kind=%s reason=role_not_allowed", user_id, kind)
        return

    user_lang = await get_user_lang(user_id)
    lang = ai.detect_script(text, user_lang) if text else user_lang

    if message.voice is None:
        if ai.is_trivial(text):
            logger.info("[AI] skip user=%s role=%s reason=trivial_message", user_id, role)
            return
        if ai.looks_off_topic(text):
            logger.info("[AI] local off-topic rejection user=%s role=%s", user_id, role)
            await message.answer(ai.OFF_TOPIC_REPLY[lang], parse_mode=None)
            return

    audio: bytes | None = None
    if message.voice is not None:
        if int(message.voice.file_size or 0) > ai.MAX_VOICE_BYTES:
            logger.info("[AI] skip user=%s reason=voice_too_big", user_id)
            await message.answer(ai.tr("voice_too_big", lang))
            return

    if not ai.check_and_mark_rate_limit(user_id):
        logger.info("[AI] skip user=%s role=%s reason=rate_limited", user_id, role)
        await message.answer(ai.tr("busy_wait", lang))
        return

    if message.voice is not None:
        try:
            buffer = io.BytesIO()
            await message.bot.download(message.voice, destination=buffer)
            audio = buffer.getvalue()
        except Exception:
            logger.exception("Could not download voice message of %s", user_id)
            await message.answer(ai.tr("api_error", lang))
            return
        if len(audio) > ai.MAX_VOICE_BYTES:
            await message.answer(ai.tr("voice_too_big", lang))
            return

    try:
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    except Exception:
        logger.debug("typing action failed", exc_info=True)

    # Live "AI thinking" bubble: 🧠 -> 🔍 -> ⚙️, replaced by the answer at the end.
    bubble: Message | None = None
    bubble_text = ai.tr("think_1", lang)
    try:
        bubble = await message.answer(bubble_text, parse_mode=None)
    except Exception:
        logger.debug("could not send thinking bubble", exc_info=True)

    async def _progress(stage_text: str) -> None:
        nonlocal bubble_text
        if bubble is None or stage_text == bubble_text:
            return
        bubble_text = stage_text
        try:
            await bubble.edit_text(stage_text, parse_mode=None)
        except Exception:
            logger.debug("thinking bubble edit failed", exc_info=True)
        try:
            await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
        except Exception:
            logger.debug("typing action failed", exc_info=True)

    logger.info(
        "[AI] -> Gemini user=%s role=%s kind=%s chars=%d audio_bytes=%d",
        user_id,
        role,
        kind,
        len(text),
        len(audio or b""),
    )
    reply = await ai.ask(
        user_id=user_id,
        role=role,
        actor_name=message.from_user.full_name or str(user_id),
        lang_hint=lang,
        text=text,
        audio=audio,
        bot=message.bot,
        progress=_progress,
    )
    logger.info(
        "[AI] <- reply user=%s chars=%d drafts=%s contacts=%d cards=%d",
        user_id,
        len(reply.text or ""),
        [d["action"] for d in reply.drafts],
        len(reply.contacts),
        len(reply.info_cards),
    )
    answered_in_bubble = False
    if reply.text:
        # Model text is plain text: escape it for the bot's HTML parse mode.
        safe_text = html.escape(reply.text)
        if bubble is not None:
            try:
                await bubble.edit_text(safe_text, disable_web_page_preview=True)
                answered_in_bubble = True
            except Exception:
                logger.debug("could not turn bubble into the answer", exc_info=True)
        if not answered_in_bubble:
            await message.answer(safe_text, disable_web_page_preview=True)
            answered_in_bubble = True
    if bubble is not None and not answered_in_bubble:
        try:
            await bubble.delete()
        except Exception:
            logger.debug("could not delete thinking bubble", exc_info=True)
    if reply.menu_lang:
        # Instant Latin <-> Cyrillic switch: re-send the role menu in the new script.
        from app.handlers.start import build_main_menu

        dual = role in {"student", "parent"} and await has_dual_student_parent_role(user_id)
        await message.answer(
            ai.tr("lang_switched", reply.menu_lang),
            reply_markup=build_main_menu(role, reply.menu_lang, has_dual_role=dual),
        )
    for section in reply.menu_sections:
        try:
            await open_menu_section(message, state, role, section)
        except Exception:
            logger.exception("[AI] menu section %s failed for user=%s", section, user_id)
            await message.answer(ai.tr("api_error", lang))
    for card in reply.info_cards:
        await message.answer(card, disable_web_page_preview=True)
    for contact in reply.contacts:
        # Native contact card: Telegram shows a green 📞 Call button (1 tap).
        try:
            await message.answer_contact(
                phone_number=contact["phone_number"],
                first_name=contact["first_name"] or "Mishkat",
                last_name=contact.get("last_name") or None,
            )
        except Exception:
            logger.exception("Could not send contact card %s", contact.get("phone_number"))
            await message.answer(f"📞 {html.escape(contact['phone_number'])}")
    for draft in reply.drafts:
        if draft["action"] == "money_choice":
            markup = _money_choice_kb(draft["draft_id"], int(draft["payload"]["short"]), reply.lang)
        else:
            markup = _draft_kb(draft["draft_id"], reply.lang)
        await message.answer(
            ai.render_draft_card(draft["action"], draft["payload"], reply.lang),
            reply_markup=markup,
            disable_web_page_preview=True,
        )


async def open_menu_section(message: Message, state: FSMContext, role: str, section: str) -> None:
    """
    Voice/text -> the exact reply-keyboard button handler of that section, so
    the AI shows the user byte-for-byte the same screen as the button.
    """
    if section == "my_group":
        from app.handlers.groups_info import handle_student_my_group

        await handle_student_my_group(message)
    elif section == "schedule":
        from app.handlers.schedule import entry_schedule_view, parent_schedule_view

        if role == "parent":
            await parent_schedule_view(message)
        else:
            await entry_schedule_view(message)
    elif section == "payments":
        from app.handlers.payments import cmd_student_parent_payments

        await cmd_student_parent_payments(message)
    elif section == "profile":
        from app.handlers.start import handle_profile_menu

        await handle_profile_menu(message, state)
    elif section == "switch_role":
        from app.handlers.start import handle_switch_active_role

        await handle_switch_active_role(message, state)
    elif section == "my_lessons":
        from app.handlers.menus import cmd_teacher_lessons

        await cmd_teacher_lessons(message)
    elif section == "my_groups":
        from app.handlers.groups_info import handle_teacher_groups_menu

        await handle_teacher_groups_menu(message, state)
    else:
        logger.warning("[AI] unknown menu section %r", section)


@router.callback_query(F.data.startswith("ai_mk_confirm:") | F.data.startswith("ai_mk_cancel:"))
async def cb_ai_draft_decision(callback: CallbackQuery) -> None:
    if not callback.from_user:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    kind, _, draft_id = (callback.data or "").partition(":")
    confirm = kind == "ai_mk_confirm"
    result, draft = await claim_ai_draft(draft_id, user_id, "confirmed" if confirm else "cancelled")
    logger.info(
        "[AI] draft %s %s by user=%s -> %s",
        draft_id,
        "confirm" if confirm else "cancel",
        user_id,
        result,
    )
    if result != "ok" or draft is None:
        key = {
            "expired": "draft_expired",
            "done": "draft_done",
            "forbidden": "draft_forbidden",
        }.get(result, "draft_not_found")
        await callback.answer(ai.tr(key, lang), show_alert=True)
        if result == "expired" and callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                logger.debug("could not drop expired draft keyboard", exc_info=True)
        return

    card = ai.render_draft_card(str(draft["action"]), dict(draft["payload"]), lang)
    if not confirm:
        if callback.message:
            await callback.message.edit_text(f"{card}\n\n{ai.tr('draft_cancelled', lang)}")
        await callback.answer()
        return

    await callback.answer("⏳")
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            logger.debug("could not remove draft keyboard", exc_info=True)
    try:
        outcome = await ai.execute_draft(
            callback.bot,
            user_id,
            callback.from_user.full_name or str(user_id),
            draft,
            lang,
        )
    except Exception:
        logger.exception("AI draft %s failed", draft_id)
        outcome = ai.tr("exec_failed", lang, reason="internal")
    if callback.message:
        await callback.message.edit_text(f"{card}\n\n{outcome}")


@router.callback_query(F.data.startswith(AI_MONEY_PREFIX))
async def cb_ai_money_choice(callback: CallbackQuery) -> None:
    """Ha / Yo'q on an AI "Oxiriga 000 qo'shilsinmi?" card: finishes the command."""
    if not callback.from_user:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    parsed = money_input.parse_choice_callback(callback.data or "", prefix=AI_MONEY_PREFIX)
    if parsed is None:
        await callback.answer()
        return
    draft_id, add_zeros = parsed
    result, draft = await claim_ai_draft(draft_id, user_id, "confirmed")
    logger.info("[AI] money choice %s add_zeros=%s by user=%s -> %s", draft_id, add_zeros, user_id, result)
    if result != "ok" or draft is None:
        key = {
            "expired": "draft_expired",
            "done": "draft_done",
            "forbidden": "draft_forbidden",
        }.get(result, "draft_not_found")
        await callback.answer(ai.tr(key, lang), show_alert=True)
        return
    await callback.answer("⏳")
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            logger.debug("could not remove money choice keyboard", exc_info=True)
    try:
        outcome = await ai.execute_money_choice(
            callback.bot,
            user_id,
            callback.from_user.full_name or str(user_id),
            draft,
            lang,
            add_zeros,
        )
    except Exception:
        logger.exception("AI money choice %s failed", draft_id)
        outcome = ai.tr("exec_failed", lang, reason="internal")
    if callback.message:
        await callback.message.edit_text(outcome, disable_web_page_preview=True)
