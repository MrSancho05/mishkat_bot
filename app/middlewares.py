import hashlib
import logging
import re
from collections import OrderedDict
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Optional

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import (
    BaseRequestMiddleware,
    NextRequestMiddlewareType,
)
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    TelegramObject,
)

from app.config import is_main_admin

from app.database import (
    get_callback_token_data,
    get_user_lang,
    save_callback_token,
)
from app.keyboards import global_cancel_fsm_kb
from app.locales import button_texts, t

_MAIN_MENU_KEYS = (
    "menu_admin_groups",
    "menu_admin_students",
    "menu_admin_schedule",
    "menu_admin_cancel_lesson",
    "menu_admin_attendance",
    "menu_admin_payments",
    "menu_admin_debtors",
    "menu_teacher_groups",
    "menu_teacher_schedule",
    "menu_teacher_attendance",
    "menu_teacher_cancel_lesson",
    "menu_teacher_payments",
    "menu_teacher_add_student",
    "menu_teacher_debtors",
    "menu_student_group",
    "menu_student_schedule",
    "menu_student_payments",
    "menu_parent_schedule",
    "menu_parent_payments",
    "btn_change_lang",
    "menu_admin_courses",
    "btn_role_switch",
    "menu_announcement",
    "menu_homework",
    "menu_guest_courses",
    "menu_guest_enroll",
    "menu_guest_contact",
    "menu_more",
    "btn_home",
    "menu_teacher_salary",
    "menu_admin_money",
    "menu_admin_reports",
    "menu_year_rollover",
    "btn_admin_observers",
    "menu_observer_status",
)

# Current labels plus legacy ones (older reply keyboards may still be on screen).
MAIN_MENU_BUTTONS: set[str] = button_texts(*_MAIN_MENU_KEYS)

DEEP_LINK_START_RE = re.compile(r"^/start(?:@\w+)?\s+\S+")

# Callback prefixes strictly tied to specific local FSM flows
_STRICT_STATE_CALLBACK_PREFIXES: dict[str, tuple[str, ...]] = {
    # "money:" = the "Oxiriga 000 qo'shilsinmi?" answer of the fee step.
    "GroupAddStates": ("grp_add:", "grp_cal:", "money:"),
    "TeacherAddStates": ("tch_add:",),
    "GroupJoinStates": (),
}

# Inline calendar callbacks (group creation start-date picker) are NEVER treated
# as a "tugallanmagan jarayon" violation: they belong to the active flow itself.
_CALENDAR_CALLBACK_PREFIXES = ("grp_cal:",)

# Navigation / cross-flow callbacks blocked whenever any FSM state is active
_NON_FSM_BLOCKED_CALLBACK_PREFIXES = (
    "groups_info:",
    "set_lang:",
    "stu_pay_toggle:",
)


