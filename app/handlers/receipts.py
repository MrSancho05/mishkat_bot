"""
🧾 «📎 Chek biriktirish» -> Cheklar topic -> «✅ Pul tushdi» / «❌ Pul tushmadi».

Student / parent (own student only), Admin, 👁 Kuzatuvchi or the group's Ustoz:
  rcpt:start:{sid} -> photo / PDF -> (amount, when Gemini could not read it)
  -> month checkboxes (oldest first, strictly up to the paid amount) -> 📤 Yuborish.
«📎 Chek biriktirish» of the menu: rcpt:menu -> rcpt:grp:{group} -> rcpt:stu:{sid}.
A photo / PDF sent straight to the bot: the same picker as a REPLY to that file.
  The file is read back from the replied message, so an open form is not touched
  until a student is chosen and several receipts in a row never get mixed up.
Card owner / Admin in the Cheklar topic: pay_ok:{id} / pay_no:{id}.

This router is included BEFORE the AI media router: a PDF sent while waiting
for the receipt file must not be taken as a voice / document AI command.
"""

from __future__ import annotations

import asyncio
import html
import logging
import uuid
from collections import OrderedDict
from typing import Any, Optional

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatType
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app import database
from app.keyboards import groups_inline_kb, students_list_kb
from app.locales import button_texts, t
from app.services import payment_receipts as R
from app.services.fin_texts import money
from app.services.money_input import parse_money_exact
from app.states import ReceiptStates

logger = logging.getLogger(__name__)
router = Router(name="receipts")

MAX_TARGET_BUTTONS = 8
ATTACH_TEXTS = button_texts("btn_attach_receipt")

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
        "is_receipt": "🧾 <b>Bu to‘lov chekimi? Qaysi talaba uchun?</b>",
        "who": "📎 <b>Chek biriktirish</b>\n\nQaysi talaba uchun?",
        "who_group": "📚 Guruh: <b>{group}</b>\n\n🎓 Qaysi talaba uchun?",
        "picked": "🧾 Chek: <code>{name}</code> — <b>{group}</b>",
        "empty_group": "Bu guruhda talaba yo‘q.",
        "admin_only": "❌ Sizda ushbu buyruqdan foydalanish huquqi yo‘q.",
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
        "is_receipt": "🧾 <b>Бу тўлов чекими? Қайси талаба учун?</b>",
        "who": "📎 <b>Чек бириктириш</b>\n\nҚайси талаба учун?",
        "who_group": "📚 Гуруҳ: <b>{group}</b>\n\n🎓 Қайси талаба учун?",
        "picked": "🧾 Чек: <code>{name}</code> — <b>{group}</b>",
        "empty_group": "Бу гуруҳда талаба йўқ.",
        "admin_only": "❌ Сизда ушбу буйруқдан фойдаланиш ҳуқуқи йўқ.",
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


async def _sees_all_groups(user_id: int) -> bool:
    from app.handlers import payments as P

    return bool(await P._is_admin(int(user_id))) or await database.is_observer(user_id)


async def _can_open_group(user_id: int, group_name: str) -> bool:
    from app.handlers import payments as P

    return await _sees_all_groups(user_id) or bool(await P._can_manage_group(int(user_id), group_name))


async def _linked_sid(user_id: int) -> str:
    """The student a Talaba / Ota-ona account is tied to in SQLite (may be "")."""
    db_user = await database.get_user(int(user_id)) or {}
    if str(db_user.get("role") or "") not in {"student", "parent"}:
        return ""
    return str(db_user.get("linked_student_id") or "").strip()


async def can_submit(user_id: int, student: dict[str, Any]) -> bool:
    """The student, one of their parents, Admin, Kuzatuvchi or the group's Ustoz.
    Submitting only creates a pending receipt; deciding stays with the card owner."""
    if int(user_id) in _chat_ids(student):
        return True
    sid = str(student.get("Talaba_ID") or "").strip()
    if sid and sid == await _linked_sid(user_id):
        return True
    return await _can_open_group(user_id, str(student.get("Guruh") or ""))


