"""
Mishkat AI assistant handlers.

Two routers:

* ``media_router`` is included FIRST in main.py. It takes every private voice
  message, audio file, video note, audio document (≤ 15 MB) and forwarded
  voice of an AI-enabled user (Admin, Ustoz, Talaba, Ota-ona). If the user is
  in the middle of a button flow (FSM state), the state is cleared and the
  voice command runs — a voice message never gets stuck in a form step.
  Other users fall through untouched (SkipHandler).
* ``router`` is included LAST: it only gets private TEXT that no command, menu
  button or active FSM state handled.

Voice turns send the audio DIRECTLY to Gemini (no intermediate
"🎙 Eshitdim: «...»" message): one thinking bubble, then the answer / draft
cards. The whole turn is capped at MEDIA_TURN_TIMEOUT_SECONDS with a clean
retry prompt. Each voice turn is stored in the short conversation memory as a
structured summary (intent, group, student, draft ids), so follow-ups such as
"Vali ham" / "Ha, o'sha" resolve. Spoken "Ha / Tasdiq / Bekor / Hammasini
tasdiqla" reach the decide_pending_drafts tool and run here with the same
atomic claim as the card buttons; typed 1-2 word answers ("Tasdiq", "Bekor",
"Hammasini tasdiqla", "Kirill", "Lotin") are handled locally without an API
call. Two or more draft cards get a "✅ Hammasini tasdiqlash (N ta)" keyboard.
Guests and Kuzatuvchi (observers) are ignored silently (zero API calls).
"""

import asyncio
import html
import io
import logging
import secrets
from typing import Any, Optional

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatAction, ChatType
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import ai_assistant as ai
from app.config import AI_ENABLED
from app.database import (
    claim_ai_draft,
    get_latest_pending_ai_draft,
    get_user_lang,
    has_dual_student_parent_role,
    list_pending_ai_drafts_by_batch,
    set_ai_draft_card,
    set_ai_drafts_batch,
    set_user_lang,
)
from app.services import money_input, payment_ops

logger = logging.getLogger(__name__)

router = Router(name="ai_assistant")
media_router = Router(name="ai_media_first")


AI_MONEY_PREFIX = "ai_mk_amt:"
AI_BATCH_CONFIRM_PREFIX = "ai_mk_all:"
AI_BATCH_CANCEL_PREFIX = "ai_mk_none:"

AUDIO_FILE_EXTENSIONS = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".amr": "audio/amr",
    ".webm": "audio/webm",
}
# Gemini accepts these audio types directly; anything else audio/* is sent as is.
_MIME_ALIASES = {
    "audio/x-wav": "audio/wav",
    "audio/x-m4a": "audio/mp4",
    "audio/m4a": "audio/mp4",
    "audio/mp3": "audio/mpeg",
    "audio/x-flac": "audio/flac",
    "audio/opus": "audio/ogg",
}
_SOFT_YES_NO = {"ha", "xa", "yo'q", "yoq", "ok", "okey", "mayli", "no", "yes"}


def _guess_mime(mime: Optional[str], file_name: Optional[str], default: str) -> str:
    value = str(mime or "").strip().lower()
    if not value or value == "application/octet-stream":
        name = str(file_name or "").lower()
        for ext, guessed in AUDIO_FILE_EXTENSIONS.items():
            if name.endswith(ext):
                return guessed
        return default
    return _MIME_ALIASES.get(value, value)


def is_audio_document(message: Message) -> bool:
    doc = message.document
    if doc is None:
        return False
    mime = str(doc.mime_type or "").lower()
    if mime.startswith("audio/"):
        return True
    name = str(doc.file_name or "").lower()
    return any(name.endswith(ext) for ext in AUDIO_FILE_EXTENSIONS)


