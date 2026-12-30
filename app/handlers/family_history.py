"""
📜 To'lov tarixi viewer (Admin student card, Talaba, Ota-ona and linked
family bot users) and the 🔗 Ota–Bola family-link flow (after ➕ Talaba
qo'shish, from the student card, edit role / unlink).
"""

from __future__ import annotations

import html
import logging
from typing import Any, Optional

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import database
from app.database import get_user, get_user_lang
from app.handlers import payments as P
from app.services import family_links, payment_history, payment_ops
from app.services.fin_texts import (
    RELATION_ORDER,
    ft,
    money,
    relation_debt_title,
    relation_icon,
    relation_label,
)
from app.sheets import get_sheets_manager
from app.states import FamilyLinkStates

logger = logging.getLogger(__name__)
router = Router(name="family_history")


def _chat_id(val: Any) -> Optional[int]:
    try:
        cid = int(str(val or "").strip())
    except (TypeError, ValueError):
        return None
    return cid if cid > 0 else None


async def _is_admin(user_id: int) -> bool:
    from app.handlers.payments import _is_admin as payments_is_admin

    return await payments_is_admin(user_id)


async def can_view_history(user_id: int, student_id: str) -> bool:
    """Admin; the student themself; a parent of the student; a linked relative."""
    sid = str(student_id or "").strip()
    if not sid:
        return False
    if await _is_admin(user_id):
        return True
    user = await get_user(user_id)
    if user and str(user.get("linked_student_id") or "").strip() == sid:
        return True
    for link in await family_links.links_for_student(sid):
        if _chat_id(link.get("target_telegram_id")) == int(user_id):
            return True
    try:
        student = await get_sheets_manager().a_get_student_by_id(sid)
    except Exception:
        student = None
    if student:
        for col in ("Talaba_Chat_ID", "Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
            if _chat_id(student.get(col)) == int(user_id):
                return True
    return False


def _history_kb(
    student_id: str, page: int, pages: int, ctx: str, lang: str, payments: tuple = ()
) -> Optional[InlineKeyboardMarkup]:
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text=ft("hist_prev", lang), callback_data=f"phist:{student_id}:{page - 1}:{ctx}:e"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text=ft("hist_next", lang), callback_data=f"phist:{student_id}:{page + 1}:{ctx}:e"))
    # ↩️ One button per payment still in force (newest first).
    rows = [
        [InlineKeyboardButton(
            text=_revert_label(payment, lang), callback_data=f"prev:ask:{student_id}:{payment.key}"
        )]
        for payment in payments[:REVERT_BUTTONS]
    ]
    if nav:
        rows.append(nav)
    if ctx == "c":
        rows.append([InlineKeyboardButton(text=ft("hist_back", lang), callback_data=f"legacy:card:{student_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def history_view(
    viewer_id: int, student_id: str, page: int = 0, ctx: str = "s"
) -> tuple[str, Optional[InlineKeyboardMarkup]]:
    """(text, keyboard) of one history page, or the denied notice."""
    lang = await get_user_lang(viewer_id)
    if not await can_view_history(viewer_id, student_id):
        return ft("hist_denied", lang), None
    student = None
    try:
        student = await get_sheets_manager().a_get_student_by_id(student_id)
    except Exception:
        logger.warning("Student lookup failed for history %s", student_id, exc_info=True)
    rows = await database.list_payment_history(student_id, limit=1)
    name = str((student or {}).get("F.I.O.") or (rows[0].get("student_name") if rows else "") or student_id)
    group = str((student or {}).get("Guruh") or (rows[0].get("group_name") if rows else "") or "")
    text, page, pages = await payment_history.render_history(
        student_id, name, lang, page=page, group_name=group
    )
    payments: list = []
    if ctx == "c" and await P._is_admin(viewer_id):
        try:
            payments = await payment_ops.visible_payments(viewer_id, student_id)
        except Exception:
            logger.exception("Could not list the cancellable payments of %s", student_id)
    return text, _history_kb(student_id, page, pages, ctx, lang, tuple(payments))


REVERT_BUTTONS = 6


def _revert_label(payment: "payment_ops.Payment", lang: str) -> str:
    word = "Бекор қилиш" if lang == "cyrl" else "Bekor qilish"
    return f"↩️ {word}: {money(payment.amount, lang)} · {payment.when[:10] or payment.period(lang)}"


@router.callback_query(F.data.startswith("prev:"))
async def cb_payment_revert_one(callback: CallbackQuery) -> None:
    """↩️ in 📜 To‘lov tarixi: ask (amount + date), then cancel that payment."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await P._is_admin(user_id):
        await callback.answer(payment_ops.tx("no_permission", lang), show_alert=True)
        return
    _, step, sid, key = (callback.data or "").split(":", 3)
    back = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=ft("hist_back", lang), callback_data=f"legacy:card:{sid}")
    ]])
    if step == "ask":
        account = await payment_ops.load_account(sid)
        payment = next((p for p in await payment_ops.active_payments(sid, account) if p.key == key), None)
        if payment is None:
            await callback.answer(payment_ops.tx("gone", lang), show_alert=True)
            return
        cy = lang == "cyrl"
        linked = await payment_ops.linked_payments(sid, payment)
        await callback.message.edit_text(
            payment_ops.confirm_text(account.name, payment, lang, linked),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="✅ Ҳа, бекор қилиш" if cy else "✅ Ha, bekor qilish",
                    callback_data=f"prev:yes:{sid}:{key}",
                ),
                InlineKeyboardButton(
                    text="❌ Йўқ" if cy else "❌ Yo‘q", callback_data=f"phist:{sid}:0:c"
                ),
            ]]),
            parse_mode="HTML",
        )
        await callback.answer()
        return
    await callback.answer("⏳")
    result = await payment_ops.revert_payment(
        callback.bot, user_id, callback.from_user.full_name or str(user_id), sid, key
    )
    await callback.message.edit_text(
        payment_ops.revert_text(result, lang), reply_markup=back, parse_mode="HTML"
    )


@router.callback_query(F.data.startswith("phist:"))
async def cb_payment_history(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    parts = (callback.data or "").split(":")
    sid = parts[1] if len(parts) > 1 else ""
    try:
        page = int(parts[2]) if len(parts) > 2 else 0
    except ValueError:
        page = 0
    ctx = parts[3] if len(parts) > 3 else "s"
    text, kb = await history_view(callback.from_user.id, sid, page, ctx)
    try:
        if ctx == "c" or (len(parts) > 4 and parts[4] == "e"):
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        else:
            await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


# ----------------------------------------------------------------------
# 💳 To'lov va qarzlar: family block + history buttons (Talaba / Ota-ona)
# ----------------------------------------------------------------------


async def family_payments_block(
    user_id: int, own_students: list[dict[str, Any]], lang: str
) -> tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Separate debts of the viewer's own record(s) and of every linked relative:
      👤 Sizning qarzingiz (Ali): 400,000 so'm
      👨‍👦 Otangizning qarzi (Otabek): 850,000 so'm
      💰 Jami oilaviy qarzdorlik: 1,250,000 so'm
    plus one 📜 history button per person. Text is "" without family links.
    """
    from app.debt_view import compute_debt_details_map

    links = await family_links.links_for_target(user_id)
    sheets = get_sheets_manager()
    relatives: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for link in links:
        try:
            stu = await sheets.a_get_student_by_id(str(link.get("student_id") or ""))
        except Exception:
            stu = None
        relatives.append((link, stu or {
            "Talaba_ID": link.get("student_id"),
            "F.I.O.": link.get("student_name"),
            "Guruh": link.get("group_name"),
        }))

    buttons: list[list[InlineKeyboardButton]] = []
    seen: set[str] = set()
    user = await get_user(user_id)
    is_student_view = bool(user and str(user.get("role") or "") == "student")
    for stu in own_students:
        sid = str(stu.get("Talaba_ID") or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        label = (
            ft("hist_btn_mine", lang)
            if is_student_view and len(own_students) == 1
            else ft("hist_btn_child", lang, name=str(stu.get("F.I.O.") or sid)[:24])
        )
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"phist:{sid}:0:s")])
    for link, stu in relatives:
        sid = str(stu.get("Talaba_ID") or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        name = str(stu.get("F.I.O.") or link.get("student_name") or sid)
        buttons.append([InlineKeyboardButton(
            text=ft("hist_btn_child", lang, name=name[:24]), callback_data=f"phist:{sid}:0:s"
        )])
    kb = InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
    if not relatives:
        return "", kb

    try:
        details = await compute_debt_details_map(
            sheets, [s for s in own_students] + [stu for _l, stu in relatives if stu.get("Guruh")]
        )
    except Exception:
        logger.exception("Family debt computation failed for %s", user_id)
        details = {}
    lines = [ft("fam_view_header", lang), ""]
    total = 0
    for stu in own_students:
        sid = str(stu.get("Talaba_ID") or "").strip()
        amount = int((details.get(sid) or {}).get("total_sum") or 0)
        total += amount
        lines.append(ft("fam_view_own", lang, name=html.escape(str(stu.get("F.I.O.") or sid)), summa=money(amount, lang)))
    for link, stu in relatives:
        sid = str(stu.get("Talaba_ID") or "").strip()
        amount = int((details.get(sid) or {}).get("total_sum") or 0)
        if not details.get(sid):
            legacy = await database.get_legacy_debts(sid)
            amount = sum(int(r.get("amount") or 0) for r in legacy)
        total += amount
        name = html.escape(str(stu.get("F.I.O.") or link.get("student_name") or sid))
        lines.append(
            ft(
                "fam_view_rel",
                lang,
                icon=relation_icon(str(link.get("relation_key") or "")),
                title=relation_debt_title(
                    str(link.get("relation_key") or "other"),
                    str(link.get("relation_label") or ""),
                    name,
                    lang,
                ),
                summa=money(amount, lang),
            )
        )
    lines += ["", ft("fam_view_total", lang, summa=money(total, lang))]
    return "\n".join(lines), kb


async def send_family_payments_block(
    message: Message, user_id: int, own_students: list[dict[str, Any]], lang: str
) -> None:
    """Follow-up message of 💳 To'lov va qarzlar (never breaks the main view)."""
    try:
        text, kb = await family_payments_block(user_id, own_students, lang)
    except Exception:
        logger.exception("Family payments block failed for %s", user_id)
        return
    if not text and kb is None:
        return
    await message.answer(text or "📜", reply_markup=kb, parse_mode="HTML")


# ----------------------------------------------------------------------
# 🔗 Ota–Bola linking (Admin)
# ----------------------------------------------------------------------


def _cancel_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=ft("fam_btn_cancel", lang), callback_data="fam:cancel")]]
    )


