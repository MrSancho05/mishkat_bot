"""
🧾 «📎 Chek biriktirish» -> Cheklar topic -> «✅ Pul tushdi» / «❌ Pul tushmadi».

Student / parent (own student only), Admin, 👁 Kuzatuvchi or the group's Ustoz:
  rcpt:start:{sid} -> photo / PDF -> (amount, only when it cannot be read)
  -> posted to the card owner. Months are picked oldest first, never asked.
A parent / student is asked "for whom?" only when the sum covers neither all
the debt nor the oldest month of every one of their students.
Who a receipt is for (a photo / PDF sent to the bot, or «📎 Chek biriktirish»):
every student tied to the Telegram account counts, whatever role is open now —
the user, their children, 🔗 Ota–Bola relatives — and nothing is ever guessed:
  1 person, not staff  -> posted to the card owner at once;
  2+ people            -> rcpt:fam:{sid} / rcpt:fam:all (one combined receipt),
                          3+ also rcpt:sel:… (tick several);
  a student with siblings picked by staff -> the same rcpt:sel:… card;
  staff + 1 or more    -> the same buttons + rcpt:other (another student);
  staff + nobody       -> rcpt:grp:{group} -> rcpt:stu:{sid};
  nobody, not staff    -> a polite refusal.
Before any of that every file passes one gate (_accept_file): only a payment
receipt goes on. A picture that is not a receipt, an unreadable receipt and a
failed check each get their own answer; nothing is asked, stored or posted.
Every picker is a REPLY to the sent file and reads it back from there, so an open
form is not touched and several receipts in a row never get mixed up.
Card owner ONLY, in the Cheklar topic: pay_ok:{id} / pay_no:{id}.
Admin / card owner there: rcpt:kin:{id} changes which siblings the receipt pays.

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

from app import config, database
from app.keyboards import groups_inline_kb, students_list_kb
from app.locales import button_texts, t
from app.services import payment_receipts as R
from app.services import family_group, receipt_gate, receipt_hint, receipt_ocr, receipt_verify
from app.services.fin_texts import money
from app.services.money_input import parse_money_exact
from app.states import ReceiptStates

logger = logging.getLogger(__name__)
router = Router(name="receipts")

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
        "not_receipt": (
            "⚠️ Bu to'lov cheki emas (oddiy rasm yoki do'kon cheki). Iltimos, faqat o'quv markaz kartasiga "
            "qilingan bank to'lov chekini (skrinshot yoki PDF) yuboring."
        ),
        "unpaid": (
            "⚠️ Bu to'lov muvaffaqiyatli yakunlanmagan. Faqat amalga oshirilgan (muvaffaqiyatli) to'lov "
            "chekini yuboring."
        ),
        "currency": (
            "⚠️ Chekdagi valyuta so'm (UZS) emas. Iltimos, so'mda amalga oshirilgan to'lov chekini yuboring."
        ),
        "wrong_card": (
            "⚠️ Bu chek boshqa kartaga o'tkazilgan. Iltimos, o'quv markaz kartasiga qilingan to'lov chekini "
            "yuboring."
        ),
        "wrong_name": (
            "⚠️ Bu chek boshqa qabul qiluvchiga o'tkazilgan. Iltimos, o'quv markaz kartasiga qilingan to'lov "
            "chekini yuboring."
        ),
        "no_recipient": (
            "⚠️ Chekda qabul qiluvchining kartasi yoki ismi ko'rinmadi. Iltimos, qabul qiluvchi ma'lumotlari "
            "aniq ko'rinadigan skrinshot yoki PDF yuboring."
        ),
        "too_old": (
            "⚠️ Bu chek {days} kundan eski ({date}). Agar bu haqiqatan ham eski to'lov bo'lsa, iltimos, "
            "administratorga murojaat qiling."
        ),
        "blurry": (
            "📸 Chek rasmi xira yoki kesilgan — iltimos, summa va sana aniq ko'rinadigan rasm yoki PDF yuboring."
        ),
        "check_failed": (
            "⏳ Chekni avtomatik tekshirishda vaqtinchalik xatolik yuz berdi. Iltimos, birozdan keyin qayta "
            "yuboring yoki adminga murojaat qiling."
        ),
        "paused": (
            "🕊 Ketma-ket bir nechta fayl to'lov chekiga o'xshamadi. Iltimos, {n} daqiqadan keyin "
            "to'lov chekining o'zini yuboring."
        ),
        "amount_too_big": (
            "⚠️ <b>{amount}</b> — bu summa odatdagi to'lovdan ancha katta, shuning uchun chek yuborilmadi.\n"
            "Chekdagi summani tekshirib, qaytadan yozing (masalan: <code>425000</code>)."
        ),
        "skip_amount": "⏭ Summasiz yuborish",
        "cancel": "❌ Bekor qilish",
        "cancelled": "Bekor qilindi.",
        "denied": "Bu talaba uchun chek yuborish huquqingiz yo‘q.",
        "not_found": "Talaba topilmadi.",
        "btn": "📎 Chek biriktirish",
        "is_receipt": "🧾 <b>Bu to‘lov chekimi? Qaysi talaba uchun?</b>",
        "auto_sent": (
            "✅ Chekingiz qabul qilindi va tasdiqlash uchun mas'ul xodimga yuborildi. "
            "Tasdiqlangach, sizga xabar beramiz.\n\n"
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
        "duplicate_wait": "⏳ Bu chek hozir tekshirilmoqda. Karta egasi tasdiqlashini kuting.",
        "duplicate_ok": "✅ Bu chek avval tasdiqlangan!",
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
        "btn_all_kids": "👨‍👩‍👧‍👦 Barcha farzandlar uchun ({n} ta)",
        "btn_several": "☑️ Bir nechtasini tanlash",
        "btn_family": "👨‍👩‍👧‍👦 Oila / Barcha farzandlar ({n} ta)",
        "btn_confirm": "✅ Tasdiqlash",
        "card_title": "👨‍👩‍👧‍👦 <b>Oilaviy to‘lov</b>",
        "card_child": "{mark} <b>{name}</b> — {group}",
        "card_owed": "      💳 Hozirgi qarz: <b>{amount}</b>",
        "card_pays": "      ➡️ To‘lanadi: <b>{paid}</b> · qoladi: <b>{left}</b>",
        "card_advance": "      ➕ Avansga: <b>{amount}</b>",
        "card_hint": "Kimlar uchun to‘layotganingizni belgilang, so‘ng «✅ Tasdiqlash»ni bosing.",
        "card_empty": "Kamida bitta farzandni belgilang.",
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
        "not_receipt": (
            "⚠️ Бу тўлов чеки эмас (оддий расм ёки дўкон чеки). Илтимос, фақат ўқув марказ картасига "
            "қилинган банк тўлов чекини (скриншот ёки ПДФ) юборинг."
        ),
        "unpaid": (
            "⚠️ Бу тўлов муваффақиятли якунланмаган. Фақат амалга оширилган (муваффақиятли) тўлов "
            "чекини юборинг."
        ),
        "currency": "⚠️ Чекдаги валюта сўм эмас. Илтимос, сўмда амалга оширилган тўлов чекини юборинг.",
        "wrong_card": (
            "⚠️ Бу чек бошқа картага ўтказилган. Илтимос, ўқув марказ картасига қилинган тўлов чекини "
            "юборинг."
        ),
        "wrong_name": (
            "⚠️ Бу чек бошқа қабул қилувчига ўтказилган. Илтимос, ўқув марказ картасига қилинган тўлов "
            "чекини юборинг."
        ),
        "no_recipient": (
            "⚠️ Чекда қабул қилувчининг картаси ёки исми кўринмади. Илтимос, қабул қилувчи маълумотлари "
            "аниқ кўринадиган скриншот ёки ПДФ юборинг."
        ),
        "too_old": (
            "⚠️ Бу чек {days} кундан эски ({date}). Агар бу ҳақиқатан ҳам эски тўлов бўлса, илтимос, "
            "администраторга мурожаат қилинг."
        ),
        "blurry": (
            "📸 Чек расми хира ёки кесилган — илтимос, сумма ва сана аниқ кўринадиган расм ёки ПДФ юборинг."
        ),
        "check_failed": (
            "⏳ Чекни автоматик текширишда вақтинчалик хатолик юз берди. Илтимос, бироздан кейин қайта "
            "юборинг ёки админга мурожаат қилинг."
        ),
        "paused": (
            "🕊 Кетма-кет бир нечта файл тўлов чекига ўхшамади. Илтимос, {n} дақиқадан кейин "
            "тўлов чекининг ўзини юборинг."
        ),
        "amount_too_big": (
            "⚠️ <b>{amount}</b> — бу сумма одатдаги тўловдан анча катта, шунинг учун чек юборилмади.\n"
            "Чекдаги суммани текшириб, қайтадан ёзинг (масалан: <code>425000</code>)."
        ),
        "skip_amount": "⏭ Суммасиз юбориш",
        "cancel": "❌ Бекор қилиш",
        "cancelled": "Бекор қилинди.",
        "denied": "Бу талаба учун чек юбориш ҳуқуқингиз йўқ.",
        "not_found": "Талаба топилмади.",
        "btn": "📎 Чек бириктириш",
        "is_receipt": "🧾 <b>Бу тўлов чекими? Қайси талаба учун?</b>",
        "auto_sent": (
            "✅ Чекингиз қабул қилинди ва тасдиқлаш учун масъул ходимга юборилди. "
            "Тасдиқлангач, сизга хабар берамиз.\n\n"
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
        "duplicate_wait": "⏳ Бу чек ҳозир текширилмоқда. Карта эгаси тасдиқлашини кутинг.",
        "duplicate_ok": "✅ Бу чек аввал тасдиқланган!",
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
        "btn_all_kids": "👨‍👩‍👧‍👦 Барча фарзандлар учун ({n} та)",
        "btn_several": "☑️ Бир нечтасини танлаш",
        "btn_family": "👨‍👩‍👧‍👦 Оила / Барча фарзандлар ({n} та)",
        "btn_confirm": "✅ Тасдиқлаш",
        "card_title": "👨‍👩‍👧‍👦 <b>Оилавий тўлов</b>",
        "card_child": "{mark} <b>{name}</b> — {group}",
        "card_owed": "      💳 Ҳозирги қарз: <b>{amount}</b>",
        "card_pays": "      ➡️ Тўланади: <b>{paid}</b> · қолади: <b>{left}</b>",
        "card_advance": "      ➕ Авансга: <b>{amount}</b>",
        "card_hint": "Кимлар учун тўлаётганингизни белгиланг, сўнг «✅ Тасдиқлаш»ни босинг.",
        "card_empty": "Камида битта фарзандни белгиланг.",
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
    if await _can_open_group(user_id, str(student.get("Guruh") or "")):
        return True
    return sid in {str(s.get("Talaba_ID") or "").strip() for s in await _my_people(user_id)}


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
    if await _sees_all_groups(user_id):
        groups = await asyncio.to_thread(sheets.get_all_groups)
    else:
        _ok, groups = await P._get_authorized_groups(int(user_id))
    people = await _my_people(user_id)
    active = [s for s in people if R.is_payable(s)]
    # Nobody active: staff simply pick from the groups; a former student may
    # still pay (e.g. in advance before coming back).
    return active or ([] if groups else people), groups


async def _my_people(user_id: int) -> list[dict[str, Any]]:
    """The account's own student(s) and relatives, plus the siblings of their
    children even while only the parent's phone is written on them."""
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
    db_user = await database.get_user(int(user_id)) or {}
    parent_role = "parent" in {str(db_user.get("role") or ""), *(str(r) for r in db_user.get("roles") or [])}
    links = await family_group.parent_links()
    children_of_user = [
        s for sid, s in linked.items()
        if family_group.is_parent_of(user_id, s, links)
        or (parent_role and sid == own_sid and not _is_self(s, user_id))
    ]
    for sibling in await family_group.family_of(children_of_user):
        if not _is_self(sibling, user_id):
            linked.setdefault(str(sibling.get("Talaba_ID") or "").strip(), sibling)
    return list(linked.values())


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
    await state.update_data(rcpt_auto_sids=[sid])
    await callback.answer()
    if from_payment:
        # The payment form was just closed: its other buttons would do nothing.
        await _drop_buttons(callback.message)
    await _ask_file(callback.message, state, lang, name, group_name)