def media_info(message: Message) -> Optional[dict[str, Any]]:
    """
    The audio carried by the message: voice, audio file, video note or audio
    document (forwarded voices are ordinary voice messages). Dynamic MIME type.
    """
    if message.voice is not None:
        v = message.voice
        return {
            "file": v,
            "kind": "voice",
            "mime": _guess_mime(v.mime_type, None, "audio/ogg"),
            "duration": int(v.duration or 0),
            "size": int(v.file_size or 0),
        }
    if message.audio is not None:
        a = message.audio
        return {
            "file": a,
            "kind": "audio",
            "mime": _guess_mime(a.mime_type, a.file_name, "audio/mpeg"),
            "duration": int(a.duration or 0),
            "size": int(a.file_size or 0),
        }
    if message.video_note is not None:
        vn = message.video_note
        return {
            "file": vn,
            "kind": "video_note",
            "mime": "video/mp4",
            "duration": int(vn.duration or 0),
            "size": int(vn.file_size or 0),
        }
    if is_audio_document(message):
        d = message.document
        return {
            "file": d,
            "kind": "audio_document",
            "mime": _guess_mime(d.mime_type, d.file_name, "audio/ogg"),
            "duration": 0,
            "size": int(d.file_size or 0),
        }
    return None


def _money_choice_kb(draft_id: str, short: int, lang: str) -> InlineKeyboardMarkup:
    """Same [✅ Ha, 300,000 so'm] [🔹 Yo'q, 300 so'm] buttons as every money input."""
    kb = money_input.choice_keyboard(draft_id, short, lang, prefix=AI_MONEY_PREFIX)
    kb.inline_keyboard.append(
        [InlineKeyboardButton(text=ai.tr("btn_cancel", lang), callback_data=f"ai_mk_cancel:{draft_id}")]
    )
    return kb


_DRAFT_BUTTONS = {
    # action: (confirm, cancel) as (latn, cyrl)
    "payment_revert": (("✅ Ha, bekor qilish", "✅ Ҳа, бекор қилиш"), ("❌ Yo‘q", "❌ Йўқ")),
    "debt_close": (("✅ Ha, to‘liq yopish", "✅ Ҳа, тўлиқ ёпиш"), ("❌ Bekor qilish", "❌ Бекор қилиш")),
}


def _draft_kb(draft_id: str, lang: str, action: str = "") -> InlineKeyboardMarkup:
    labels = _DRAFT_BUTTONS.get(action)
    cy = 1 if lang == "cyrl" else 0
    confirm, cancel = (
        (labels[0][cy], labels[1][cy]) if labels
        else (ai.tr("btn_confirm", lang), ai.tr("btn_cancel", lang))
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=confirm, callback_data=f"ai_mk_confirm:{draft_id}"),
                InlineKeyboardButton(text=cancel, callback_data=f"ai_mk_cancel:{draft_id}"),
            ]
        ]
    )


async def handle_money_command(message: Message, role: str, lang: str, text: str) -> bool:
    """"{talaba} to'lovini bekor qil" / "...qolgan qarzini yopib yubor": the
    confirmation card without the model. False -> the model takes the text."""
    command = ai.parse_money_command(text)
    if command is None:
        return False
    kind, who = command
    user_id = message.from_user.id
    if kind == "close" and role != "admin":
        await message.answer(payment_ops.tx("no_permission", lang))
        return True
    if role not in {"admin", "teacher"} or not (who or ai.last_student(user_id)):
        return False
    ctx = ai.ToolContext(user_id, role, lang, message.from_user.full_name or str(user_id), message.bot)
    tool = ai.tool_prepare_debt_close if kind == "close" else ai.tool_prepare_payment_revert
    result = await tool(ctx, student=who)
    if not ctx.drafts:
        if not result.get("say"):
            return False
        await message.answer(html.escape(str(result["say"])))
        return True
    for draft in ctx.drafts:
        sent = await message.answer(
            ai.render_draft_card(draft["action"], draft["payload"], lang),
            reply_markup=_draft_kb(draft["draft_id"], lang, draft["action"]),
        )
        if getattr(sent, "message_id", None):
            await set_ai_draft_card(draft["draft_id"], int(sent.message_id))
    return True


