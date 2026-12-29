"""
🧪 The gate of demo mode (app.services.demo_mode): registered before every other
middleware, so nothing a demo viewer sends reaches a real handler — no form, no
receipt, no AI, no write. Only the role picker passes through.

It also serves «🔙 Adminga qaytish» and /admin, which always bring a real Admin
back to the Admin menu. Private chats only: group and «Cheklar» buttons are
untouched.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from app import database
from app.db_conn import connect as db_connect
from app.keyboards import get_main_menu_kb, main_admin_role_switch_kb
from app.locales import button_texts
from app.services import demo_mode as D
from app.services import role_switch

logger = logging.getLogger(__name__)

PAY_TEXTS = button_texts("tab_family_pay")
STUDY_TEXTS = button_texts("tab_family_study")
PROFILE_TEXTS = button_texts("tab_profile")
HOME_TEXTS = button_texts("btn_home") | {"/start", "/menu"}
ROLE_TEXTS = button_texts("btn_role_switch")
WRITE_TEXTS = button_texts("btn_attach_receipt")
# Real buttons a demo viewer may still press: the role picker and a read-only view.
PASS_CALLBACKS = ("main_role:", "debt_rem_view:")
SCREENS = {
    "pay:short": D.payments_screen,
    "pay:full": lambda ctx: D.payments_screen(ctx, full=True),
    "study": D.study_screen,
    "schedule": D.schedule_screen,
    "group": D.group_screen,
    "profile": D.profile_screen,
    "me": D.me_screen,
}


def _is_exit(text: str) -> bool:
    return text in D.BACK_ADMIN_TEXTS or text.split("@")[0].split(" ")[0] == "/admin"


def _plain(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


async def exit_to_admin(message: Message, user: Any, state: Any) -> None:
    """Clears the role override (and with it demo mode): the Admin menu again."""
    from app.handlers.start import _welcome_menu_text, _with_signature
    from app.sheets import get_sheets_manager

    D.forget(user.id)
    if state is not None:
        await state.clear()
    async with db_connect(database.DB_PATH) as db:
        await db.execute("UPDATE users SET active_role = 'admin' WHERE telegram_id = ?;", (user.id,))
        await db.commit()
    lang = await database.get_user_lang(user.id)
    greeting = await _welcome_menu_text(user.id, user.full_name or "Admin", "admin", lang, get_sheets_manager())
    await message.answer(
        _with_signature(greeting, lang), reply_markup=get_main_menu_kb("admin", lang), parse_mode="HTML"
    )


async def send_home(message: Message, ctx: D.ViewerContext) -> None:
    await message.answer(D.home(ctx), reply_markup=D.keyboard(ctx.role, ctx.lang), parse_mode="HTML")


async def _on_message(message: Message, ctx: D.ViewerContext) -> None:
    text = (message.text or "").strip()
    screen = next(
        (build for labels, build in (
            (PAY_TEXTS, D.payments_screen), (STUDY_TEXTS, D.study_screen), (PROFILE_TEXTS, D.profile_screen),
        ) if text in labels),
        None,
    )
    if screen is not None:
        body, kb = screen(ctx)
        await message.answer(body, reply_markup=kb, parse_mode="HTML")
    elif not text or text in WRITE_TEXTS:  # a file, voice, contact...: nothing is read or kept
        await message.answer(D.framed(ctx, D.tx("no_write", ctx.lang)), parse_mode="HTML")
    elif text in HOME_TEXTS or text.split(" ")[0] in HOME_TEXTS:
        await send_home(message, ctx)
    else:
        await message.answer(D.framed(ctx, D.tx("no_write", ctx.lang)), parse_mode="HTML",
                             reply_markup=D.keyboard(ctx.role, ctx.lang))


async def _edit(message: Any, text: str, kb: Any) -> None:
    try:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception as exc:
        if "not modified" not in str(exc).lower():
            logger.warning("[DEMO] edit failed", exc_info=True)


async def _on_callback(callback: CallbackQuery, ctx: D.ViewerContext) -> None:
    action = str(callback.data or "")
    action = action[len(D.CALLBACK):] if action.startswith(D.CALLBACK) else ""
    if callback.message is None or action not in {*SCREENS, "lang", "roles"}:
        # "write" and every real button: simulated, never executed.
        await callback.answer(_plain(D.tx("no_write", ctx.lang)), show_alert=True)
        return
    if action == "lang":
        D.set_lang(ctx.user_id, "latn" if ctx.lang == "cyrl" else "cyrl")
        ctx = await D.get_effective_viewer_context(ctx.user_id)
        await _edit(callback.message, *D.profile_screen(ctx))
        await send_home(callback.message, ctx)  # the tabs in the new script
    elif action == "roles":
        roles = await role_switch.switchable_roles(ctx.user_id)
        await _edit(callback.message, D.framed(ctx, D.tx("roles", ctx.lang)),
                    main_admin_role_switch_kb(ctx.role, ctx.lang, roles))
    else:
        await _edit(callback.message, *SCREENS[action](ctx))
    await callback.answer()


class DemoModeMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        message = event if isinstance(event, Message) else getattr(event, "message", None)
        chat = getattr(message, "chat", None)
        if user is None or user.is_bot or getattr(chat, "type", "") != "private":
            return await handler(event, data)

        is_message = isinstance(event, Message)
        payload = str((event.text if is_message else event.data) or "").strip()
        wants_exit = _is_exit(payload) if is_message else payload == D.CALLBACK + "exit"
        if wants_exit and await role_switch.is_real_admin(user.id):
            if not is_message:
                await event.answer()
            return await exit_to_admin(message, user, data.get("state"))

        ctx = await D.get_effective_viewer_context(user.id)
        if not ctx.demo:
            if not is_message and payload.startswith(D.CALLBACK):
                return await event.answer(D.tx("ended", ctx.lang), show_alert=True)
            return await handler(event, data)
        if is_message:
            if payload in ROLE_TEXTS:
                return await handler(event, data)
            return await _on_message(event, ctx)
        if payload.startswith(PASS_CALLBACKS):
            return await handler(event, data)
        return await _on_callback(event, ctx)
