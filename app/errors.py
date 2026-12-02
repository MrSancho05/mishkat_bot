"""
Global safety net: any exception that escapes a handler is logged with its
traceback, and the user gets a short localized message instead of silence or
a raw (English) error text.
"""

import logging

from aiogram.enums import ChatType
from aiogram.types import ErrorEvent

from app.database import get_user_lang
from app.locales import t

logger = logging.getLogger(__name__)


async def on_unhandled_error(event: ErrorEvent) -> bool:
    update = event.update
    logger.exception(
        "Unhandled error in update %s", getattr(update, "update_id", "?"), exc_info=event.exception
    )
    try:
        if update.callback_query is not None and update.callback_query.from_user:
            cq = update.callback_query
            lang = await get_user_lang(cq.from_user.id)
            try:
                await cq.answer(t("error_friendly", lang), show_alert=True)
            except Exception:
                if cq.message is not None:
                    await cq.message.answer(t("error_friendly", lang))
        elif (
            update.message is not None
            and update.message.from_user
            and update.message.chat.type == ChatType.PRIVATE
        ):
            lang = await get_user_lang(update.message.from_user.id)
            await update.message.answer(t("error_friendly", lang))
    except Exception:
        logger.debug("Could not deliver the friendly error message", exc_info=True)
    return True
