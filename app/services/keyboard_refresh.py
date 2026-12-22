"""
🔄 Zero-/start reply keyboard refresh.

Every user's bottom (reply) keyboard is the main menu of their current role
(Admin / Ustoz / Talaba / Ota-ona / Kuzatuvchi). When a deploy changes those
buttons, users would keep the old keyboard until they pressed /start. This
module keeps them in sync automatically:

* ``compute_keyboard_signature(role, markup)``: short SHA-256 of the role and
  the exact button labels / layout;
* SQLite ``user_keyboard_state.last_kb_sig``: the signature last delivered to
  each user (written after every successful main-keyboard send);
* ``refresh_all_keyboards(bot)`` (startup): ONE silent message with the new
  keyboard to every user whose stored signature differs — unchanged keyboards
  never send anything, blocked users are skipped, sends are rate limited and
  never mirrored to Kuzatuvchi;
* ``KeyboardRefreshMiddleware`` + ``KeyboardRefreshRequestMiddleware``
  (interaction): when a stale user (no form in progress) taps anything, the
  first plain reply the bot sends them carries the fresh keyboard; every main
  keyboard a handler sends is recorded.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import time
from typing import Any, Awaitable, Callable, Optional

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import (
    BaseRequestMiddleware,
    NextRequestMiddlewareType,
)
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import ReplyKeyboardMarkup, TelegramObject

from app import database
from app.locales import t
from app.services.role_switch import with_role_switch_row

logger = logging.getLogger(__name__)

MAIN_ROLES = ("admin", "teacher", "student", "parent", "observer")
SEND_DELAY = 0.05
FRESH_TTL = 600.0

# user_id -> (monotonic time, signature) of users verified to be in sync.
_FRESH: dict[int, tuple[float, str]] = {}
# Per update: {"chat_id", "role", "markup", "sig", "done"} for a stale user.
_PENDING: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "keyboard_refresh_pending", default=None
)


def compute_keyboard_signature(role: str, markup: ReplyKeyboardMarkup) -> str:
    """Short (16 hex) SHA-256 of the role + the button labels and layout."""
    rows = [[str(getattr(btn, "text", btn)) for btn in row] for row in (markup.keyboard or [])]
    payload = json.dumps(
        {
            "role": str(role or ""),
            "rows": rows,
            "resize": bool(getattr(markup, "resize_keyboard", False)),
            "persistent": bool(getattr(markup, "is_persistent", False)),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


async def _resolve_role(user_id: int) -> Optional[str]:
    try:
        if await database.is_observer(user_id):
            return "observer"
    except Exception:
        logger.debug("observer check failed for %s", user_id, exc_info=True)
    user = await database.get_user(user_id) or {}
    role = str(user.get("active_role") or user.get("role") or "").strip()
    if role in MAIN_ROLES:
        return role
    from app.services.observers import is_admin_account

    if await is_admin_account(user_id):
        return "admin"
    return None


async def expected_keyboard(user_id: int) -> Optional[tuple[str, ReplyKeyboardMarkup, str]]:
    """(role, current main keyboard, its signature) or None (guest / unknown)."""
    from app.keyboards import get_main_menu_kb

    role = await _resolve_role(int(user_id))
    if role is None:
        return None
    lang = await database.get_user_lang(int(user_id))
    dual = False
    if role in {"student", "parent"}:
        try:
            dual = await database.has_dual_student_parent_role(int(user_id))
        except Exception:
            dual = False
    markup = get_main_menu_kb(role, lang, has_dual_role=dual)
    # Includes the "🔄 Rolni almashtirish" row, so gaining / losing it is a change.
    markup = await with_role_switch_row(user_id, markup)
    return role, markup, compute_keyboard_signature(role, markup)


async def mark_sent(user_id: int, role: str, sig: str) -> None:
    await database.set_keyboard_sig(int(user_id), sig, role)
    _FRESH[int(user_id)] = (time.monotonic(), sig)


async def stale_keyboard(user_id: int) -> Optional[tuple[str, ReplyKeyboardMarkup, str]]:
    """The expected keyboard when the user's stored signature is outdated, else None."""
    uid = int(user_id)
    cached = _FRESH.get(uid)
    if cached and time.monotonic() - cached[0] < FRESH_TTL:
        return None
    expected = await expected_keyboard(uid)
    if expected is None:
        return None
    role, markup, sig = expected
    if await database.get_keyboard_sig(uid) == sig:
        _FRESH[uid] = (time.monotonic(), sig)
        return None
    return role, markup, sig


def clear_cache() -> None:
    _FRESH.clear()


# ----------------------------------------------------------------------
# Startup refresh
# ----------------------------------------------------------------------


async def _send_silent(bot: Any, user_id: int, text: str, markup: ReplyKeyboardMarkup) -> None:
    try:
        await bot.send_message(chat_id=user_id, text=text, reply_markup=markup, disable_notification=True)
    except TelegramRetryAfter as exc:
        await asyncio.sleep(float(exc.retry_after) + 0.5)
        await bot.send_message(chat_id=user_id, text=text, reply_markup=markup, disable_notification=True)