@router.callback_query(F.data.startswith("rcpt:tg:") | (F.data == "rcpt:send"))
async def cb_receipt_old_picker(callback: CallbackQuery) -> None:
    """Buttons of the removed month picker on messages still in a chat."""
    if not callback.from_user:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    await callback.answer(ui("expired", lang), show_alert=True)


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


# file_unique_id -> what Gemini read from a file that PASSED the check (one file
# is read once: picker -> button). Refused files are never kept here.
_READ_CACHE: "OrderedDict[str, dict[str, Any]]" = OrderedDict()


async def _read_receipt(bot: Any, media: ReceiptFile) -> dict[str, Any]:
    """What the AI says about one file; {} (= could not be checked) on a crash."""
    file_id, file_type, mime, _unique = media
    from app.services.receipt_ocr import extract_receipt

    try:
        return await extract_receipt(bot, file_id, file_type, mime)
    except Exception:
        logger.warning("[RECEIPT] reading failed", exc_info=True)
        return {}


async def _accept_file(view: Any, bot: Any, user: Any, lang: str, media: ReceiptFile) -> Optional[dict[str, Any]]:
    """
    🚧 The gate every photo / PDF goes through BEFORE anything is asked, stored or
    posted. Returns what was read from a payment receipt; otherwise ``view`` tells
    the sender why the file stops here and None is returned.
    """
    unique = media[3]
    if unique and unique in _READ_CACHE:
        return dict(_READ_CACHE[unique])
    minutes = receipt_gate.pause_minutes(user.id)
    if minutes:
        await _edit_or_answer(view, ui("paused", lang, n=minutes), None)
        return None
    detected = await _read_receipt(bot, media)
    kind = receipt_ocr.verdict(detected)
    retake = kind == receipt_ocr.BLURRY and receipt_gate.note_blurry(user.id, unique)
    if kind != receipt_ocr.RECEIPT and not retake:
        logger.info(
            "[RECEIPT] file of %s stopped: %s (%s, %s)",
            user.id, kind, detected.get("reason"), detected.get("confidence"),
        )
        await _refuse_file(view, bot, user, lang, kind, str(detected.get("reason") or ""))
        return None
    if not retake:
        receipt_gate.note_receipt(user.id)
    # The AI only reads the file: status, currency, recipient and age are checked here.
    problem = receipt_verify.problem(detected)
    if problem:
        logger.info("[RECEIPT] file of %s stopped: %s", user.id, problem)
        if retake and problem in receipt_verify.UNRELIABLE_WHEN_BLURRY:
            text = ui("blurry", lang)  # a misread name, card or date proves nothing
        elif problem == "too_old":
            text = ui(problem, lang, days=config.MAX_RECEIPT_AGE_DAYS, date=detected["detected_date"])
        else:
            text = ui(problem, lang)
        await _edit_or_answer(view, text, None)
        return None
    if retake:
        # The retake is unreadable too: the sum is typed, the card owner is warned.
        # Nothing the AI made out of such a picture is trusted, the code included.
        detected = {
            **detected, "detected_amount": None, "detected_date": None, "payment_code": None,
            "is_old_date": False, "needs_check": True,
        }
    if unique:
        _READ_CACHE[unique] = dict(detected)
        while len(_READ_CACHE) > 300:
            _READ_CACHE.popitem(last=False)
    return detected


