"""The «📱 Mini App» buttons: only in the private chats of Admins."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

from aiogram.types import InlineKeyboardButton, MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from app import config, database
from app.services import delivery

logger = logging.getLogger(__name__)

STATE_KEY = "webapp_menu_buttons"
CHECK_EVERY = 60
LABEL = {"latn": "📱 Mini App", "cyrl": "📱 Мини Апп"}


def inline_button(lang: str) -> Optional[InlineKeyboardButton]:
    if not config.WEBAPP_URL:
        return None
    return InlineKeyboardButton(
        text=LABEL["cyrl" if lang == "cyrl" else "latn"], web_app=WebAppInfo(url=config.WEBAPP_URL)
    )


async def sync_buttons(bot: Any) -> None:
    """
    Every Admin's chat has the button, a former Admin's chat no longer does.
    Always with a chat_id: the default button of all other users is never set.
    """
    try:
        have = dict(json.loads(await database.get_bot_state(STATE_KEY) or "{}"))
    except (ValueError, TypeError):
        have = {}
    want: dict[str, str] = {}
    if config.WEBAPP_URL:
        for uid in await delivery.admin_ids():
            if uid > 0:
                want[str(uid)] = f"{config.WEBAPP_URL}|{await database.get_user_lang(uid)}"
    now = dict(have)
    for uid in {**have, **want}:
        if have.get(uid) == want.get(uid):
            continue
        button: Any = MenuButtonDefault()
        if uid in want:
            lang = "cyrl" if want[uid].endswith("cyrl") else "latn"
            button = MenuButtonWebApp(text=LABEL[lang], web_app=WebAppInfo(url=config.WEBAPP_URL))
        try:
            await bot.set_chat_menu_button(chat_id=int(uid), menu_button=button)
        except Exception as exc:
            logger.warning("[WEBAPP] menu button of %s not changed: %s", uid, exc)
            continue
        if uid in want:
            now[uid] = want[uid]
        else:
            now.pop(uid)
    if now != have:
        await database.set_bot_state(STATE_KEY, json.dumps(now))


async def keep_synced(bot: Any) -> None:
    while True:
        try:
            await sync_buttons(bot)
        except Exception:
            logger.exception("[WEBAPP] menu button check failed")
        await asyncio.sleep(CHECK_EVERY)
