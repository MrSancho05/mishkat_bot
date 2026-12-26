"""
🧾 «📎 Chek biriktirish» -> Cheklar topic -> «✅ Pul tushdi» / «❌ Pul tushmadi».

Student / parent (own student only), Admin, 👁 Kuzatuvchi or the group's Ustoz:
  rcpt:start:{sid} -> photo / PDF -> (amount, when Gemini could not read it)
  -> month checkboxes (oldest first, strictly up to the paid amount) -> 📤 Yuborish.
Who a receipt is for (a photo / PDF sent to the bot, or «📎 Chek biriktirish»):
every student tied to the Telegram account counts, whatever role is open now —
the user, their children, 🔗 Ota–Bola relatives — and nothing is ever guessed:
  1 person, not staff  -> posted to the card owner at once;
  2+ people            -> rcpt:fam:{sid} / rcpt:fam:all (one combined receipt);
  staff + 1 or more    -> the same buttons + rcpt:other (another student);
  staff + nobody       -> rcpt:grp:{group} -> rcpt:stu:{sid};
  nobody, not staff    -> a polite refusal.
Every picker is a REPLY to the sent file and reads it back from there, so an open
form is not touched and several receipts in a row never get mixed up.
Card owner ONLY, in the Cheklar topic: pay_ok:{id} / pay_no:{id}.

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
from app.services import receipt_hint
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
        "auto_sent": (
            "✅ Chekingiz karta egasiga tasdiqlash uchun yuborildi. Tasdiqlangach xabar olasiz.\n\n"
            "{summary}"
        ),
        "auto_failed": (
            "⚠️ Chekingiz saqlandi, lekin karta egasiga yuborib bo‘lmadi. "
            "Administrator xabardor qilindi.\n\n{summary}"
        ),
        "sum_child": "🎓 <b>{name}</b> — {group}",
        "sum_amount": "💰 Summa: <b>{amount}</b>",
        "sum_assumed": "💰 Summa chekdan o‘qilmadi: eng eski 1 oy hisobga olindi — <b>{amount}</b>",
        "sum_target": "• {label} — {amount}",
        "sum_advance": "• ➕ Avansga: {amount}",
        "sum_none": "• summa ajratilmadi",
        "duplicate": "⚠️ <b>Bu chek avval yuborilgan</b> (#{id}, {status}).\n\nXatolik deb hisoblasangiz, Administratorga murojaat qiling.",
        "status_wait": "tasdiqlanishi kutilmoqda",
        "status_ok": "tasdiqlangan",
        "not_linked": (
            "ℹ️ Telegram hisobingiz birorta talabaga ulanmagan, shuning uchun chekni qabul qila olmaymiz.\n\n"
            "Iltimos, Administratorga murojaat qiling."
        ),
        "family_who": "🧾 <b>Kim uchun to‘lov qilyapsiz?</b>",
        "family_hint": "💡 Bu summa hammasining bir oylik to‘loviga to‘g‘ri keladi.",
        "btn_self": "🙋 O‘zim uchun ({name})",
        "btn_other": "🏫 Boshqa talaba uchun",
        "btn_all": "👨‍👩‍👧‍👦 Barchasi uchun ({n} kishi)",
        "btn_all_groups": "📚 Barcha guruhlarim uchun",
        "who": "📎 <b>Chek biriktirish</b>\n\nQaysi talaba uchun?",
        "who_group": "📚 Guruh: <b>{group}</b>\n\n🎓 Qaysi talaba uchun?",
        "picked": "🧾 Chek: <code>{name}</code> — <b>{group}</b>",
        "empty_group": "Bu guruhda talaba yo‘q.",
        "admin_only": "❌ Sizda ushbu buyruqdan foydalanish huquqi yo‘q.",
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
        "auto_sent": (
            "✅ Чекингиз карта эгасига тасдиқлаш учун юборилди. Тасдиқлангач хабар оласиз.\n\n"
            "{summary}"
        ),
        "auto_failed": (
            "⚠️ Чекингиз сақланди, лекин карта эгасига юбориб бўлмади. "
            "Администратор хабардор қилинди.\n\n{summary}"
        ),
        "sum_child": "🎓 <b>{name}</b> — {group}",
        "sum_amount": "💰 Сумма: <b>{amount}</b>",
        "sum_assumed": "💰 Сумма чекдан ўқилмади: энг эски 1 ой ҳисобга олинди — <b>{amount}</b>",
        "sum_target": "• {label} — {amount}",
        "sum_advance": "• ➕ Авансга: {amount}",
        "sum_none": "• сумма ажратилмади",
        "duplicate": "⚠️ <b>Бу чек аввал юборилган</b> (#{id}, {status}).\n\nХатолик деб ҳисобласангиз, Администраторга мурожаат қилинг.",
        "status_wait": "тасдиқланиши кутилмоқда",
        "status_ok": "тасдиқланган",
        "not_linked": (
            "ℹ️ Telegram ҳисобингиз бирорта талабага уланмаган, шунинг учун чекни қабул қила олмаймиз.\n\n"
            "Илтимос, Администраторга мурожаат қилинг."
        ),
        "family_who": "🧾 <b>Ким учун тўлов қиляпсиз?</b>",
        "family_hint": "💡 Бу сумма ҳаммасининг бир ойлик тўловига тўғри келади.",
        "btn_self": "🙋 Ўзим учун ({name})",
        "btn_other": "🏫 Бошқа талаба учун",
        "btn_all": "👨‍👩‍👧‍👦 Барчаси учун ({n} киши)",
        "btn_all_groups": "📚 Барча гуруҳларим учун",
        "who": "📎 <b>Чек бириктириш</b>\n\nҚайси талаба учун?",
        "who_group": "📚 Гуруҳ: <b>{group}</b>\n\n🎓 Қайси талаба учун?",
        "picked": "🧾 Чек: <code>{name}</code> — <b>{group}</b>",
        "empty_group": "Бу гуруҳда талаба йўқ.",
        "admin_only": "❌ Сизда ушбу буйруқдан фойдаланиш ҳуқуқи йўқ.",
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


async def _linked_sids(user_id: int) -> tuple[str, set[str]]:
    """(the student a Talaba / Ota-ona account is tied to in SQLite or "",
    🔗 Ota–Bola relatives linked to this account). A failed lookup raises: a
    missing relative would make an uncertain receipt look certain."""
    db_user = await database.get_user(int(user_id)) or {}
    roles = {str(db_user.get("role") or ""), *(str(r) for r in db_user.get("roles") or [])}
    own = str(db_user.get("linked_student_id") or "").strip() if roles & {"student", "parent"} else ""
    links = await database.get_family_links_for_target(int(user_id))
    return own, {str(x.get("student_id") or "").strip() for x in links} - {""}


async def can_submit(user_id: int, student: dict[str, Any]) -> bool:
    """The student, a parent / linked relative, Admin, Kuzatuvchi or the group's
    Ustoz. Submitting only creates a pending receipt; the card owner decides."""
    if int(user_id) in _chat_ids(student):
        return True
    sid = str(student.get("Talaba_ID") or "").strip()
    own, relatives = await _linked_sids(user_id)
    if sid and (sid == own or sid in relatives):
        return True
    return await _can_open_group(user_id, str(student.get("Guruh") or ""))


async def _submit_scope(user_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    (every student tied to this account — themselves first, each once —,
    groups a staff member may pick from; [] = not staff).
    The open role does not matter: an Admin / Ustoz / Kuzatuvchi may also be a
    student or a parent, and a student may also pay for a relative.
    """
    from app.handlers import payments as P
    from app.sheets import get_sheets_manager

    sheets = get_sheets_manager()
    own_sid, relative_sids = await _linked_sids(user_id)
    mine, children = await asyncio.to_thread(P._find_role_linked_students_sync, int(user_id), own_sid or None)
    rows = [*mine, *children]
    for sid in sorted(relative_sids):
        student = await sheets.a_get_student_by_id(sid)
        if student:
            rows.append(student)
    linked: dict[str, dict[str, Any]] = {}
    for row in rows:
        linked.setdefault(str(row.get("Talaba_ID") or "").strip(), row)
    linked.pop("", None)
    if await _sees_all_groups(user_id):
        groups = await asyncio.to_thread(sheets.get_all_groups)
    else:
        _ok, groups = await P._get_authorized_groups(int(user_id))
    people = list(linked.values())
    active = [s for s in people if R.is_payable(s)]
    # Nobody active: staff simply pick from the groups; a former student may
    # still pay (e.g. in advance before coming back).
    return active or ([] if groups else people), groups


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
    """Under the student / parent payments view: how to send a receipt, «📎 Chek
    yuborish» and one named button per person of this account."""
    people, groups = await _submit_scope(message.from_user.id)
    kb = entry_kb(people or students, lang)
    rows = [[receipt_hint.button(lang)], *(kb.inline_keyboard if kb else [])]
    if len(people) > 1:
        rows.append(_all_row(people, message.from_user.id, lang))
    if groups:
        rows.append([InlineKeyboardButton(text=ui("btn_other", lang), callback_data="rcpt:other")])
    try:
        await message.answer(receipt_hint.text("screen", lang), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except Exception:
        logger.warning("[RECEIPT] entry buttons failed", exc_info=True)


@router.callback_query(F.data == receipt_hint.CALLBACK)
async def cb_receipt_hint(callback: CallbackQuery, state: FSMContext) -> None:
    """«📎 Chek yuborish» under a reminder: how to attach. The file sent next is
    routed exactly like any other one."""
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    own, groups = await _submit_scope(callback.from_user.id)
    await callback.answer()
    if not own and not groups:
        await callback.message.answer(ui("not_linked", lang), parse_mode="HTML")
        return
    if str(await state.get_state() or "").startswith("ReceiptStates"):
        await state.clear()  # an older draft must not decide who this file is for
    await callback.message.answer(receipt_hint.text("prompt", lang))


def _cancel_kb(lang: str, skip: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if skip:
        rows.append([InlineKeyboardButton(text=ui("skip_amount", lang), callback_data="rcpt:skipamt")])
    rows.append([InlineKeyboardButton(text=ui("cancel", lang), callback_data="rcpt:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ----------------------------------------------------------------------
# File helpers + draft bookkeeping
# ----------------------------------------------------------------------


ReceiptFile = tuple[str, str, str, str]


def receipt_media(message: Any) -> Optional[ReceiptFile]:
    """(file_id, "photo" | "document", mime, file_unique_id) of a photo / image file / PDF."""
    photo = getattr(message, "photo", None)
    if photo:
        return photo[-1].file_id, "photo", "image/jpeg", str(getattr(photo[-1], "file_unique_id", "") or "")
    doc = getattr(message, "document", None)
    if doc is None:
        return None
    mime = str(getattr(doc, "mime_type", "") or "").lower()
    if str(getattr(doc, "file_name", "") or "").lower().endswith(".pdf"):
        mime = "application/pdf"  # some apps share PDFs as application/octet-stream
    if mime == "application/pdf" or mime.startswith("image/"):
        return doc.file_id, "document", mime, str(getattr(doc, "file_unique_id", "") or "")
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


# file_unique_id -> what Gemini read (one file is read once: picker -> button).
_READ_CACHE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()


async def _read_receipt(bot: Any, media: ReceiptFile) -> dict[str, Any]:
    """Best-effort amount / date / payment code; {} when nothing could be read."""
    file_id, file_type, mime, unique = media
    if unique and unique in _READ_CACHE:
        return dict(_READ_CACHE[unique])
    from app.services.receipt_ocr import extract_receipt

    try:
        detected = await extract_receipt(bot, file_id, file_type, mime)
    except Exception:
        logger.warning("[RECEIPT] reading failed", exc_info=True)
        return {}
    if unique and any(detected.values()):
        _READ_CACHE[unique] = dict(detected)
        while len(_READ_CACHE) > 300:
            _READ_CACHE.popitem(last=False)
    return detected


def _duplicate_text(twin: dict[str, Any], lang: str) -> str:
    status = ui("status_ok" if twin.get("status") == "confirmed" else "status_wait", lang)
    return ui("duplicate", lang, id=twin.get("id"), status=status)


async def _process_file(message: Any, state: FSMContext, lang: str, media: ReceiptFile) -> None:
    """File -> Gemini reading (best effort) -> amount question or month picker."""
    token = (await state.get_data()).get("rcpt_token")
    wait = await message.answer(ui("reading", lang))
    detected = await _read_receipt(message.bot, media)
    try:
        await wait.delete()
    except Exception:
        logger.debug("[RECEIPT] progress message not deleted", exc_info=True)
    if (await state.get_data()).get("rcpt_token") != token:
        return  # cancelled, or another receipt was started meanwhile
    twin = await R.find_duplicate([str((await state.get_data()).get("rcpt_sid") or "")], detected, media[3])
    if twin is not None:
        await state.clear()
        await message.answer(_duplicate_text(twin, lang), parse_mode="HTML")
        return
    await state.update_data(
        rcpt_file_id=media[0], rcpt_file_type=media[1], rcpt_file_unique=media[3], rcpt_detected=detected
    )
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
    data = await state.get_data()
    if data.get("rcpt_auto_sids"):
        await state.clear()
        await _forward_draft(message, state, lang, data, media)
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
        skip = not (await state.get_data()).get("rcpt_auto_sids")
        await message.answer(ui("bad_amount", lang), reply_markup=_cancel_kb(lang, skip=skip), parse_mode="HTML")
        return
    data = await state.get_data()
    if data.get("rcpt_auto_sids"):
        await state.clear()
        await _forward_draft(message, state, lang, data, tuple(data["rcpt_media"]), amount=int(amount))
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
        file_unique_id=str(data.get("rcpt_file_unique") or ""),
        amount_assumed=data.get("rcpt_amount") is None,
        submitted_by=callback.from_user.id,
        submitted_by_name=callback.from_user.full_name or "",
    )
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    if receipt.get("duplicate"):
        await callback.message.answer(_duplicate_text(receipt, lang), parse_mode="HTML")
        return
    key = "sent" if receipt.get("log_message_id") else "send_failed"
    await callback.message.answer(ui(key, lang, id=receipt.get("id")))


# ----------------------------------------------------------------------
# «📎 Chek biriktirish» menu + a photo / PDF sent straight to the bot
# ----------------------------------------------------------------------


def _groups_kb(groups: list[dict[str, Any]], lang: str, back: bool = False) -> InlineKeyboardMarkup:
    """🏫 Group -> student selector of the staff."""
    rows = groups_inline_kb(
        groups, prefix="rcpt:grp", lang=lang, include_back=False, include_cancel=False
    ).inline_keyboard
    nav = list(_cancel_kb(lang).inline_keyboard[0])
    if back:
        nav.insert(0, InlineKeyboardButton(text=t("btn_back", lang), callback_data="rcpt:menu"))
    return InlineKeyboardMarkup(inline_keyboard=[*[r for r in rows if r], nav])


def _is_self(student: dict[str, Any], user_id: int) -> bool:
    return str(student.get("Talaba_Chat_ID") or "").strip() == str(user_id)


def _all_row(people: list[dict[str, Any]], user_id: int, lang: str) -> list[InlineKeyboardButton]:
    """«Barchasi uchun (N kishi)»; one person in several groups is one person."""
    names = {
        "" if _is_self(s, user_id) else str(s.get("F.I.O.") or s.get("Talaba_ID")).strip().lower() for s in people
    }
    text = ui("btn_all", lang, n=len(names)) if len(names) > 1 else ui("btn_all_groups", lang)
    return [InlineKeyboardButton(text=text, callback_data="rcpt:fam:all")]


def _who_kb(
    people: list[dict[str, Any]], groups: list[dict[str, Any]], user_id: int, lang: str
) -> InlineKeyboardMarkup:
    """🙋 self · 👤 each relative · 👨‍👩‍👧‍👦 all · 🏫 another student (staff) · ❌."""
    rows = []
    several_own = sum(1 for s in people if _is_self(s, user_id)) > 1
    for s in people:
        sid = str(s.get("Talaba_ID")).strip()
        name = str(s.get("F.I.O.") or sid).strip()[:35]
        group = str(s.get("Guruh") or "—").strip()[:20]
        if _is_self(s, user_id):
            label = ui("btn_self", lang, name=f"{name}, {group}" if several_own else name)
        else:
            label = f"👤 {name} ({group})"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"rcpt:fam:{sid}")])
    if len(people) > 1:
        rows.append(_all_row(people, user_id, lang))
    if groups:
        rows.append([InlineKeyboardButton(text=ui("btn_other", lang), callback_data="rcpt:other")])
    return InlineKeyboardMarkup(inline_keyboard=[*rows, *_cancel_kb(lang).inline_keyboard])


async def _who_view(
    people: list[dict[str, Any]],
    groups: list[dict[str, Any]],
    user_id: int,
    lang: str,
    has_file: bool,
    amount: Optional[int] = None,
) -> tuple[str, InlineKeyboardMarkup]:
    """The question + buttons whenever the recipient is not certain."""
    if people:
        text, kb = ui("family_who", lang), _who_kb(people, groups, user_id, lang)
    else:
        text, kb = ui("is_receipt" if has_file else "who", lang), _groups_kb(groups, lang)
    if amount:
        text += "\n\n" + ui("sum_amount", lang, amount=money(amount, lang))
        if len(people) > 1 and await _covers_everyone(people, amount):
            text += "\n" + ui("family_hint", lang)
    return text, kb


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
        await _ask_file_for(message, state, lang, own)
        return
    text, kb = await _who_view(own, groups, message.from_user.id, lang, has_file=False)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


async def _ask_file_for(message: Any, state: FSMContext, lang: str, students: list[dict[str, Any]]) -> None:
    """The people are chosen, the file is not sent yet: it is posted on arrival."""
    await _begin_draft(state, students[0])
    await state.update_data(rcpt_auto_sids=[str(s.get("Talaba_ID") or "").strip() for s in students])
    names = ", ".join(str(s.get("F.I.O.") or s.get("Talaba_ID")).strip() for s in students)
    groups = ", ".join(dict.fromkeys(str(s.get("Guruh") or "").strip() or "—" for s in students))
    await _ask_file(message, state, lang, names, groups)


def _summary_lines(children: list[dict[str, Any]], amount: int, assumed: bool, lang: str) -> str:
    lines = []
    for child in children:
        lines.append(ui("sum_child", lang, name=html.escape(child["student_name"]),
                        group=html.escape(child["group_name"] or "—")))
        left = child["amount"] - child["surplus"]
        for target in child["targets"]:
            part = min(left, int(target["due"]))
            left -= part
            lines.append(ui("sum_target", lang, label=html.escape(target["label"]), amount=money(part, lang)))
        if child["surplus"] > 0:
            lines.append(ui("sum_advance", lang, amount=money(child["surplus"], lang)))
        if not child["amount"]:
            lines.append(ui("sum_none", lang))
    lines.append(ui("sum_assumed" if assumed else "sum_amount", lang, amount=money(amount, lang)))
    return "\n".join(lines)


async def _forward_family(
    view: Any,
    state: FSMContext,
    user: Any,
    lang: str,
    students: list[dict[str, Any]],
    media: ReceiptFile,
    detected: dict[str, Any],
    amount: Optional[int] = None,
) -> None:
    """Posts the receipt to the card owner at once; ``view`` shows the result."""
    twin = await R.find_duplicate([str(s.get("Talaba_ID") or "").strip() for s in students], detected, media[3])
    if twin is not None:
        await _edit_or_answer(view, _duplicate_text(twin, lang), None)
        return
    amount = amount or detected.get("detected_amount")
    children = await R.plan_students(students, amount)
    total = sum(c["amount"] for c in children)
    if total <= 0:
        # Unreadable amount and no open debt: there is nothing to confirm yet.
        await _begin_draft(state, students[0])
        await state.set_state(ReceiptStates.waiting_amount)
        await state.update_data(
            rcpt_auto_sids=[c["student_id"] for c in children], rcpt_media=list(media), rcpt_detected=detected
        )
        await _edit_or_answer(view, ui("ask_amount", lang), _cancel_kb(lang))
        return
    receipt = await R.submit_children(
        view.bot,
        children=children,
        detected=detected,
        file_id=media[0],
        file_type=media[1],
        file_unique_id=media[3],
        submitted_by=user.id,
        submitted_by_name=user.full_name or "",
        amount_assumed=amount is None,
    )
    if receipt.get("duplicate"):
        await _edit_or_answer(view, _duplicate_text(receipt, lang), None)
        return
    key = "auto_sent" if receipt.get("log_message_id") else "auto_failed"
    summary = _summary_lines(children, total, amount is None, lang)
    await _edit_or_answer(view, ui(key, lang, summary=summary), None)


async def _forward_draft(
    message: Message,
    state: FSMContext,
    lang: str,
    data: dict[str, Any],
    media: ReceiptFile,
    amount: Optional[int] = None,
) -> None:
    """The missing part (the file, or the unreadable amount) of a draft whose
    people were already chosen has arrived."""
    wanted = set(data.get("rcpt_auto_sids") or [])
    own, _groups = await _submit_scope(message.from_user.id)
    students = [s for s in own if str(s.get("Talaba_ID") or "").strip() in wanted]
    if len(students) != len(wanted):  # unlinked meanwhile: never guess
        await message.answer(ui("expired", lang))
        return
    view = await message.reply(ui("reading", lang))
    detected = data.get("rcpt_detected") or await _read_receipt(message.bot, media)
    await _forward_family(view, state, message.from_user, lang, students, media, detected, amount=amount)


async def _covers_everyone(people: list[dict[str, Any]], amount: int) -> bool:
    """The amount is close (±5%) to one month of everybody together."""
    one_month = sum(c["amount"] for c in await R.plan_students(people, None))
    return one_month > 0 and abs(int(amount) - one_month) * 20 <= one_month


@router.message(F.chat.type == ChatType.PRIVATE, F.photo | F.document)
async def msg_direct_receipt(message: Message, state: FSMContext) -> None:
    """A photo / PDF sent to the bot: posted at once only when it can be for
    exactly one person; otherwise the sender says who it is for."""
    media = receipt_media(message)
    if not message.from_user or media is None:
        raise SkipHandler()  # voice / audio files belong to the AI media router
    in_form = await state.get_state() is not None
    user_id = message.from_user.id
    own, groups = await _submit_scope(user_id)
    if not own and not groups and in_form:
        raise SkipHandler()  # e.g. a guest filling in a form: its own step answers
    if _repeats_album(message):
        return
    lang = await database.get_user_lang(user_id)
    if not own and not groups:
        await message.reply(ui("not_linked", lang), parse_mode="HTML")
        return
    if in_form and not groups:
        # Another form is open: ask first, nothing is sent and the form stays.
        text, kb = await _who_view(own, groups, user_id, lang, has_file=True)
        await message.reply(text, reply_markup=kb, parse_mode="HTML")
        return
    view = await message.reply(ui("reading", lang))
    detected = await _read_receipt(message.bot, media)
    if len(own) == 1 and not groups:
        await _forward_family(view, state, message.from_user, lang, own, media, detected)
        return
    # Nobody is chosen yet, so only the payment code / file can prove a repeat
    # (two children may pay the same amount on the same day).
    twin = await R.find_duplicate([], detected, media[3])
    if twin is not None:
        await _edit_or_answer(view, _duplicate_text(twin, lang), None)
        return
    text, kb = await _who_view(own, groups, user_id, lang, True, detected.get("detected_amount"))
    await view.edit_text(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("rcpt:fam:"))
async def cb_receipt_family(callback: CallbackQuery, state: FSMContext) -> None:
    """«O‘zim uchun», one relative or «Barchasi uchun» -> posted at once."""
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    wanted = (callback.data or "").split(":", 2)[2]
    own, _groups = await _submit_scope(callback.from_user.id)
    students = own if wanted == "all" else [
        s for s in own if str(s.get("Talaba_ID") or "").strip() == wanted
    ]
    if not students:
        await callback.answer(ui("denied", lang), show_alert=True)
        return
    await callback.answer()
    media = receipt_media(getattr(callback.message, "reply_to_message", None))
    if media is None:  # opened from the menu, or the sender deleted the file
        await _drop_buttons(callback.message)
        await _ask_file_for(callback.message, state, lang, students)
        return
    await _edit_or_answer(callback.message, ui("reading", lang), None)
    detected = await _read_receipt(callback.bot, media)
    await _forward_family(callback.message, state, callback.from_user, lang, students, media, detected)


@router.callback_query(F.data.in_({"rcpt:menu", "rcpt:other"}))
async def cb_receipt_pick_group(callback: CallbackQuery) -> None:
    """rcpt:menu = who is it for; rcpt:other = 🏫 the staff group selector."""
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    own, groups = await _submit_scope(callback.from_user.id)
    other = callback.data == "rcpt:other"
    if not groups and (other or not own):
        await callback.answer(ui("denied", lang), show_alert=True)
        return
    has_file = receipt_media(getattr(callback.message, "reply_to_message", None)) is not None
    if other:
        text, kb = ui("is_receipt" if has_file else "who", lang), _groups_kb(groups, lang, back=bool(own))
    else:
        text, kb = await _who_view(own, groups, callback.from_user.id, lang, has_file)
    await _edit_or_answer(callback.message, text, kb)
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
        InlineKeyboardButton(text=t("btn_back", lang), callback_data="rcpt:other"),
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


async def _decide(callback: CallbackQuery, action: Any, done_key: str) -> None:
    """Card owner only: anybody else (Admins too) gets an alert and nothing changes."""
    if not callback.from_user:
        return
    if not R.can_decide(callback.from_user.id):
        await callback.answer(R.denied_text(), show_alert=True)
        return
    receipt_id = _receipt_id(callback.data)
    if receipt_id is None:
        await callback.answer()
        return
    res = await action(callback.bot, receipt_id, callback.from_user.id, callback.from_user.full_name or "")
    if res.get("ok"):
        await callback.answer(R.tx(done_key))
        # Pressed on the 🧾 Cheklar copy, not in the topic: its buttons are done too.
        receipt = await database.get_payment_receipt(receipt_id) or {}
        if callback.message and callback.message.message_id != int(receipt.get("log_message_id") or 0):
            await _drop_buttons(callback.message)
        return
    reason = str(res.get("reason") or "")
    if reason == "partial":
        text = R.tx("partial", done=res["done"], total=res["total"])
    else:
        text = R.tx(reason if reason in {"already", "dates_missing"} else "failed")
    await callback.answer(text, show_alert=True)


@router.callback_query(F.data.startswith("pay_ok:"))
async def cb_pay_ok(callback: CallbackQuery) -> None:
    await _decide(callback, R.confirm_receipt, "btn_ok")


@router.callback_query(F.data.startswith("pay_no:"))
async def cb_pay_no(callback: CallbackQuery) -> None:
    await _decide(callback, R.reject_receipt, "btn_no")