async def _refuse_file(view: Any, bot: Any, user: Any, lang: str, kind: str, reason: str) -> None:
    if kind == receipt_ocr.BLURRY:
        await _edit_or_answer(view, ui("blurry", lang), None)
        return
    if kind != receipt_ocr.NOT_RECEIPT:
        await _edit_or_answer(view, ui("check_failed", lang), None)
        if receipt_gate.note_outage():
            await receipt_gate.alert_admins(bot, R.tx("check_outage", reason=html.escape(reason or "—")))
        return
    text = ui("not_receipt", lang)
    paused = receipt_gate.note_not_receipt(user.id)
    if paused:
        text += "\n\n" + ui("paused", lang, n=receipt_gate.pause_minutes(user.id))
    await _edit_or_answer(view, text, None)
    if paused:
        await receipt_gate.alert_admins(
            bot, R.tx("junk_sender", id=user.id, name=html.escape(str(getattr(user, "full_name", "") or user.id)))
        )


def _duplicate_text(twin: dict[str, Any], lang: str) -> str:
    return ui("duplicate_ok" if twin.get("status") == "confirmed" else "duplicate_wait", lang)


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
    await state.clear()
    if not await _forward_draft(message, state, lang, data, media) and await state.get_state() is None:
        # The file was not a readable receipt: the next one is for the same people.
        await state.set_state(ReceiptStates.waiting_file)
        await state.update_data(**data)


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
    typed = (message.text or "").strip()
    # "-425000" is a mistake, not 425,000.
    amount = None if typed[:1] in {"-", "−", "–"} else parse_money_exact(typed)
    if amount is not None and 0 < amount < 1000:
        amount *= 1000  # "425" -> 425,000 so'm
    data = await state.get_data()
    skip = not (data.get("rcpt_detected") or {}).get("needs_check")
    if not amount:
        await message.answer(ui("bad_amount", lang), reply_markup=_cancel_kb(lang, skip=skip), parse_mode="HTML")
        return
    students = await _draft_students(message.from_user.id, data)
    if students and amount > await R.manual_limit(students):
        # Asked again; the draft stays open and nothing is stored or posted.
        await message.answer(
            ui("amount_too_big", lang, amount=money(amount, lang)),
            reply_markup=_cancel_kb(lang, skip=skip), parse_mode="HTML",
        )
        return
    await state.clear()
    await _forward_draft(message, state, lang, data, tuple(data["rcpt_media"]), amount=int(amount))