async def _submit_scope(user_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(own students / children, groups a staff member may pick from)."""
    from app.handlers import payments as P
    from app.sheets import get_sheets_manager

    mine, children = await asyncio.to_thread(
        P._find_role_linked_students_sync, int(user_id), await _linked_sid(user_id) or None
    )
    own = {str(s.get("Talaba_ID") or "").strip(): s for s in [*mine, *children]}
    if await _sees_all_groups(user_id):
        groups = await asyncio.to_thread(get_sheets_manager().get_all_groups)
    else:
        _ok, groups = await P._get_authorized_groups(int(user_id))
    return list(own.values()), groups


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


# ----------------------------------------------------------------------
# File helpers + draft bookkeeping
# ----------------------------------------------------------------------


def receipt_media(message: Any) -> Optional[tuple[str, str, str]]:
    """(file_id, "photo" | "document", mime) of a photo / image file / PDF."""
    photo = getattr(message, "photo", None)
    if photo:
        return photo[-1].file_id, "photo", "image/jpeg"
    doc = getattr(message, "document", None)
    if doc is None:
        return None
    mime = str(getattr(doc, "mime_type", "") or "").lower()
    if str(getattr(doc, "file_name", "") or "").lower().endswith(".pdf"):
        mime = "application/pdf"  # some apps share PDFs as application/octet-stream
    if mime == "application/pdf" or mime.startswith("image/"):
        return doc.file_id, "document", mime
    return None


_SEEN_ALBUMS: "OrderedDict[tuple[int, str], None]" = OrderedDict()


def _repeats_album(message: Message) -> bool:
    """True for the 2nd, 3rd… file of one album: an album is asked about once."""
    album = getattr(message, "media_group_id", None)
    if not album:
        return False
    key = (int(message.from_user.id), str(album))
    if key in _SEEN_ALBUMS:
        return True
    _SEEN_ALBUMS[key] = None
    while len(_SEEN_ALBUMS) > 500:
        _SEEN_ALBUMS.popitem(last=False)
    return False


async def _begin_draft(state: FSMContext, student: dict[str, Any]) -> tuple[str, str]:
    sid = str(student.get("Talaba_ID") or "").strip()
    group_name = str(student.get("Guruh") or "").strip()
    name = str(student.get("F.I.O.") or sid).strip()
    await state.clear()
    await state.set_state(ReceiptStates.waiting_file)
    await state.update_data(
        rcpt_sid=sid, rcpt_group=group_name, rcpt_name=name, rcpt_token=uuid.uuid4().hex
    )
    return name, group_name


async def _remember_view(state: FSMContext, message: Any) -> None:
    """The message whose buttons belong to the current draft."""
    await state.update_data(rcpt_view=getattr(message, "message_id", None))


def _other_view(callback: CallbackQuery, data: dict[str, Any]) -> bool:
    """True when the button is on a message of an older / another receipt."""
    current = data.get("rcpt_view")
    pressed = getattr(callback.message, "message_id", None)
    return current is not None and pressed is not None and current != pressed


async def _drop_buttons(message: Any) -> None:
    try:
        await message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.debug("[RECEIPT] keyboard removal failed", exc_info=True)


async def _ask_file(message: Any, state: FSMContext, lang: str, name: str, group_name: str) -> None:
    sent = await message.answer(
        ui("ask_file", lang, name=html.escape(name), group=html.escape(group_name or "—")),
        reply_markup=_cancel_kb(lang),
        parse_mode="HTML",
    )
    await _remember_view(state, sent)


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
    from_payment = str(await state.get_state() or "").startswith("PaymentStates")
    name, group_name = await _begin_draft(state, student)
    await callback.answer()
    if from_payment:
        # The payment form was just closed: its other buttons would do nothing.
        await _drop_buttons(callback.message)
    await _ask_file(callback.message, state, lang, name, group_name)


@router.callback_query(F.data == "rcpt:cancel")
async def cb_receipt_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    if str(await state.get_state() or "").startswith("ReceiptStates") and not _other_view(
        callback, await state.get_data()
    ):
        await state.clear()
    await callback.answer(ui("cancelled", lang))
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await callback.message.answer(ui("cancelled", lang))


async def _process_file(message: Any, state: FSMContext, lang: str, media: tuple[str, str, str]) -> None:
    """File -> Gemini reading (best effort) -> amount question or month picker."""
    file_id, file_type, mime = media
    token = (await state.get_data()).get("rcpt_token")
    wait = await message.answer(ui("reading", lang))
    from app.services.receipt_ocr import extract_receipt

    try:
        detected = await extract_receipt(message.bot, file_id, file_type, mime)
    except Exception:
        logger.warning("[RECEIPT] reading failed", exc_info=True)
        detected = {}
    try:
        await wait.delete()
    except Exception:
        logger.debug("[RECEIPT] progress message not deleted", exc_info=True)
    if (await state.get_data()).get("rcpt_token") != token:
        return  # cancelled, or another receipt was started meanwhile
    await state.update_data(rcpt_file_id=file_id, rcpt_file_type=file_type, rcpt_detected=detected)
    if detected.get("detected_amount"):
        await state.update_data(rcpt_amount=int(detected["detected_amount"]))
        await _show_targets(message, state, lang, edit=False)
        return
    await state.set_state(ReceiptStates.waiting_amount)
    sent = await message.answer(
        ui("ask_amount", lang), reply_markup=_cancel_kb(lang, skip=True), parse_mode="HTML"
    )
    await _remember_view(state, sent)


@router.message(ReceiptStates.waiting_file, F.photo | F.document)
async def msg_receipt_file(message: Message, state: FSMContext) -> None:
    if not message.from_user or _repeats_album(message):
        return
    lang = await database.get_user_lang(message.from_user.id)
    media = receipt_media(message)
    if media is None:
        await message.answer(ui("need_file", lang), reply_markup=_cancel_kb(lang))
        return
    await _process_file(message, state, lang, media)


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
    if await state.get_state() != ReceiptStates.waiting_amount.state or _other_view(
        callback, await state.get_data()
    ):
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
            await _remember_view(state, message)
            return
        except Exception:
            logger.debug("[RECEIPT] month picker edit failed", exc_info=True)
    await _remember_view(state, await message.answer(text, reply_markup=kb, parse_mode="HTML"))


@router.callback_query(ReceiptStates.choosing_targets, F.data.startswith("rcpt:tg:"))
async def cb_receipt_toggle(callback: CallbackQuery, state: FSMContext) -> None:
    """FIFO checkboxes: ticking month k selects months 1..k (the newest month
    stays locked until older ones are paid); unticking the last one shrinks."""
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    data = await state.get_data()
    if _other_view(callback, data):
        await callback.answer(ui("expired", lang), show_alert=True)
        return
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
    data = await state.get_data()
    if await state.get_state() != ReceiptStates.choosing_targets.state or _other_view(callback, data):
        await callback.answer(ui("expired", lang), show_alert=True)
        return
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
# «📎 Chek biriktirish» menu + a photo / PDF sent straight to the bot
# ----------------------------------------------------------------------


def _pick_kb(own: list[dict[str, Any]], groups: list[dict[str, Any]], lang: str) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"✅ {str(s.get('F.I.O.') or s.get('Talaba_ID')).strip()}"[:60],
            callback_data=f"rcpt:stu:{str(s.get('Talaba_ID')).strip()}",
        )]
        for s in own
    ]
    if groups:
        rows += groups_inline_kb(
            groups, prefix="rcpt:grp", lang=lang, include_back=False, include_cancel=False
        ).inline_keyboard
    return InlineKeyboardMarkup(inline_keyboard=[*[r for r in rows if r], *_cancel_kb(lang).inline_keyboard])


async def _edit_or_answer(message: Any, text: str, kb: Optional[InlineKeyboardMarkup]) -> None:
    try:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        logger.debug("[RECEIPT] picker edit failed", exc_info=True)
        await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(F.chat.type == ChatType.PRIVATE, F.text.in_(ATTACH_TEXTS))
async def msg_attach_menu(message: Message, state: FSMContext) -> None:
    """«📎 Chek biriktirish» of 💳 To‘lovlar & Qarz."""
    if not message.from_user:
        return
    lang = await database.get_user_lang(message.from_user.id)
    own, groups = await _submit_scope(message.from_user.id)
    if not own and not groups:
        await message.answer(t("unregistered_user", lang))
        return
    await state.clear()
    if len(own) == 1 and not groups:
        name, group_name = await _begin_draft(state, own[0])
        await _ask_file(message, state, lang, name, group_name)
        return
    await message.answer(ui("who", lang), reply_markup=_pick_kb(own, groups, lang), parse_mode="HTML")


@router.message(F.chat.type == ChatType.PRIVATE, F.photo | F.document)
async def msg_direct_receipt(message: Message) -> None:
    """A photo / PDF outside the receipt flow -> "Bu to‘lov chekimi?"."""
    if not message.from_user or receipt_media(message) is None:
        raise SkipHandler()  # voice / audio files belong to the AI media router
    own, groups = await _submit_scope(message.from_user.id)
    if not own and not groups:
        raise SkipHandler()
    if _repeats_album(message):
        return
    lang = await database.get_user_lang(message.from_user.id)
    await message.reply(
        ui("is_receipt", lang), reply_markup=_pick_kb(own, groups, lang), parse_mode="HTML"
    )


@router.callback_query(F.data == "rcpt:menu")
async def cb_receipt_pick_group(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    own, groups = await _submit_scope(callback.from_user.id)
    if not own and not groups:
        await callback.answer(ui("denied", lang), show_alert=True)
        return
    replied = receipt_media(getattr(callback.message, "reply_to_message", None))
    await _edit_or_answer(
        callback.message, ui("is_receipt" if replied else "who", lang), _pick_kb(own, groups, lang)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("rcpt:grp:"))
async def cb_receipt_pick_student(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    group_name = (callback.data or "").split(":", 2)[2]
    if not await _can_open_group(callback.from_user.id, group_name):
        await callback.answer(ui("denied", lang), show_alert=True)
        return
    from app.sheets import get_sheets_manager

    students = await asyncio.to_thread(get_sheets_manager().get_all_students, group_name, False)
    if not students:
        await callback.answer(ui("empty_group", lang), show_alert=True)
        return
    rows = students_list_kb(students, prefix="rcpt:stu", lang=lang, include_back=False).inline_keyboard
    nav = [
        InlineKeyboardButton(text=t("btn_back", lang), callback_data="rcpt:menu"),
        *_cancel_kb(lang).inline_keyboard[0],
    ]
    await _edit_or_answer(
        callback.message,
        ui("who_group", lang, group=html.escape(group_name)),
        InlineKeyboardMarkup(inline_keyboard=[*[r for r in rows if r], nav]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("rcpt:stu:"))
async def cb_receipt_student_picked(callback: CallbackQuery, state: FSMContext) -> None:
    """Student chosen: read the replied photo / PDF, or ask for the file."""
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    from app.sheets import get_sheets_manager

    sid = (callback.data or "").split(":", 2)[2].strip()
    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student:
        await callback.answer(ui("not_found", lang), show_alert=True)
        return
    if not await can_submit(callback.from_user.id, student):
        await callback.answer(ui("denied", lang), show_alert=True)
        return
    name, group_name = await _begin_draft(state, student)
    await callback.answer()
    media = receipt_media(getattr(callback.message, "reply_to_message", None))
    if media is None:
        await _drop_buttons(callback.message)
        await _ask_file(callback.message, state, lang, name, group_name)
        return
    await _edit_or_answer(
        callback.message,
        ui("picked", lang, name=html.escape(name), group=html.escape(group_name or "—")),
        None,
    )
    await _process_file(callback.message, state, lang, media)


# ----------------------------------------------------------------------
# Admin: 🔄 retry of a failed post + /test_check_log
# ----------------------------------------------------------------------


@router.callback_query(F.data.startswith("rcpt:resend:"))
async def cb_receipt_resend(callback: CallbackQuery) -> None:
    if not callback.from_user:
        return
    from app.handlers import payments as P

    lang = await database.get_user_lang(callback.from_user.id)
    if not await P._is_admin(callback.from_user.id):
        await callback.answer(ui("admin_only", lang), show_alert=True)
        return
    raw = (callback.data or "").rsplit(":", 1)[1]
    receipt = await database.get_payment_receipt(int(raw)) if raw.isdigit() else None
    if not receipt or receipt.get("status") != "pending" or receipt.get("log_message_id"):
        await callback.answer(R.tx("already") if receipt and receipt.get("status") != "pending"
                              else R.tx("resent", id=raw), show_alert=True)
        return
    if await R.post_receipt(callback.bot, receipt) is None:
        await callback.answer(R.tx("resend_failed"), show_alert=True)
        return
    await callback.answer(R.tx("resent", id=raw), show_alert=True)
    if callback.message:
        await _drop_buttons(callback.message)


@router.message(Command("test_check_log"), StateFilter("*"))
async def cmd_test_check_log(message: Message) -> None:
    """Admin only: sends a tiny test text to the Cheklar topic and reports the result."""
    if not message.from_user:
        return
    from app.handlers import payments as P

    if not await P._is_admin(message.from_user.id):
        lang = await database.get_user_lang(message.from_user.id)
        await message.answer(ui("admin_only", lang))
        return
    _ok, report = await R.test_log_destination(message.bot)
    if message.chat.type != ChatType.PRIVATE:
        # Run inside the topic itself: shows the exact IDs to put into .env.
        report += R.tx(
            "test_here", chat=message.chat.id,
            thread=getattr(message, "message_thread_id", None) or R.tx("not_set"),
        )
    await message.answer(report, parse_mode="HTML")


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
