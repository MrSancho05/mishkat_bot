"""
In-place navigation of the inline hubs (📋 Bugun, 💳 To'lovlar, 📚 O'quv, ...).

``HubMessage`` lets an existing message handler draw its screen INSIDE the hub
card instead of posting a new message: its first plain ``answer()`` edits the
card. ``HubBackRequestMiddleware`` then keeps a "⬅️ Orqaga" on every later edit
of that card that would otherwise be a dead end ("❌ Bekor qilindi", a result).
"""

from __future__ import annotations

import logging
import re
from collections import OrderedDict
from typing import Any, Optional

from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.locales import t

logger = logging.getLogger(__name__)

_LIMIT = 5000
# (chat_id, message_id) -> callback_data of the hub screen it belongs to.
_CARDS: "OrderedDict[tuple[int, int], str]" = OrderedDict()

_EXIT_DATA_RE = re.compile(r"(cancel|close|back)(_menu)?(__)?$|:root$")
_EDIT_KEYS = {"parse_mode", "entities", "disable_web_page_preview", "link_preview_options"}


def remember(message: Any, back: str) -> None:
    try:
        key = (int(message.chat.id), int(message.message_id))
    except (AttributeError, TypeError, ValueError):
        return
    _CARDS[key] = back
    _CARDS.move_to_end(key)
    while len(_CARDS) > _LIMIT:
        _CARDS.popitem(last=False)


def forget(message: Any) -> None:
    """The card shows a hub's own screen again, which has all its buttons."""
    try:
        _CARDS.pop((int(message.chat.id), int(message.message_id)), None)
    except (AttributeError, TypeError, ValueError):
        return


def back_of(chat_id: Any, message_id: Any) -> Optional[str]:
    try:
        return _CARDS.get((int(chat_id), int(message_id)))
    except (TypeError, ValueError):
        return None


def _is_exit(button: InlineKeyboardButton) -> bool:
    """A "⬅️ Orqaga" / "❌ Bekor qilish" navigation button (never "❌ Vali")."""
    if button.text.startswith(("⬅️", "🔙")):
        return True
    return button.text.startswith("❌") and bool(_EXIT_DATA_RE.search(str(button.callback_data or "")))


def with_back(
    markup: Optional[InlineKeyboardMarkup], back: str, lang: str, replace: bool = False
) -> InlineKeyboardMarkup:
    """
    ``markup`` plus "⬅️ Orqaga" -> ``back``. A screen that already has its own way
    out keeps it; with ``replace`` (first screen of a section) the hub button
    takes its place.
    """
    rows = [list(row) for row in (markup.inline_keyboard if markup else [])]
    if any(_is_exit(b) for row in rows for b in row):
        if not replace:
            return markup  # type: ignore[return-value]
        rows = [kept for row in rows if (kept := [b for b in row if not _is_exit(b)])]
    rows.append([InlineKeyboardButton(text=t("btn_back", lang), callback_data=back)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


class HubMessage:
    """The hub card as seen by an ordinary ``@router.message`` handler."""

    def __init__(
        self,
        base: Any,
        user: Any,
        back: str,
        lang: str,
        text: str = "",
        top: Optional[list[list[InlineKeyboardButton]]] = None,
        title: str = "",
        bottom: Optional[list[list[InlineKeyboardButton]]] = None,
    ) -> None:
        self._base, self._back, self._lang = base, back, lang
        self._top, self._bottom, self._title = top or [], bottom or [], title
        self._drawn = False
        self.from_user = user
        self.text = text

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)

    def _markup(self, markup: Any, replace: bool) -> InlineKeyboardMarkup:
        rows = [*self._top, *(markup.inline_keyboard if markup else []), *self._bottom]
        return with_back(InlineKeyboardMarkup(inline_keyboard=rows), self._back, self._lang, replace)

    def _text(self, text: str) -> str:
        return f"{self._title}\n\n{text}" if self._title else text

    async def answer(self, text: str = "", reply_markup: Any = None, **kwargs: Any) -> Any:
        inline = reply_markup is None or isinstance(reply_markup, InlineKeyboardMarkup)
        if self._drawn or not inline:
            return await self._base.answer(text, reply_markup=reply_markup, **kwargs)
        self._drawn = True
        markup = self._markup(reply_markup, replace=True)
        remember(self._base, self._back)
        try:
            await self._base.edit_text(
                self._text(text), reply_markup=markup,
                **{k: v for k, v in kwargs.items() if k in _EDIT_KEYS},
            )
        except Exception as exc:
            if "not modified" not in str(exc).lower():
                logger.debug("hub card edit failed: sending a new one", exc_info=True)
                self._base = await self._base.answer(self._text(text), reply_markup=markup, **kwargs)
                remember(self._base, self._back)
        return self

    async def edit_text(self, text: str = "", reply_markup: Any = None, **kwargs: Any) -> Any:
        self._drawn = True
        remember(self._base, self._back)
        await self._base.edit_text(
            self._text(text), reply_markup=self._markup(reply_markup, replace=False), **kwargs
        )
        return self


class HubCallback:
    """``callback`` with other data / message, for calling an existing handler."""

    def __init__(self, base: Any, data: str, message: Any = None) -> None:
        self._base = base
        self.data = data
        self.message = message if message is not None else base.message

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


class HubBackRequestMiddleware(BaseRequestMiddleware):
    """Outgoing: an edited hub card never loses its way back."""

    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Any, method: Any) -> Any:
        if type(method).__name__ == "EditMessageText":
            back = back_of(getattr(method, "chat_id", None), getattr(method, "message_id", None))
            markup = getattr(method, "reply_markup", None)
            if back and not str(method.text or "").startswith("⏳"):
                try:
                    from app.database import get_user_lang

                    lang = await get_user_lang(int(method.chat_id))
                    method = method.model_copy(update={"reply_markup": with_back(markup, back, lang)})
                except Exception:
                    logger.debug("hub back button failed", exc_info=True)
        return await make_request(bot, method)
