"""
"Oxiriga 000 qo'shilsinmi?" answers for EVERY money input of the bot.

money_input.ask_add_zeros() stores the pending action (kind + context + the
FSM state it belongs to) and sends [✅ Ha, 300,000 so'm] [🔹 Yo'q, 300 so'm].
This router turns the tap into the chosen amount and hands it to the resolver
registered for that kind (payments, group/course fees, legacy debts, AI), so
the original action finishes at once without retyping anything.
"""

import html
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from app.database import get_user_lang
from app.services import money_input

logger = logging.getLogger(__name__)

router = Router(name="money_input")


@router.callback_query(F.data.startswith(money_input.CALLBACK_PREFIX))
async def cb_money_choice(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    parsed = money_input.parse_choice_callback(callback.data or "")
    pending = money_input.peek_pending(parsed[0]) if parsed else None
    expired = pending is None or pending.user_id != user_id
    if not expired and pending.state is not None and await state.get_state() != pending.state:
        # The flow moved on (cancelled / amount typed again): never apply twice.
        money_input.pop_pending(parsed[0], user_id)
        expired = True
    resolver = money_input.get_resolver(pending.kind) if not expired else None
    if expired or resolver is None:
        await callback.answer(
            money_input.EXPIRED_TEXTS.get(lang, money_input.EXPIRED_TEXTS["latn"]), show_alert=True
        )
        if callback.message:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                logger.debug("could not drop stale money keyboard", exc_info=True)
        return
    token, add_zeros = parsed
    pending = money_input.pop_pending(token, user_id)
    if pending is None:
        await callback.answer()
        return
    amount = money_input.chosen_amount(pending, add_zeros)
    await callback.answer()
    if callback.message:
        chosen = money_input.CHOSEN_TEXTS.get(lang, money_input.CHOSEN_TEXTS["latn"]).format(
            amount=html.escape(money_input.format_uzs(amount, lang), quote=False)
        )
        try:
            await callback.message.edit_text(chosen, parse_mode="HTML")
        except Exception:
            logger.debug("could not mark the money choice", exc_info=True)
    logger.info("[MONEY] user=%s kind=%s amount=%s", user_id, pending.kind, amount)
    await resolver(
        target=callback.message,
        state=state,
        user=callback.from_user,
        lang=lang,
        amount=amount,
        context=pending.context,
    )