class StateGuardMiddleware(BaseMiddleware):
    """
    Strict FSM State Lock Middleware.
    Whenever a user has an active FSM state, blocks main ReplyKeyboard menu
    buttons, slash commands (except /start <deep_link>), and cross-flow inline
    callbacks, replying with a warning and an inline ❌ Bekor qilish button.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state: Optional[FSMContext] = data.get("state")
        if state is None:
            return await handler(event, data)

        current_state = await state.get_state()
        if current_state is None:
            return await handler(event, data)

        if isinstance(event, Message):
            if not event.from_user:
                return await handler(event, data)

            text = (event.text or "").strip()
            if not text:
                return await handler(event, data)

            if DEEP_LINK_START_RE.match(text):
                return await handler(event, data)

            is_slash_command = text.startswith("/")
            is_main_menu_button = text in MAIN_MENU_BUTTONS

            if is_slash_command or is_main_menu_button:
                lang = await get_user_lang(event.from_user.id)
                await event.answer(
                    text=t("fsm_lock_warning", lang),
                    reply_markup=global_cancel_fsm_kb(lang),
                )
                return None

            return await handler(event, data)

        if isinstance(event, CallbackQuery):
            if not event.from_user:
                return await handler(event, data)

            cb_data = event.data or ""
            if cb_data == "global_cancel_fsm" or cb_data.startswith(
                _CALENDAR_CALLBACK_PREFIXES
            ):
                return await handler(event, data)

            state_group = current_state.split(":", 1)[0]
            should_block = False

            if state_group in _STRICT_STATE_CALLBACK_PREFIXES:
                allowed_prefixes = _STRICT_STATE_CALLBACK_PREFIXES[state_group]
                if not any(cb_data.startswith(p) for p in allowed_prefixes):
                    should_block = True
            elif cb_data.startswith(_NON_FSM_BLOCKED_CALLBACK_PREFIXES):
                should_block = True

            if should_block:
                lang = await get_user_lang(event.from_user.id)
                if event.message:
                    await event.message.answer(
                        text=t("fsm_lock_warning", lang),
                        reply_markup=global_cancel_fsm_kb(lang),
                    )
                await event.answer()
                return None

            return await handler(event, data)

        return await handler(event, data)

# ----------------------------------------------------------------------
# Long callback_data support (unrestricted group names)
# ----------------------------------------------------------------------
# Telegram rejects inline buttons whose callback_data exceeds 64 bytes. Group
# names are embedded in many callbacks ("grp_edit:open:{group}", ...), so long
# or multi-byte names would break those keyboards. Every outgoing inline
# keyboard is scanned; an over-long payload is swapped for a short
# deterministic token "~<hash>" persisted in SQLite, and the incoming callback
# is expanded back to the exact original payload before any filter/handler
# (including StateGuardMiddleware) sees it.

TELEGRAM_CALLBACK_MAX_BYTES = 64
CALLBACK_TOKEN_PREFIX = "~"
_TOKEN_CACHE_LIMIT = 5000
_token_cache: "OrderedDict[str, str]" = OrderedDict()
_mw_logger = logging.getLogger(__name__)


def callback_token_for(data: str) -> str:
    digest = hashlib.sha1(data.encode("utf-8")).hexdigest()[:24]
    return f"{CALLBACK_TOKEN_PREFIX}{digest}"


def _remember_token(token: str, data: str) -> None:
    _token_cache[token] = data
    _token_cache.move_to_end(token)
    while len(_token_cache) > _TOKEN_CACHE_LIMIT:
        _token_cache.popitem(last=False)


async def shorten_callback_data(data: str) -> str:
    if len(data.encode("utf-8")) <= TELEGRAM_CALLBACK_MAX_BYTES:
        return data
    token = callback_token_for(data)
    if _token_cache.get(token) != data:
        await save_callback_token(token, data)
        _remember_token(token, data)
    return token


async def resolve_callback_token(token: str) -> Optional[str]:
    cached = _token_cache.get(token)
    if cached is not None:
        _token_cache.move_to_end(token)
        return cached
    data = await get_callback_token_data(token)
    if data is not None:
        _remember_token(token, data)
    return data


async def _shorten_inline_markup(
    markup: InlineKeyboardMarkup,
) -> Optional[InlineKeyboardMarkup]:
    changed = False
    new_rows: list[list[InlineKeyboardButton]] = []
    for row in markup.inline_keyboard:
        new_row: list[InlineKeyboardButton] = []
        for button in row:
            cb = button.callback_data
            if isinstance(cb, str) and cb:
                short = await shorten_callback_data(cb)
                if short != cb:
                    button = button.model_copy(update={"callback_data": short})
                    changed = True
            new_row.append(button)
        new_rows.append(new_row)
    if not changed:
        return None
    return markup.model_copy(update={"inline_keyboard": new_rows})


class CallbackDataShortenerRequestMiddleware(BaseRequestMiddleware):
    """Outgoing (bot.session) middleware: tokenizes over-long callback_data."""

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType,
        bot: Any,
        method: Any,
    ) -> Any:
        markup = getattr(method, "reply_markup", None)
        if isinstance(markup, InlineKeyboardMarkup):
            try:
                new_markup = await _shorten_inline_markup(markup)
            except Exception:
                _mw_logger.exception("Failed to shorten inline keyboard callbacks")
                new_markup = None
            if new_markup is not None:
                method = method.model_copy(update={"reply_markup": new_markup})
        return await make_request(bot, method)


class CallbackTokenResolverMiddleware(BaseMiddleware):
    """Incoming (outer callback_query) middleware: expands '~<hash>' tokens."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery):
            cb_data = event.data or ""
            if cb_data.startswith(CALLBACK_TOKEN_PREFIX):
                original = await resolve_callback_token(cb_data)
                if original is None:
                    lang = (
                        await get_user_lang(event.from_user.id)
                        if event.from_user
                        else "latn"
                    )
                    await event.answer(
                        t("callback_token_expired", lang), show_alert=True
                    )
                    return None
                event = event.model_copy(update={"data": original})
        return await handler(event, data)