@router.callback_query(F.data == "rcpt:skipamt")
async def cb_receipt_skip_amount(callback: CallbackQuery, state: FSMContext) -> None:
    """The sender cannot name the sum either: the card owner checks the receipt,
    which counts as the oldest month."""
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    data = await state.get_data()
    detected = data.get("rcpt_detected") or {}
    if (
        await state.get_state() != ReceiptStates.waiting_amount.state
        or _other_view(callback, data)
        or detected.get("needs_check")  # an unreadable picture is never sent without a sum
    ):
        await callback.answer(ui("expired", lang), show_alert=True)
        return
    await callback.answer()
    await state.clear()
    await _drop_buttons(callback.message)
    students = await _draft_students(callback.from_user.id, data)
    if students is None:
        await callback.message.answer(ui("expired", lang))
        return
    view = await callback.message.answer(ui("reading", lang))
    await _forward_family(
        view, state, callback.from_user, lang, students, tuple(data["rcpt_media"]),
        detected, assume=True,
    )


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
    key = "btn_all" if any(_is_self(s, user_id) for s in people) else "btn_all_kids"
    text = ui(key, lang, n=len(names)) if len(names) > 1 else ui("btn_all_groups", lang)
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
    if len(people) > 2:  # with two, one button per child and «all» say it all
        rows.append([InlineKeyboardButton(
            text=ui("btn_several", lang),
            callback_data=f"rcpt:sel:v:me:{len(people)}:{(1 << len(people)) - 1:x}",
        )])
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
            lines.append(ui("sum_target", lang, label=R.script_label(target["label"], lang), amount=money(part, lang)))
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
    assume: bool = False,
) -> None:
    """Posts the receipt to the card owner at once; ``view`` shows the result.
    The months are picked oldest first — the sender is never asked which. Only
    an unreadable sum is asked for (once; ``assume`` = sent without it)."""
    twin = await R.find_duplicate([str(s.get("Talaba_ID") or "").strip() for s in students], detected, media[3])
    if twin is not None:
        await _edit_or_answer(view, _duplicate_text(twin, lang), None)
        return
    amount = amount or detected.get("detected_amount")
    children = await R.plan_students(students, amount) if amount or assume else []
    total = sum(c["amount"] for c in children)
    if total <= 0:
        await _begin_draft(state, students[0])
        await state.set_state(ReceiptStates.waiting_amount)
        await state.update_data(
            rcpt_auto_sids=[str(s.get("Talaba_ID") or "").strip() for s in students],
            rcpt_media=list(media), rcpt_detected=detected,
        )
        # "Without a sum" needs an open month to count it as.
        skip = not assume and not detected.get("needs_check")
        await _edit_or_answer(view, ui("ask_amount", lang), _cancel_kb(lang, skip=skip))
        await _remember_view(state, view)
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