def relation_kb(prefix: str, lang: str) -> InlineKeyboardMarkup:
    """7 preset relations + ✍️ Boshqa (custom). prefix = 'fam:rel:<sid>:<tid>' / 'fam:erel:<id>'."""
    buttons = [
        InlineKeyboardButton(text=relation_label(key, "", lang), callback_data=f"{prefix}:{key}")
        for key in RELATION_ORDER
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text=ft("fam_btn_custom", lang), callback_data=f"{prefix}:other")])
    rows.append([InlineKeyboardButton(text=ft("fam_btn_cancel", lang), callback_data="fam:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _student(sid: str) -> Optional[dict[str, Any]]:
    try:
        return await get_sheets_manager().a_get_student_by_id(sid)
    except Exception:
        logger.warning("Student lookup failed for %s", sid, exc_info=True)
        return None


async def create_link(
    bot: Any,
    actor_id: int,
    student_id: str,
    target_id: int,
    relation_key: str,
    relation_custom: str = "",
) -> Optional[dict[str, Any]]:
    """Shared by the buttons and the AI executor: saves the link + notifies the target."""
    student = await _student(student_id)
    if not student:
        return None
    link = await database.add_family_link(
        student_id,
        int(target_id),
        relation_key,
        relation_custom if relation_key == "other" else relation_label(relation_key, "", "latn"),
        student_name=str(student.get("F.I.O.") or ""),
        group_name=str(student.get("Guruh") or ""),
        created_by=actor_id,
    )
    await family_links.notify_link_created(bot, link)
    return link


async def _link_done_text(link: dict[str, Any], lang: str, key: str = "fam_linked") -> str:
    target_name = await family_links.target_display_name(int(link.get("target_telegram_id") or 0))
    return ft(
        key,
        lang,
        student_name=html.escape(str(link.get("student_name") or link.get("student_id") or "")),
        target_name=html.escape(target_name),
        relation=html.escape(
            relation_label(str(link.get("relation_key") or ""), str(link.get("relation_label") or ""), lang)
        ),
    )


def _back_to_card_kb(sid: str, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=ft("hist_back", lang), callback_data=f"legacy:card:{sid}")]]
    )