# ----------------------------------------------------------------------
# "🔄 Rolni almashtirish" — injected ONLY into the main admin's main menus
# ----------------------------------------------------------------------

ROLE_SWITCH_TEXTS: set[str] = button_texts("btn_role_switch")
# The 4-button Ustoz menu has neither 🌐 nor 🏠, so its 📋 Yo‘qlama button marks it.
_MAIN_MENU_MARKER_TEXTS: set[str] = button_texts(
    "btn_change_lang", "btn_home", "menu_teacher_attendance"
)


class MainAdminRoleSwitchMenuMiddleware(BaseRequestMiddleware):
    """
    Outgoing (bot.session) middleware: every main-menu reply keyboard (it always
    contains the 🌐 language button) sent to the MAIN admin (ADMIN_ID / first
    ADMIN_IDS) gets a '🔄 Rolni almashtirish' row — whichever role's menu
    (Admin / Ustoz / Talaba / Ota-ona) is being shown. Secondary admins and
    everyone else never receive the button.
    """

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType,
        bot: Any,
        method: Any,
    ) -> Any:
        markup = getattr(method, "reply_markup", None)
        chat_id = getattr(method, "chat_id", None)
        if isinstance(markup, ReplyKeyboardMarkup) and is_main_admin(chat_id):
            texts = {btn.text for row in markup.keyboard for btn in row}
            if texts & _MAIN_MENU_MARKER_TEXTS and not texts & ROLE_SWITCH_TEXTS:
                try:
                    lang = await get_user_lang(int(str(chat_id)))
                    new_rows = [list(row) for row in markup.keyboard]
                    new_rows.append([KeyboardButton(text=t("btn_role_switch", lang))])
                    method = method.model_copy(
                        update={
                            "reply_markup": markup.model_copy(
                                update={"keyboard": new_rows}
                            )
                        }
                    )
                except Exception:
                    _mw_logger.exception("Could not add the role switch button")
        return await make_request(bot, method)


# ----------------------------------------------------------------------
# Instant inline buttons: every callback query is answered within
# AUTO_ANSWER_DELAY seconds, so Telegram never shows a spinning button while a
# handler is still reading / writing Google Sheets.
# ----------------------------------------------------------------------

AUTO_ANSWER_DELAY = 0.3
_ANSWERED_TTL = 600.0
# callback_query_id -> (answered_at_monotonic | None, chat_id)
_CALLBACK_REGISTRY: "OrderedDict[str, list[Any]]" = OrderedDict()


def _registry_prune() -> None:
    import time as _t

    now = _t.monotonic()
    while _CALLBACK_REGISTRY:
        key, (answered_at, _cid, created) = next(iter(_CALLBACK_REGISTRY.items()))
        if now - created < _ANSWERED_TTL:
            break
        _CALLBACK_REGISTRY.pop(key, None)


def mark_callback_answered(query_id: str) -> bool:
    """Marks the query answered; False when it already was (second answer)."""
    import time as _t

    entry = _CALLBACK_REGISTRY.get(query_id)
    if entry is None:
        _CALLBACK_REGISTRY[query_id] = [_t.monotonic(), None, _t.monotonic()]
        return True
    if entry[0] is not None:
        return False
    entry[0] = _t.monotonic()
    return True