async def _draft_students(user_id: int, data: dict[str, Any]) -> Optional[list[dict[str, Any]]]:
    """The students of a draft, re-checked now; None = never guess."""
    from app.sheets import get_sheets_manager

    wanted = list(data.get("rcpt_auto_sids") or [])
    own, _groups = await _submit_scope(user_id)
    mine = {str(s.get("Talaba_ID") or "").strip(): s for s in own}
    students = []
    for sid in wanted:
        student = mine.get(sid)
        if student is None:  # picked by staff: not one of their own people
            student = await get_sheets_manager().a_get_student_by_id(sid)
            if not student or not await can_submit(user_id, student):
                return None
        students.append(student)
    return students or None


async def _forward_draft(
    message: Message,
    state: FSMContext,
    lang: str,
    data: dict[str, Any],
    media: ReceiptFile,
    amount: Optional[int] = None,
) -> bool:
    """The missing part (the file, or the unreadable amount) of a draft whose
    people were already chosen has arrived. False = the file is not a readable
    receipt and another one may be sent."""
    students = await _draft_students(message.from_user.id, data)
    if students is None:  # unlinked meanwhile
        await message.answer(ui("expired", lang))
        return True
    view = await message.reply(ui("reading", lang))
    detected = data.get("rcpt_detected") or await _accept_file(view, message.bot, message.from_user, lang, media)
    if detected is None:
        return False
    await _forward_family(view, state, message.from_user, lang, students, media, detected, amount=amount)
    return True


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
    view = await message.reply(ui("reading", lang))
    detected = await _accept_file(view, message.bot, message.from_user, lang, media)
    if detected is None:
        return
    # A student / parent is asked "for whom?" only when the sum cannot cover
    # everybody; staff may be paying for anyone, so they always choose.
    if not groups and (
        len(own) == 1 or R.covers_everyone(await R.student_entries(own), detected.get("detected_amount"))
    ):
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
    detected = await _accept_file(callback.message, callback.bot, callback.from_user, lang, media)
    if detected is None:
        return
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
    family = await _card_family(callback.from_user.id, sid)
    if len(family) > 1:
        await state.clear()
        await callback.answer()
        position = [str(s.get("Talaba_ID") or "").strip() for s in family].index(sid)
        await _show_card(callback, lang, sid, family, 1 << position)
        return
    name, group_name = await _begin_draft(state, student)
    await callback.answer()
    media = receipt_media(getattr(callback.message, "reply_to_message", None))
    if media is None:
        await state.update_data(rcpt_auto_sids=[sid])
        await _drop_buttons(callback.message)
        await _ask_file(callback.message, state, lang, name, group_name)
        return
    await state.clear()
    await _edit_or_answer(
        callback.message,
        ui("picked", lang, name=html.escape(name), group=html.escape(group_name or "—")),
        None,
    )
    view = await callback.message.answer(ui("reading", lang))
    detected = await _accept_file(view, callback.bot, callback.from_user, lang, media)
    if detected is None:
        return
    await _forward_family(view, state, callback.from_user, lang, [student], media, detected)