@router.callback_query(F.data == "fam:later")
async def cb_family_later(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.debug("Could not drop the add-student keyboard", exc_info=True)
    await callback.message.answer(ft("fam_later_done", lang))
    await callback.answer()


@router.callback_query(F.data == "fam:cancel")
async def cb_family_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if str(await state.get_state() or "").startswith("FamilyLinkStates"):
        await state.clear()
    try:
        await callback.message.edit_text(ft("fam_btn_cancel", lang))
    except Exception:
        await callback.message.answer(ft("fam_btn_cancel", lang))
    await callback.answer()


@router.callback_query(F.data.startswith("fam:start:"))
async def cb_family_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(ft("fam_denied", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 2)[2].strip()
    student = await _student(sid)
    if not student:
        await callback.answer(ft("fam_not_found", lang), show_alert=True)
        return
    await state.set_state(FamilyLinkStates.searching_target)
    await state.update_data(fam_sid=sid, fam_link_id=None)
    await callback.message.answer(
        ft("fam_search_prompt", lang, student_name=html.escape(str(student.get("F.I.O.") or sid))),
        reply_markup=_cancel_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(FamilyLinkStates.searching_target, F.text)
async def msg_family_search(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await state.clear()
        await message.answer(ft("fam_denied", lang))
        return
    data = await state.get_data()
    sid = str(data.get("fam_sid") or "")
    found = await family_links.search_bot_users(message.text or "")
    if not found:
        await message.answer(ft("fam_search_none", lang), reply_markup=_cancel_kb(lang))
        return
    rows = []
    for user in found:
        roles = "/".join(
            {"student": "Talaba", "parent": "Ota-ona"}.get(r, r)
            if lang != "cyrl" else {"student": "Талаба", "parent": "Ота-она"}.get(r, r)
            for r in user.get("roles") or []
            if r in {"student", "parent"}
        )
        rows.append([InlineKeyboardButton(
            text=f"{str(user.get('full_name') or user.get('telegram_id'))[:30]} · {roles}",
            callback_data=f"fam:pick:{sid}:{user['telegram_id']}",
        )])
    rows.append([InlineKeyboardButton(text=ft("fam_btn_cancel", lang), callback_data="fam:cancel")])
    await message.answer(ft("fam_search_results", lang), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("fam:pick:"))
async def cb_family_pick_target(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(ft("fam_denied", lang), show_alert=True)
        return
    try:
        _, _, sid, tid = (callback.data or "").split(":", 3)
        target_id = int(tid)
    except ValueError:
        await callback.answer(ft("fam_not_found", lang), show_alert=True)
        return
    student = await _student(sid)
    if not student:
        await callback.answer(ft("fam_not_found", lang), show_alert=True)
        return
    await state.update_data(fam_sid=sid, fam_tid=target_id)
    target_name = await family_links.target_display_name(target_id)
    await callback.message.edit_text(
        ft(
            "fam_pick_relation",
            lang,
            student_name=html.escape(str(student.get("F.I.O.") or sid)),
            target_name=html.escape(target_name),
        ),
        reply_markup=relation_kb(f"fam:rel:{sid}:{target_id}", lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("fam:rel:"))
async def cb_family_relation(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(ft("fam_denied", lang), show_alert=True)
        return
    try:
        _, _, sid, tid, key = (callback.data or "").split(":", 4)
        target_id = int(tid)
    except ValueError:
        await callback.answer(ft("fam_not_found", lang), show_alert=True)
        return
    if key == "other":
        await state.set_state(FamilyLinkStates.entering_custom_relation)
        await state.update_data(fam_sid=sid, fam_tid=target_id, fam_link_id=None)
        await callback.message.answer(ft("fam_custom_prompt", lang), reply_markup=_cancel_kb(lang))
        await callback.answer()
        return
    link = await create_link(callback.bot, callback.from_user.id, sid, target_id, key)
    if str(await state.get_state() or "").startswith("FamilyLinkStates"):
        await state.clear()
    if not link:
        await callback.answer(ft("fam_not_found", lang), show_alert=True)
        return
    await callback.message.edit_text(
        await _link_done_text(link, lang), reply_markup=_back_to_card_kb(sid, lang), parse_mode="HTML"
    )
    await callback.answer()


@router.message(FamilyLinkStates.entering_custom_relation, F.text)
async def msg_family_custom_relation(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await state.clear()
        await message.answer(ft("fam_denied", lang))
        return
    label = (message.text or "").strip()
    if not (2 <= len(label) <= 30) or label.startswith("/"):
        await message.answer(ft("fam_custom_invalid", lang), reply_markup=_cancel_kb(lang))
        return
    label = label[0].upper() + label[1:]
    data = await state.get_data()
    await state.clear()
    link_id = data.get("fam_link_id")
    if link_id:
        await database.update_family_link_relation(int(link_id), "other", label)
        link = await database.get_family_link(int(link_id)) or {}
        await message.answer(
            await _link_done_text(link, lang, "fam_updated"),
            reply_markup=_back_to_card_kb(str(link.get("student_id") or ""), lang),
            parse_mode="HTML",
        )
        return
    sid = str(data.get("fam_sid") or "")
    link = await create_link(message.bot, message.from_user.id, sid, int(data.get("fam_tid") or 0), "other", label)
    if not link:
        await message.answer(ft("fam_not_found", lang))
        return
    await message.answer(
        await _link_done_text(link, lang), reply_markup=_back_to_card_kb(sid, lang), parse_mode="HTML"
    )


async def _manage_view(sid: str, lang: str) -> tuple[str, InlineKeyboardMarkup]:
    student = await _student(sid)
    name = str((student or {}).get("F.I.O.") or sid)
    links = await family_links.links_for_student(sid)
    lines = [ft("fam_links_title", lang, student_name=html.escape(name)), ""]
    rows: list[list[InlineKeyboardButton]] = []
    if not links:
        lines.append(ft("fam_links_none", lang))
    for link in links:
        target_name = await family_links.target_display_name(int(link.get("target_telegram_id") or 0))
        rel = relation_label(str(link.get("relation_key") or ""), str(link.get("relation_label") or ""), lang)
        lines.append(ft("fam_links_line", lang, target_name=html.escape(target_name), relation=html.escape(rel)))
        rows.append([
            InlineKeyboardButton(text=f"{ft('fam_btn_change', lang)}: {target_name[:16]}", callback_data=f"fam:edit:{link['id']}"),
            InlineKeyboardButton(text=ft("fam_btn_unlink", lang), callback_data=f"fam:del:{link['id']}"),
        ])
    rows.append([InlineKeyboardButton(text=ft("fam_btn_link", lang), callback_data=f"fam:start:{sid}")])
    rows.append([InlineKeyboardButton(text=ft("hist_back", lang), callback_data=f"legacy:card:{sid}")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("fam:manage:"))
async def cb_family_manage(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(ft("fam_denied", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 2)[2].strip()
    text, kb = await _manage_view(sid, lang)
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("fam:edit:"))
async def cb_family_edit(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(ft("fam_denied", lang), show_alert=True)
        return
    try:
        link_id = int((callback.data or "").split(":", 2)[2])
    except ValueError:
        await callback.answer()
        return
    link = await database.get_family_link(link_id)
    if not link:
        await callback.answer(ft("fam_not_found", lang), show_alert=True)
        return
    target_name = await family_links.target_display_name(int(link["target_telegram_id"]))
    await callback.message.edit_text(
        ft(
            "fam_pick_relation",
            lang,
            student_name=html.escape(str(link.get("student_name") or link.get("student_id"))),
            target_name=html.escape(target_name),
        ),
        reply_markup=relation_kb(f"fam:erel:{link_id}", lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("fam:erel:"))
async def cb_family_edit_relation(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(ft("fam_denied", lang), show_alert=True)
        return
    try:
        _, _, link_id_raw, key = (callback.data or "").split(":", 3)
        link_id = int(link_id_raw)
    except ValueError:
        await callback.answer()
        return
    if key == "other":
        await state.set_state(FamilyLinkStates.entering_custom_relation)
        await state.update_data(fam_link_id=link_id)
        await callback.message.answer(ft("fam_custom_prompt", lang), reply_markup=_cancel_kb(lang))
        await callback.answer()
        return
    await database.update_family_link_relation(link_id, key, relation_label(key, "", "latn"))
    link = await database.get_family_link(link_id) or {}
    await callback.message.edit_text(
        await _link_done_text(link, lang, "fam_updated"),
        reply_markup=_back_to_card_kb(str(link.get("student_id") or ""), lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("fam:del:"))
async def cb_family_unlink(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(ft("fam_denied", lang), show_alert=True)
        return
    try:
        link_id = int((callback.data or "").split(":", 2)[2])
    except ValueError:
        await callback.answer()
        return
    link = await database.get_family_link(link_id)
    if not link:
        await callback.answer(ft("fam_not_found", lang), show_alert=True)
        return
    await database.delete_family_link(link_id)
    target_name = await family_links.target_display_name(int(link["target_telegram_id"]))
    text, kb = await _manage_view(str(link["student_id"]), lang)
    notice = ft(
        "fam_unlinked",
        lang,
        student_name=html.escape(str(link.get("student_name") or link.get("student_id"))),
        target_name=html.escape(target_name),
    )
    await callback.message.edit_text(f"{notice}\n\n{text}", reply_markup=kb, parse_mode="HTML")
    await callback.answer()