class CallbackAutoAnswerMiddleware(BaseMiddleware):
    """
    Outer callback_query middleware: if the handler has not answered the query
    after AUTO_ANSWER_DELAY seconds, it is answered silently (spinner stops at
    once); when the handler ends without answering, it is answered right away.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        import asyncio
        import time as _t

        if not isinstance(event, CallbackQuery):
            return await handler(event, data)
        _registry_prune()
        chat_id = event.message.chat.id if event.message else (event.from_user.id if event.from_user else None)
        _CALLBACK_REGISTRY[event.id] = [None, chat_id, _t.monotonic()]
        bot = data.get("bot")

        async def _auto_answer() -> None:
            if bot is None:
                return
            entry = _CALLBACK_REGISTRY.get(event.id)
            if entry is None or entry[0] is not None:
                return
            try:
                await bot.answer_callback_query(event.id)
            except Exception:
                _mw_logger.debug("auto answer failed", exc_info=True)

        async def _delayed() -> None:
            await asyncio.sleep(AUTO_ANSWER_DELAY)
            await _auto_answer()

        timer = asyncio.create_task(_delayed())
        try:
            return await handler(event, data)
        finally:
            timer.cancel()
            await _auto_answer()


class CallbackAnswerGuardRequestMiddleware(BaseRequestMiddleware):
    """
    Outgoing middleware for answerCallbackQuery: a second answer of the same
    query (auto-answer already happened) is never sent to Telegram (it would
    fail); its text, if any, is delivered as a normal message instead.
    """

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType,
        bot: Any,
        method: Any,
    ) -> Any:
        from aiogram.methods import AnswerCallbackQuery

        if not isinstance(method, AnswerCallbackQuery):
            return await make_request(bot, method)
        query_id = str(method.callback_query_id)
        if mark_callback_answered(query_id):
            try:
                return await make_request(bot, method)
            except Exception:
                _mw_logger.debug("answerCallbackQuery failed (query too old?)", exc_info=True)
                return True
        text = (method.text or "").strip()
        entry = _CALLBACK_REGISTRY.get(query_id)
        chat_id = entry[1] if entry else None
        if text and text not in _SILENT_LATE_ANSWER_TEXTS and chat_id:
            try:
                await bot.send_message(chat_id, text, parse_mode=None)
            except Exception:
                _mw_logger.debug("could not deliver late callback text", exc_info=True)
        return True


# ----------------------------------------------------------------------
# Anti-double-click (3 layers, every role)
#   1. InFlightLockMiddleware: per-user in-flight lock — while one button
#      action of a user is running, further taps are answered with
#      "⏳ Ma'lumotlar yuklanmoqda..." and dropped; an identical text/voice
#      message sent again while the first is still processed is dropped.
#   2. LoadingFeedbackMiddleware: slow buttons (Sheets reads/writes, payments,
#      attendance save, AI confirm...) are answered INSTANTLY with
#      "⏳ Ma'lumotlar yuklanmoqda..." and their inline keyboard is swapped
#      for a single "⏳ Yuklanmoqda..." button, so it cannot be spam-clicked.
#   3. LoadingTouchTrackerRequestMiddleware: if the handler never edited or
#      deleted that message (e.g. it only showed an alert), the original
#      keyboard is restored afterwards — nobody is left with a dead button.
# ----------------------------------------------------------------------

LOADING_ANSWER_TEXT = "⏳ Ma'lumotlar yuklanmoqda..."
LOADING_BUTTON_TEXT = "⏳ Yuklanmoqda..."
LOADING_NOOP_CALLBACK = "loading:noop"
# Late (second) answers with these texts are dropped silently instead of
# being re-sent as a chat message by CallbackAnswerGuardRequestMiddleware.
_SILENT_LATE_ANSWER_TEXTS = {"⏳", "✅", LOADING_ANSWER_TEXT, LOADING_BUTTON_TEXT}
IN_FLIGHT_STALE_SECONDS = 120.0

# Buttons whose handler reads/writes Google Sheets or does other slow work.
SLOW_CALLBACK_PREFIXES: tuple[str, ...] = (
    "ai_mk_confirm:",
    "ai_mk_all:",
    "att_grp:",
    "att_date:",
    "att_sess:",
    "att_now:",
    "att_finish",
    "att_extra:",
    "att_cancel_today:",
    "pay_grp:",
    "pay_stu:",
    "pay_cyc:",
    "pay_confirm:",
    "pay_partial:",
    "pay_revert:",
    "pay_pending_cancel:",
    "pay_fifo:",
    "phist:",
    "fam:pick:",
    "fam:rel:",
    "ann:send",
    "debt_remind_all",
    "debt_view:",
    "groups_info:view:",
    "groups_info:mode:",
    "grp_add:confirm",
    "grp_del_ok:",
    "grp_edit:sched_confirm",
    "full_grp:confirm_all",
    "stu_del_confirm:",
    "stu_mng_grp:",
    "res_grp:",
    "res_restore:",
    "transfer_keep:",
    "topic_save:",
    "topic_bc:",
    "publish_topics:",
    "legacy:save",
    "legacy:paid:",
    "legacy:del:",
    "tch_mgr:list",
    "tch_mgr:del_ok:",
    "adm_mgr:del_ok:",
    "join_approve:",
    "pjoin_ok:",
    "approve_role_change:",
    "yr_roll:go:",
    "money:",
    "ai_mk_amt:",
)


def is_slow_callback(data: Optional[str]) -> bool:
    return bool(data) and str(data).startswith(SLOW_CALLBACK_PREFIXES)


def loading_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=LOADING_BUTTON_TEXT, callback_data=LOADING_NOOP_CALLBACK)]
        ]
    )


# user_id -> monotonic start of the running button action
_IN_FLIGHT_CALLBACKS: dict[int, float] = {}
# (user_id, message content key) -> monotonic start
_IN_FLIGHT_MESSAGES: dict[tuple[int, str], float] = {}


def _message_key(message: Message) -> Optional[str]:
    if message.voice is not None:
        return f"voice:{message.voice.file_unique_id}"
    for media in (message.audio, message.video_note, message.document):
        if media is not None:
            return f"media:{media.file_unique_id}"
    if message.text:
        return f"text:{message.text.strip()}"
    return None


def try_acquire_callback_lock(user_id: int) -> bool:
    import time as _t

    now = _t.monotonic()
    started = _IN_FLIGHT_CALLBACKS.get(user_id)
    if started is not None and now - started < IN_FLIGHT_STALE_SECONDS:
        return False
    _IN_FLIGHT_CALLBACKS[user_id] = now
    return True


def release_callback_lock(user_id: int) -> None:
    _IN_FLIGHT_CALLBACKS.pop(user_id, None)


def try_acquire_message_lock(user_id: int, key: str) -> bool:
    import time as _t

    now = _t.monotonic()
    started = _IN_FLIGHT_MESSAGES.get((user_id, key))
    if started is not None and now - started < IN_FLIGHT_STALE_SECONDS:
        return False
    _IN_FLIGHT_MESSAGES[(user_id, key)] = now
    return True


def release_message_lock(user_id: int, key: str) -> None:
    _IN_FLIGHT_MESSAGES.pop((user_id, key), None)


class InFlightLockMiddleware(BaseMiddleware):
    """Layer 1: one running action per user; duplicates are ignored."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery) and event.from_user:
            user_id = event.from_user.id
            if event.data == LOADING_NOOP_CALLBACK:
                try:
                    await event.answer(LOADING_ANSWER_TEXT)
                except Exception:
                    _mw_logger.debug("loading noop answer failed", exc_info=True)
                return None
            if not try_acquire_callback_lock(user_id):
                _mw_logger.info("[IN_FLIGHT] duplicate tap ignored user=%s data=%r", user_id, event.data)
                try:
                    await event.answer(LOADING_ANSWER_TEXT)
                except Exception:
                    _mw_logger.debug("in-flight answer failed", exc_info=True)
                return None
            try:
                return await handler(event, data)
            finally:
                release_callback_lock(user_id)
        if isinstance(event, Message) and event.from_user:
            key = _message_key(event)
            if key is None:
                return await handler(event, data)
            user_id = event.from_user.id
            if not try_acquire_message_lock(user_id, key):
                _mw_logger.info("[IN_FLIGHT] duplicate message ignored user=%s", user_id)
                return None
            try:
                return await handler(event, data)
            finally:
                release_message_lock(user_id, key)
        return await handler(event, data)