# ----------------------------------------------------------------------
# 👨‍👩‍👧‍👦 Several children of one family on one receipt
# ----------------------------------------------------------------------


async def _card_family(user_id: int, anchor: str) -> list[dict[str, Any]]:
    """Who can be ticked, ordered by ID: the sender's own people ("me"), or the
    picked student with the siblings this sender may submit for."""
    from app.sheets import get_sheets_manager

    own, _groups = await _submit_scope(user_id)

    def sid_of(student: dict[str, Any]) -> str:
        return str(student.get("Talaba_ID") or "").strip()

    if anchor == "me":
        return sorted(own, key=sid_of)
    student = await get_sheets_manager().a_get_student_by_id(anchor)
    if not student or not await can_submit(user_id, student):
        return []
    mine = {sid_of(s) for s in own} | {anchor}
    return [
        s for s in await family_group.family_of([student])
        if sid_of(s) in mine or await _can_open_group(user_id, str(s.get("Guruh") or ""))
    ]


async def _card_view(
    family: list[dict[str, Any]], mask: int, anchor: str, lang: str, amount: Optional[int]
) -> tuple[str, InlineKeyboardMarkup]:
    """The preview: every child with group and debt, how the sum would be split,
    one tick button each."""
    entries = await R.student_entries(family)
    chosen = [e for i, e in enumerate(entries) if mask >> i & 1]
    plan = {c["student_id"]: c for c in R.allocate_children(chosen, amount)} if amount and chosen else {}
    lines = [ui("card_title", lang)]
    if amount:
        lines.append(ui("sum_amount", lang, amount=money(amount, lang)))
    rows = []

    def data(act: str, new_mask: int) -> str:
        return f"rcpt:sel:{act}:{anchor}:{len(family)}:{new_mask:x}"

    for i, entry in enumerate(entries):
        ticked = bool(mask >> i & 1)
        mark = "✅" if ticked else "⬜"
        lines += ["", ui(
            "card_child", lang, mark=mark, name=html.escape(entry["student_name"]),
            group=html.escape(entry["group_name"] or "—"),
        ), ui("card_owed", lang, amount=money(sum(int(x["due"]) for x in entry["items"]), lang))]
        child = plan.get(entry["student_id"])
        if child:
            lines.append(ui(
                "card_pays", lang, paid=money(child["amount"] - child["surplus"], lang),
                left=money(child["remaining_due"], lang),
            ))
            if child["surplus"] > 0:
                lines.append(ui("card_advance", lang, amount=money(child["surplus"], lang)))
        rows.append([InlineKeyboardButton(
            text=f"{mark} {entry['student_name'][:30]} ({entry['group_name'][:20]})",
            callback_data=data("v", mask ^ (1 << i)),
        )])
    lines += ["", ui("card_hint", lang)]
    rows.append([InlineKeyboardButton(
        text=ui("btn_family", lang, n=len(family)), callback_data=data("v", (1 << len(family)) - 1),
    )])
    rows.append([InlineKeyboardButton(text=ui("btn_confirm", lang), callback_data=data("go", mask))])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=[*rows, *_cancel_kb(lang).inline_keyboard])


