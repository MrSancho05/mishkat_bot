"""
🧾 «📎 Chek biriktirish» -> Cheklar topic -> «✅ Pul tushdi» / «❌ Pul tushmadi».

Student / parent (own student only) or Admin:
  rcpt:start:{sid} -> photo / PDF -> (amount, when Gemini could not read it)
  -> month checkboxes (oldest first, strictly up to the paid amount) -> 📤 Yuborish.
Card owner / Admin in the Cheklar topic: pay_ok:{id} / pay_no:{id}.

This router is included BEFORE the AI media router: a PDF sent while waiting
for the receipt file must not be taken as a voice / document AI command.
"""

from __future__ import annotations

import html
import logging
from typing import Any, Optional

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import database
from app.services import payment_receipts as R
from app.services.fin_texts import money
from app.services.money_input import parse_money_exact
from app.states import ReceiptStates

logger = logging.getLogger(__name__)
router = Router(name="receipts")

MAX_TARGET_BUTTONS = 8

UI = {
    "latn": {
        "ask_file": (
            "📎 <b>To‘lov cheki</b>\n\n🎓 Talaba: <code>{name}</code>\n📚 Guruh: <b>{group}</b>\n\n"
            "Chek rasmini (skrinshot) yoki PDF faylini yuboring."
        ),
        "need_file": "Iltimos, chekni rasm yoki PDF fayl ko‘rinishida yuboring.",
        "reading": "⏳ Chek o‘qilmoqda…",
        "ask_amount": (
            "💰 Chekdagi summani aniqlab bo‘lmadi.\n"
            "To‘langan summani yozing (masalan: <code>425000</code>)."
        ),
        "bad_amount": "Summani raqam bilan yozing (masalan: <code>425000</code>).",
        "skip_amount": "⏭ Summasiz yuborish",
        "choose": (
            "🧾 <b>Chek ma'lumotlari</b>\n\n🎓 Talaba: <code>{name}</code>\n"
            "💰 Summa: <b>{amount}</b>\n📅 Chek sanasi: <b>{date}</b>\n\n"
            "🗂 Qaysi oy(lar) uchun? Eng eski oydan boshlab belgilang:"
        ),
        "no_debt": "\n\n✅ Ochiq qarz yo‘q — summa avansga o‘tkaziladi.",
        "advance": "\n➕ Avansga: <b>+{amount}</b>",
        "unknown": "aniqlanmadi",
        "send": "📤 Yuborish",
        "cancel": "❌ Bekor qilish",
        "cancelled": "Bekor qilindi.",
        "sent": (
            "✅ Chek yuborildi (#{id}).\n"
            "Karta egasi pul tushganini tasdiqlagach, to‘lov avtomatik yoziladi."
        ),
        "send_failed": "⚠️ Chek saqlandi (#{id}), lekin Cheklar bo‘limiga yuborib bo‘lmadi. Admin xabardor qilinadi.",
        "denied": "Bu talaba uchun chek yuborish huquqingiz yo‘q.",
        "not_found": "Talaba topilmadi.",
        "btn": "📎 Chek biriktirish",
        "btn_hint": "🧾 To‘lov qildingizmi? Chekni shu yerga biriktiring:",
        "expired": "Sessiya eskirdi. «📎 Chek biriktirish» tugmasini qayta bosing.",
    },
    "cyrl": {
        "ask_file": (
            "📎 <b>Тўлов чеки</b>\n\n🎓 Талаба: <code>{name}</code>\n📚 Гуруҳ: <b>{group}</b>\n\n"
            "Чек расмини (скриншот) ёки PDF файлини юборинг."
        ),
        "need_file": "Илтимос, чекни расм ёки PDF файл кўринишида юборинг.",
        "reading": "⏳ Чек ўқилмоқда…",
        "ask_amount": (
            "💰 Чекдаги суммани аниқлаб бўлмади.\n"
            "Тўланган суммани ёзинг (масалан: <code>425000</code>)."
        ),
        "bad_amount": "Суммани рақам билан ёзинг (масалан: <code>425000</code>).",
        "skip_amount": "⏭ Суммасиз юбориш",
        "choose": (
            "🧾 <b>Чек маълумотлари</b>\n\n🎓 Талаба: <code>{name}</code>\n"
            "💰 Сумма: <b>{amount}</b>\n📅 Чек санаси: <b>{date}</b>\n\n"
            "🗂 Қайси ой(лар) учун? Энг эски ойдан бошлаб белгиланг:"
        ),
        "no_debt": "\n\n✅ Очиқ қарз йўқ — сумма авансга ўтказилади.",
        "advance": "\n➕ Авансга: <b>+{amount}</b>",
        "unknown": "аниқланмади",
        "send": "📤 Юбориш",
        "cancel": "❌ Бекор қилиш",
        "cancelled": "Бекор қилинди.",
        "sent": (
            "✅ Чек юборилди (#{id}).\n"
            "Карта эгаси пул тушганини тасдиқлагач, тўлов автоматик ёзилади."
        ),
        "send_failed": "⚠️ Чек сақланди (#{id}), лекин Чеклар бўлимига юбориб бўлмади. Админ хабардор қилинади.",
        "denied": "Бу талаба учун чек юбориш ҳуқуқингиз йўқ.",
        "not_found": "Талаба топилмади.",
        "btn": "📎 Чек бириктириш",
        "btn_hint": "🧾 Тўлов қилдингизми? Чекни шу ерга бириктиринг:",
        "expired": "Сессия эскирди. «📎 Чек бириктириш» тугмасини қайта босинг.",
    },
}