_LOADING_TARGET: "ContextVar[Optional[dict[str, Any]]]" = ContextVar(
    "mishkat_loading_target", default=None
)
_TOUCH_METHODS = (
    "EditMessageText",
    "EditMessageReplyMarkup",
    "EditMessageCaption",
    "EditMessageMedia",
    "DeleteMessage",
)


class LoadingFeedbackMiddleware(BaseMiddleware):
    """Layer 2: instant "⏳" answer + keyboard swap on slow buttons."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, CallbackQuery) or not is_slow_callback(event.data):
            return await handler(event, data)
        try:
            await event.answer(LOADING_ANSWER_TEXT)
        except Exception:
            _mw_logger.debug("loading answer failed", exc_info=True)
        message = event.message
        original = getattr(message, "reply_markup", None) if message is not None else None
        if message is None or not isinstance(message, Message) or original is None:
            return await handler(event, data)
        try:
            await message.edit_reply_markup(reply_markup=loading_markup())
        except Exception:
            _mw_logger.debug("loading keyboard swap failed", exc_info=True)
            return await handler(event, data)
        target = {"chat_id": message.chat.id, "message_id": message.message_id, "touched": False}
        token = _LOADING_TARGET.set(target)
        try:
            return await handler(event, data)
        finally:
            _LOADING_TARGET.reset(token)
            if not target["touched"]:
                try:
                    await message.edit_reply_markup(reply_markup=original)
                except Exception:
                    _mw_logger.debug("could not restore original keyboard", exc_info=True)


class LoadingTouchTrackerRequestMiddleware(BaseRequestMiddleware):
    """Layer 3: notes when the handler edited/deleted the loading message."""

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType,
        bot: Any,
        method: Any,
    ) -> Any:
        target = _LOADING_TARGET.get()
        if target is not None and type(method).__name__ in _TOUCH_METHODS:
            try:
                same_chat = str(getattr(method, "chat_id", "")) == str(target["chat_id"])
                same_msg = int(getattr(method, "message_id", 0) or 0) == int(target["message_id"])
            except (TypeError, ValueError):
                same_chat = same_msg = False
            if same_chat and same_msg:
                target["touched"] = True
        return await make_request(bot, method)


# ----------------------------------------------------------------------
# Outbound message safety net (every bot.send_message in the whole bot)
# ----------------------------------------------------------------------

TELEGRAM_TEXT_LIMIT = 4096
_HTML_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|a|span|tg-spoiler|tg-emoji|blockquote)(?:\s[^>]*)?>",
    re.IGNORECASE,
)


def split_message_text(text: str, limit: int = TELEGRAM_TEXT_LIMIT - 96) -> list[str]:
    """
    Splits a long message into Telegram-sized parts on blank lines first,
    then on single line breaks (HTML tags in this bot never span lines),
    and only as a last resort inside a line.
    """
    text = str(text or "")
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    current = ""
    for block in text.split("\n\n"):
        pieces = [block]
        if len(block) > limit:
            pieces = []
            line_buf = ""
            for line in block.split("\n"):
                while len(line) > limit:
                    if line_buf:
                        pieces.append(line_buf)
                        line_buf = ""
                    pieces.append(line[:limit])
                    line = line[limit:]
                candidate = f"{line_buf}\n{line}" if line_buf else line
                if len(candidate) > limit:
                    pieces.append(line_buf)
                    line_buf = line
                else:
                    line_buf = candidate
            if line_buf:
                pieces.append(line_buf)
        for piece in pieces:
            candidate = f"{current}\n\n{piece}" if current else piece
            if len(candidate) > limit:
                if current:
                    parts.append(current)
                current = piece
            else:
                current = candidate
    if current:
        parts.append(current)
    return [p for p in parts if p.strip()] or [text[:limit]]


def _is_html_parse_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "can't parse entities" in msg or "unsupported start tag" in msg or (
        "parse" in msg and "entit" in msg
    )


class OutboundMessageSafetyRequestMiddleware(BaseRequestMiddleware):
    """
    Wraps every sendMessage request of the bot:
    - texts longer than 4096 chars are split into several messages (the
      keyboard stays on the last one) instead of crashing;
    - Telegram flood limits (RetryAfter) are waited out and retried;
    - a message whose HTML Telegram rejects (stray '<' / '&' from a name) is
      re-sent once as plain text, so it is never dropped because of markup;
    - every final failure is logged with the chat id and Telegram's reason
      and then re-raised, so callers keep their own error handling.
    """

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType,
        bot: Any,
        method: Any,
    ) -> Any:
        import asyncio
        import html as _html

        from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
        from aiogram.methods import SendMessage

        if not isinstance(method, SendMessage):
            return await make_request(bot, method)

        async def _send(m: Any) -> Any:
            plain_done = False
            for _attempt in range(3):
                try:
                    return await make_request(bot, m)
                except TelegramRetryAfter as exc:
                    _mw_logger.warning(
                        "[SEND] flood limit for chat %s, retrying in %ss", m.chat_id, exc.retry_after
                    )
                    await asyncio.sleep(float(exc.retry_after) + 0.5)
                except TelegramBadRequest as exc:
                    if m.parse_mode and not plain_done and _is_html_parse_error(exc):
                        _mw_logger.warning(
                            "[SEND] HTML rejected for chat %s (%s): re-sending as plain text",
                            m.chat_id,
                            exc,
                        )
                        m = m.model_copy(
                            update={
                                "text": _html.unescape(_HTML_TAG_RE.sub("", m.text)),
                                "parse_mode": None,
                                "entities": None,
                            }
                        )
                        plain_done = True
                        continue
                    _mw_logger.warning("[SEND] FAILED for chat %s: %s", m.chat_id, exc)
                    raise
                except Exception as exc:
                    _mw_logger.warning(
                        "[SEND] FAILED for chat %s: %s: %s", m.chat_id, type(exc).__name__, exc
                    )
                    raise
            _mw_logger.warning("[SEND] gave up for chat %s after flood retries", m.chat_id)
            return await make_request(bot, m)

        text = str(method.text or "")
        if len(text) <= TELEGRAM_TEXT_LIMIT:
            return await _send(method)
        chunks = split_message_text(text)
        _mw_logger.info("[SEND] long text (%d chars) split into %d parts for chat %s",
                        len(text), len(chunks), method.chat_id)
        result = None
        for idx, chunk in enumerate(chunks):
            is_last = idx == len(chunks) - 1
            part = method.model_copy(
                update={
                    "text": chunk,
                    "reply_markup": method.reply_markup if is_last else None,
                    "entities": None,
                }
            )
            result = await _send(part)
        return result


# ----------------------------------------------------------------------
# 👁 Kuzatuvchi (observer): read-only guard + centralized message mirroring
# ----------------------------------------------------------------------

_OBSERVER_ALLOWED_TEXTS: set[str] = button_texts("menu_observer_status", "btn_change_lang")
_OBSERVER_ALLOWED_CALLBACKS: tuple[str, ...] = ("set_lang:", "global_cancel_fsm")


class ObserverReadOnlyMiddleware(BaseMiddleware):
    """
    Observers are strictly read-only: in private chats they may only use
    /start, «📊 Kuzatuv holati» and «🌐 Til» (+ the language picker). Every other
    message (text, voice → no AI) or button gets a short read-only notice.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        from app.database import is_observer

        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)
        try:
            observer = await is_observer(user.id)
        except Exception:
            _mw_logger.debug("observer check failed", exc_info=True)
            observer = False
        if not observer:
            return await handler(event, data)

        if isinstance(event, Message):
            if event.chat.type != "private":
                return await handler(event, data)
            text = (event.text or "").strip()
            if text.startswith("/start") or text in _OBSERVER_ALLOWED_TEXTS:
                return await handler(event, data)
            from app.keyboards import observer_menu_kb

            lang = await get_user_lang(user.id)
            await event.answer(
                t("observer_readonly", lang), reply_markup=observer_menu_kb(lang), parse_mode="HTML"
            )
            return None

        if isinstance(event, CallbackQuery):
            if (event.data or "").startswith(_OBSERVER_ALLOWED_CALLBACKS):
                return await handler(event, data)
            lang = await get_user_lang(user.id)
            try:
                await event.answer(_HTML_TAG_RE.sub("", t("observer_readonly", lang))[:190], show_alert=True)
            except Exception:
                _mw_logger.debug("observer callback notice failed", exc_info=True)
            return None

        return await handler(event, data)