async def _show_card(
    callback: CallbackQuery, lang: str, anchor: str, family: list[dict[str, Any]], mask: int
) -> None:
    """Draws the card on the picker (a reply to the file, when one was sent)."""
    media = receipt_media(getattr(callback.message, "reply_to_message", None))
    amount = None
    if media is not None:
        if media[3] not in _READ_CACHE:
            await _edit_or_answer(callback.message, ui("reading", lang), None)
        detected = await _accept_file(callback.message, callback.bot, callback.from_user, lang, media)
        if detected is None:
            return
        # A repeat is said at once, before anybody is ticked.
        twin = await R.find_duplicate([], detected, media[3])
        if twin is not None:
            await _edit_or_answer(callback.message, _duplicate_text(twin, lang), None)
            return
        amount = detected.get("detected_amount")
    text, kb = await _card_view(family, mask, anchor, lang, amount)
    await _edit_or_answer(callback.message, text, kb)


@router.callback_query(F.data.startswith("rcpt:sel:"))
async def cb_receipt_select(callback: CallbackQuery, state: FSMContext) -> None:
    """Ticking children (v) and «✅ Tasdiqlash» (go): one receipt for all ticked."""
    if not callback.from_user or not callback.message:
        return
    lang = await database.get_user_lang(callback.from_user.id)
    try:
        _rcpt, _sel, act, anchor, size, raw = (callback.data or "").split(":")
        mask = int(raw, 16)
        family = await _card_family(callback.from_user.id, anchor)
    except ValueError:
        family, size = [], "0"
    if not family or len(family) != int(size):  # the family changed meanwhile
        await callback.answer(ui("expired", lang), show_alert=True)
        return
    students = [s for i, s in enumerate(family) if mask >> i & 1]
    if act != "go":
        await callback.answer()
        await _show_card(callback, lang, anchor, family, mask)
        return
    if not students:
        await callback.answer(ui("card_empty", lang), show_alert=True)
        return
    await callback.answer()
    media = receipt_media(getattr(callback.message, "reply_to_message", None))
    if media is None:
        await _drop_buttons(callback.message)
        await _ask_file_for(callback.message, state, lang, students)
        return
    await _edit_or_answer(callback.message, ui("reading", lang), None)
    detected = await _accept_file(callback.message, callback.bot, callback.from_user, lang, media)
    if detected is None:
        return
    await _forward_family(callback.message, state, callback.from_user, lang, students, media, detected)