def ui(key: str, lang: str = "latn", **kw: Any) -> str:
    text = UI["cyrl" if lang == "cyrl" else "latn"][key]
    return text.format(**kw) if kw else text


def _chat_ids(student: dict[str, Any]) -> set[int]:
    out: set[int] = set()
    for col in ("Talaba_Chat_ID", "Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
        try:
            out.add(int(str(student.get(col) or "").strip()))
        except ValueError:
            continue
    return out


async def can_submit(user_id: int, student: dict[str, Any]) -> bool:
    """Admin, the student themselves, or one of the student's parents."""
    from app.handlers import payments as P

    if int(user_id) in _chat_ids(student):
        return True
    return bool(await P._is_admin(int(user_id)))


def entry_kb(students: list[dict[str, Any]], lang: str = "latn") -> Optional[InlineKeyboardMarkup]:
    rows = []
    for s in students:
        sid = str(s.get("Talaba_ID") or "").strip()
        if not sid:
            continue
        label = ui("btn", lang)
        if len(students) > 1:
            label = f"{label} — {str(s.get('F.I.O.') or sid).strip()[:30]}"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"rcpt:start:{sid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def send_entry_buttons(message: Message, students: list[dict[str, Any]], lang: str) -> None:
    """«📎 Chek biriktirish» under the student / parent payments view."""
    kb = entry_kb(students, lang)
    if kb is None:
        return
    try:
        await message.answer(ui("btn_hint", lang), reply_markup=kb)
    except Exception:
        logger.warning("[RECEIPT] entry buttons failed", exc_info=True)


def _cancel_kb(lang: str, skip: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if skip:
        rows.append([InlineKeyboardButton(text=ui("skip_amount", lang), callback_data="rcpt:skipamt")])
    rows.append([InlineKeyboardButton(text=ui("cancel", lang), callback_data="rcpt:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("rcpt:start:"))
async def cb_receipt_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    sid = (callback.data or "").split(":", 2)[2].strip()
    from app.sheets import get_sheets_manager

    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student:
        await callback.answer(ui("not_found", lang), show_alert=True)
        return
    if not await can_submit(callback.from_user.id, student):
        await callback.answer(ui("denied", lang), show_alert=True)
        return
    group_name = str(student.get("Guruh") or "").strip()
    name = str(student.get("F.I.O.") or sid).strip()
    await state.clear()
    await state.set_state(ReceiptStates.waiting_file)
    await state.update_data(rcpt_sid=sid, rcpt_group=group_name, rcpt_name=name)
    await callback.answer()
    await callback.message.answer(
        ui("ask_file", lang, name=html.escape(name), group=html.escape(group_name or "—")),
        reply_markup=_cancel_kb(lang),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "rcpt:cancel")
async def cb_receipt_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    if str(await state.get_state() or "").startswith("ReceiptStates"):
        await state.clear()
    await callback.answer(ui("cancelled", lang))
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await callback.message.answer(ui("cancelled", lang))


@router.message(ReceiptStates.waiting_file, F.photo | F.document)
async def msg_receipt_file(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await database.get_user_lang(message.from_user.id)
    if message.photo:
        file_id, file_type, mime = message.photo[-1].file_id, "photo", "image/jpeg"
    else:
        doc = message.document
        mime = str(doc.mime_type or "")
        if not (mime.startswith("image/") or mime == "application/pdf"):
            await message.answer(ui("need_file", lang), reply_markup=_cancel_kb(lang))
            return
        file_id, file_type = doc.file_id, "document"
    wait = await message.answer(ui("reading", lang))
    from app.services.receipt_ocr import extract_receipt

    detected = await extract_receipt(message.bot, file_id, file_type, mime)
    try:
        await wait.delete()
    except Exception:
        pass
    await state.update_data(rcpt_file_id=file_id, rcpt_file_type=file_type, rcpt_detected=detected)
    if detected.get("detected_amount"):
        await state.update_data(rcpt_amount=int(detected["detected_amount"]))
        await _show_targets(message, state, lang, edit=False)
        return
    await state.set_state(ReceiptStates.waiting_amount)
    await message.answer(ui("ask_amount", lang), reply_markup=_cancel_kb(lang, skip=True), parse_mode="HTML")


@router.message(ReceiptStates.waiting_file)
async def msg_receipt_not_file(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await database.get_user_lang(message.from_user.id)
    await message.answer(ui("need_file", lang), reply_markup=_cancel_kb(lang))


@router.message(ReceiptStates.waiting_amount, F.text)
async def msg_receipt_amount(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await database.get_user_lang(message.from_user.id)
    amount = parse_money_exact(message.text or "")
    if amount is not None and 0 < amount < 1000:
        amount *= 1000  # "425" -> 425,000 so'm
    if not amount:
        await message.answer(ui("bad_amount", lang), reply_markup=_cancel_kb(lang, skip=True), parse_mode="HTML")
        return
    await state.update_data(rcpt_amount=int(amount))
    await _show_targets(message, state, lang, edit=False)


@router.callback_query(F.data == "rcpt:skipamt")
async def cb_receipt_skip_amount(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    if await state.get_state() != ReceiptStates.waiting_amount.state:
        await callback.answer(ui("expired", lang), show_alert=True)
        return
    await callback.answer()
    await state.update_data(rcpt_amount=None)
    await _show_targets(callback.message, state, lang, edit=True)


async def _queue_views(group_name: str, sid: str) -> list[dict[str, Any]]:
    from app.services import debt_queue

    queue = await debt_queue.load_queue(group_name, sid)
    return [R.target_view(i) for i in queue["items"] if int(i.get("due") or 0) > 0]


def _plan(data: dict[str, Any]) -> dict[str, Any]:
    items = list(data.get("rcpt_items") or [])
    count = data.get("rcpt_count")
    return R.resolve_targets(items, data.get("rcpt_amount"), count=count)


def _targets_kb(data: dict[str, Any], lang: str) -> InlineKeyboardMarkup:
    items = list(data.get("rcpt_items") or [])
    selected = len(_plan(data)["targets"])
    rows = []
    for idx, item in enumerate(items[:MAX_TARGET_BUTTONS]):
        mark = "☑️" if idx < selected else "⬜️"
        span = f" ({item['start']}–{item['end']})" if item.get("start") else ""
        text = f"{mark} {item['label']}{span} · {money(item['due'], lang)}"
        rows.append([InlineKeyboardButton(text=text[:64], callback_data=f"rcpt:tg:{idx}")])
    rows.append([
        InlineKeyboardButton(text=ui("send", lang), callback_data="rcpt:send"),
        InlineKeyboardButton(text=ui("cancel", lang), callback_data="rcpt:cancel"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _summary(data: dict[str, Any], lang: str) -> str:
    plan = _plan(data)
    detected = data.get("rcpt_detected") or {}
    amount = plan["amount"]
    date_txt = html.escape(str(detected.get("detected_date") or "")) or ui("unknown", lang)
    if detected.get("is_old_date"):
        date_txt += " ⚠️"
    text = ui(
        "choose", lang,
        name=html.escape(str(data.get("rcpt_name") or "")),
        amount=money(amount, lang) if amount else ui("unknown", lang),
        date=date_txt,
    )
    if not data.get("rcpt_items"):
        text += ui("no_debt", lang)
    elif plan["surplus"] > 0:
        text += ui("advance", lang, amount=money(plan["surplus"], lang))
    return text


async def _show_targets(message: Message, state: FSMContext, lang: str, edit: bool) -> None:
    data = await state.get_data()
    items = await _queue_views(str(data.get("rcpt_group") or ""), str(data.get("rcpt_sid") or ""))
    await state.update_data(rcpt_items=items, rcpt_count=None)
    await state.set_state(ReceiptStates.choosing_targets)
    data = await state.get_data()
    text, kb = _summary(data, lang), _targets_kb(data, lang)
    if edit:
        try:
            await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
            return
        except Exception:
            pass
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(ReceiptStates.choosing_targets, F.data.startswith("rcpt:tg:"))
async def cb_receipt_toggle(callback: CallbackQuery, state: FSMContext) -> None:
    """FIFO checkboxes: ticking month k selects months 1..k (the newest month
    stays locked until older ones are paid); unticking the last one shrinks."""
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    data = await state.get_data()
    try:
        idx = int((callback.data or "").split(":")[2])
    except (IndexError, ValueError):
        await callback.answer()
        return
    selected = len(_plan(data)["targets"])
    count = idx if idx + 1 == selected and idx > 0 else idx + 1
    await state.update_data(rcpt_count=count)
    data = await state.get_data()
    await callback.answer()
    try:
        await callback.message.edit_text(_summary(data, lang), reply_markup=_targets_kb(data, lang), parse_mode="HTML")
    except Exception:
        logger.debug("[RECEIPT] toggle edit failed", exc_info=True)


@router.callback_query(F.data == "rcpt:send")
async def cb_receipt_send(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    if await state.get_state() != ReceiptStates.choosing_targets.state:
        await callback.answer(ui("expired", lang), show_alert=True)
        return
    data = await state.get_data()
    from app.sheets import get_sheets_manager

    sid = str(data.get("rcpt_sid") or "")
    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student or not await can_submit(callback.from_user.id, student):
        await state.clear()
        await callback.answer(ui("denied", lang), show_alert=True)
        return
    await state.clear()
    await callback.answer()
    receipt = await R.submit_receipt(
        callback.bot,
        student=student,
        group_name=str(data.get("rcpt_group") or student.get("Guruh") or ""),
        plan=_plan(data),
        detected=data.get("rcpt_detected") or {},
        file_id=str(data.get("rcpt_file_id") or ""),
        file_type=str(data.get("rcpt_file_type") or ""),
        submitted_by=callback.from_user.id,
        submitted_by_name=callback.from_user.full_name or "",
    )
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    key = "sent" if receipt.get("log_message_id") else "send_failed"
    await callback.message.answer(ui(key, lang, id=receipt.get("id")))


# ----------------------------------------------------------------------
# Cheklar topic: ✅ Pul tushdi / ❌ Pul tushmadi
# ----------------------------------------------------------------------


def _receipt_id(data: Optional[str]) -> Optional[int]:
    try:
        return int(str(data or "").split(":", 1)[1])
    except (IndexError, ValueError):
        return None


@router.callback_query(F.data.startswith("pay_ok:"))
async def cb_pay_ok(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    if not await R.can_decide(callback.from_user.id):
        await callback.answer(R.tx("denied"), show_alert=True)
        return
    receipt_id = _receipt_id(callback.data)
    if receipt_id is None:
        await callback.answer()
        return
    res = await R.confirm_receipt(
        callback.bot, receipt_id, callback.from_user.id, callback.from_user.full_name or ""
    )
    if res.get("ok"):
        await callback.answer(R.tx("btn_ok"))
    elif res.get("reason") == "already":
        await callback.answer(R.tx("already"), show_alert=True)
    elif res.get("reason") == "dates_missing":
        await callback.answer(R.tx("dates_missing"), show_alert=True)
    else:
        await callback.answer(R.tx("failed"), show_alert=True)


@router.callback_query(F.data.startswith("pay_no:"))
async def cb_pay_no(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    if not await R.can_decide(callback.from_user.id):
        await callback.answer(R.tx("denied"), show_alert=True)
        return
    receipt_id = _receipt_id(callback.data)
    if receipt_id is None:
        await callback.answer()
        return
    res = await R.reject_receipt(
        callback.bot, receipt_id, callback.from_user.id, callback.from_user.full_name or ""
    )
    if res.get("ok"):
        await callback.answer(R.tx("btn_no"))
    else:
        await callback.answer(R.tx("already"), show_alert=True)