async def refresh_all_keyboards(bot: Any, delay: float = SEND_DELAY) -> dict[str, int]:
    """
    One silent "🔄 Bot yangilandi" message with the current keyboard to every
    user whose stored signature differs. Returns {"checked", "sent", "unchanged",
    "failed"}. Never raises; never mirrored to Kuzatuvchi.
    """
    stats = {"checked": 0, "sent": 0, "unchanged": 0, "failed": 0}
    if bot is None:
        return stats
    from app.config import ADMIN_IDS
    from app.services import observers

    try:
        user_ids = await database.list_keyboard_user_ids()
    except Exception:
        logger.exception("[KB_REFRESH] user listing failed")
        return stats
    for aid in ADMIN_IDS:
        if int(aid) > 0 and int(aid) not in user_ids:
            user_ids.append(int(aid))

    # A digest scope with no entries: every mirror copy is suppressed.
    async with observers.digest_scope(bot):
        for uid in user_ids:
            stats["checked"] += 1
            try:
                expected = await expected_keyboard(uid)
                if expected is None:
                    continue
                role, markup, sig = expected
                if await database.get_keyboard_sig(uid) == sig:
                    stats["unchanged"] += 1
                    _FRESH[uid] = (time.monotonic(), sig)
                    continue
                lang = await database.get_user_lang(uid)
                await _send_silent(bot, uid, t("kb_refreshed_notice", lang), markup)
                await mark_sent(uid, role, sig)
                stats["sent"] += 1
            except TelegramForbiddenError:
                stats["failed"] += 1
                logger.info("[KB_REFRESH] %s blocked the bot: skipped", uid)
            except Exception:
                stats["failed"] += 1
                logger.warning("[KB_REFRESH] refresh for %s failed: skipped", uid, exc_info=True)
            if delay:
                await asyncio.sleep(delay)
    logger.info(
        "[KB_REFRESH] checked=%s sent=%s unchanged=%s failed=%s",
        stats["checked"], stats["sent"], stats["unchanged"], stats["failed"],
    )
    return stats


# ----------------------------------------------------------------------
# Interaction refresh
# ----------------------------------------------------------------------


def _private_user_id(event: TelegramObject) -> Optional[int]:
    user = getattr(event, "from_user", None)
    msg = event if hasattr(event, "chat") else getattr(event, "message", None)
    chat = getattr(msg, "chat", None)
    if user is None or chat is None or getattr(chat, "type", "") != "private":
        return None
    return int(user.id)


class KeyboardRefreshMiddleware(BaseMiddleware):
    """
    Update outer middleware (messages + callbacks): a stale user with no form
    in progress gets the fresh main keyboard on the first plain reply.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        pending = None
        try:
            uid = _private_user_id(event)
            if uid is not None and data.get("raw_state") is None:
                stale = await stale_keyboard(uid)
                if stale is not None:
                    role, markup, sig = stale
                    pending = {"chat_id": uid, "role": role, "markup": markup, "sig": sig, "done": False}
        except Exception:
            logger.debug("keyboard staleness check failed", exc_info=True)
        if pending is None:
            return await handler(event, data)
        token = _PENDING.set(pending)
        try:
            return await handler(event, data)
        finally:
            _PENDING.reset(token)


def _chat_int(raw: Any) -> Optional[int]:
    try:
        cid = int(str(raw))
    except (TypeError, ValueError):
        return None
    return cid if cid > 0 else None


class KeyboardRefreshRequestMiddleware(BaseRequestMiddleware):
    """
    Outgoing (bot.session) middleware, registered BEFORE the main-admin role
    switch decoration so it sees the plain main keyboard:
    * a plain SendMessage to a stale user (see KeyboardRefreshMiddleware)
      carries the fresh keyboard;
    * every successfully delivered main keyboard is recorded in SQLite.
    """

    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Any, method: Any) -> Any:
        if type(method).__name__ != "SendMessage":
            return await make_request(bot, method)
        chat_id = _chat_int(getattr(method, "chat_id", None))
        pending = _PENDING.get()
        attached: Optional[dict[str, Any]] = None
        if chat_id is not None and pending and not pending["done"] and pending["chat_id"] == chat_id:
            if getattr(method, "reply_markup", None) is None:
                try:
                    method = method.model_copy(update={"reply_markup": pending["markup"]})
                    attached = pending
                except Exception:
                    logger.debug("could not attach refreshed keyboard", exc_info=True)
            pending["done"] = True
        result = await make_request(bot, method)
        if chat_id is None:
            return result
        try:
            if attached is not None:
                await mark_sent(chat_id, attached["role"], attached["sig"])
            else:
                markup = getattr(method, "reply_markup", None)
                if isinstance(markup, ReplyKeyboardMarkup):
                    expected = await expected_keyboard(chat_id)
                    if expected is not None:
                        role, _m, sig = expected
                        markup = await with_role_switch_row(chat_id, markup)
                        if compute_keyboard_signature(role, markup) == sig:
                            await mark_sent(chat_id, role, sig)
        except Exception:
            logger.debug("keyboard signature recording failed", exc_info=True)
        return result


__all__ = [
    "KeyboardRefreshMiddleware",
    "KeyboardRefreshRequestMiddleware",
    "clear_cache",
    "compute_keyboard_signature",
    "expected_keyboard",
    "mark_sent",
    "refresh_all_keyboards",
    "stale_keyboard",
]