@router.callback_query(F.data.startswith("rcpt:kin:"))
async def cb_receipt_kin(callback: CallbackQuery) -> None:
    """On the posted receipt: which siblings it pays. «✅ Tasdiqlash» stays the
    card owner's button."""
    if not callback.from_user or not callback.message:
        return
    from app.handlers import payments as P

    if not (R.can_decide(callback.from_user.id) or await P._is_admin(callback.from_user.id)):
        await callback.answer(R.tx("kin_denied"), show_alert=True)
        return
    parts = (callback.data or "").split(":", 3)
    if len(parts) < 3 or not parts[2].isdigit():
        await callback.answer()
        return
    res = await R.set_receipt_family(int(parts[2]), parts[3] if len(parts) > 3 else "")
    if not res["ok"]:
        await callback.answer(R.tx(res["reason"]), show_alert=True)
        return
    await callback.answer()
    receipt = res["receipt"]
    await R.refresh_review(callback.bot, receipt, R.family_kb(receipt, res["family"]), callback.message)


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
    """Card owner only: anybody else (Admins too) gets an alert and nothing changes.
    The result is ONLY a toast: no message is ever sent to the chat of the button."""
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
        await callback.answer(R.tx("toast_no_kept" if res.get("deleted") is False else done_key))
        # Pressed on the 🧾 Cheklar copy, not in the topic: its buttons are done too.
        receipt = await database.get_payment_receipt(receipt_id) or {}
        if callback.message and callback.message.message_id != int(receipt.get("log_message_id") or 0):
            await _drop_buttons(callback.message)
        return
    reason = str(res.get("reason") or "")
    if reason == "already" and callback.message:
        receipt = await database.get_payment_receipt(receipt_id) or {}
        if receipt.get("status") in {"confirmed", "rejected"}:
            await _drop_buttons(callback.message)  # a decided receipt keeps no live buttons
    if reason == "partial":
        text = R.tx("partial", done=res["done"], total=res["total"])
    else:
        text = R.tx(reason if reason in {"already", "dates_missing"} else "failed")
    await callback.answer(text, show_alert=True)


@router.callback_query(F.data.startswith("pay_ok:"))
async def cb_pay_ok(callback: CallbackQuery) -> None:
    await _decide(callback, R.confirm_receipt, "toast_ok")


@router.callback_query(F.data.startswith("pay_no:"))
async def cb_pay_no(callback: CallbackQuery) -> None:
    await _decide(callback, R.reject_receipt, "toast_no")