# ----------------------------------------------------------------------
# 👨‍🏫 Ustoz: only the 4 core sections (Yo‘qlama, Dars mavzusi, Uyga vazifa,
# To‘lovni tasdiqlash). Admins (also in Ustoz mode) are never restricted.
# ----------------------------------------------------------------------


class TeacherScopeMiddleware(BaseMiddleware):
    """
    Blocks every removed teacher feature for plain teachers: reply buttons of
    the old «➕ Boshqa» / admin / student sections, inline callbacks of the
    student / group / profile / debt panels and their half-finished forms.
    The 4 core flows, /start, 🏠 / ⬅️ / ❌ navigation and AI chat are untouched.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        from app.teacher_scope import (
            is_restricted_teacher,
            is_teacher_blocked_callback,
            is_teacher_blocked_state,
            is_teacher_blocked_text,
        )

        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)

        state: Optional[FSMContext] = data.get("state")
        if isinstance(event, Message):
            if event.chat.type != "private":
                return await handler(event, data)
            text = (event.text or "").strip()
            blocked = is_teacher_blocked_text(text)
            state_name = await state.get_state() if (state is not None and not blocked) else None
            stale_form = bool(
                not text.startswith("/") and is_teacher_blocked_state(state_name)
            )
            if not (blocked or stale_form) or not await is_restricted_teacher(user.id):
                return await handler(event, data)
            from app.keyboards import teacher_menu_kb

            if state is not None:
                await state.clear()
            lang = await get_user_lang(user.id)
            _mw_logger.info("Teacher scope: blocked message %r for user_id=%s", text[:40], user.id)
            await event.answer(
                t("teacher_scope_blocked", lang),
                reply_markup=teacher_menu_kb(lang),
                parse_mode="HTML",
            )
            return None

        if isinstance(event, CallbackQuery):
            if not is_teacher_blocked_callback(event.data) or not await is_restricted_teacher(user.id):
                return await handler(event, data)
            if state is not None:
                state_name = await state.get_state()
                if is_teacher_blocked_state(state_name):
                    await state.clear()
            lang = await get_user_lang(user.id)
            _mw_logger.info(
                "Teacher scope: blocked callback %r for user_id=%s", str(event.data)[:40], user.id
            )
            try:
                await event.answer(t("teacher_scope_blocked_short", lang), show_alert=True)
            except Exception:
                _mw_logger.debug("teacher scope callback notice failed", exc_info=True)
            return None

        return await handler(event, data)


class ObserverMirrorRequestMiddleware(BaseRequestMiddleware):
    """
    Registered FIRST (outermost) on the bot session. After every successful
    outgoing request it hands the request to app.services.observers, which
    mirrors private messages of Ustoz / Talaba / Ota-ona chats to every active
    observer in a background task. The primary delivery is never delayed or
    changed, and mirroring errors never propagate.
    """

    async def __call__(
        self,
        make_request: NextRequestMiddlewareType,
        bot: Any,
        method: Any,
    ) -> Any:
        result = await make_request(bot, method)
        try:
            from app.services.observers import schedule_mirror

            schedule_mirror(bot, method, result)
        except Exception:
            _mw_logger.debug("observer mirror hook failed", exc_info=True)
        return result