def batch_kb(batch_id: str, count: int, lang: str) -> InlineKeyboardMarkup:
    """✅ Hammasini tasdiqlash (N ta) / ❌ Hammasini bekor qilish."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=ai.tr("btn_confirm_all", lang, n=count),
                    callback_data=f"{AI_BATCH_CONFIRM_PREFIX}{batch_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=ai.tr("btn_cancel_all", lang),
                    callback_data=f"{AI_BATCH_CANCEL_PREFIX}{batch_id}",
                )
            ],
        ]
    )


async def _saved_lang(user_id: int) -> str:
    lang = await get_user_lang(user_id)
    return lang if lang in {"latn", "cyrl"} else "latn"


# ----------------------------------------------------------------------
# Entry points
# ----------------------------------------------------------------------


@media_router.message(
    F.chat.type == ChatType.PRIVATE,
    F.voice | F.audio | F.video_note | F.document.func(lambda d: d is not None),
)
async def ai_media_message(message: Message, state: FSMContext) -> None:
    """Voice / audio of an AI user — escapes any active form (FSM) step."""
    if not message.from_user:
        raise SkipHandler()
    info = media_info(message)
    if info is None:
        # A non-audio document: not ours.
        raise SkipHandler()
    user_id = message.from_user.id
    if not AI_ENABLED:
        logger.info("[AI] skip user=%s kind=%s reason=GEMINI_API_KEY_empty", user_id, info["kind"])
        raise SkipHandler()
    role = await ai.resolve_ai_role(user_id)
    if role not in ai.AI_ROLES:
        logger.info("[AI] skip user=%s kind=%s reason=role_not_allowed", user_id, info["kind"])
        raise SkipHandler()
    current_state = await state.get_state()
    if current_state is not None:
        # A voice command always wins over a half-finished button flow.
        logger.info("[AI] voice escapes fsm_state(%s) user=%s", current_state, user_id)
        await state.clear()
    lang = await _saved_lang(user_id)
    if info["size"] > ai.MAX_VOICE_BYTES:
        logger.info("[AI] skip user=%s reason=voice_too_big", user_id)
        await message.answer(ai.tr("voice_too_big", lang))
        return
    if info["duration"] > ai.MAX_MEDIA_SECONDS:
        logger.info("[AI] skip user=%s reason=media_too_long (%ss)", user_id, info["duration"])
        await message.answer(ai.tr("media_too_long", lang, limit=ai.MAX_MEDIA_SECONDS))
        return
    async with ai.user_turn(user_id):
        await _run_media_turn(message, state, role, lang, info)


@router.message(F.chat.type == ChatType.PRIVATE, F.text)
async def ai_fallback_message(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    current_state = await state.get_state()
    if current_state is not None:
        # An active flow owns this text (its own handler did not match it).
        logger.info("[AI] skip user=%s kind=text reason=fsm_state(%s)", user_id, current_state)
        return
    if not AI_ENABLED:
        logger.info("[AI] skip user=%s kind=text reason=GEMINI_API_KEY_empty", user_id)
        return
    text = (message.text or "").strip()
    if text.startswith("/"):
        logger.info("[AI] skip user=%s kind=text reason=unknown_command", user_id)
        return
    role = await ai.resolve_ai_role(user_id)
    if role not in ai.AI_ROLES:
        # Guests / unregistered users: unchanged behaviour, zero API calls.
        logger.info("[AI] skip user=%s kind=text reason=role_not_allowed", user_id)
        return
    lang = await _saved_lang(user_id)
    if await handle_quick_command(message, state, role, lang, text):
        return
    if await handle_money_command(message, role, lang, text):
        return
    if ai.is_trivial(text):
        logger.info("[AI] skip user=%s role=%s reason=trivial_message", user_id, role)
        return
    if ai.looks_off_topic(text):
        logger.info("[AI] local off-topic rejection user=%s role=%s", user_id, role)
        await message.answer(ai.OFF_TOPIC_REPLY[lang], parse_mode=None)
        return
    async with ai.user_turn(user_id):
        await _run_ai_turn(message, state, role, lang, text=text)


# ----------------------------------------------------------------------
# Pipeline
# ----------------------------------------------------------------------


async def _typing(message: Message) -> None:
    try:
        await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    except Exception:
        logger.debug("typing action failed", exc_info=True)


async def _run_media_turn(
    message: Message, state: FSMContext, role: str, lang: str, info: dict[str, Any]
) -> None:
    user_id = message.from_user.id
    try:
        buffer = io.BytesIO()
        await message.bot.download(info["file"], destination=buffer)
        audio = buffer.getvalue()
    except Exception:
        logger.exception("Could not download %s of %s", info["kind"], user_id)
        await message.answer(ai.tr("api_error", lang))
        return
    if len(audio) > ai.MAX_VOICE_BYTES:
        await message.answer(ai.tr("voice_too_big", lang))
        return
    logger.info(
        "[AI] direct audio user=%s kind=%s mime=%s bytes=%d", user_id, info["kind"], info["mime"], len(audio)
    )
    # The audio itself goes to Gemini: no transcription echo in the chat.
    await _run_ai_turn(
        message,
        state,
        role,
        lang,
        audio=audio,
        audio_mime=info["mime"],
        timeout=ai.MEDIA_TURN_TIMEOUT_SECONDS,
    )


async def _replace_or_send(
    message: Message, bubble: Optional[Message], text: str, parse_mode: Optional[str] = None
) -> None:
    if bubble is not None:
        try:
            await bubble.edit_text(text, parse_mode=parse_mode)
            return
        except Exception:
            logger.debug("bubble edit failed", exc_info=True)
    await message.answer(text, parse_mode=parse_mode)


async def _run_ai_turn(
    message: Message,
    state: FSMContext,
    role: str,
    lang: str,
    text: str = "",
    audio: Optional[bytes] = None,
    audio_mime: str = "audio/ogg",
    timeout: Optional[float] = None,
) -> None:
    user_id = message.from_user.id
    await _typing(message)
    # Live "AI thinking" bubble: 🧠 -> 🔍 -> ⚙️, replaced by the answer at the end.
    bubble: Optional[Message] = None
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
        await _typing(message)

    logger.info(
        "[AI] -> Gemini user=%s role=%s chars=%d audio_bytes=%d",
        user_id,
        role,
        len(text),
        len(audio or b""),
    )
    ask_call = ai.ask(
        user_id=user_id,
        role=role,
        actor_name=message.from_user.full_name or str(user_id),
        lang_hint=lang,
        text=text,
        audio=audio,
        bot=message.bot,
        progress=_progress,
        audio_mime=audio_mime,
    )
    if timeout is None:
        reply = await ask_call
    else:
        try:
            # Only the model turn is capped; delivery / execution is never cut.
            reply = await asyncio.wait_for(ask_call, timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("[AI] media turn timeout user=%s after %ss", user_id, timeout)
            await _replace_or_send(message, bubble, ai.tr("media_timeout", lang))
            return
    logger.info(
        "[AI] <- reply user=%s chars=%d drafts=%s contacts=%d cards=%d",
        user_id,
        len(reply.text or ""),
        [d["action"] for d in reply.drafts],
        len(reply.contacts),
        len(reply.info_cards),
    )
    await deliver_reply(message, state, role, reply, bubble)


async def deliver_reply(
    message: Message, state: FSMContext, role: str, reply: Any, bubble: Optional[Message] = None
) -> None:
    """Sends text, menu sections, cards, contacts and draft cards (+ batch keyboard)."""
    user_id = message.from_user.id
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
        await _send_lang_menu(message, role, reply.menu_lang)
    decision = getattr(reply, "pending_decision", None)
    if decision:
        await apply_draft_decision(
            message, reply.lang, confirm=bool(decision.get("confirm")), all_cards=bool(decision.get("all"))
        )
    if getattr(reply, "lookup", ""):
        from app.handlers.hubs import send_lookup

        if not await send_lookup(message, state, user_id, reply.lookup):
            await message.answer(ai.tr("empty_answer", reply.lang))
    wanted = getattr(reply, "debtors_report", None)
    if wanted:
        from app.services import debtors_report

        await debtors_report.deliver(message, user_id, wanted)
    for section in reply.menu_sections:
        try:
            await open_menu_section(message, state, role, section)
        except Exception:
            logger.exception("[AI] menu section %s failed for user=%s", section, user_id)
            await message.answer(ai.tr("api_error", reply.lang))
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
    batchable: list[str] = []
    for draft in reply.drafts:
        if draft["action"] == "money_choice":
            markup = _money_choice_kb(draft["draft_id"], int(draft["payload"]["short"]), reply.lang)
        else:
            markup = _draft_kb(draft["draft_id"], reply.lang, draft["action"])
            batchable.append(draft["draft_id"])
        sent = await message.answer(
            ai.render_draft_card(draft["action"], draft["payload"], reply.lang),
            reply_markup=markup,
            disable_web_page_preview=True,
        )
        try:
            if sent is not None and getattr(sent, "message_id", None):
                await set_ai_draft_card(draft["draft_id"], int(sent.message_id))
        except Exception:
            logger.debug("could not store draft card message id", exc_info=True)
    if len(batchable) >= 2:
        batch_id = secrets.token_hex(5)
        await set_ai_drafts_batch(batchable, batch_id)
        await message.answer(
            ai.tr("batch_prompt", reply.lang, n=len(batchable)),
            reply_markup=batch_kb(batch_id, len(batchable), reply.lang),
        )


async def _send_lang_menu(message: Message, role: str, new_lang: str) -> None:
    """Instant Latin <-> Cyrillic switch: re-send the role menu in the new script."""
    from app.handlers.start import build_main_menu

    user_id = message.from_user.id
    dual = role in {"student", "parent"} and await has_dual_student_parent_role(user_id)
    await message.answer(
        ai.tr("lang_switched", new_lang),
        reply_markup=build_main_menu(role, new_lang, has_dual_role=dual),
    )


# ----------------------------------------------------------------------
# Local quick commands: Tasdiq / Bekor / Hammasini tasdiqla / Kirill / Lotin
# ----------------------------------------------------------------------


async def handle_quick_command(
    message: Message, state: FSMContext, role: str, lang: str, text: str
) -> bool:
    """True when the 1-2 word command was fully handled locally (no API call)."""
    kind = ai.parse_quick_command(text)
    if kind is None:
        return False
    user_id = message.from_user.id
    full_name = message.from_user.full_name or str(user_id)
    if kind in {"cyrl", "latn"}:
        if role == "teacher":
            from app.teacher_scope import is_restricted_teacher

            if await is_restricted_teacher(user_id):
                # 👨‍🏫 Ustoz: language switching is not one of the 4 sections.
                from app.keyboards import teacher_menu_kb
                from app.locales import t as _lt

                await message.answer(
                    _lt("teacher_scope_blocked", lang),
                    reply_markup=teacher_menu_kb(lang),
                    parse_mode="HTML",
                )
                return True
        await set_user_lang(user_id, kind)
        logger.info("[AI] quick script switch user=%s -> %s", user_id, kind)
        await _send_lang_menu(message, role, kind)
        return True
    if await get_latest_pending_ai_draft(user_id) is None and ai._norm(text).strip(" .!?") in _SOFT_YES_NO:
        # A plain "Ha" / "Yo'q" may answer the assistant's question.
        return False
    await apply_draft_decision(
        message,
        lang,
        confirm=kind in {"confirm", "confirm_all"},
        all_cards=kind in {"confirm_all", "cancel_all"},
        full_name=full_name,
    )
    return True


async def apply_draft_decision(
    message: Message, lang: str, confirm: bool, all_cards: bool, full_name: Optional[str] = None
) -> None:
    """
    Shared by typed quick commands and the voice decide_pending_drafts tool:
    confirms / cancels the newest open draft (or its whole batch) with the same
    atomic claim as the ✅ / ❌ card buttons.
    """
    user_id = message.from_user.id
    full_name = full_name or message.from_user.full_name or str(user_id)
    latest = await get_latest_pending_ai_draft(user_id)
    if latest is None:
        await message.answer(ai.tr("no_pending_draft", lang))
        return
    if all_cards and latest.get("batch_id"):
        ok, failed, total = await run_batch(
            message.bot, user_id, full_name, str(latest["batch_id"]), lang, confirm=confirm
        )
        if confirm:
            await message.answer(ai.tr("batch_result", lang, ok=ok, failed=failed))
        else:
            await message.answer(ai.tr("batch_cancelled", lang, n=total))
        return
    logger.info("[AI] voice %s of draft %s by user=%s", "confirm" if confirm else "cancel", latest["draft_id"], user_id)
    _ok, text_out = await decide_draft(message.bot, user_id, full_name, latest, lang, confirm)
    await message.answer(text_out, disable_web_page_preview=True)


def _outcome_failed(outcome: str) -> bool:
    return str(outcome or "").lstrip().startswith(("⚠️", "⛔️", "⌛️"))


async def decide_draft(
    bot: Any, user_id: int, full_name: str, draft: dict[str, Any], lang: str, confirm: bool
) -> tuple[bool, str]:
    """
    Confirms / cancels ONE pending draft (voice or batch path) with the same
    atomic claim as the card buttons; the card message itself is updated too.
    Returns (ok, card + outcome HTML).
    """
    draft_id = str(draft["draft_id"])
    result, stored = await claim_ai_draft(draft_id, user_id, "confirmed" if confirm else "cancelled")
    if result != "ok" or stored is None:
        key = {"expired": "draft_expired", "done": "draft_done", "forbidden": "draft_forbidden"}.get(
            result, "draft_not_found"
        )
        return False, ai.tr(key, lang)
    card = ai.render_draft_card(str(stored["action"]), dict(stored["payload"]), lang)
    if confirm:
        try:
            outcome = await ai.execute_draft(bot, user_id, full_name, stored, lang)
        except Exception:
            logger.exception("AI draft %s failed", draft_id)
            outcome = ai.tr("exec_failed", lang, reason="internal")
        ok = not _outcome_failed(outcome)
    else:
        outcome = ai.tr("draft_cancelled", lang)
        ok = True
    full_text = f"{card}\n\n{outcome}"
    card_message_id = stored.get("card_message_id") or draft.get("card_message_id")
    if card_message_id and bot is not None:
        try:
            await bot.edit_message_text(
                full_text,
                chat_id=user_id,
                message_id=int(card_message_id),
                disable_web_page_preview=True,
            )
        except Exception:
            logger.debug("could not update draft card %s", draft_id, exc_info=True)
    return ok, full_text


async def run_batch(
    bot: Any, user_id: int, full_name: str, batch_id: str, lang: str, confirm: bool
) -> tuple[int, int, int]:
    """Confirms / cancels every pending draft of a batch in order. (ok, failed, total)."""
    drafts = await list_pending_ai_drafts_by_batch(batch_id, user_id)
    ok = failed = 0
    for draft in drafts:
        good, _ = await decide_draft(bot, user_id, full_name, draft, lang, confirm)
        if good:
            ok += 1
        else:
            failed += 1
    logger.info(
        "[AI] batch %s %s by user=%s -> ok=%d failed=%d", batch_id, "confirm" if confirm else "cancel", user_id, ok, failed
    )
    return ok, failed, len(drafts)


# ----------------------------------------------------------------------
# Menu sections (same handlers as the reply-keyboard buttons)
# ----------------------------------------------------------------------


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


# ----------------------------------------------------------------------
# Callbacks: single card, batch card, money choice
# ----------------------------------------------------------------------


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


@router.callback_query(
    F.data.startswith(AI_BATCH_CONFIRM_PREFIX) | F.data.startswith(AI_BATCH_CANCEL_PREFIX)
)
async def cb_ai_batch_decision(callback: CallbackQuery) -> None:
    """✅ Hammasini tasdiqlash / ❌ Hammasini bekor qilish under 2+ draft cards."""
    if not callback.from_user:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    data = callback.data or ""
    confirm = data.startswith(AI_BATCH_CONFIRM_PREFIX)
    batch_id = data.split(":", 1)[1] if ":" in data else ""
    pending = await list_pending_ai_drafts_by_batch(batch_id, user_id)
    if not pending:
        await callback.answer(ai.tr("batch_empty", lang), show_alert=True)
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                logger.debug("could not drop batch keyboard", exc_info=True)
        return
    await callback.answer("⏳")
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            logger.debug("could not remove batch keyboard", exc_info=True)
    ok, failed, total = await run_batch(
        callback.bot, user_id, callback.from_user.full_name or str(user_id), batch_id, lang, confirm
    )
    text = (
        ai.tr("batch_result", lang, ok=ok, failed=failed)
        if confirm
        else ai.tr("batch_cancelled", lang, n=total)
    )
    if callback.message:
        try:
            await callback.message.edit_text(text)
        except Exception:
            await callback.message.answer(text)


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
