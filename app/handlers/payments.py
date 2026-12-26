import asyncio
import contextlib
import contextvars
import hashlib
import html
import logging
import os
import re
import uuid
from datetime import date, datetime
from typing import Any, Optional

import aiosqlite
from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.handlers.undo import with_undo
from app.services import undo
from app.db_conn import connect as db_connect
from app.services import debtors_report
from app.services import delivery
from app.services import money_input
from app.services import debt_queue, family_links, payment_history, payment_notice, remaining_payments
from app.services.fin_texts import ft as fin_ft
from app.services.period_span import period_full, span_from_cycle, span_from_row
from app.services.fin_texts import money as fin_money
from app.services.money_input import currency as _money_currency
from app.services.money_input import format_amount as _money_format_amount
from app import config
from app.utils import (
    dual_role_header,
    format_clickable_person,
    format_clickable_phone,
    format_clickable_telegram,
    now_tashkent,
)
from app.config import ADMIN_IDS, DB_PATH, TZ
from app.database import (
    create_revert_notice_prompt,
    get_cycle_period,
    resolve_revert_notice_prompt,
    get_cycle_overrides_sync,
    get_partial_payments_sync,
    AUDIT_PAYMENT_CONFIRMED,
    AUDIT_PAYMENT_PARTIAL,
    AUDIT_PAYMENT_REVERTED,
    clear_partial_payment,
    set_partial_payment,
    get_partial_payment,
    get_legacy_debts,
    log_audit_event,
    get_unpaid_legacy_debts_map,
    get_notification_details,
    get_pending_action,
    get_teacher_by_telegram_id,
    get_user,
    get_user_lang,
    has_dual_student_parent_role,
    register_debt_cache_invalidator,
    save_notification_details,
    sync_student_debt_everywhere,
    update_pending_action_status,
)
from app.debt_view import (
    build_debt_notice,
    compute_children_debts,
    format_admin_extra_lines,
    format_total_debt_lines,
    load_group_fees,
    send_expandable_notice,
)
from app.debt_view import _dt as debt_text
from app.debt_view import format_uzs as debt_format_uzs
from app.keyboards import (
    InlineKeyboardBuilder,
    build_expandable_notif_kb,
    groups_inline_kb,
    pair_buttons,
    payment_confirm_kb,
    student_payment_detail_kb,
    students_list_kb,
    with_receipt_button,
)
from app.locales import (
    debt_closing,
    strip_empty_card_lines,
    button_texts,
    format_human_cycle_title,
    format_lesson_line,
    format_next_payment_info,
    format_uz_date,
    t,
)
from app.sheets import SheetsManager, _is_paid_status, get_sheets_manager
from app.states import PaymentStates

logger = logging.getLogger(__name__)

router = Router(name="payments")

PAYMENT_CONFIRM_MENU_TEXTS = button_texts(
    "menu_admin_payments", "menu_teacher_payments"
)

STUDENT_PARENT_PAYMENTS_TEXTS = button_texts(
    "menu_student_payments", "menu_parent_payments"
)

DEBTORS_MENU_TEXTS = button_texts("menu_admin_debtors", "menu_teacher_debtors")

LOCAL_TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "fee_summary_line": "💰 Guruh oylik to‘lovi: <b>{fee} so'm</b>",
        "cycle_fee_line": "💰 To‘lov summasi: <b>{fee} so'm</b>",
        "debt_summary_line": (
            "⚠️ Jami qarzdorlik: <b>{months} oy × {fee} = {total} so'm</b>\n"
            "🗓 Qarzdor sikllar: <i>{cycles}</i>"
        ),
        "debtor_amount_part": "💰 <b>{months} oy × {fee} = {total} so'm</b>",
        "debtors_grand_total": (
            "\n━━━━━━━━━━━━━━\n"
            "👥 Jami qarzdorlar: <b>{count} ta</b>\n"
            "💵 Umumiy qarz summasi: <b>{total} so'm</b>"
        ),
        "btn_remind_debtors": "📢 Eslatma yuborish",
        "btn_debtors_compact": "🔼 Qisqacha",
        "btn_debtors_all": "📋 Hammasi (guruhma-guruh)",
        "btn_debtors_back": "⬅️ Barcha guruhlar",
        "btn_debtors_pdf": "📄 PDF yuklab olish",
        "btn_debtors_pdf_group": "📄 Shu guruh PDF",
        "debtors_group_header": "📚 <b>{group}</b> · Jami qarz: <b>{total} so'm</b>",
        "debtors_card_header": (
            "💳 <b>QARZDOR TALABALAR RO‘YXATI</b>\n\n"
            "👥 Jami qarzdorlar: <b>{count} nafar</b>\n"
            "💰 Umumiy qarz: <b>{total} so'm</b>\n"
            "━━━━━━━━━━━━━━━━━━━━"
        ),
        "debtors_card_header_cont": "💳 <b>QARZDOR TALABALAR</b> (davomi, {page}-sahifa)\n━━━━━━━━━━━━━━━━━━━━",
        "debtor_card": (
            "<b>{index}.</b> 👤 <b>{name}</b>\n"
            "🗓 Oy: {period}\n"
            "{debt_lines}\n"
            "📞 Tel: {phone}"
        ),
        "debtor_phone_missing": "Kiritilmagan",
        "debtor_card_paid": (
            "\n💵 Umumiy oylik to‘lov: <b>{gross} so'm</b>"
            "\n✅ To‘langan summa: <b>{paid} so'm</b>"
            "\n❗️ Qolgan qarz: <b>{remaining} so'm</b>"
        ),
        "debtor_card_father": "\n👨 Otasi: {person}",
        "debtor_card_mother": "\n👩 Onasi: {person}",
        "debtor_card_parent": "\n👪 Ota-ona: {person}",
        "debtor_period_previous": "Avvalgi qarz",
        "btn_debtors_detailed": "📄 Batafsil",
        "debtor_compact_line": (
            "• <b>{name}</b> ({group})\n"
            "  📞 {phone} | 💰 <b>{total} so'm</b>"
        ),
        "debtor_unpaid_cycle_line": "  🗓 <b>{cycle}</b>: {lessons}",
        "debtor_dates_copy_line": "  📋 Sanalar: <code>{dates}</code>",
        "parent_child_payment_block": (
            "👶 Farzand: <b>{child_fio}</b>\n"
            "📚 Guruh: <b>{group_name}</b>\n"
            "💵 Oylik to'lov: <b>{monthly_fee} so'm</b>\n"
            "📊 Holati: <b>{status_text}</b>\n"
            "❗️ Qarzdorlik: <b>{child_debt} so'm ({debt_months} oy)</b>"
        ),
        "parent_total_debt_footer": (
            "━━━━━━━━━━━━━━\n"
            "💰 Barcha farzandlar bo'yicha umumiy qarzdorlik: <b>{total_debt} so'm</b>\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "reminder_student": (
            "🔔 <b>To‘lov eslatmasi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 Qarzdor oylar: <b>{cycles}</b>\n"
            "💰 Qarzdorlik summasi: <b>{months} oy × {fee} = {total} so'm</b>\n\n"
            "💳 Karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "reminder_parent_same_group": (
            "🔔 <b>To‘lov eslatmasi</b>\n\n"
            "📚 Guruh: <b>{group}</b> (Oylik to‘lov: <b>{fee} so'm</b>)\n\n"
            "👨‍👩‍👧‍👦 <b>Farzandlaringiz ({child_count} nafar):</b>\n{children_lines}\n\n"
            "{amount_lines}\n\n"
            "💳 Karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "reminder_parent_multi_group": (
            "🔔 <b>Umumiy to‘lov eslatmasi</b>\n\n"
            "{groups_blocks}\n\n"
            "━━━━━━━━━━━━━━\n"
            "{amount_lines}\n\n"
            "💳 Karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "reminder_sent_report_short": (
            "✅ <b>Qarzdorlik eslatmasi yuborildi!</b>\n\n"
            "🎓 Talabalarga yuborildi: <b>{stu_sent} ta</b>\n"
            "👨‍👩‍👧 Ota-onalarga yuborildi: <b>{par_sent} ta</b>\n"
            "📨 Jami xabarlar: <b>{total_sent} ta</b>\n\n"
            "<i>Batafsil ro‘yxat va aloqa havolalarini ko‘rish uchun pastdagi tugmani bosing.</i>"
        ),
        "reminder_sent_report_detailed": (
            "✅ <b>Qarzdorlik eslatmasi hisoboti (Batafsil)</b>\n\n"
            "🎓 Talabalar: <b>{stu_sent} ta</b> | 👨‍👩‍👧 Ota-onalar: <b>{par_sent} ta</b>\n\n"
            "🎓 <b>Xabar yuborilgan talabalar:</b>\n{student_lines}\n\n"
            "👨‍👩‍👧 <b>Xabar yuborilgan ota-onalar:</b>\n{parent_lines}"
        ),
        "payment_confirmed_instant_admin": (
            "✅ <b>To‘lov tasdiqlandi va jadval yashil rangga bo‘yaldi!</b>\n\n"
            "👤 Talaba: <b>{student_name}</b> ({group})\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>"
        ),
        "signature_center": "\n\nMishkat NTM Ma'muriyati",
    },
    "cyrl": {
        "fee_summary_line": "💰 Гуруҳ ойлик тўлови: <b>{fee} сўм</b>",
        "cycle_fee_line": "💰 Тўлов суммаси: <b>{fee} сўм</b>",
        "debt_summary_line": (
            "⚠️ Жами қарздорлик: <b>{months} ой × {fee} = {total} сўм</b>\n"
            "🗓 Қарздор сикллар: <i>{cycles}</i>"
        ),
        "debtor_amount_part": "💰 <b>{months} ой × {fee} = {total} сўм</b>",
        "debtors_grand_total": (
            "\n━━━━━━━━━━━━━━\n"
            "👥 Жами қарздорлар: <b>{count} та</b>\n"
            "💵 Умумий қарз суммаси: <b>{total} сўм</b>"
        ),
        "btn_remind_debtors": "📢 Эслатма юбориш",
        "btn_debtors_compact": "🔼 Қисқача",
        "btn_debtors_all": "📋 Ҳаммаси (гуруҳма-гуруҳ)",
        "btn_debtors_back": "⬅️ Барча гуруҳлар",
        "btn_debtors_pdf": "📄 PDF юклаб олиш",
        "btn_debtors_pdf_group": "📄 Шу гуруҳ PDF",
        "debtors_group_header": "📚 <b>{group}</b> · Жами қарз: <b>{total} сўм</b>",
        "debtors_card_header": (
            "💳 <b>ҚАРЗДОР ТАЛАБАЛАР РЎЙХАТИ</b>\n\n"
            "👥 Жами қарздорлар: <b>{count} нафар</b>\n"
            "💰 Умумий қарз: <b>{total} сўм</b>\n"
            "━━━━━━━━━━━━━━━━━━━━"
        ),
        "debtors_card_header_cont": "💳 <b>ҚАРЗДОР ТАЛАБАЛАР</b> (давоми, {page}-саҳифа)\n━━━━━━━━━━━━━━━━━━━━",
        "debtor_card": (
            "<b>{index}.</b> 👤 <b>{name}</b>\n"
            "🗓 Ой: {period}\n"
            "{debt_lines}\n"
            "📞 Тел: {phone}"
        ),
        "debtor_phone_missing": "Киритилмаган",
        "debtor_card_paid": (
            "\n💵 Умумий ойлик тўлов: <b>{gross} сўм</b>"
            "\n✅ Тўланган сумма: <b>{paid} сўм</b>"
            "\n❗️ Қолган қарз: <b>{remaining} сўм</b>"
        ),
        "debtor_card_father": "\n👨 Отаси: {person}",
        "debtor_card_mother": "\n👩 Онаси: {person}",
        "debtor_card_parent": "\n👪 Ота-она: {person}",
        "debtor_period_previous": "Аввалги қарз",
        "btn_debtors_detailed": "📄 Батафсил",
        "debtor_compact_line": (
            "• <b>{name}</b> ({group})\n"
            "  📞 {phone} | 💰 <b>{total} сўм</b>"
        ),
        "debtor_unpaid_cycle_line": "  🗓 <b>{cycle}</b>: {lessons}",
        "debtor_dates_copy_line": "  📋 Саналар: <code>{dates}</code>",
        "parent_child_payment_block": (
            "👶 Фарзанд: <b>{child_fio}</b>\n"
            "📚 Гуруҳ: <b>{group_name}</b>\n"
            "💵 Ойлик тўлов: <b>{monthly_fee} сўм</b>\n"
            "📊 Ҳолати: <b>{status_text}</b>\n"
            "❗️ Қарздорлик: <b>{child_debt} сўм ({debt_months} ой)</b>"
        ),
        "parent_total_debt_footer": (
            "━━━━━━━━━━━━━━\n"
            "💰 Барча фарзандлар бўйича умумий қарздорлик: <b>{total_debt} сўм</b>\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "reminder_student": (
            "🔔 <b>Тўлов эслатмаси</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Қарздор ойлар: <b>{cycles}</b>\n"
            "💰 Қарздорлик суммаси: <b>{months} ой × {fee} = {total} сўм</b>\n\n"
            "💳 Карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "reminder_parent_same_group": (
            "🔔 <b>Тўлов эслатмаси</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b> (Ойлик тўлов: <b>{fee} сўм</b>)\n\n"
            "👨‍👩‍👧‍👦 <b>Фарзандларингиз ({child_count} нафар):</b>\n{children_lines}\n\n"
            "{amount_lines}\n\n"
            "💳 Карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "reminder_parent_multi_group": (
            "🔔 <b>Умумий тўлов эслатмаси</b>\n\n"
            "{groups_blocks}\n\n"
            "━━━━━━━━━━━━━━\n"
            "{amount_lines}\n\n"
            "💳 Карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "reminder_sent_report_short": (
            "✅ <b>Қарздорлик эслатмаси юборилди!</b>\n\n"
            "🎓 Талабаларга юборилди: <b>{stu_sent} та</b>\n"
            "👨‍👩‍👧 Ота-оналарга юборилди: <b>{par_sent} та</b>\n"
            "📨 Жами хабарлар: <b>{total_sent} та</b>\n\n"
            "<i>Батафсил рўйхат ва алоқа ҳаволаларини кўриш учун пастдаги тугмани босинг.</i>"
        ),
        "reminder_sent_report_detailed": (
            "✅ <b>Қарздорлик эслатмаси ҳисоботи (Батафсил)</b>\n\n"
            "🎓 Талабалар: <b>{stu_sent} та</b> | 👨‍👩‍👧 Ота-оналар: <b>{par_sent} та</b>\n\n"
            "🎓 <b>Хабар юборилган талабалар:</b>\n{student_lines}\n\n"
            "👨‍👩‍👧 <b>Хабар юборилган ота-оналар:</b>\n{parent_lines}"
        ),
        "payment_confirmed_instant_admin": (
            "✅ <b>Тўлов тасдиқланди ва жадвал яшил рангга бўялди!</b>\n\n"
            "👤 Талаба: <b>{student_name}</b> ({group})\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>"
        ),
        "signature_center": "\n\nМишкат НТМ Маъмурияти",
    },
}


def _lt(key: str, lang: str = "latn", **kwargs: Any) -> str:
    safe_lang = lang if lang in LOCAL_TEXTS else "latn"
    template = LOCAL_TEXTS[safe_lang].get(key) or LOCAL_TEXTS["latn"].get(key, key)
    return strip_empty_card_lines(template.format(**kwargs)) if kwargs else template


def _parse_chat_id(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val != 0 else None
    if isinstance(val, float):
        try:
            int_val = int(val)
            return int_val if int_val != 0 and float(int_val) == val else None
        except (ValueError, OverflowError):
            return None
    cleaned = str(val).strip()
    if not cleaned or cleaned == "Ma'lumot kiritilmagan":
        return None
    if re.fullmatch(r"-?\d+(?:\.0+)?", cleaned):
        int_val = int(cleaned.split(".", 1)[0])
        return int_val if int_val != 0 else None
    return None


def _normalize_phone_key(phone: Any) -> str:
    cleaned = str(phone or "").strip()
    if not cleaned or cleaned in {"Ma'lumot kiritilmagan", "Yo'q", "yo'q", "yoq", "—", "-"}:
        return ""
    digits = re.sub(r"\D", "", cleaned)
    if not digits or len(digits) < 7:
        return ""
    if len(digits) == 9:
        return f"998{digits}"
    if len(digits) == 12 and digits.startswith("998"):
        return digits
    return digits


def _get_default_monthly_fee() -> int:
    cfg_val = getattr(config, "DEFAULT_MONTHLY_FEE", None)
    if cfg_val is not None and str(cfg_val).strip() != "":
        cleaned = re.sub(r"[^\d]", "", str(cfg_val).strip())
        if cleaned:
            return int(cleaned)
    env_val = os.getenv("DEFAULT_MONTHLY_FEE", "").strip()
    if env_val:
        cleaned = re.sub(r"[^\d]", "", env_val)
        if cleaned:
            return int(cleaned)
    return config.DEFAULT_GROUP_FEE


def _parse_group_fee(group: Optional[dict[str, Any]]) -> int:
    if group:
        raw = str(group.get("Oylik_Tolov_Summa", "")).strip()
        if raw:
            cleaned = re.sub(r"[^\d]", "", raw)
            if cleaned:
                val = int(cleaned)
                if val > 0:
                    return val
    return _get_default_monthly_fee()


def _format_uzs(amount: int) -> str:
    return _money_format_amount(amount)


def _count_debt_months(debt_raw: str) -> int:
    """Cycle months of Qarzdor_Oylar (the old-debt token is never counted)."""
    from app.services.debt_raw import cycle_months

    return cycle_months(debt_raw)


def _format_lesson_attendance_stats(
    held: int, attended: int, missed: int, lang: str
) -> str:
    if lang == "cyrl":
        return (
            f"📊 <b>{held}</b> та ўтилган дарс: "
            f"<b>{attended}</b> та келган, <b>{missed}</b> та келмаган"
        )
    return (
        f"📊 <b>{held}</b> ta o'tilgan dars: "
        f"<b>{attended}</b> ta kelgan, <b>{missed}</b> ta kelmagan"
    )


async def _resolve_debtor_stats(
    sheets: SheetsManager, debtor: dict[str, Any], group_name: str
) -> dict[str, Any]:
    if (
        "total_held_lessons" in debtor
        and "attended_lessons" in debtor
        and "missed_lessons" in debtor
    ):
        return {
            "total_held_lessons": int(debtor.get("total_held_lessons") or 0),
            "attended_lessons": int(debtor.get("attended_lessons") or 0),
            "missed_lessons": int(debtor.get("missed_lessons") or 0),
            "cycle_title": str(debtor.get("cycle_title") or ""),
        }
    return await asyncio.to_thread(
        sheets.get_student_cycle_lesson_stats,
        group_name,
        str(debtor.get("Talaba_ID", "")).strip(),
        str(debtor.get("F.I.O.", "")).strip(),
    )


def _get_payment_card_info() -> tuple[str, str]:
    """Configured payment card; '—' placeholders are stripped from messages."""
    from app.config import get_payment_card

    card_number, card_owner = get_payment_card()
    return card_number or "—", card_owner or "—"


def _normalize_phone(raw_phone: str) -> str:
    cleaned = str(raw_phone or "").strip()
    if not cleaned:
        return ""
    compact = re.sub(r"[^\d+]", "", cleaned)
    if re.fullmatch(r"\d{9}", compact):
        return f"+998{compact}"
    if re.fullmatch(r"998\d{9}", compact):
        return f"+{compact}"
    if compact and not compact.startswith("+") and len(compact) >= 7:
        return f"+{compact}"
    return compact


def _format_tel_link(raw_phone: str, lang: str = "latn") -> str:
    """One-tap tel: link; "—" when there is no number."""
    cleaned = str(raw_phone or "").strip()
    if not cleaned or cleaned == "—":
        return "—"
    return format_clickable_phone(cleaned, lang, fallback="—")


def _format_tg_link(
    raw_tg: str = "", chat_id: Any = None, fallback_label: str = "Telegram"
) -> str:
    cid_int = _parse_chat_id(chat_id)
    return format_clickable_telegram(
        raw_tg, cid_int if cid_int and cid_int > 0 else None, fallback="—", label=fallback_label
    )



def _safe_truncate_html_lines(text: str, limit: int = 3950) -> str:
    if len(text) <= limit:
        return text
    out_lines: list[str] = []
    cur_len = 0
    for line in text.split("\n"):
        add_len = len(line) + (1 if out_lines else 0)
        if cur_len + add_len > limit - 4:
            break
        out_lines.append(line)
        cur_len += add_len
    return "\n".join(out_lines) + "\n..."


def _debt_report_toggle_kb(
    notif_id: str, is_detailed: bool, lang: str
) -> InlineKeyboardMarkup:
    btn_text = t("btn_short", lang) if is_detailed else t("btn_detailed", lang)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=btn_text,
                    callback_data=f"debt_rep_toggle:{notif_id}:{int(not is_detailed)}",
                )
            ]
        ]
    )


async def _is_admin(user_id: int) -> bool:
    if user_id in ADMIN_IDS:
        return True
    db_user = await get_user(user_id)
    if db_user and db_user.get("role") == "admin":
        return True
    try:
        async with db_connect(DB_PATH) as db:
            async with db.execute(
                "SELECT 1 FROM dynamic_admins WHERE telegram_id = ?;",
                (user_id,),
            ) as cur:
                if await cur.fetchone():
                    return True
    except Exception:
        pass
    return False


async def _resolve_actor_teacher_name(
    user_id: int, group: Optional[dict[str, Any]]
) -> str:
    db_tch = await get_teacher_by_telegram_id(user_id)
    if db_tch and db_tch.get("full_name"):
        return str(db_tch["full_name"]).strip()
    sheets = get_sheets_manager()
    try:
        sheet_tch = await sheets.a_get_teacher_by_chat_id(user_id)
        if sheet_tch and sheet_tch.get("F.I.O."):
            fio = str(sheet_tch["F.I.O."]).strip()
            if fio and fio != "Ma'lumot kiritilmagan":
                return fio
    except Exception:
        pass
    db_usr = await get_user(user_id)
    if db_usr and db_usr.get("full_name"):
        return str(db_usr["full_name"]).strip()
    if group and group.get("Ustoz_FIO"):
        return str(group["Ustoz_FIO"]).strip()
    return str(user_id)


async def _get_authorized_groups(user_id: int) -> tuple[bool, list[dict[str, Any]]]:
    sheets = get_sheets_manager()
    if await _is_admin(user_id):
        groups = await asyncio.to_thread(sheets.get_all_groups)
        return True, groups
    raw_groups = await asyncio.to_thread(sheets.get_teacher_groups, user_id)
    teacher_groups = [
        g
        for g in raw_groups
        if str(g.get("Ustoz_Chat_ID", "")).strip() == str(user_id)
    ]
    if teacher_groups:
        return True, teacher_groups
    return False, []


# 🧾 Receipt confirmations ("✅ Pul tushdi" by the card owner) and advance
# auto-payments run the normal payment engine as a TRUSTED actor for exactly
# that call (scoped by a ContextVar, never global).
_TRUSTED_PAYMENT_ACTOR: "contextvars.ContextVar[Optional[int]]" = contextvars.ContextVar(
    "trusted_payment_actor", default=None
)


_TRUSTED_PAYMENT_ROLE: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "trusted_payment_role", default=None
)


@contextlib.contextmanager
def trusted_payment_actor(user_id: int, role: Optional[str] = None):
    """Lets ONE verified non-teacher actor (the card owner confirming a receipt,
    or the system advance account) run the payment engine for this call only;
    ``role`` is what the payment history shows (e.g. "Karta egasi")."""
    token = _TRUSTED_PAYMENT_ACTOR.set(int(user_id))
    role_token = _TRUSTED_PAYMENT_ROLE.set(role)
    try:
        yield
    finally:
        _TRUSTED_PAYMENT_ROLE.reset(role_token)
        _TRUSTED_PAYMENT_ACTOR.reset(token)


async def _can_manage_group(user_id: int, group_name: str) -> bool:
    trusted = _TRUSTED_PAYMENT_ACTOR.get()
    if trusted is not None and int(user_id) == trusted:
        return True
    if await _is_admin(user_id):
        return True
    sheets = get_sheets_manager()
    teacher_groups = await asyncio.to_thread(sheets.get_teacher_groups, user_id)
    target = group_name.strip().lower()
    return any(
        g.get("Guruh_Nomi", "").strip().lower() == target
        and str(g.get("Ustoz_Chat_ID", "")).strip() == str(user_id)
        for g in teacher_groups
    )


def _enrich_cycle_with_weekdays(
    cycle: dict[str, Any], base_year: int
) -> dict[str, Any]:
    lessons = cycle.get("lessons", [])
    running_year = base_year
    prev_month: Optional[int] = None
    enriched_lessons: list[dict[str, Any]] = []

    for idx, lesson in enumerate(lessons, start=1):
        d_str = str(lesson.get("date", "")).strip()
        weekday_idx: Optional[int] = None
        try:
            day_val, month_val = map(int, d_str.split("."))
            if prev_month is not None and month_val < prev_month:
                running_year += 1
            prev_month = month_val
            weekday_idx = date(running_year, month_val, day_val).weekday()
        except ValueError:
            weekday_idx = None

        enriched_lessons.append(
            {
                "lesson_num": idx,
                "date": d_str,
                "mark": lesson.get("mark", "⏳"),
                "weekday_idx": weekday_idx,
            }
        )

    enriched = dict(cycle)
    enriched["enriched_lessons"] = enriched_lessons
    enriched["lesson_count"] = len(enriched_lessons)
    return enriched


def _fetch_full_cycle_history_sync(
    group_name: str, student_id: str
) -> list[dict[str, Any]]:
    sheets = get_sheets_manager()
    current_year = now_tashkent().year
    cycles: list[dict[str, Any]] = []
    seen_titles: set[str] = set()

    for yr in (current_year - 1, current_year):
        yr_cycles = sheets.get_student_cycle_history(group_name, student_id, year=yr)
        for c in yr_cycles:
            title = c["cycle_title"]
            if title not in seen_titles:
                seen_titles.add(title)
                enriched = _enrich_cycle_with_weekdays(c, yr)
                enriched["cycle_year"] = yr
                cycles.append(enriched)

    # Prorated ("🆕 Bugundan qo‘shildi") cycles of this student in this group.
    group_key = group_name.strip().lower()
    overrides_by_title = {
        o["cycle_title"]: {
            "remaining_lessons": o["remaining_lessons"],
            "custom_amount": o["custom_amount"],
        }
        for o in get_cycle_overrides_sync(student_id)
        if o["group_name"] == group_key
    }
    for cyc in cycles:
        cyc["student_overrides"] = overrides_by_title
        ov = overrides_by_title.get(str(cyc.get("cycle_title") or "").strip())
        if ov:
            cyc["prorated_remaining"] = ov["remaining_lessons"]
            cyc["prorated_amount"] = ov["custom_amount"]
    # Partial payments ("🟡 Qisman to‘lov") of still-unpaid cycles.
    partial_by_title = {p["cycle_title"]: p for p in get_partial_payments_sync(student_id)}
    for cyc in cycles:
        part = partial_by_title.get(str(cyc.get("cycle_title") or "").strip())
        if part and not cyc.get("is_paid"):
            cyc["partial_paid"] = int(part["paid_amount"])
            cyc["partial_remaining"] = int(part["remaining_debt"])
    return cycles


def _cycle_part_display(debt_raw: str) -> str:
    """Cycle part of Qarzdor_Oylar for display (old-debt token removed:
    old months are always shown from SQLite)."""
    from app.services.debt_raw import cycle_raw, cycle_titles

    titles = cycle_titles(debt_raw)
    return "; ".join(titles) if titles else cycle_raw(debt_raw)


def _debt_sum_with_overrides(
    debt_raw: str, fee: int, overrides_by_title: Optional[dict[str, Any]]
) -> int:
    """Debt total: prorated cycles at their custom amount, every other at full fee."""
    from app.services.debt_raw import cycle_titles

    months = _count_debt_months(debt_raw)
    titles = set(cycle_titles(debt_raw))
    prorated = [
        v for k, v in (overrides_by_title or {}).items() if k in titles
    ][: max(months, 0)]
    return (max(months, 0) - len(prorated)) * int(fee) + sum(
        int(v.get("custom_amount") or 0) for v in prorated
    )


def _format_cycle_display_title(cycle: dict[str, Any], lang: str) -> str:
    num = int(cycle.get("cycle_number") or 1)
    count = int(cycle.get("lesson_count") or len(cycle.get("lessons", [])) or 12)
    if cycle.get("prorated_remaining"):
        human = t(
            "human_cycle_label_prorated",
            lang,
            num=num,
            remaining=int(cycle["prorated_remaining"]),
        )
    else:
        human = format_human_cycle_title(num, count, lang)
    raw_title = cycle.get("cycle_title", "")
    return f"{human} — {raw_title}" if raw_title else human


def _compute_next_payment_info(cycle: dict[str, Any], lang: str) -> str:
    lessons = cycle.get("enriched_lessons") or cycle.get("lessons") or []
    total_lessons = len(lessons) or int(cycle.get("lesson_count") or 12)
    last_date = (
        lessons[-1].get("date", "") if lessons else cycle.get("end_date", "")
    )
    last_date_fmt = format_uz_date(last_date, lang) if last_date else "-"
    return format_next_payment_info(total_lessons, last_date_fmt or "-", lang)


def _build_lessons_lines(cycle: dict[str, Any], lang: str) -> str:
    enriched = cycle.get("enriched_lessons")
    if not enriched:
        enriched = _enrich_cycle_with_weekdays(
            cycle, now_tashkent().year
        ).get("enriched_lessons", [])
    if not enriched:
        return "—"
    return "\n".join(
        format_lesson_line(
            lesson_num=item["lesson_num"],
            date_str=format_uz_date(item["date"], lang),
            weekday_idx=item.get("weekday_idx"),
            mark=item["mark"],
            lang=lang,
        )
        for item in enriched
    )


def _cycles_selection_kb(
    cycles: list[dict[str, Any]], lang: str
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for idx, c in enumerate(cycles):
        icon = "✅" if c["is_paid"] else "❌"
        builder.button(
            text=f"{icon} {_format_cycle_display_title(c, lang)}",
            callback_data=f"pay_cyc:{idx}",
        )
    builder.adjust(2)
    builder.row(
        InlineKeyboardButton(text=t("btn_back", lang), callback_data="pay_cyc:__back__"),
        InlineKeyboardButton(
            text=t("btn_cancel", lang), callback_data="pay_cyc:__cancel__"
        ),
    )
    return builder.as_markup()


def _format_teacher_payment_text(
    student_name: str,
    group_name: str,
    cycle: dict[str, Any],
    is_detailed: bool,
    lang: str,
    monthly_fee: Optional[int] = None,
    debt_raw: str = "",
) -> str:
    payment_status = (
        t("status_paid", lang) if cycle["is_paid"] else t("status_unpaid", lang)
    )
    card_number, card_owner = _get_payment_card_info()
    cycle_display = _format_cycle_display_title(cycle, lang)
    next_payment_info = _compute_next_payment_info(cycle, lang)
    fee = monthly_fee if monthly_fee is not None else _get_default_monthly_fee()
    fee_fmt = _format_uzs(fee)
    debt_count = _count_debt_months(debt_raw)
    debt_total = _debt_sum_with_overrides(
        debt_raw, fee, cycle.get("student_overrides")
    )

    fee_lines = _lt("fee_summary_line", lang, fee=fee_fmt)
    if cycle.get("prorated_amount") and not cycle["is_paid"]:
        fee_lines += "\n" + _lt(
            "cycle_fee_line", lang, fee=_format_uzs(int(cycle["prorated_amount"]))
        )
    if cycle.get("partial_paid") and not cycle["is_paid"]:
        due = int(cycle.get("prorated_amount") or fee)
        fee_lines += "\n" + t(
            "payment_partial_card_lines",
            lang,
            due=_format_uzs(due),
            paid=_format_uzs(int(cycle["partial_paid"])),
            remaining=_format_uzs(max(0, due - int(cycle["partial_paid"]))),
        )
    if debt_count > 0:
        fee_lines += "\n" + _lt(
            "debt_summary_line",
            lang,
            months=debt_count,
            fee=fee_fmt,
            total=_format_uzs(debt_total),
            cycles=html.escape(_cycle_part_display(debt_raw)),
        )

    if not is_detailed:
        base = t(
            "payment_summary_compact",
            lang,
            student_name=html.escape(student_name),
            group=html.escape(group_name),
            cycle_title=html.escape(cycle_display),
            next_payment_info=html.escape(next_payment_info),
            payment_status=payment_status,
            card_number=html.escape(card_number),
            card_owner=html.escape(card_owner),
        )
        return f"{base}\n\n{fee_lines}"

    dates_lines = _build_lessons_lines(cycle, lang)
    start_uz = format_uz_date(cycle.get("start_date", ""), lang)
    end_uz = format_uz_date(cycle.get("end_date", ""), lang)
    detailed_base = t(
        "payment_summary_detailed",
        lang,
        student_name=html.escape(student_name),
        group=html.escape(group_name),
        cycle_title=html.escape(cycle_display),
        start_date=html.escape(start_uz or "—"),
        end_date=html.escape(end_uz or "—"),
        next_payment_info=html.escape(next_payment_info),
        present_count=cycle.get("present_count", 0),
        absent_count=cycle.get("absent_count", 0),
        payment_status=payment_status,
        dates_lines=dates_lines,
        card_number=html.escape(card_number),
        card_owner=html.escape(card_owner),
    )
    return f"{detailed_base}\n\n{fee_lines}"


def _get_student_cycle_status_label(
    cycle: dict[str, Any],
    debt_titles: set[str],
    lang: str,
) -> str:
    if cycle["is_paid"]:
        return t("status_paid", lang)
    lessons = cycle.get("lessons", [])
    all_marked = bool(lessons) and all(
        lesson.get("mark") in {"✅", "❌"} for lesson in lessons
    )
    if cycle["cycle_title"] in debt_titles or all_marked:
        return t("status_unpaid", lang)
    return t("status_active_cycle", lang)


def _format_student_cycle_text(
    cycle: dict[str, Any],
    status_label: str,
    is_detailed: bool,
    lang: str,
    monthly_fee: Optional[int] = None,
    debt_raw: str = "",
) -> str:
    cycle_display = _format_cycle_display_title(cycle, lang)
    next_payment_info = _compute_next_payment_info(cycle, lang)
    fee = monthly_fee if monthly_fee is not None else _get_default_monthly_fee()
    cycle_fee = int(cycle.get("prorated_amount") or fee)
    fee_fmt = _format_uzs(cycle_fee)
    debt_count = _count_debt_months(debt_raw)
    debt_total = _debt_sum_with_overrides(
        debt_raw, fee, cycle.get("student_overrides")
    )

    if not is_detailed:
        compact_text = t(
            "student_payment_cycle_compact",
            lang,
            cycle_title=html.escape(cycle_display),
            next_payment_info=html.escape(next_payment_info),
            status_label=status_label,
        )
        if not cycle["is_paid"]:
            compact_text = f"{compact_text}\n{_lt('cycle_fee_line', lang, fee=fee_fmt)}"
        return compact_text

    card_number, card_owner = _get_payment_card_info()
    dates_lines = _build_lessons_lines(cycle, lang)
    start_uz = format_uz_date(cycle.get("start_date", ""), lang)
    end_uz = format_uz_date(cycle.get("end_date", ""), lang)
    body = t(
        "student_payment_cycle_detailed",
        lang,
        cycle_title=html.escape(cycle_display),
        start_date=html.escape(start_uz or "—"),
        end_date=html.escape(end_uz or "—"),
        next_payment_info=html.escape(next_payment_info),
        present_count=cycle.get("present_count", 0),
        absent_count=cycle.get("absent_count", 0),
        status_label=status_label,
        dates_lines=dates_lines,
    )
    fee_block = _lt("cycle_fee_line", lang, fee=fee_fmt)
    if debt_count > 0:
        fee_block += "\n" + _lt(
            "debt_summary_line",
            lang,
            months=debt_count,
            fee=_format_uzs(fee),
            total=_format_uzs(debt_total),
            cycles=html.escape(_cycle_part_display(debt_raw)),
        )
    card_block = t(
        "payment_card_block",
        lang,
        card_number=html.escape(card_number),
        card_owner=html.escape(card_owner),
    )
    return f"{body}\n\n{fee_block}\n\n{card_block}"


def _build_parent_payment_context_lines(
    target_student: dict[str, Any],
    group_name: str,
    monthly_fee: int,
    parent_cid: int,
    all_students: list[dict[str, Any]],
    group_fees: dict[str, int],
    default_fee: int,
    is_confirm: bool,
    lang: str,
    legacy_rows: Optional[list[dict[str, Any]]] = None,
    paid_amount: Optional[int] = None,
    overrides_by_title: Optional[dict[str, Any]] = None,
) -> str:
    """
    Real-time payment context for a parent. It names ONLY the specific child
    whose payment was confirmed/reverted (siblings are never listed or marked
    as paid) and shows that child's remaining debt (current cycles + legacy).
    """
    stu_name = str(target_student.get("F.I.O.") or target_student.get("Talaba_ID") or "").strip()
    fee_fmt = _format_uzs(monthly_fee)
    shown_amount_fmt = _format_uzs(
        int(paid_amount) if paid_amount is not None else monthly_fee
    )

    if lang == "cyrl":
        amount_label = "Тасдиқланган сумма" if is_confirm else "Янгиланган сумма"
        lines = [
            f"👦 <b>Фарзандингиз {html.escape(stu_name)}</b> ({html.escape(group_name)})",
            f"💰 {amount_label}: <b>{shown_amount_fmt} сўм</b>",
        ]
    else:
        amount_label = "Tasdiqlangan summa" if is_confirm else "Yangilangan summa"
        lines = [
            f"👦 <b>Farzandingiz {html.escape(stu_name)}</b> ({html.escape(group_name)})",
            f"💰 {amount_label}: <b>{shown_amount_fmt} so'm</b>",
        ]

    debt_months = _count_debt_months(str(target_student.get("Qarzdor_Oylar") or "").strip())
    rem_sum = _debt_sum_with_overrides(
        str(target_student.get("Qarzdor_Oylar") or "").strip(),
        monthly_fee,
        overrides_by_title,
    )
    legacy_list = list(legacy_rows or [])
    legacy_months = sum(max(1, int(r.get("months") or 1)) for r in legacy_list)
    legacy_sum = sum(max(0, int(r.get("amount") or 0)) for r in legacy_list)
    total_months = debt_months + legacy_months
    total_sum = rem_sum + legacy_sum

    if lang == "cyrl":
        if total_months <= 0:
            lines.append(
                f"✅ <b>{html.escape(stu_name)}</b> бўйича қолган қарздорлик: <b>0 сўм</b>"
            )
        else:
            lines.append(
                f"⚠️ <b>{html.escape(stu_name)}</b> бўйича қолган қарздорлик: "
                f"<b>{total_months} ой — {_format_uzs(total_sum)} сўм</b>"
            )
            if legacy_sum:
                lines.append(
                    f"   (жорий: {debt_months} ой × {fee_fmt} = {_format_uzs(rem_sum)} сўм; "
                    f"аввалги қарз: {legacy_months} ой — {_format_uzs(legacy_sum)} сўм)"
                )
    else:
        if total_months <= 0:
            lines.append(
                f"✅ <b>{html.escape(stu_name)}</b> bo‘yicha qolgan qarzdorlik: <b>0 so'm</b>"
            )
        else:
            lines.append(
                f"⚠️ <b>{html.escape(stu_name)}</b> bo‘yicha qolgan qarzdorlik: "
                f"<b>{total_months} oy — {_format_uzs(total_sum)} so'm</b>"
            )
            if legacy_sum:
                lines.append(
                    f"   (joriy: {debt_months} oy × {fee_fmt} = {_format_uzs(rem_sum)} so'm; "
                    f"avvalgi qarz: {legacy_months} oy — {_format_uzs(legacy_sum)} so'm)"
                )
    return "\n".join(lines)


def _family_students_of_parent(
    parent_cid: int, target_student: dict[str, Any], all_students: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Every active child whose parent chat is ``parent_cid`` (target first)."""
    out: list[dict[str, Any]] = [target_student]
    seen = {str(target_student.get("Talaba_ID") or "").strip()}
    for row in all_students or []:
        sid = str(row.get("Talaba_ID") or "").strip()
        if not sid or sid in seen:
            continue
        if str(row.get("Status") or "O'qiyapti").strip() != "O'qiyapti":
            continue
        if any(
            _parse_chat_id(row.get(col)) == parent_cid
            for col in ("Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID")
        ):
            seen.add(sid)
            out.append(row)
    return out


def _humanize_delivery_error(exc: BaseException) -> str:
    """Telegram delivery errors in plain Uzbek for the admin alert."""
    raw = str(exc).lower()
    if "blocked" in raw:
        return "botni bloklagan"
    if "chat not found" in raw or "user not found" in raw:
        return "chat topilmadi (botga /start bosmagan)"
    if "deactivated" in raw:
        return "Telegram hisobi o‘chirilgan"
    if "too many requests" in raw or "retry after" in raw:
        return "Telegram cheklovi, keyinroq qayta yuboriladi"
    return "xabar yetkazilmadi"


async def _notify_admins_delivery_failure(
    bot: Any,
    actor_user_id: int,
    student_name: str,
    group_name: str,
    failed_parents: list[tuple[int, str]],
) -> None:
    if not failed_parents:
        return
    recipients: set[int] = set(ADMIN_IDS)
    if await _is_admin(actor_user_id):
        recipients.add(actor_user_id)

    fail_lines = "\n".join(
        f"• Chat ID <code>{cid}</code>: <code>{html.escape(err[:180])}</code>"
        for cid, err in failed_parents
    )
    alert_text = (
        f"⚠️ <b>To‘lov xabarini yetkazishda xatolik (talaba / ota-ona)!</b>\n\n"
        f"👤 Talaba: <b>{html.escape(student_name)}</b> ({html.escape(group_name)})\n"
        f"{fail_lines}"
    )
    for admin_cid in recipients:
        try:
            await bot.send_message(
                chat_id=admin_cid,
                text=alert_text,
                parse_mode="HTML",
            )
        except Exception:
            logger.exception(
                "Failed to notify admin_id=%s about parent payment delivery failure",
                admin_cid,
            )


async def _broadcast_payment_event(
    bot: Any,
    group_name: str,
    student: dict[str, Any],
    cycle_title: str,
    is_confirm: bool,
    actor_user_id: int,
    paid_amount: Optional[int] = None,
    overrides_by_title: Optional[dict[str, Any]] = None,
    period_span: Optional[dict[str, Any]] = None,
) -> None:
    """Payment confirmed / reverted -> student, parents, linked family bot
    users and the group teacher. period_span = {"start", "end"} adds the exact
    lesson range + spanned month(s) to every message."""
    sheets = get_sheets_manager()
    student_id = str(student.get("Talaba_ID") or "").strip()
    if student_id:
        fresh_student = await sheets.a_get_student_by_id(student_id)
        if fresh_student:
            student = fresh_student

    all_students = await sheets.a_get_all_students()
    all_groups = await sheets.a_get_all_groups()
    group = await sheets.a_get_group(group_name)
    default_fee = _get_default_monthly_fee()
    group_fees = {
        g.get("Guruh_Nomi", "").strip().lower(): _parse_group_fee(g)
        for g in all_groups
    }
    monthly_fee = group_fees.get(group_name.strip().lower(), _parse_group_fee(group))
    stu_name = str(student.get("F.I.O.") or student_id).strip()

    def _signature(target_lang: str) -> str:
        """Payment confirmations / reversals always carry the official center signature."""
        return _lt("signature_center", target_lang)

    stu_key = "payment_confirmed_student" if is_confirm else "payment_reverted_student"
    par_key = "payment_confirmed_parent" if is_confirm else "payment_reverted_parent"
    tch_key = "payment_confirmed_teacher" if is_confirm else "payment_reverted_teacher"

    try:
        legacy_rows = await get_legacy_debts(student_id) if student_id else []
    except Exception:
        logger.exception("Failed loading legacy debts for %s", student_id)
        legacy_rows = []

    failed_deliveries: list[tuple[int, str]] = []

    stu_cid = _parse_chat_id(student.get("Talaba_Chat_ID"))
    if stu_cid is not None:
        try:
            s_lang = await get_user_lang(stu_cid)
            s_prefix = (
                dual_role_header("student", s_lang)
                if await has_dual_student_parent_role(stu_cid)
                else ""
            )
            stu_name_line = (
                f"👤 Талаба: <b>{html.escape(stu_name)}</b>\n"
                if s_lang == "cyrl"
                else f"👤 Talaba: <b>{html.escape(stu_name)}</b>\n"
            )
            if is_confirm:
                # ONE clean confirmation (+ "⚠️ Qolgan to'lovlar" when anything
                # is still owed) — no separate old-debt follow-up.
                stu_text = payment_notice.confirmation_text(
                    s_lang,
                    stu_name,
                    group_name,
                    cycle_title,
                    span=period_span,
                    remaining_block=await remaining_payments.block_for_student(
                        student, s_lang, group_name=group_name, sheets=sheets
                    ),
                )
            else:
                stu_body = t(
                    stu_key,
                    s_lang,
                    group=html.escape(group_name),
                    cycle_title=html.escape(cycle_title),
                    student_name=html.escape(stu_name),
                )
                first_break = stu_body.find("\n\n")
                if first_break != -1 and html.escape(stu_name) not in stu_body:
                    stu_body = (
                        stu_body[: first_break + 2] + stu_name_line + stu_body[first_break + 2 :]
                    )
                s_span = _span_line(period_span, s_lang)
                if s_span:
                    stu_body = f"{stu_body.rstrip()}\n{s_span}"
                stu_text = stu_body + _signature(s_lang)
            await bot.send_message(
                chat_id=stu_cid,
                text=s_prefix + stu_text,
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.exception(
                "Failed to send payment notification to student chat_id=%s student=%s",
                stu_cid,
                stu_name,
            )
            failed_deliveries.append((stu_cid, f"talaba: {_humanize_delivery_error(exc)}"))

    parent_cids: set[int] = set()
    for col in ("Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
        p_cid = _parse_chat_id(student.get(col))
        if p_cid is not None:
            parent_cids.add(p_cid)

    src_phones = {
        p
        for p in (
            _normalize_phone_key(student.get("Otasi_Tel")),
            _normalize_phone_key(student.get("Onasi_Tel")),
            _normalize_phone_key(student.get("OtaOna_Tel")),
        )
        if p
    }
    if src_phones:
        for row in all_students:
            row_phones = {
                p
                for p in (
                    _normalize_phone_key(row.get("Otasi_Tel")),
                    _normalize_phone_key(row.get("Onasi_Tel")),
                    _normalize_phone_key(row.get("OtaOna_Tel")),
                )
                if p
            }
            if src_phones & row_phones:
                for col in ("Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
                    sib_p_cid = _parse_chat_id(row.get(col))
                    if sib_p_cid is not None:
                        parent_cids.add(sib_p_cid)

    failed_parents: list[tuple[int, str]] = failed_deliveries
    notified_parents: set[int] = set()
    for p_cid in sorted(parent_cids):
        if p_cid == stu_cid or p_cid in notified_parents:
            continue
        notified_parents.add(p_cid)
        try:
            p_lang = await get_user_lang(p_cid)
            p_prefix = (
                dual_role_header("parent", p_lang, [stu_name])
                if await has_dual_student_parent_role(p_cid)
                else ""
            )
            base_par_text = t(
                par_key,
                p_lang,
                student_name=html.escape(stu_name),
                group=html.escape(group_name),
                cycle_title=html.escape(cycle_title),
            )
            context_block = _build_parent_payment_context_lines(
                target_student=student,
                group_name=group_name,
                monthly_fee=monthly_fee,
                parent_cid=p_cid,
                all_students=all_students,
                group_fees=group_fees,
                default_fee=default_fee,
                is_confirm=is_confirm,
                lang=p_lang,
                legacy_rows=legacy_rows,
                paid_amount=paid_amount,
                overrides_by_title=overrides_by_title,
            )
            p_span = _span_line(period_span, p_lang)
            if p_span:
                base_par_text = f"{base_par_text.rstrip()}\n{p_span}"
            if is_confirm:
                family_block = await remaining_payments.block_for_family(
                    _family_students_of_parent(p_cid, student, all_students), p_lang, sheets=sheets
                )
                if family_block:
                    context_block = f"{context_block}\n\n{family_block}"
            await bot.send_message(
                chat_id=p_cid,
                text=f"{p_prefix}{base_par_text}\n\n{context_block}{_signature(p_lang)}",
                parse_mode="HTML",
            )
        except Exception as exc:
            logger.exception(
                "Failed to send payment notification to parent chat_id=%s student=%s",
                p_cid,
                stu_name,
            )
            failed_parents.append((p_cid, f"ota-ona: {_humanize_delivery_error(exc)}"))

    if student_id:
        # 🔗 Linked family bot users get their own clearly titled copy
        # (confirmation, or the cancellation the actor chose to announce).
        await family_links.notify_family_links(
            bot,
            student_id,
            "payment" if is_confirm else "revert",
            student_name=stu_name,
            group=group_name,
            period=cycle_title,
            amount=int(paid_amount or monthly_fee or 0),
            exclude=[c for c in (stu_cid, actor_user_id, *notified_parents) if c],
            span=period_span or None,
        )

    if failed_parents:
        await _notify_admins_delivery_failure(
            bot=bot,
            actor_user_id=actor_user_id,
            student_name=stu_name,
            group_name=group_name,
            failed_parents=failed_parents,
        )

    if group:
        t_cid = _parse_chat_id(group.get("Ustoz_Chat_ID"))
        if t_cid is not None and t_cid != actor_user_id and t_cid != stu_cid and t_cid not in notified_parents:
            try:
                t_lang = await get_user_lang(t_cid)
                await bot.send_message(
                    chat_id=t_cid,
                    text=t(
                        tch_key,
                        t_lang,
                        student_name=html.escape(stu_name),
                        group=html.escape(group_name),
                        cycle_title=html.escape(cycle_title),
                    )
                    + (("\n" + _span_line(period_span, t_lang)) if _span_line(period_span, t_lang) else "")
                    + _signature(t_lang),
                    parse_mode="HTML",
                )
            except Exception:
                logger.exception(
                    "Failed to send payment notification to teacher chat_id=%s student=%s",
                    t_cid,
                    stu_name,
                )


# ----------------------------------------------------------------------
# 1. Teacher / Admin: "💰 To'lovni tasdiqlash" / "💳 To'lovlarni tasdiqlash"
# ----------------------------------------------------------------------


@router.message(F.text.in_(PAYMENT_CONFIRM_MENU_TEXTS))
async def cmd_payment_start(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    await state.clear()
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)

    authorized, groups = await _get_authorized_groups(user_id)
    if not authorized:
        return

    if not groups:
        await message.answer(t("contacts_empty", lang))
        return

    await state.set_state(PaymentStates.selecting_group)
    await message.answer(
        t("payment_select_group", lang),
        reply_markup=with_receipt_button(groups_inline_kb(
            groups, prefix="pay_grp", lang=lang, include_back=False, include_cancel=True
        ), "rcpt:menu", lang),
    )


@router.callback_query(PaymentStates.selecting_group, F.data.startswith("pay_grp:"))
async def cb_payment_select_group(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    group_name = (callback.data or "").split(":", 1)[1]

    if group_name == "__cancel__":
        await state.clear()
        await callback.message.edit_text(t("btn_cancel", lang))
        await callback.answer()
        return

    if not await _can_manage_group(user_id, group_name):
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return

    sheets = get_sheets_manager()
    students = await asyncio.to_thread(sheets.get_all_students, group_name, False)
    if not students:
        await callback.answer(t("contacts_empty", lang), show_alert=True)
        return

    group = await sheets.a_get_group(group_name)
    monthly_fee = _parse_group_fee(group)

    await state.set_state(PaymentStates.selecting_student)
    await state.update_data(group_name=group_name, monthly_fee=monthly_fee)
    await callback.message.edit_text(
        t("payment_select_student", lang, group=html.escape(group_name)),
        reply_markup=with_receipt_button(students_list_kb(
            students, prefix="pay_stu", lang=lang, include_back=True, include_cancel=True
        ), f"rcpt:grp:{group_name}", lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(PaymentStates.selecting_student, F.data.startswith("pay_stu:"))
async def cb_payment_select_student(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    student_id = (callback.data or "").split(":", 1)[1]

    if student_id == "__cancel__":
        await state.clear()
        await callback.message.edit_text(t("btn_cancel", lang))
        await callback.answer()
        return

    if student_id == "__back__":
        _, groups = await _get_authorized_groups(user_id)
        await state.set_state(PaymentStates.selecting_group)
        await callback.message.edit_text(
            t("payment_select_group", lang),
            reply_markup=with_receipt_button(groups_inline_kb(
                groups,
                prefix="pay_grp",
                lang=lang,
                include_back=False,
                include_cancel=True,
            ), "rcpt:menu", lang),
        )
        await callback.answer()
        return

    data = await state.get_data()
    group_name: str = data["group_name"]

    sheets = get_sheets_manager()
    student = await asyncio.to_thread(sheets.get_student_by_id, student_id)
    if not student:
        await callback.answer(
            t("link_student_not_found", lang, student_id=student_id),
            show_alert=True,
        )
        return

    cycles = await asyncio.to_thread(
        _fetch_full_cycle_history_sync, group_name, student_id
    )
    debt_raw = str(student.get("Qarzdor_Oylar", "")).strip()
    if not cycles:
        # No cycle rows yet, but old (legacy) months may still be owed.
        queue = await _fifo_queue_for([], student_id, data.get("monthly_fee"))
        if not queue["items"]:
            await callback.answer(t("error_generic", lang), show_alert=True)
            return
        await state.update_data(
            student_id=student_id,
            student_name=student["F.I.O."],
            student_debts=debt_raw,
            cycles=[],
        )
        await _show_fifo_card(callback.message, state, queue, lang, edit=True)
        await callback.answer()
        return

    cycles.sort(key=lambda c: (c["is_paid"], c["cycle_number"]))

    await state.set_state(PaymentStates.selecting_cycle)
    await state.update_data(
        student_id=student_id,
        student_name=student["F.I.O."],
        student_debts=debt_raw,
        cycles=cycles,
    )
    text, markup = await _cycle_list_view(cycles, student_id, data.get("monthly_fee"), lang)
    await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(PaymentStates.selecting_cycle, F.data.startswith("pay_cyc:"))
async def cb_payment_select_cycle(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    val = (callback.data or "").split(":", 1)[1]
    data = await state.get_data()
    group_name: str = data["group_name"]

    if val == "__cancel__":
        await state.clear()
        await callback.message.edit_text(t("btn_cancel", lang))
        await callback.answer()
        return

    if val == "__back__":
        sheets = get_sheets_manager()
        students = await asyncio.to_thread(sheets.get_all_students, group_name, False)
        await state.set_state(PaymentStates.selecting_student)
        await callback.message.edit_text(
            t("payment_select_student", lang, group=html.escape(group_name)),
            reply_markup=with_receipt_button(students_list_kb(
                students,
                prefix="pay_stu",
                lang=lang,
                include_back=True,
                include_cancel=True,
            ), f"rcpt:grp:{group_name}", lang),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    cycle_idx = int(val)
    cycles: list[dict[str, Any]] = data["cycles"]
    if cycle_idx < 0 or cycle_idx >= len(cycles):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    student_id: str = data["student_id"]
    student_name: str = data["student_name"]
    monthly_fee: Optional[int] = data.get("monthly_fee")
    debt_raw: str = data.get("student_debts", "")
    cycle = cycles[cycle_idx]

    if not cycle.get("is_paid"):
        queue = await _fifo_queue_for(cycles, student_id, monthly_fee)
        if debt_queue.blocks(queue, str(cycle.get("cycle_title") or "")):
            # 🔒 Newer month picked while an older one is unpaid -> oldest first.
            await _show_fifo_card(callback.message, state, queue, lang, edit=True)
            await callback.answer()
            return

    await state.set_state(PaymentStates.confirming)
    await state.update_data(selected_cycle_idx=cycle_idx)

    text = _format_teacher_payment_text(
        student_name=student_name,
        group_name=group_name,
        cycle=cycle,
        is_detailed=False,
        lang=lang,
        monthly_fee=monthly_fee,
        debt_raw=debt_raw,
    )
    await callback.message.edit_text(
        text,
        reply_markup=with_receipt_button(payment_confirm_kb(
            student_id,
            cycle_idx,
            is_detailed=False,
            lang=lang,
            include_confirm=True,
            back_cb="pay_back:cycle",
            is_paid=bool(cycle["is_paid"]),
            has_partial=bool(cycle.get("partial_paid")),
        ), f"rcpt:start:{student_id}", lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(PaymentStates.confirming, F.data == "pay_back:cycle")
async def cb_payment_back_to_cycle(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    data = await state.get_data()
    cycles: list[dict[str, Any]] = data.get("cycles", [])
    await state.set_state(PaymentStates.selecting_cycle)
    text, markup = await _cycle_list_view(
        cycles, str(data.get("student_id") or ""), data.get("monthly_fee"), lang
    )
    await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(PaymentStates.confirming, F.data.startswith("pay_toggle:"))
async def cb_payment_toggle_detail(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    _, student_id, cycle_idx_str, detailed_str = (callback.data or "").split(":", 3)
    cycle_idx = int(cycle_idx_str)
    is_detailed = bool(int(detailed_str))

    data = await state.get_data()
    group_name: str = data["group_name"]
    student_name: str = data["student_name"]
    cycles: list[dict[str, Any]] = data["cycles"]
    monthly_fee: Optional[int] = data.get("monthly_fee")
    debt_raw: str = data.get("student_debts", "")

    if cycle_idx < 0 or cycle_idx >= len(cycles):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    cycle = cycles[cycle_idx]
    text = _format_teacher_payment_text(
        student_name=student_name,
        group_name=group_name,
        cycle=cycle,
        is_detailed=is_detailed,
        lang=lang,
        monthly_fee=monthly_fee,
        debt_raw=debt_raw,
    )
    if len(text) > 4090:
        text = text[:4085] + "..."
    await callback.message.edit_text(
        text,
        reply_markup=with_receipt_button(payment_confirm_kb(
            student_id,
            cycle_idx,
            is_detailed=is_detailed,
            lang=lang,
            include_confirm=True,
            back_cb="pay_back:cycle",
            is_paid=bool(cycle["is_paid"]),
            has_partial=bool(cycle.get("partial_paid")),
        ), f"rcpt:start:{student_id}", lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(PaymentStates.confirming, F.data == "pay_edit")
async def cb_payment_edit_return_groups(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    _, groups = await _get_authorized_groups(user_id)

    await state.set_state(PaymentStates.selecting_group)
    await callback.message.edit_text(
        t("payment_select_group", lang),
        reply_markup=with_receipt_button(groups_inline_kb(
            groups, prefix="pay_grp", lang=lang, include_back=False, include_cancel=True
        ), "rcpt:menu", lang),
    )
    await callback.answer()


@router.callback_query(StateFilter(PaymentStates), F.data == "pay_cancel")
async def cb_payment_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    await state.clear()
    await callback.message.edit_text(t("btn_cancel", lang))
    await callback.answer()


async def _fifo_queue_for(
    cycles: list[dict[str, Any]], student_id: str, monthly_fee: Optional[int]
) -> dict[str, Any]:
    """FIFO queue of a student from already loaded cycles + SQLite legacy rows."""
    try:
        legacy_rows = await get_legacy_debts(student_id)
    except Exception:
        logger.exception("Legacy debts lookup failed for %s", student_id)
        legacy_rows = []
    return debt_queue.build_queue(
        cycles or [], legacy_rows, monthly_fee or None, _get_default_monthly_fee()
    )


async def _record_history(
    actor_id: int,
    actor_name: str,
    student_id: str,
    student_name: str,
    group_name: str,
    amount: int,
    period_label: str,
    span: Optional[dict[str, Any]] = None,
) -> None:
    """📜 To'lov tarixi row (SQLite + Tolov_Tarixi sheet); never raises.
    span = {"start", "end"}: the exact lesson range the payment covers."""
    if not amount:
        return
    trusted_role = _TRUSTED_PAYMENT_ROLE.get()
    if trusted_role and _TRUSTED_PAYMENT_ACTOR.get() == int(actor_id):
        role = trusted_role
    else:
        try:
            role = "Admin" if await _is_admin(actor_id) else "Ustoz"
        except Exception:
            role = "Ustoz"
    await payment_history.record_payment(
        student_id,
        int(amount),
        period_label,
        actor_id=actor_id,
        actor_name=actor_name,
        actor_role=role,
        student_name=student_name,
        group_name=group_name,
        sheets=get_sheets_manager(),
        period_start=(span or {}).get("start"),
        period_end=(span or {}).get("end"),
    )


async def _resolve_cycle_span(group_name: str, cycle: dict[str, Any]) -> dict[str, Any]:
    """{"start", "end"} of a cycle: its lesson dates in the cycle sheet, else
    the stored active-cycle record (cycle_periods). {} when unknown."""
    span = span_from_cycle(cycle or {})
    if span:
        return span
    try:
        rec = await get_cycle_period(group_name, str((cycle or {}).get("cycle_title") or ""))
    except Exception:
        logger.debug("cycle_periods lookup failed", exc_info=True)
        rec = None
    return span_from_row(rec or {})


_SPAN_LINE = {
    "latn": "📅 Davr: <b>{span}</b>",
    "cyrl": "📅 Давр: <b>{span}</b>",
}


def _span_line(span: Optional[dict[str, Any]], lang: str) -> str:
    """'📅 Davr: Oktabr – Noyabr 2026 (15.10.2026 sanadan 12.11.2026 sanagacha
    bo'lib o'tgan/o'tadigan darslar uchun)' or '' when the dates are unknown."""
    if not span or not span.get("start"):
        return ""
    text = period_full(span["start"], span.get("end"), lang)
    return (_SPAN_LINE.get(lang) or _SPAN_LINE["latn"]).format(span=html.escape(text, quote=False))


async def execute_payment_confirmation(
    bot: Any,
    actor_id: int,
    actor_name: str,
    group_name: str,
    student_id: str,
    cycle_title: str,
    revert: bool = False,
    enforce_fifo: bool = True,
    period_label: Optional[str] = None,
) -> dict[str, Any]:
    """
    FIFO: while the student has an older unpaid month (legacy debt or an
    earlier cycle) the newer month cannot be confirmed directly ->
    {"ok": False, "reason": "old_debt_first", "notice": "⚠️ ..."}.
    revert=False: the exact "✅ To'lovni tasdiqlash" flow; revert=True: the exact
    "↩️ To'lovni bekor qilish" flow (red cells back, debt restored,
    AUDIT_PAYMENT_REVERTED, revert notices). Without the inline UI (used by the
    AI assistant's confirmation card): green cells + debt removal in Sheets
    (a_confirm_student_payment), Audit_Log entry and student/parent/group
    notifications. Returns {"ok": bool, "reason": str, "amount": int}.
    """
    if not await _can_manage_group(actor_id, group_name):
        return {"ok": False, "reason": "no_permission", "amount": 0}
    cycles = await asyncio.to_thread(
        _fetch_full_cycle_history_sync, group_name, student_id
    )
    cycle = next(
        (c for c in cycles if str(c.get("cycle_title") or "").strip() == cycle_title.strip()),
        None,
    )
    if cycle is None:
        return {"ok": False, "reason": "cycle_not_found", "amount": 0}
    if cycle.get("is_paid") and not revert:
        return {"ok": False, "reason": "already_paid", "amount": 0}
    if revert and not cycle.get("is_paid"):
        return {"ok": False, "reason": "not_paid_yet", "amount": 0}
    sheets = get_sheets_manager()
    student = await sheets.a_get_student_by_id(student_id)
    if not student:
        return {"ok": False, "reason": "student_not_found", "amount": 0}
    group = await sheets.a_get_group(group_name) or {}
    fee_digits = re.sub(r"[^\d]", "", str(group.get("Oylik_Tolov_Summa") or ""))
    monthly_fee = int(fee_digits) if fee_digits else _get_default_monthly_fee()
    amount = int(cycle["prorated_amount"]) if cycle.get("prorated_amount") else monthly_fee
    queue = await _fifo_queue_for(cycles, student_id, monthly_fee)
    if not revert and enforce_fifo and debt_queue.blocks(queue, cycle_title):
        return {
            "ok": False,
            "reason": "old_debt_first",
            "amount": 0,
            "notice": debt_queue.lock_notice(queue),
            "old_count": queue["old_count"],
            "old_sum": queue["old_sum"],
        }
    history_label = period_label or debt_queue.label_for_cycle(
        queue, cycle_title, _format_cycle_display_title(cycle, "latn")
    )
    partial = None if revert else await get_partial_payment(student_id, cycle_title)
    already_paid = int(partial["paid_amount"]) if partial else 0

    action_fn = sheets.a_revert_student_payment if revert else sheets.a_confirm_student_payment
    ok = await action_fn(
        student_id=student_id, group_name=group_name, cycle_title=cycle_title
    )
    if not ok:
        return {"ok": False, "reason": "sheets_failed", "amount": 0}
    await clear_partial_payment(student_id, cycle_title)
    if not revert and already_paid:
        # Earlier installments were already logged as AUDIT_PAYMENT_PARTIAL.
        amount = max(0, amount - already_paid)
    student_name = str(student.get("F.I.O.") or student_id).strip()
    span = await _resolve_cycle_span(group_name, cycle)
    await log_audit_event(
        actor_id=actor_id,
        action=AUDIT_PAYMENT_REVERTED if revert else AUDIT_PAYMENT_CONFIRMED,
        target=f"{student_name} ({student_id}) | {group_name} | {cycle_title}",
        amount=amount,
        details=f"Talaba: {student_name}; Guruh: {group_name}; Sikl: {cycle_title}",
        actor_name=actor_name,
    )
    await _record_history(
        actor_id,
        actor_name,
        student_id,
        student_name,
        group_name,
        -amount if revert else amount,
        fin_ft("hist_revert_label", "latn", period=history_label) if revert else history_label,
        span=span,
    )
    await sync_student_debt_everywhere(
        student_id, sheets=sheets, reason="payment reverted" if revert else "payment confirmed"
    )
    if revert:
        # Nobody is told yet: the acting Admin / Ustoz decides with 2 buttons.
        token = await send_revert_notify_prompt(
            bot,
            actor_id,
            {
                "kind": "cycle",
                "group_name": group_name,
                "student_id": student_id,
                "student_name": student_name,
                "cycle_title": _format_cycle_display_title(cycle, "latn"),
                "amount": amount,
                "paid_amount": cycle.get("prorated_amount"),
                "overrides_by_title": cycle.get("student_overrides"),
                "span": _span_payload(span),
            },
        )
        return {"ok": True, "reason": "", "amount": amount, "revert_token": token}
    fresh = await sheets.a_get_student_by_id(student_id) or student
    await _broadcast_payment_event(
        bot=bot,
        group_name=group_name,
        student=fresh,
        cycle_title=_format_cycle_display_title(cycle, "latn"),
        is_confirm=True,
        actor_user_id=actor_id,
        paid_amount=cycle.get("prorated_amount"),
        overrides_by_title=cycle.get("student_overrides"),
        period_span=span,
    )
    return {"ok": True, "reason": "", "amount": amount, "span": _span_payload(span)}


@router.callback_query(PaymentStates.confirming, F.data.startswith("pay_confirm:"))
async def cb_payment_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    _, student_id, cycle_idx_str = (callback.data or "").split(":", 2)
    cycle_idx = int(cycle_idx_str)

    data = await state.get_data()
    group_name: str = data["group_name"]
    student_name: str = data["student_name"]
    cycles: list[dict[str, Any]] = data["cycles"]
    monthly_fee: Optional[int] = data.get("monthly_fee")

    if not await _can_manage_group(user_id, group_name):
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return

    if cycle_idx < 0 or cycle_idx >= len(cycles):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    cycle = cycles[cycle_idx]
    cycle_title = cycle["cycle_title"]
    sheets = get_sheets_manager()
    if cycle.get("is_paid"):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    queue = await _fifo_queue_for(cycles, student_id, monthly_fee)
    if debt_queue.blocks(queue, cycle_title):
        # 🔒 Current month locked: route to the oldest unpaid month first.
        await _show_fifo_card(callback.message, state, queue, lang, edit=True)
        await callback.answer(debt_queue.lock_notice(queue, lang), show_alert=True)
        return
    history_label = debt_queue.label_for_cycle(
        queue, cycle_title, _format_cycle_display_title(cycle, "latn")
    )
    partial = await get_partial_payment(student_id, cycle_title)

    async with undo.capture(student_id=student_id) as cap:
        ok = await sheets.a_confirm_student_payment(
            student_id=student_id,
            group_name=group_name,
            cycle_title=cycle_title,
        )
        if not ok:
            await callback.answer(t("error_generic", lang), show_alert=True)
            return
        await clear_partial_payment(student_id, cycle_title)

        confirmed_amount = max(
            0,
            _cycle_due_amount(cycle, monthly_fee)
            - (int(partial["paid_amount"]) if partial else 0),
        )
        await log_audit_event(
            actor_id=user_id,
            action=AUDIT_PAYMENT_CONFIRMED,
            target=f"{student_name} ({student_id}) | {group_name} | {cycle_title}",
            amount=confirmed_amount,
            details=f"Talaba: {student_name}; Guruh: {group_name}; Sikl: {cycle_title}",
            actor_name=callback.from_user.full_name or "",
        )
        span = await _resolve_cycle_span(group_name, cycle)
        await _record_history(
            user_id,
            callback.from_user.full_name or "",
            student_id,
            student_name,
            group_name,
            confirmed_amount,
            history_label,
            span=span,
        )

        await sync_student_debt_everywhere(student_id, sheets=sheets, reason="payment confirmed")
        student = await sheets.a_get_student_by_id(student_id)
        if student:
            await _broadcast_payment_event(
                bot=callback.bot,
                group_name=group_name,
                student=student,
                cycle_title=_format_cycle_display_title(cycle, "latn"),
                is_confirm=True,
                actor_user_id=user_id,
                paid_amount=cycle.get("prorated_amount"),
                overrides_by_title=cycle.get("student_overrides"),
                period_span=span,
            )

    token = payment_undo_token(
        cap, user_id, {"ok": True, "applied": confirmed_amount, "settlements": [{"label": history_label}]},
        student_id, student_name, group_name,
    )
    cycle["is_paid"] = True
    cycles[cycle_idx] = cycle
    new_debt_raw = str(student.get("Qarzdor_Oylar", "") if student else "").strip()
    await state.update_data(cycles=cycles, student_debts=new_debt_raw)

    notice = _lt(
        "payment_confirmed_instant_admin",
        lang,
        student_name=html.escape(student_name),
        group=html.escape(group_name),
        cycle_title=html.escape(_format_cycle_display_title(cycle, lang)),
    )
    card_text = _format_teacher_payment_text(
        student_name=student_name,
        group_name=group_name,
        cycle=cycle,
        is_detailed=False,
        lang=lang,
        monthly_fee=monthly_fee,
        debt_raw=new_debt_raw,
    )
    await callback.message.edit_text(
        f"{notice}\n\n{card_text}",
        reply_markup=with_undo(payment_confirm_kb(
            student_id,
            cycle_idx,
            is_detailed=False,
            lang=lang,
            include_confirm=True,
            back_cb="pay_back:cycle",
            is_paid=True,
        ), token, lang),
        parse_mode="HTML",
    )
    await callback.answer()


def _cycle_due_amount(cycle: dict[str, Any], monthly_fee: Optional[int]) -> int:
    """Full amount owed for one cycle (prorated amount, else the monthly fee)."""
    if cycle.get("prorated_amount"):
        return int(cycle["prorated_amount"])
    if monthly_fee:
        return int(monthly_fee)
    return _get_default_monthly_fee()


async def _notify_partial_payment(
    bot: Any,
    student: dict[str, Any],
    group_name: str,
    cycle_title: str,
    due: int,
    paid: int,
    remaining: int,
    actor_user_id: int,
    span: Optional[dict[str, Any]] = None,
) -> None:
    """Student + parents (+ group teacher) get paid / remaining amounts in a DM
    (with the exact lesson range + spanned month(s) when known)."""
    stu_name = str(student.get("F.I.O.") or student.get("Talaba_ID") or "").strip()
    recipients: list[int] = []
    for col in ("Talaba_Chat_ID", "Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
        cid = _parse_chat_id(student.get(col))
        if cid is not None and cid != actor_user_id and cid not in recipients:
            recipients.append(cid)
    for cid in recipients:
        try:
            r_lang = await get_user_lang(cid)
            await bot.send_message(
                chat_id=cid,
                text=t(
                    "payment_partial_notice",
                    r_lang,
                    student_name=html.escape(stu_name),
                    group=html.escape(group_name),
                    cycle_title=html.escape(cycle_title),
                    due=_format_uzs(due),
                    paid=_format_uzs(paid),
                    remaining=_format_uzs(remaining),
                )
                + (("\n" + _span_line(span, r_lang)) if _span_line(span, r_lang) else ""),
                parse_mode="HTML",
            )
        except Exception:
            logger.exception("Partial payment notice failed for chat_id=%s", cid)
    await family_links.notify_family_links(
        bot,
        str(student.get("Talaba_ID") or ""),
        "payment",
        student_name=stu_name,
        group=group_name,
        period=cycle_title,
        amount=max(0, int(paid)),
        details="",
        exclude=recipients + [actor_user_id],
        span=span or None,
    )


async def _partial_context(
    actor_id: int, group_name: str, student_id: str, cycle_title: str
) -> tuple[Optional[dict[str, Any]], str]:
    """Shared checks of partial payment create / edit -> (context, error reason)."""
    if not await _can_manage_group(actor_id, group_name):
        return None, "no_permission"
    cycles = await asyncio.to_thread(_fetch_full_cycle_history_sync, group_name, student_id)
    cycle = next(
        (c for c in cycles if str(c.get("cycle_title") or "").strip() == cycle_title.strip()),
        None,
    )
    if cycle is None:
        return None, "cycle_not_found"
    if cycle.get("is_paid"):
        return None, "already_paid"
    sheets = get_sheets_manager()
    student = await sheets.a_get_student_by_id(student_id)
    if not student:
        return None, "student_not_found"
    group = await sheets.a_get_group(group_name) or {}
    due = _cycle_due_amount(cycle, _parse_group_fee(group) or None)
    existing = await get_partial_payment(student_id, cycle_title)
    already = int(existing["paid_amount"]) if existing else 0
    return {
        "sheets": sheets,
        "cycle": cycle,
        "cycles": cycles,
        "fee": _parse_group_fee(group) or None,
        "student": student,
        "due": due,
        "already": already,
    }, ""


async def _store_partial_atomic(
    sheets: Any,
    student_id: str,
    group_name: str,
    cycle_title: str,
    new_paid: int,
    due: int,
    previous_paid: int,
) -> Optional[dict[str, Any]]:
    """
    Google Sheets To'lov cell first, then SQLite (partial_payments). If the
    SQLite write fails the Sheets cell is put back, so both stores always
    agree. Returns the saved {"paid_amount", "due_amount", "remaining_debt"}
    or None when nothing was changed.
    """
    remaining = max(0, int(due) - int(new_paid))
    ok = await sheets.a_record_partial_payment(
        student_id, group_name, cycle_title, int(new_paid), remaining
    )
    if not ok:
        logger.warning("Partial payment: To'lov cell not found for %s %s", student_id, cycle_title)
        return None
    try:
        saved = await set_partial_payment(student_id, group_name, cycle_title, int(new_paid), int(due))
        await sync_student_debt_everywhere(student_id, sheets=sheets, reason="partial payment")
        return saved
    except Exception:
        logger.exception("Partial payment SQLite write failed; restoring the Sheets cell")
        try:
            await sheets.a_record_partial_payment(
                student_id,
                group_name,
                cycle_title,
                int(previous_paid),
                max(0, int(due) - int(previous_paid)),
            )
        except Exception:
            logger.exception("Could not restore the To'lov cell of %s %s", student_id, cycle_title)
        return None


async def execute_partial_payment(
    bot: Any,
    actor_id: int,
    actor_name: str,
    group_name: str,
    student_id: str,
    cycle_title: str,
    amount: int,
    enforce_fifo: bool = True,
    period_label: Optional[str] = None,
) -> dict[str, Any]:
    """
    Records a payment of `amount` UZS for one unpaid cycle (buttons + AI).
    FIFO: refused with reason "old_debt_first" while an older month is unpaid
    (use debt_queue.settle_fifo, which pays the oldest month first).
    amount < remaining  -> partial: the new cumulative paid_amount and
                           remaining_debt are written to the cycle's To'lov
                           cell in Google Sheets and to SQLite (atomically);
                           AUDIT_PAYMENT_PARTIAL logged.
    amount >= remaining -> the cycle is closed with the normal full
                           confirmation flow (green row, debt removed).
    Returns {"ok", "reason", "full", "due", "paid_amount", "remaining_debt", "amount"}.
    """
    result: dict[str, Any] = {
        "ok": False, "reason": "", "full": False, "due": 0,
        "paid_amount": 0, "remaining_debt": 0, "amount": 0,
    }
    amount = int(amount or 0)
    if amount <= 0:
        result["reason"] = "invalid_amount"
        return result
    ctx, reason = await _partial_context(actor_id, group_name, student_id, cycle_title)
    if ctx is None:
        result["reason"] = reason
        return result
    due, already = ctx["due"], ctx["already"]
    remaining_before = max(0, due - already)
    result["due"] = due
    queue = await _fifo_queue_for(ctx["cycles"], student_id, ctx["fee"])
    if enforce_fifo and debt_queue.blocks(queue, cycle_title):
        result["reason"] = "old_debt_first"
        result["notice"] = debt_queue.lock_notice(queue)
        return result
    history_label = period_label or debt_queue.label_for_cycle(
        queue, cycle_title, _format_cycle_display_title(ctx["cycle"], "latn")
    )

    if amount >= remaining_before:
        extra: dict[str, Any] = {}
        if not enforce_fifo:
            extra["enforce_fifo"] = False
        if period_label:
            extra["period_label"] = period_label
        full = await execute_payment_confirmation(
            bot, actor_id, actor_name, group_name, student_id, cycle_title, **extra
        )
        result.update(
            ok=bool(full.get("ok")),
            reason=str(full.get("reason") or ""),
            notice=str(full.get("notice") or ""),
            full=True,
            paid_amount=due if full.get("ok") else already,
            remaining_debt=0 if full.get("ok") else remaining_before,
            amount=int(full.get("amount") or 0),
        )
        return result

    saved = await _store_partial_atomic(
        ctx["sheets"], student_id, group_name, cycle_title, already + amount, due, already
    )
    if saved is None:
        result["reason"] = "save_failed"
        return result
    student = ctx["student"]
    student_name = str(student.get("F.I.O.") or student_id).strip()
    await log_audit_event(
        actor_id=actor_id,
        action=AUDIT_PAYMENT_PARTIAL,
        target=f"{student_name} ({student_id}) | {group_name} | {cycle_title}",
        amount=amount,
        details=(
            f"Talaba: {student_name}; Guruh: {group_name}; Sikl: {cycle_title}; "
            f"To'langan: {saved['paid_amount']}; Qolgan qarz: {saved['remaining_debt']}"
        ),
        actor_name=actor_name,
    )
    span = await _resolve_cycle_span(group_name, ctx["cycle"])
    await _record_history(
        actor_id, actor_name, student_id, student_name, group_name, amount, history_label,
        span=span,
    )
    await _notify_partial_payment(
        bot,
        student,
        group_name,
        _format_cycle_display_title(ctx["cycle"], "latn"),
        due,
        saved["paid_amount"],
        saved["remaining_debt"],
        actor_id,
        span=span,
    )
    result.update(
        ok=True,
        paid_amount=saved["paid_amount"],
        remaining_debt=saved["remaining_debt"],
        amount=amount,
    )
    return result


async def execute_partial_payment_edit(
    bot: Any,
    actor_id: int,
    actor_name: str,
    group_name: str,
    student_id: str,
    cycle_title: str,
    new_paid: int,
) -> dict[str, Any]:
    """
    "✏️ Qisman to'lovni o'zgartirish" (buttons + AI): OVERWRITES paid_amount
    with the corrected value; remaining_debt = monthly fee - new paid amount.
    remaining_debt <= 0 -> the cycle is closed as fully paid (normal flow).
    Returns {"ok", "reason", "full", "due", "old_paid", "paid_amount", "remaining_debt"}.
    """
    result: dict[str, Any] = {
        "ok": False, "reason": "", "full": False, "due": 0, "old_paid": 0,
        "paid_amount": 0, "remaining_debt": 0,
    }
    new_paid = int(new_paid or 0)
    if new_paid <= 0:
        result["reason"] = "invalid_amount"
        return result
    ctx, reason = await _partial_context(actor_id, group_name, student_id, cycle_title)
    if ctx is None:
        result["reason"] = reason
        return result
    due, old_paid = ctx["due"], ctx["already"]
    result.update(due=due, old_paid=old_paid)
    if old_paid <= 0:
        result["reason"] = "no_partial_payment"
        return result

    if new_paid >= due:
        full = await execute_payment_confirmation(
            bot, actor_id, actor_name, group_name, student_id, cycle_title
        )
        result.update(
            ok=bool(full.get("ok")),
            reason=str(full.get("reason") or ""),
            notice=str(full.get("notice") or ""),
            full=True,
            paid_amount=due if full.get("ok") else old_paid,
            remaining_debt=0 if full.get("ok") else max(0, due - old_paid),
        )
        return result

    saved = await _store_partial_atomic(
        ctx["sheets"], student_id, group_name, cycle_title, new_paid, due, old_paid
    )
    if saved is None:
        result["reason"] = "save_failed"
        return result
    student = ctx["student"]
    student_name = str(student.get("F.I.O.") or student_id).strip()
    await log_audit_event(
        actor_id=actor_id,
        action=AUDIT_PAYMENT_PARTIAL,
        target=f"{student_name} ({student_id}) | {group_name} | {cycle_title}",
        amount=new_paid - old_paid,
        details=(
            f"Qisman to'lov o'zgartirildi: {old_paid} -> {new_paid}; Talaba: {student_name}; "
            f"Guruh: {group_name}; Sikl: {cycle_title}; Qolgan qarz: {saved['remaining_debt']}"
        ),
        actor_name=actor_name,
    )
    await _record_history(
        actor_id,
        actor_name,
        student_id,
        student_name,
        group_name,
        new_paid - old_paid,
        f"{_format_cycle_display_title(ctx['cycle'], 'latn')} (tuzatish)",
    )
    await _notify_partial_payment(
        bot,
        student,
        group_name,
        _format_cycle_display_title(ctx["cycle"], "latn"),
        due,
        saved["paid_amount"],
        saved["remaining_debt"],
        actor_id,
    )
    result.update(ok=True, paid_amount=saved["paid_amount"], remaining_debt=saved["remaining_debt"])
    return result


def _cancel_only_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t("btn_cancel", lang), callback_data="pay_cancel")]]
    )


async def _partial_cycle_from_callback(
    callback: CallbackQuery, state: FSMContext, lang: str
) -> Optional[tuple[str, int, dict[str, Any], dict[str, Any]]]:
    """pay_partial / pay_pedit:<student>:<idx> -> (student_id, idx, cycle, fsm data)."""
    try:
        _, student_id, cycle_idx_str = (callback.data or "").split(":", 2)
        cycle_idx = int(cycle_idx_str)
    except ValueError:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return None
    data = await state.get_data()
    cycles: list[dict[str, Any]] = data.get("cycles") or []
    group_name = str(data.get("group_name") or "")
    if not group_name or cycle_idx < 0 or cycle_idx >= len(cycles):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return None
    if not await _can_manage_group(callback.from_user.id, group_name):
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return None
    cycle = cycles[cycle_idx]
    if cycle.get("is_paid"):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return None
    return student_id, cycle_idx, cycle, data


@router.callback_query(PaymentStates.confirming, F.data.startswith("pay_partial:"))
async def cb_payment_partial_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    picked = await _partial_cycle_from_callback(callback, state, lang)
    if picked is None:
        return
    student_id, cycle_idx, cycle, data = picked
    queue = await _fifo_queue_for(data.get("cycles") or [], student_id, data.get("monthly_fee"))
    if debt_queue.blocks(queue, str(cycle.get("cycle_title") or "")):
        await _show_fifo_card(callback.message, state, queue, lang, edit=True)
        await callback.answer(debt_queue.lock_notice(queue, lang), show_alert=True)
        return
    due = _cycle_due_amount(cycle, data.get("monthly_fee"))
    existing = await get_partial_payment(student_id, cycle["cycle_title"])
    paid = int(existing["paid_amount"]) if existing else 0
    await state.set_state(PaymentStates.entering_partial_amount)
    await state.update_data(partial_student_id=student_id, partial_cycle_idx=cycle_idx)
    await callback.message.answer(
        t(
            "payment_partial_ask",
            lang,
            student_name=html.escape(str(data.get("student_name") or "")),
            cycle_title=html.escape(_format_cycle_display_title(cycle, lang)),
            due=_format_uzs(due),
            paid=_format_uzs(paid),
            remaining=_format_uzs(max(0, due - paid)),
        ),
        reply_markup=_cancel_only_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(PaymentStates.confirming, F.data.startswith("pay_pedit:"))
async def cb_payment_partial_edit_start(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    picked = await _partial_cycle_from_callback(callback, state, lang)
    if picked is None:
        return
    student_id, cycle_idx, cycle, data = picked
    existing = await get_partial_payment(student_id, cycle["cycle_title"])
    if not existing or int(existing["paid_amount"]) <= 0:
        await callback.answer(t("payment_partial_edit_none", lang), show_alert=True)
        return
    due = _cycle_due_amount(cycle, data.get("monthly_fee"))
    paid = int(existing["paid_amount"])
    await state.set_state(PaymentStates.entering_partial_edit_amount)
    await state.update_data(partial_student_id=student_id, partial_cycle_idx=cycle_idx)
    await callback.message.answer(
        t(
            "payment_partial_edit_ask",
            lang,
            student_name=html.escape(str(data.get("student_name") or "")),
            cycle_title=html.escape(_format_cycle_display_title(cycle, lang)),
            due=_format_uzs(due),
            paid=_format_uzs(paid),
            remaining=_format_uzs(max(0, due - paid)),
        ),
        reply_markup=_cancel_only_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


async def _apply_partial_amount(
    target: Message,
    state: FSMContext,
    user_id: int,
    actor_name: str,
    lang: str,
    amount: int,
    edit: bool = False,
) -> None:
    """Finishes "💳 Qisman to'lov" (edit=False) or "✏️ ... o'zgartirish" (edit=True)."""
    data = await state.get_data()
    cycles: list[dict[str, Any]] = data.get("cycles") or []
    cycle_idx = int(data.get("partial_cycle_idx") or 0)
    student_id = str(data.get("partial_student_id") or data.get("student_id") or "")
    group_name = str(data.get("group_name") or "")
    if not cycles or cycle_idx >= len(cycles) or not student_id or not group_name:
        await state.clear()
        await target.answer(t("error_generic", lang))
        return
    cycle = cycles[cycle_idx]
    runner = execute_partial_payment_edit if edit else execute_partial_payment
    async with undo.capture(student_id=student_id) as cap:
        res = await runner(
            target.bot,
            user_id,
            actor_name,
            group_name,
            student_id,
            str(cycle["cycle_title"]),
            amount,
        )
    if not res["ok"] and res.get("reason") == "old_debt_first" and not edit:
        # Older month unpaid: the amount goes to the oldest month first.
        await _apply_fifo_amount(target, state, user_id, actor_name, lang, amount)
        return
    if not res["ok"]:
        await state.set_state(PaymentStates.confirming)
        await target.answer(str(res.get("notice") or "") or t("error_generic", lang))
        return
    display_title = _format_cycle_display_title(cycle, lang)
    student_name = str(data.get("student_name") or "")
    if res["full"]:
        cycle["is_paid"] = True
        cycle.pop("partial_paid", None)
        text = t(
            "payment_partial_closed",
            lang,
            student_name=html.escape(student_name),
            cycle_title=html.escape(display_title),
            paid=_format_uzs(res["paid_amount"]),
        )
    else:
        cycle["partial_paid"] = int(res["paid_amount"])
        cycle["partial_remaining"] = int(res["remaining_debt"])
        common = dict(
            student_name=html.escape(student_name),
            group=html.escape(group_name),
            cycle_title=html.escape(display_title),
            due=_format_uzs(res["due"]),
            paid=_format_uzs(res["paid_amount"]),
            remaining=_format_uzs(res["remaining_debt"]),
        )
        if edit:
            text = t("payment_partial_edited", lang, old_paid=_format_uzs(res["old_paid"]), **common)
        else:
            text = t("payment_partial_saved", lang, **common)
    cycles[cycle_idx] = cycle
    await state.set_state(PaymentStates.confirming)
    await state.update_data(cycles=cycles)
    token = payment_undo_token(
        cap, user_id, {"ok": True, "applied": amount, "settlements": [{"label": display_title}]},
        student_id, student_name, group_name,
    )
    await target.answer(
        text,
        reply_markup=with_undo(payment_confirm_kb(
            student_id,
            cycle_idx,
            is_detailed=False,
            lang=lang,
            include_confirm=True,
            back_cb="pay_back:cycle",
            is_paid=bool(cycle.get("is_paid")),
            has_partial=bool(cycle.get("partial_paid")),
        ), token, lang),
        parse_mode="HTML",
    )


async def _payment_amount_message(message: Message, state: FSMContext, edit: bool) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    actor_name = message.from_user.full_name or ""
    current = await state.get_state()

    async def _apply(amount: int) -> None:
        await _apply_partial_amount(message, state, user_id, actor_name, lang, amount, edit=edit)

    outcome = await money_input.handle_amount_input(
        message,
        user_id,
        lang,
        message.text,
        "pay_partial_edit" if edit else "pay_partial",
        _apply,
        context={"actor_name": actor_name},
        state=current,
    )
    if outcome == "invalid":
        await message.answer(t("payment_partial_invalid", lang), parse_mode="HTML")


@router.message(PaymentStates.entering_partial_amount, F.text)
async def msg_payment_partial_amount(message: Message, state: FSMContext) -> None:
    await _payment_amount_message(message, state, edit=False)


@router.message(PaymentStates.entering_partial_edit_amount, F.text)
async def msg_payment_partial_edit_amount(message: Message, state: FSMContext) -> None:
    await _payment_amount_message(message, state, edit=True)


@money_input.register_money_resolver("pay_partial")
async def _resolve_pay_partial(target, state, user, lang, amount, context) -> None:
    await _apply_partial_amount(
        target, state, user.id, str(context.get("actor_name") or user.full_name or ""), lang, amount
    )


@money_input.register_money_resolver("pay_partial_edit")
async def _resolve_pay_partial_edit(target, state, user, lang, amount, context) -> None:
    await _apply_partial_amount(
        target,
        state,
        user.id,
        str(context.get("actor_name") or user.full_name or ""),
        lang,
        amount,
        edit=True,
    )


# ----------------------------------------------------------------------
# 🔒 FIFO: oldest unpaid month first ("1-eski oy", "2-eski oy" ...)
# ----------------------------------------------------------------------


async def _cycle_list_view(
    cycles: list[dict[str, Any]], student_id: str, monthly_fee: Optional[int], lang: str
) -> tuple[str, InlineKeyboardMarkup]:
    """Cycle picker; with old debt the ⚠️ notice + a top "1-eski oy" button."""
    markup = _cycles_selection_kb(cycles, lang)
    text = t("payment_select_cycle", lang)
    if not student_id:
        return text, markup
    markup = with_receipt_button(markup, f"rcpt:start:{student_id}", lang)
    queue = await _fifo_queue_for(cycles, student_id, monthly_fee)
    if not queue["old_count"]:
        return text, markup
    head = queue["head"] or {}
    top = InlineKeyboardButton(
        text=fin_ft(
            "fifo_btn_full",
            lang,
            label=fin_ft("fifo_old_label", lang, n=1),
            due=fin_money(head.get("due"), lang),
        ),
        callback_data="pay_fifo:open",
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[[top], *markup.inline_keyboard])
    return f"{debt_queue.lock_notice(queue, lang)}\n\n{text}", markup


@router.callback_query(PaymentStates.selecting_cycle, F.data == "pay_fifo:open")
async def cb_payment_fifo_open(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    data = await state.get_data()
    if not await _can_manage_group(callback.from_user.id, str(data.get("group_name") or "")):
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return
    queue = await _fifo_queue_for(
        data.get("cycles") or [], str(data.get("student_id") or ""), data.get("monthly_fee")
    )
    if not queue["items"]:
        await callback.answer(fin_ft("fifo_no_debt", lang), show_alert=True)
        return
    await _show_fifo_card(callback.message, state, queue, lang, edit=True)
    await callback.answer()


def _fifo_kb(queue: dict[str, Any], lang: str) -> InlineKeyboardMarkup:
    head = queue.get("head") or {}
    label = head.get("label") or ""
    if head.get("is_old"):
        label = fin_ft("fifo_old_label", lang, n=head.get("old_index") or 1)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=fin_ft("fifo_btn_full", lang, label=label, due=fin_money(head.get("due"), lang)),
                    callback_data="pay_fifo:full",
                )
            ],
            [InlineKeyboardButton(text=fin_ft("fifo_btn_amount", lang), callback_data="pay_fifo:amt")],
            [
                InlineKeyboardButton(text=t("btn_back", lang), callback_data="pay_back:cycle"),
                InlineKeyboardButton(text=t("btn_cancel", lang), callback_data="pay_cancel"),
            ],
        ]
    )


def _fifo_card_text(
    queue: dict[str, Any], student_name: str, group_name: str, lang: str
) -> str:
    head = queue.get("head") or {}
    label = head.get("label") or ""
    if head.get("is_old"):
        label = fin_ft("fifo_old_label", lang, n=head.get("old_index") or 1)
    return fin_ft(
        "fifo_head_card",
        lang,
        notice=debt_queue.lock_notice(queue, lang),
        student_name=html.escape(student_name),
        group=html.escape(group_name),
        label=label,
        source=html.escape(str(head.get("source") or "")),
        due=fin_money(head.get("due"), lang),
        queue=debt_queue.queue_lines(queue, lang),
    )


async def _show_fifo_card(
    message: Any, state: FSMContext, queue: dict[str, Any], lang: str, edit: bool = True
) -> None:
    """Locked current month -> card of the oldest unpaid month with settle buttons."""
    data = await state.get_data()
    text = _fifo_card_text(
        queue, str(data.get("student_name") or ""), str(data.get("group_name") or ""), lang
    )
    await state.set_state(PaymentStates.confirming)
    await state.update_data(fifo_old_sum=int(queue.get("old_sum") or 0))
    kb = _fifo_kb(queue, lang)
    if data.get("student_id"):
        kb = with_receipt_button(kb, f"rcpt:start:{data['student_id']}", lang)
    if edit:
        try:
            await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
            return
        except Exception:
            logger.debug("FIFO card edit failed; sending a new message", exc_info=True)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


async def _refresh_payment_cycles(state: FSMContext) -> None:
    data = await state.get_data()
    group_name = str(data.get("group_name") or "")
    student_id = str(data.get("student_id") or "")
    if not group_name or not student_id:
        return
    try:
        cycles = await asyncio.to_thread(_fetch_full_cycle_history_sync, group_name, student_id)
    except Exception:
        logger.exception("Cycle refresh failed after FIFO settlement")
        return
    cycles.sort(key=lambda c: (c["is_paid"], c["cycle_number"]))
    await state.update_data(cycles=cycles)


def _fifo_result_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=t("btn_back", lang), callback_data="pay_back:cycle"),
                InlineKeyboardButton(text=t("btn_cancel", lang), callback_data="pay_cancel"),
            ]
        ]
    )


def payment_undo_token(
    cap: Any, user_id: int, res: dict[str, Any], student_id: str, student_name: str, group_name: str
) -> Optional[str]:
    """↩️ for a manual payment (never for a bank receipt); None when nothing was paid."""
    if not res.get("ok"):
        return None
    target = f"{student_name} | {fin_money(res.get('applied') or 0, 'latn')}"
    months = ", ".join(str(s.get("label") or "") for s in res.get("settlements") or [])
    return undo.register(cap, "payment", user_id, {
        "target": f"{target} ({student_id}) | {group_name}",
        "target_html": html.escape(target),
        "notice": {
            "kind": "cycle", "group_name": group_name, "student_id": student_id,
            "student_name": student_name, "cycle_title": months, "amount": int(res.get("applied") or 0),
            "paid_amount": int(res.get("applied") or 0), "span": {},
        },
    })


async def _apply_fifo_amount(
    target: Any,
    state: FSMContext,
    user_id: int,
    actor_name: str,
    lang: str,
    amount: Optional[int],
    edit: bool = False,
) -> dict[str, Any]:
    """Runs the FIFO settlement of the student in the FSM and shows the result."""
    data = await state.get_data()
    group_name = str(data.get("group_name") or "")
    student_id = str(data.get("student_id") or data.get("partial_student_id") or "")
    if not group_name or not student_id:
        await state.clear()
        await target.answer(t("error_generic", lang))
        return {"ok": False, "reason": "no_context"}
    async with undo.capture(student_id=student_id) as cap:
        res = await debt_queue.settle_fifo(
            target.bot, user_id, actor_name, group_name, student_id, amount
        )
    if res.get("reason") == "dates_missing":
        # 🛡 Old month without dates: nothing confirmed / sent. Admin enters
        # the dates and lands back on the confirmation (same amount).
        await state.update_data(fifo_pending_amount=amount, fifo_pending_group=group_name)
        can_edit = await _is_admin(user_id)
        text = debt_queue.dates_missing_text(res, lang, str(data.get("student_name") or ""))
        kb = debt_queue.dates_missing_kb(
            int(res.get("debt_id") or 0), lang, mode="f", cancel_cb="pay_cancel", can_edit=can_edit
        )
        if edit:
            try:
                await target.edit_text(text, reply_markup=kb, parse_mode="HTML")
                return res
            except Exception:
                logger.debug("Dates guard edit failed; sending a new message", exc_info=True)
        await target.answer(text, reply_markup=kb, parse_mode="HTML")
        return res
    await _refresh_payment_cycles(state)
    await state.set_state(PaymentStates.confirming)
    text = debt_queue.render_settlement(res, lang)
    token = payment_undo_token(
        cap, user_id, res, student_id, str(data.get("student_name") or student_id), group_name
    )
    kb = with_undo(_fifo_result_kb(lang), token, lang)
    if edit:
        try:
            await target.edit_text(text, reply_markup=kb, parse_mode="HTML")
            return res
        except Exception:
            logger.debug("FIFO result edit failed; sending a new message", exc_info=True)
    await target.answer(text, reply_markup=kb, parse_mode="HTML")
    return res


@router.callback_query(PaymentStates.confirming, F.data == "pay_fifo:full")
async def cb_payment_fifo_full(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    data = await state.get_data()
    if not await _can_manage_group(callback.from_user.id, str(data.get("group_name") or "")):
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return
    await callback.answer()
    await _apply_fifo_amount(
        callback.message,
        state,
        callback.from_user.id,
        callback.from_user.full_name or "",
        lang,
        None,
        edit=True,
    )


@router.callback_query(PaymentStates.confirming, F.data == "pay_fifo:amt")
async def cb_payment_fifo_amount(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    data = await state.get_data()
    if not await _can_manage_group(callback.from_user.id, str(data.get("group_name") or "")):
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return
    await state.set_state(PaymentStates.entering_fifo_amount)
    await callback.message.answer(
        fin_ft(
            "fifo_ask_amount",
            lang,
            student_name=html.escape(str(data.get("student_name") or "")),
            old_sum=fin_money(data.get("fifo_old_sum") or 0, lang),
        ),
        reply_markup=_cancel_only_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(PaymentStates.entering_fifo_amount, F.text)
async def msg_payment_fifo_amount(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    actor_name = message.from_user.full_name or ""
    current = await state.get_state()

    async def _apply(amount: int) -> None:
        await _apply_fifo_amount(message, state, user_id, actor_name, lang, amount)

    outcome = await money_input.handle_amount_input(
        message,
        user_id,
        lang,
        message.text,
        "pay_fifo",
        _apply,
        context={"actor_name": actor_name},
        state=current,
    )
    if outcome == "invalid":
        await message.answer(t("payment_partial_invalid", lang), parse_mode="HTML")


@money_input.register_money_resolver("pay_fifo")
async def _resolve_pay_fifo(target, state, user, lang, amount, context) -> None:
    await _apply_fifo_amount(
        target, state, user.id, str(context.get("actor_name") or user.full_name or ""), lang, amount
    )


@router.callback_query(PaymentStates.confirming, F.data.startswith("pay_revert:"))
async def cb_payment_revert(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    _, student_id, cycle_idx_str = (callback.data or "").split(":", 2)
    cycle_idx = int(cycle_idx_str)

    data = await state.get_data()
    group_name: str = data["group_name"]
    student_name: str = data["student_name"]
    cycles: list[dict[str, Any]] = data["cycles"]
    monthly_fee: Optional[int] = data.get("monthly_fee")

    if not await _can_manage_group(user_id, group_name):
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return

    if cycle_idx < 0 or cycle_idx >= len(cycles):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    cycle = cycles[cycle_idx]
    cycle_title = cycle["cycle_title"]
    sheets = get_sheets_manager()

    ok = await sheets.a_revert_student_payment(
        student_id=student_id,
        group_name=group_name,
        cycle_title=cycle_title,
    )
    if not ok:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    await clear_partial_payment(student_id, cycle_title)

    await log_audit_event(
        actor_id=user_id,
        action=AUDIT_PAYMENT_REVERTED,
        target=f"{student_name} ({student_id}) | {group_name} | {cycle_title}",
        amount=(
            int(cycle["prorated_amount"])
            if cycle.get("prorated_amount")
            else (int(monthly_fee) if monthly_fee is not None else _get_default_monthly_fee())
        ),
        details=f"Talaba: {student_name}; Guruh: {group_name}; Sikl: {cycle_title}",
        actor_name=callback.from_user.full_name or "",
    )
    reverted_amount = (
        int(cycle["prorated_amount"])
        if cycle.get("prorated_amount")
        else (int(monthly_fee) if monthly_fee is not None else _get_default_monthly_fee())
    )
    span = await _resolve_cycle_span(group_name, cycle)
    await _record_history(
        user_id,
        callback.from_user.full_name or "",
        student_id,
        student_name,
        group_name,
        -reverted_amount,
        fin_ft("hist_revert_label", "latn", period=_format_cycle_display_title(cycle, "latn")),
        span=span,
    )

    await sync_student_debt_everywhere(student_id, sheets=sheets, reason="payment reverted")
    student = await sheets.a_get_student_by_id(student_id)
    # Nobody is told yet: the acting Admin / Ustoz decides with 2 buttons.
    await send_revert_notify_prompt(
        callback.bot,
        user_id,
        {
            "kind": "cycle",
            "group_name": group_name,
            "student_id": student_id,
            "student_name": student_name,
            "cycle_title": _format_cycle_display_title(cycle, "latn"),
            "amount": reverted_amount,
            "paid_amount": cycle.get("prorated_amount"),
            "overrides_by_title": cycle.get("student_overrides"),
            "span": _span_payload(span),
        },
    )

    cycle["is_paid"] = False
    cycles[cycle_idx] = cycle
    new_debt_raw = str(student.get("Qarzdor_Oylar", "") if student else "").strip()
    await state.update_data(cycles=cycles, student_debts=new_debt_raw)

    notice = t(
        "payment_reverted_admin",
        lang,
        student_name=html.escape(student_name),
        group=html.escape(group_name),
        cycle_title=html.escape(_format_cycle_display_title(cycle, lang)),
    )
    card_text = _format_teacher_payment_text(
        student_name=student_name,
        group_name=group_name,
        cycle=cycle,
        is_detailed=False,
        lang=lang,
        monthly_fee=monthly_fee,
        debt_raw=new_debt_raw,
    )
    await callback.message.edit_text(
        f"{notice}\n\n{card_text}",
        reply_markup=payment_confirm_kb(
            student_id,
            cycle_idx,
            is_detailed=False,
            lang=lang,
            include_confirm=True,
            back_cb="pay_back:cycle",
            is_paid=False,
        ),
        parse_mode="HTML",
    )
    await callback.answer()


# ----------------------------------------------------------------------
# ↩️ Payment reverted -> "notify the family?" (exactly 2 buttons)
# ----------------------------------------------------------------------

REVERT_NOTIFY_TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "prompt": (
            "↩️ <b>To'lov bekor qilindi</b>\n\n"
            "👤 Talaba: <b>{student}</b>{group}\n"
            "🗂 Davr: <b>{period}</b>\n"
            "💵 Summa: <b>{amount}</b>\n"
            "{span}"
            "\nTalaba, ota-ona va bog'langan qarindoshlarga xabar yuborilsinmi?"
        ),
        "btn_yes": "✅ Ha, xabar yuborilsin",
        "btn_no": "🔕 Yo'q, xabar yuborilmasin",
        "silent": "🔕 To'lov bekor qilindi. Foydalanuvchilarga xabar yuborilmadi.",
        "sent": "✅ To'lov bekor qilindi. Talaba, ota-ona va qarindoshlarga xabar yuborildi.",
        "done_already": "ℹ️ Bu so'rov allaqachon yakunlangan.",
        "not_yours": "⛔️ Bu tugma faqat to'lovni bekor qilgan foydalanuvchi uchun.",
    },
    "cyrl": {
        "prompt": (
            "↩️ <b>Тўлов бекор қилинди</b>\n\n"
            "👤 Талаба: <b>{student}</b>{group}\n"
            "🗂 Давр: <b>{period}</b>\n"
            "💵 Сумма: <b>{amount}</b>\n"
            "{span}"
            "\nТалаба, ота-она ва боғланган қариндошларга хабар юборилсинми?"
        ),
        "btn_yes": "✅ Ҳа, хабар юборилсин",
        "btn_no": "🔕 Йўқ, хабар юборилмасин",
        "silent": "🔕 Тўлов бекор қилинди. Фойдаланувчиларга хабар юборилмади.",
        "sent": "✅ Тўлов бекор қилинди. Талаба, ота-она ва қариндошларга хабар юборилди.",
        "done_already": "ℹ️ Бу сўров аллақачон якунланган.",
        "not_yours": "⛔️ Бу тугма фақат тўловни бекор қилган фойдаланувчи учун.",
    },
}


def _rn(key: str, lang: str, **kwargs: Any) -> str:
    table = REVERT_NOTIFY_TEXTS.get(lang) or REVERT_NOTIFY_TEXTS["latn"]
    text = table.get(key) or REVERT_NOTIFY_TEXTS["latn"][key]
    return text.format(**kwargs) if kwargs else text


def _span_payload(span: Optional[dict[str, Any]]) -> dict[str, str]:
    """JSON-safe {"start", "end"} ('DD.MM.YYYY') of a span ({} when unknown)."""
    from app.services.period_span import fmt_date, to_date

    start = to_date((span or {}).get("start"))
    if start is None:
        return {}
    return {"start": fmt_date(start), "end": fmt_date(to_date((span or {}).get("end")) or start)}


def revert_notify_kb(token: str, lang: str) -> InlineKeyboardMarkup:
    """EXACTLY 2 buttons: send the cancellation notice, or stay silent."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=_rn("btn_yes", lang), callback_data=f"rev_notify:yes:{token}")],
            [InlineKeyboardButton(text=_rn("btn_no", lang), callback_data=f"rev_notify:no:{token}")],
        ]
    )


async def send_revert_notify_prompt(
    bot: Any, actor_id: int, payload: dict[str, Any]
) -> str:
    """
    After ANY payment revert (Admin / Ustoz buttons, AI agent, old-debt
    "↩️ qaytarish"): stores what the cancellation notice would say and asks the
    acting user privately with 2 buttons. Until "✅ Ha" is pressed, the
    student, parents, linked relatives (and so Kuzatuvchi mirrors) get NOTHING.
    Returns the prompt token ('' when it could not be stored).
    """
    try:
        token = await create_revert_notice_prompt(int(actor_id), payload)
    except Exception:
        logger.exception("Could not store the revert notice prompt")
        return ""
    if bot is None:
        return token
    try:
        lang = await get_user_lang(int(actor_id))
    except Exception:
        lang = "latn"
    span = payload.get("span") or {}
    span_txt = _span_line(span, lang)
    group = str(payload.get("group_name") or "").strip()
    text = _rn(
        "prompt",
        lang,
        student=html.escape(str(payload.get("student_name") or payload.get("student_id") or "—")),
        group=f" ({html.escape(group)})" if group else "",
        period=html.escape(str(payload.get("cycle_title") or payload.get("label") or "—")),
        amount=fin_money(int(payload.get("amount") or 0), lang),
        span=(span_txt + "\n") if span_txt else "",
    )
    try:
        await bot.send_message(
            chat_id=int(actor_id),
            text=text,
            reply_markup=revert_notify_kb(token, lang),
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Could not send the revert notice prompt to %s", actor_id)
    return token


async def deliver_revert_notice(bot: Any, actor_id: int, payload: dict[str, Any]) -> None:
    """'✅ Ha, xabar yuborilsin': the cancellation notice (amount, month(s),
    DD.MM.YYYY — DD.MM.YYYY range) -> student, parents, linked relatives."""
    kind = str(payload.get("kind") or "cycle")
    sheets = get_sheets_manager()
    student = await sheets.a_get_student_by_id(str(payload.get("student_id") or ""))
    if not student:
        return
    span = payload.get("span") or {}
    if kind == "legacy":
        await debt_queue.send_old_debt_revert_notice(
            bot, student, str(payload.get("group_name") or student.get("Guruh") or ""),
            payload, actor_id=actor_id,
        )
        return
    await _broadcast_payment_event(
        bot=bot,
        group_name=str(payload.get("group_name") or student.get("Guruh") or ""),
        student=student,
        cycle_title=str(payload.get("cycle_title") or ""),
        is_confirm=False,
        actor_user_id=int(actor_id),
        paid_amount=payload.get("paid_amount") or payload.get("amount"),
        overrides_by_title=payload.get("overrides_by_title"),
        period_span=span or None,
    )


@router.callback_query(F.data.startswith("rev_notify:"))
async def cb_revert_notify(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    parts = (callback.data or "").split(":", 2)
    if len(parts) != 3 or parts[1] not in {"yes", "no"}:
        await callback.answer()
        return
    decision, token = parts[1], parts[2]
    from app.database import get_revert_notice_prompt

    record = await get_revert_notice_prompt(token)
    if record and int(record.get("actor_id") or 0) != int(user_id):
        await callback.answer(_rn("not_yours", lang), show_alert=True)
        return
    resolved = await resolve_revert_notice_prompt(token, "sent" if decision == "yes" else "silent")
    if resolved is None:
        await callback.answer(_rn("done_already", lang), show_alert=True)
        return
    if decision == "yes":
        try:
            await deliver_revert_notice(callback.bot, user_id, resolved["payload"])
        except Exception:
            logger.exception("Revert notice delivery failed")
        result = _rn("sent", lang)
    else:
        result = _rn("silent", lang)
    try:
        await callback.message.edit_text(result, reply_markup=None, parse_mode="HTML")
    except Exception:
        await callback.message.answer(result, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("pay_pending_cancel:"))
async def cb_payment_pending_cancel(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    action_id = int((callback.data or "").split(":", 1)[1])

    action = await get_pending_action(action_id)
    if (
        not action
        or action["status"] != "pending"
        or action["action_type"] != "payment"
    ):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    await update_pending_action_status(action_id, "cancelled")
    await callback.message.edit_text(t("btn_cancel", lang))
    await callback.answer()


# ----------------------------------------------------------------------
# 2. Student & Parent: "💳 To'lovlar va Qarzlar" (Strictly Single Message)
# ----------------------------------------------------------------------


def _find_role_linked_students_sync(
    user_id: int, fallback_student_id: Optional[str] = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    sheets = get_sheets_manager()
    target = _parse_chat_id(user_id)
    self_students: list[dict[str, Any]] = []
    parent_children: list[dict[str, Any]] = []
    seen_self: set[tuple[str, str]] = set()
    seen_parent: set[tuple[str, str]] = set()

    all_rows = sheets.get_all_students()
    for s in all_rows:
        sid = str(s.get("Talaba_ID", "")).strip()
        grp = str(s.get("Guruh", "")).strip().lower()
        if not sid:
            continue
        key = (sid, grp)

        stu_cid = _parse_chat_id(s.get("Talaba_Chat_ID"))
        parent_cids = {
            cid
            for cid in (
                _parse_chat_id(s.get("Otasi_Chat_ID")),
                _parse_chat_id(s.get("Onasi_Chat_ID")),
                _parse_chat_id(s.get("OtaOna_Chat_ID")),
            )
            if cid is not None
        }

        if target is not None and stu_cid == target and key not in seen_self:
            seen_self.add(key)
            self_students.append(s)

        if target is not None and target in parent_cids and key not in seen_parent:
            seen_parent.add(key)
            parent_children.append(s)

    if not self_students and not parent_children and fallback_student_id:
        single = sheets.get_student_by_id(fallback_student_id)
        if single:
            parent_children.append(single)

    return self_students, parent_children


async def _send_combined_debt_view(
    message: Message,
    students: list[dict[str, Any]],
    lang: str,
    audience: str,
    recipient_name: str = "",
) -> None:
    """
    Student / Parent "💳 To'lovlarim" view: polite short summary (total sum +
    total months, legacy + current cycles combined) with an inline
    📄 Batafsil / 📋 Qisqacha toggle listing every unpaid cycle and its exact
    lesson dates.
    """
    sheets = get_sheets_manager()
    all_groups = await asyncio.to_thread(sheets.get_all_groups)
    group_fees = {
        g.get("Guruh_Nomi", "").strip().lower(): _parse_group_fee(g)
        for g in all_groups
    }
    default_fee = _get_default_monthly_fee()
    card_number, card_owner = _get_payment_card_info()

    children = await compute_children_debts(sheets, students, group_fees, default_fee)
    user_id = message.from_user.id if message.from_user else 0
    prefix = ""
    if user_id and await has_dual_student_parent_role(user_id):
        prefix = dual_role_header(
            "parent" if audience == "parent" else "student",
            lang,
            [str(s.get("F.I.O.") or "") for s in students],
        )
    short_text, detailed_text = build_debt_notice(
        children,
        lang,
        audience=audience,
        card_number=card_number,
        card_owner=card_owner,
        recipient_name=recipient_name,
        header_key="header_view",
        prefix=prefix,
    )
    if detailed_text != short_text:
        notif_id = f"dbt{uuid.uuid4().hex[:12]}_{lang}"
        await save_notification_details(notif_id, short_text, detailed_text)
        await message.answer(
            short_text,
            reply_markup=build_expandable_notif_kb(notif_id, expanded=False, lang=lang),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    else:
        await message.answer(short_text, parse_mode="HTML", disable_web_page_preview=True)


def _build_parent_payments_text(
    children_debts: list[dict[str, Any]],
    lang: str,
    card_number: str = "",
    card_owner: str = "",
) -> str:
    """
    Plain-language single summary for parents (no Batafsil/Qisqacha toggle):
    every child's group, monthly fee, paid/unpaid status, individual debt and
    the total debt across all children.
    """
    blocks: list[str] = []
    total_debt = 0
    for idx, child in enumerate(children_debts, 1):
        child_debt = int(child.get("total_sum") or 0)
        total_debt += child_debt
        status_key = (
            "parent_pay_status_unpaid" if child_debt > 0 else "parent_pay_status_paid"
        )
        blocks.append(
            t(
                "parent_pay_child",
                lang,
                tartib=idx,
                talaba_ismi=html.escape(str(child.get("name") or "—")),
                guruh_nomi=html.escape(str(child.get("group") or "—")),
                oylik_tolov=debt_format_uzs(int(child.get("fee") or 0)),
                tolov_holati=t(status_key, lang),
                qarz_summasi=debt_format_uzs(child_debt),
            )
            + (
                "\n" + format_total_debt_lines(
                    child.get("current_sum"),
                    child.get("legacy_sum"),
                    child.get("legacy_months"),
                    lang,
                )
                if int(child.get("legacy_sum") or 0) > 0
                else ""
            )
        )
    text = t("parent_pay_header", lang) + t("parent_pay_separator", lang).join(blocks)
    text += t("parent_pay_total", lang, umumiy_qarz=debt_format_uzs(total_debt))
    if total_debt > 0 and card_number:
        text += "\n\n" + debt_text(
            "card_block",
            lang,
            card_number=html.escape(card_number),
            card_owner=html.escape(card_owner or "—"),
        )
    return text


async def _send_parent_payments_single_message(
    message: Message,
    children: list[dict[str, Any]],
    lang: str,
) -> None:
    sheets = get_sheets_manager()
    group_fees, default_fee = await load_group_fees(sheets)
    card_number, card_owner = _get_payment_card_info()
    children_debts = await compute_children_debts(
        sheets, children, group_fees, default_fee
    )
    user_id = message.from_user.id if message.from_user else 0
    prefix = ""
    if user_id and await has_dual_student_parent_role(user_id):
        prefix = dual_role_header(
            "parent", lang, [str(c.get("F.I.O.") or "") for c in children]
        )
    text = prefix + _build_parent_payments_text(
        children_debts, lang, card_number=card_number, card_owner=card_owner
    )
    await message.answer(
        text[:4090], parse_mode="HTML", disable_web_page_preview=True
    )


@router.message(F.text.in_(STUDENT_PARENT_PAYMENTS_TEXTS))
async def cmd_student_parent_payments(message: Message) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)

    db_user = await get_user(user_id)
    active_role = db_user.get("role") if db_user else None
    fallback_sid = db_user.get("linked_student_id") if db_user else None

    try:
        self_students, parent_children = await asyncio.to_thread(
            _find_role_linked_students_sync, user_id, fallback_sid
        )

        if active_role == "parent" or (parent_children and active_role != "student"):
            target_children = parent_children or self_students
            if not target_children:
                await message.answer(t("unregistered_user", lang))
                return
            await _send_parent_payments_single_message(message, target_children, lang)
            await _send_family_block(message, user_id, target_children, lang)
            await _send_receipt_entry(message, target_children, lang)
            return

        students = self_students or parent_children
        if not students:
            if await family_links.links_for_target(user_id):
                # Only linked relatives (no own record): family view alone.
                await _send_family_block(message, user_id, [], lang)
                await _send_receipt_entry(message, [], lang)
                return
            await message.answer(t("unregistered_user", lang))
            return
        await _send_combined_debt_view(
            message,
            students,
            lang,
            audience="student",
            recipient_name=str(students[0].get("F.I.O.") or "").strip(),
        )
        await _send_family_block(message, user_id, students, lang)
        await _send_receipt_entry(message, students, lang)
    except Exception:
        logger.exception("Failed building payments view for user_id=%s", user_id)
        await message.answer(t("error_generic", lang))


async def _send_receipt_entry(message: Message, students: list[dict[str, Any]], lang: str) -> None:
    """«📎 Chek biriktirish» buttons (one per own student / child)."""
    try:
        from app.handlers.receipts import send_entry_buttons

        await send_entry_buttons(message, students, lang)
    except Exception:
        logger.warning("Receipt entry buttons failed", exc_info=True)


async def _send_family_block(
    message: Message, user_id: int, own_students: list[dict[str, Any]], lang: str
) -> None:
    """📜 history buttons + 👨‍👩‍👦 separate family debts (linked relatives)."""
    from app.handlers.family_history import send_family_payments_block

    await send_family_payments_block(message, user_id, own_students, lang)


@router.callback_query(F.data.startswith("stu_pay_toggle:"))
async def cb_student_payment_toggle(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    _, student_id, cycle_idx_str, detailed_str = (callback.data or "").split(":", 3)
    cycle_idx = int(cycle_idx_str)
    is_detailed = bool(int(detailed_str))

    sheets = get_sheets_manager()
    student = await asyncio.to_thread(sheets.get_student_by_id, student_id)
    if not student:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    group_name = student.get("Guruh", "")
    group = await sheets.a_get_group(group_name) if group_name else None
    monthly_fee = _parse_group_fee(group)

    cycles = await asyncio.to_thread(
        _fetch_full_cycle_history_sync, group_name, student_id
    )
    if cycle_idx < 0 or cycle_idx >= len(cycles):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    debt_raw = student.get("Qarzdor_Oylar", "").strip()
    from app.services.debt_raw import cycle_titles as _cycle_titles

    debt_titles = set(_cycle_titles(debt_raw))
    cycle = cycles[cycle_idx]
    status_label = _get_student_cycle_status_label(cycle, debt_titles, lang)

    text = _format_student_cycle_text(
        cycle,
        status_label,
        is_detailed,
        lang,
        monthly_fee=monthly_fee,
        debt_raw=debt_raw,
    )
    if len(text) > 4090:
        text = text[:4085] + "..."
    await callback.message.edit_text(
        text,
        reply_markup=student_payment_detail_kb(
            student_id, cycle_idx, is_detailed, lang
        ),
        parse_mode="HTML",
    )
    await callback.answer()


# ----------------------------------------------------------------------
# 3. Teacher / Admin: "⚠️ Qarzdorlar" + Smart Multi-Child Debt Broadcast
# ----------------------------------------------------------------------


async def _fetch_authorized_debtors_and_fees(
    user_id: int,
) -> tuple[bool, list[dict[str, Any]], dict[str, int]]:
    sheets = get_sheets_manager()
    is_admin = await _is_admin(user_id)
    all_groups = await asyncio.to_thread(sheets.get_all_groups)
    group_fees = {
        g.get("Guruh_Nomi", "").strip().lower(): _parse_group_fee(g)
        for g in all_groups
    }

    if is_admin:
        debtors = await asyncio.to_thread(sheets.get_debtors, None)
        debtors = await _augment_debtors_with_legacy(sheets, debtors, None)
        return True, debtors, group_fees

    raw_groups = await asyncio.to_thread(sheets.get_teacher_groups, user_id)
    teacher_groups = [
        g
        for g in raw_groups
        if str(g.get("Ustoz_Chat_ID", "")).strip() == str(user_id)
    ]
    if not teacher_groups:
        return False, [], group_fees

    allowed_groups = {
        g.get("Guruh_Nomi", "").strip().lower() for g in teacher_groups
    }
    all_debtors = await asyncio.to_thread(sheets.get_debtors, None)
    debtors = [
        d
        for d in all_debtors
        if d.get("Guruh", "").strip().lower() in allowed_groups
    ]
    debtors = await _augment_debtors_with_legacy(sheets, debtors, allowed_groups)
    return True, debtors, group_fees


async def _augment_debtors_with_legacy(
    sheets: SheetsManager,
    debtors: list[dict[str, Any]],
    allowed_groups: Optional[set[str]],
) -> list[dict[str, Any]]:
    """
    Adds students who owe ONLY pre-system (legacy) debts to the debtor list and
    attaches `_legacy_rows` to every debtor so totals include legacy cycles.
    """
    try:
        legacy_map = await get_unpaid_legacy_debts_map()
    except Exception:
        logger.exception("Failed loading legacy debts map")
        legacy_map = {}
    result = list(debtors)
    known = {str(d.get("Talaba_ID", "")).strip() for d in result}
    if legacy_map:
        all_students = await sheets.a_get_all_students()
        by_id = {str(s.get("Talaba_ID", "")).strip(): s for s in all_students}
        for sid in legacy_map:
            if sid in known or sid not in by_id:
                continue
            stu = by_id[sid]
            grp_key = str(stu.get("Guruh", "")).strip().lower()
            sobiq_key = str(stu.get("Sobiq_Guruh", "")).strip().lower()
            if allowed_groups is not None and not (
                grp_key in allowed_groups or sobiq_key in allowed_groups
            ):
                continue
            enriched = dict(stu)
            enriched.setdefault("total_held_lessons", 0)
            enriched.setdefault("attended_lessons", 0)
            enriched.setdefault("missed_lessons", 0)
            result.append(enriched)
            known.add(sid)
    for d in result:
        d["_legacy_rows"] = legacy_map.get(str(d.get("Talaba_ID", "")).strip(), [])
    return result


# Per-user cache of the rendered debtors views, so "🔼 Qisqacha" / "📄 Batafsil"
# and page switches are instant edits (no Google Sheets re-reads).
_DEBTOR_VIEW_TTL_SECONDS = 300
_debtor_view_cache: dict[int, tuple[float, dict[str, Any]]] = {}
# Any debt / payment change anywhere drops the rendered debtor views.
register_debt_cache_invalidator(_debtor_view_cache.clear)
_MARK_ICONS = {"✅": "✅", "❌": "❌"}


def _lesson_status_icon(mark: str) -> str:
    cleaned = str(mark or "").strip()
    if cleaned in _MARK_ICONS:
        return _MARK_ICONS[cleaned]
    if cleaned.casefold().startswith("qoldirildi"):
        return "🚫"
    if cleaned in {"+", "1", "bor", "Bor", "Keldi", "keldi"}:
        return "✅"
    if cleaned in {"-", "0", "yo'q", "Yo'q", "Kelmadi", "kelmadi"}:
        return "❌"
    return "⏳"


def _sync_collect_unpaid_cycles(
    sheets: SheetsManager, debtors: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """
    {Talaba_ID: [{"title", "lessons": [(label, icon)], "labels": [...]}]} for every
    UNPAID cycle row of each debtor in their group's cycle sheets (this year and
    last year). Each group/year sheet is read only once.
    """
    by_group: dict[str, set[str]] = {}
    for d in debtors:
        sid = str(d.get("Talaba_ID", "")).strip()
        grp = str(d.get("Guruh", "")).strip()
        if sid and grp:
            by_group.setdefault(grp, set()).add(sid)
    result: dict[str, list[dict[str, Any]]] = {}
    now_year = now_tashkent().year
    with sheets._lock:
        ss = sheets._get_spreadsheet()
        for grp, sids in by_group.items():
            for year in (now_year - 1, now_year):
                try:
                    ws = sheets._open_group_year_ws(ss, grp, year)
                except Exception:
                    continue
                try:
                    cycles = sheets.parse_cycles_from_sheet(ws)
                except Exception:
                    logger.exception("Debtors view: cannot parse %s %s", grp, year)
                    continue
                for cycle in cycles:
                    for s_row in cycle["student_rows"]:
                        sid = str(s_row.get("student_id") or "").strip()
                        if sid not in sids:
                            continue
                        if _is_paid_status(str(s_row.get("payment_status") or "")):
                            continue
                        lessons = [
                            (
                                str(dc.get("label") or dc["date_str"]),
                                _lesson_status_icon(
                                    s_row["marks"].get(dc["col_idx"], "")
                                ),
                            )
                            for dc in cycle["date_columns"]
                        ]
                        result.setdefault(sid, []).append(
                            {"title": cycle["title"], "lessons": lessons}
                        )
    return result


def _format_unpaid_cycles_block(cycles: list[dict[str, Any]], lang: str) -> str:
    """Detailed view: unpaid cycles, dated lessons with ✅/❌/⏳ and a one-tap
    copyable <code>DD.MM, DD.MM, ...</code> block of all those dates."""
    if not cycles:
        return ""
    parts: list[str] = []
    all_labels: list[str] = []
    for cyc in cycles:
        lesson_txt = ", ".join(
            f"{html.escape(label)} {icon}" for label, icon in cyc["lessons"]
        )
        parts.append(
            _lt(
                "debtor_unpaid_cycle_line",
                lang,
                cycle=html.escape(str(cyc["title"])),
                lessons=lesson_txt or "—",
            )
        )
        all_labels.extend(label for label, _icon in cyc["lessons"])
    copy_block = ", ".join(html.escape(label) for label in all_labels)
    tail = (
        "\n" + _lt("debtor_dates_copy_line", lang, dates=copy_block) if copy_block else ""
    )
    return "\n" + "\n".join(parts) + tail


DEBTORS_PAGE_LIMIT = 3800  # safely below Telegram's 4096-character limit


def _debtor_contact(name: Any, phone: Any, chat_id: Any, lang: str) -> str:
    """'Name — +998...' with a tappable name (tg://) and tappable phone (tel:)."""
    parts: list[str] = []
    clean_name = str(name or "").strip()
    cid = _parse_chat_id(chat_id)
    if clean_name or (cid and cid > 0):
        parts.append(
            format_clickable_person(clean_name, cid if cid and cid > 0 else None)
        )
    parts.append(format_clickable_phone(phone, lang))
    return " — ".join(p for p in parts if p)


def _entry_debt_lines(entry: dict[str, Any], lang: str) -> str:
    """💵 Jami qarz (+ └ Joriy | Avvalgi breakdown) for a debtor card entry."""
    total = int(entry.get("amount") or 0)
    legacy = int(entry.get("legacy_amount") or 0)
    current = entry.get("current_amount")
    current = max(0, total - legacy) if current is None else int(current or 0)
    return format_total_debt_lines(
        current, legacy, int(entry.get("legacy_months") or 0), lang
    )


def format_debtor_card(index: int, entry: dict[str, Any], lang: str) -> str:
    """
    One student card, every field on its own line, all values HTML-escaped:
    name (tap = Telegram chat), group, month, debt, student phone (tap = call)
    and - when known - father / mother (name + tappable phone).
    """
    card = _lt(
        "debtor_card",
        lang,
        index=int(index),
        name=format_clickable_person(
            entry.get("name") or "—", entry.get("chat_id"), None
        ),
        period=html.escape(str(entry.get("period") or "—")),
        debt_lines=_entry_debt_lines(entry, lang),
        phone=format_clickable_phone(entry.get("phone"), lang),
    )
    paid = int(entry.get("paid") or 0)
    if paid > 0:
        card += _lt(
            "debtor_card_paid",
            lang,
            gross=_format_uzs(paid + int(entry.get("amount") or 0)),
            paid=_format_uzs(paid),
            remaining=_format_uzs(int(entry.get("amount") or 0)),
        )
    for key, fio, tel, cid in (
        ("debtor_card_father", "father_name", "father_phone", "father_chat_id"),
        ("debtor_card_mother", "mother_name", "mother_phone", "mother_chat_id"),
        ("debtor_card_parent", "parent_name", "parent_phone", "parent_chat_id"),
    ):
        if any(str(entry.get(k) or "").strip() for k in (fio, tel)) or _parse_chat_id(entry.get(cid)):
            card += _lt(
                key,
                lang,
                person=_debtor_contact(entry.get(fio), entry.get(tel), entry.get(cid), lang),
            )
    return card


def debtor_group_key(name: Any) -> str:
    """Short stable id of a group for debt_view: / debt_remind_all: callbacks."""
    return hashlib.sha1(str(name or "").strip().lower().encode("utf-8")).hexdigest()[:8]


def group_debtor_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Debtors bucketed by group, groups in alphabetical order (no group = last),
    list order kept inside a group: [{key, name, count, total, entries}].
    """
    buckets: dict[str, dict[str, Any]] = {}
    for entry in entries:
        name = str(entry.get("group") or "").strip()
        bucket = buckets.setdefault(
            name.lower(), {"key": debtor_group_key(name), "name": name, "count": 0, "total": 0, "entries": []}
        )
        bucket["entries"].append(entry)
        bucket["count"] += 1
        bucket["total"] += int(entry.get("amount") or 0)
    return sorted(buckets.values(), key=lambda b: (not b["name"], b["name"].casefold()))


def _pages_by_group(
    header: str, header_cont: Any, groups: list[tuple[str, list[str]]], limit: int
) -> list[str]:
    """
    Packs (group header, cards) blocks into pages under ``limit`` characters. A
    group moves whole to the next page when it fits there; a longer one is split
    between cards and its header is repeated.
    """
    pages: list[str] = []
    current, empty = header, True

    def _next_page() -> None:
        nonlocal current, empty
        pages.append(current)
        current, empty = header_cont(len(pages) + 1), True

    for group_header, cards in groups:
        whole = "".join(f"\n\n{part}" for part in (group_header, *cards))
        if not empty and len(current) + len(whole) > limit:
            _next_page()
        opened = False
        for card in cards:
            card = _safe_truncate_html_lines(card, limit=limit - 600)
            piece = f"\n\n{card}" if opened else f"\n\n{group_header}\n\n{card}"
            if not empty and len(current) + len(piece) > limit:
                _next_page()
                piece = f"\n\n{group_header}\n\n{card}"
            current += piece
            opened, empty = True, False
    pages.append(current)
    return pages


def _group_header(group: dict[str, Any], lang: str) -> str:
    return _lt(
        "debtors_group_header", lang,
        group=html.escape(group["name"] or "—"), total=_format_uzs(group["total"]),
    )


def build_debtor_card_pages(
    entries: list[dict[str, Any]], lang: str, limit: int = DEBTORS_PAGE_LIMIT
) -> list[str]:
    """
    💳 QARZDOR TALABALAR RO‘YXATI: totals header, then group after group (header
    with its subtotal + ALL its debtors), numbering continued across pages, every
    page under `limit` characters. Returns [] when there are no debtors.
    """
    if not entries:
        return []
    blocks: list[tuple[str, list[str]]] = []
    number = 0
    for group in group_debtor_entries(entries):
        cards = []
        for entry in group["entries"]:
            number += 1
            cards.append(format_debtor_card(number, entry, lang))
        blocks.append((_group_header(group, lang), cards))
    return _pages_by_group(
        _lt(
            "debtors_card_header", lang, count=len(entries),
            total=_format_uzs(sum(int(e.get("amount") or 0) for e in entries)),
        ),
        lambda page: _lt("debtors_card_header_cont", lang, page=page),
        blocks,
        limit,
    )


def _build_detailed_pages(entries: list[dict[str, Any]], lang: str) -> list[str]:
    header = t("debtors_list_header", lang).rstrip()
    footer = "\n" + _lt(
        "debtors_grand_total", lang, count=len(entries),
        total=_format_uzs(sum(int(e.get("amount") or 0) for e in entries)),
    )
    pages = _pages_by_group(
        header,
        lambda _page: header,
        [
            (_group_header(g, lang), [e["detailed"] for e in g["entries"]])
            for g in group_debtor_entries(entries)
        ],
        DEBTORS_PAGE_LIMIT - len(footer),
    )
    pages[-1] += footer
    return pages


async def _build_debtor_views(user_id: int, lang: str) -> Optional[dict[str, Any]]:
    """
    Builds both debtors views for the user (None = not authorized):
    {"compact": [pages], "detailed": [pages]} or {"empty": True}.
    """
    authorized, debtors, group_fees = await _fetch_authorized_debtors_and_fees(
        user_id
    )
    if not authorized:
        return None
    if not debtors:
        return {"empty": True}

    sheets = get_sheets_manager()
    default_fee = _get_default_monthly_fee()
    card_entries: list[dict[str, Any]] = []

    legacy_map_local = {
        str(d.get("Talaba_ID", "")).strip(): list(d.get("_legacy_rows") or [])
        for d in debtors
    }
    try:
        child_debts = await compute_children_debts(
            sheets, debtors, group_fees, default_fee, legacy_map=legacy_map_local
        )
    except Exception:
        logger.exception("Failed computing combined debts for debtor list")
        child_debts = []
    child_by_sid = {c["student_id"]: c for c in child_debts}
    try:
        unpaid_cycles = await asyncio.to_thread(
            _sync_collect_unpaid_cycles, sheets, debtors
        )
    except Exception:
        logger.exception("Failed collecting unpaid cycle dates for debtors view")
        unpaid_cycles = {}

    from app.services.debt_raw import cycle_raw as _cycle_raw, cycle_titles as _cycle_titles

    for d in debtors:
        group_name = d.get("Guruh", "")
        group = html.escape(group_name)
        # Only the CYCLE part of Qarzdor_Oylar: old months come from SQLite.
        full_raw = str(d.get("Qarzdor_Oylar", "") or "").strip()
        cycle_part = _cycle_raw(full_raw)

        fee = group_fees.get(group_name.strip().lower(), default_fee)
        child = child_by_sid.get(str(d.get("Talaba_ID", "")).strip())
        months = child["total_months"] if child else _count_debt_months(full_raw)
        total_debt = int(child["total_sum"] if child else months * fee)
        # Single source of truth: a debtor is anyone whose TOTAL debt > 0.
        if total_debt <= 0:
            continue
        legacy_sum = int((child or {}).get("legacy_sum") or 0)
        legacy_months = int((child or {}).get("legacy_months") or 0)
        if child and not legacy_months and child.get("legacy"):
            legacy_months = sum(
                int(x.get("months") or 1) for x in child.get("legacy") or []
            )
        current_sum = max(0, total_debt - legacy_sum)

        stats = await _resolve_debtor_stats(sheets, d, group_name)
        cycle_title = str(stats.get("cycle_title") or "").strip()
        titles = _cycle_titles(full_raw)
        if cycle_part.isdigit() and cycle_part != "0":
            period_parts = [f"{cycle_title} ({cycle_part})" if cycle_title else cycle_part]
        elif titles:
            period_parts = list(titles)
        else:
            period_parts = [cycle_title] if (cycle_title and current_sum > 0) else []
        if legacy_sum > 0:
            period_parts.append(_lt("debtor_period_previous", lang))
        period_txt = ", ".join(p for p in period_parts if p) or "—"
        debts = html.escape(period_txt)
        debt_lines = format_total_debt_lines(current_sum, legacy_sum, legacy_months, lang)
        lesson_stats_line = _format_lesson_attendance_stats(
            stats["total_held_lessons"],
            stats["attended_lessons"],
            stats["missed_lessons"],
            lang,
        )

        stu_phone_link = _format_tel_link(d.get("Talaba_Tel", ""))
        stu_tg_link = _format_tg_link(
            d.get("Talaba_TG", ""),
            d.get("Talaba_Chat_ID", ""),
            fallback_label="Talaba TG" if lang == "latn" else "Талаба TG",
        )

        par_parts: list[str] = []
        for lbl_lat, lbl_cyr, fio_col, tel_col, cid_col in (
            ("Otasi", "Отаси", "Otasi_FIO", "Otasi_Tel", "Otasi_Chat_ID"),
            ("Onasi", "Онаси", "Onasi_FIO", "Onasi_Tel", "Onasi_Chat_ID"),
        ):
            tel_val = str(d.get(tel_col) or "").strip()
            cid_val = _parse_chat_id(d.get(cid_col))
            if tel_val or cid_val is not None:
                lbl = lbl_lat if lang == "latn" else lbl_cyr
                par_parts.append(
                    f"{lbl}: " + _debtor_contact(d.get(fio_col), tel_val, cid_val, lang)
                )
        if not par_parts:
            fallback_par = str(d.get("OtaOna_Tel") or "").strip()
            fallback_cid = _parse_chat_id(d.get("OtaOna_Chat_ID"))
            if fallback_par or fallback_cid is not None:
                lbl = "Ota-ona" if lang == "latn" else "Ота-она"
                par_parts.append(
                    f"{lbl}: " + _debtor_contact(d.get("Otasi_FIO"), fallback_par, fallback_cid, lang)
                )
            else:
                par_parts.append("—")

        extra_lines = format_admin_extra_lines(child, lang) if child else ""
        card_entries.append(
            {
                "months_text": debtors_report.months_text(child, list(d.get("_legacy_rows") or []), lang),
                "phone_text": debtors_report.phone_text(
                    d.get("Talaba_Tel"), d.get("Otasi_Tel"), d.get("Onasi_Tel"), d.get("OtaOna_Tel")
                ),
                "sid": str(d.get("Talaba_ID", "") or "").strip(),
                "name": str(d.get("F.I.O.", "") or "").strip() or str(d.get("Talaba_ID", "")),
                "group": str(group_name or "").strip(),
                "period": period_txt,
                "amount": int(total_debt or 0),
                "current_amount": current_sum,
                "legacy_amount": legacy_sum,
                "legacy_months": legacy_months,
                "paid": int((child or {}).get("paid_sum") or 0),
                "chat_id": d.get("Talaba_Chat_ID"),
                "phone": str(d.get("Talaba_Tel") or "").strip(),
                "father_name": d.get("Otasi_FIO"),
                "father_phone": d.get("Otasi_Tel"),
                "father_chat_id": d.get("Otasi_Chat_ID"),
                "mother_name": d.get("Onasi_FIO"),
                "mother_phone": d.get("Onasi_Tel"),
                "mother_chat_id": d.get("Onasi_Chat_ID"),
                "parent_name": ""
                if (d.get("Otasi_Tel") or d.get("Onasi_Tel"))
                else d.get("Otasi_FIO"),
                "parent_phone": ""
                if (d.get("Otasi_Tel") or d.get("Onasi_Tel"))
                else d.get("OtaOna_Tel"),
                "parent_chat_id": ""
                if (d.get("Otasi_Tel") or d.get("Onasi_Tel"))
                else d.get("OtaOna_Chat_ID"),
            }
        )
        name_link = format_clickable_person(
            d.get("F.I.O.", ""), _parse_chat_id(d.get("Talaba_Chat_ID"))
        )
        card_entries[-1]["detailed"] = (
            f"• <b>{name_link}</b> ({group}) — <i>{debts}</i>\n"
            f"  {debt_lines}\n"
            f"  {lesson_stats_line}\n"
            + (f"{extra_lines}\n" if extra_lines else "")
            + f"  📞 {stu_phone_link} | 💬 {stu_tg_link}\n"
            f"  👨‍👩‍👧 {' | '.join(par_parts)}"
            + _format_unpaid_cycles_block(
                unpaid_cycles.get(str(d.get("Talaba_ID", "")).strip(), []), lang
            )
        )

    if not card_entries:
        return {"empty": True}
    return {
        "compact": build_debtor_card_pages(card_entries, lang),
        "detailed": _build_detailed_pages(card_entries, lang),
        "groups": group_debtor_entries(card_entries),
    }


async def count_debtors(user_id: int) -> int:
    """Live number of students whose TOTAL debt > 0 (the «Qarzdorlar (N)» badge)."""
    authorized, debtors, group_fees = await _fetch_authorized_debtors_and_fees(user_id)
    if not authorized or not debtors:
        return 0
    children = await compute_children_debts(
        get_sheets_manager(), debtors, group_fees, _get_default_monthly_fee(),
        legacy_map={
            str(d.get("Talaba_ID", "")).strip(): list(d.get("_legacy_rows") or []) for d in debtors
        },
    )
    return sum(1 for child in children if int(child.get("total_sum") or 0) > 0)


def _view_pages(views: dict[str, Any], mode: str, group_key: str, lang: str) -> list[str]:
    """Pages of «Hammasi» or of one group; [] when that group has no debtors now."""
    if not group_key:
        return views[mode]
    entries = next((g["entries"] for g in views["groups"] if g["key"] == group_key), [])
    if not entries:
        return []
    return build_debtor_card_pages(entries, lang) if mode == "compact" else _build_detailed_pages(entries, lang)


def _debtors_view_kb(
    mode: str,
    page: int,
    pages: int,
    lang: str,
    groups: Optional[list[dict[str, Any]]] = None,
    group_key: str = "",
    is_admin: bool = False,
) -> InlineKeyboardMarkup:
    """
    «Hammasi»: 📋 + one filter button per group with debtors on top. One group:
    its debtors (tap = student card with every action) + ⬅️ Barcha guruhlar.
    """
    suffix = f":{group_key}" if group_key else ""

    def _button(text: str, data: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=data)

    rows: list[list[InlineKeyboardButton]] = []
    if group_key:
        chosen = next((g for g in groups or [] if g["key"] == group_key), None)
        if is_admin and chosen:
            rows += pair_buttons(
                [_button(f"👤 {e['name']}", f"qs:stu:{e['sid']}") for e in chosen["entries"][:40]]
            )
    else:
        if is_admin:  # first row = right under the list
            rows.append([_button(_lt("btn_debtors_pdf", lang), "debt_pdf:all")])
        rows.append([_button(f"✅ {_lt('btn_debtors_all', lang)}", "debt_view:compact:0")])
        rows += pair_buttons(
            [
                _button(f"📚 {g['name'] or '—'} ({g['count']})", f"debt_view:{mode}:0:{g['key']}")
                for g in (groups or [])[:60]
            ]
        )
    rows.append(
        [
            _button(("✅ " if mode == m else "") + _lt(f"btn_debtors_{m}", lang), f"debt_view:{m}:0{suffix}")
            for m in ("compact", "detailed")
        ]
    )
    if pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(_button("◀️", f"debt_view:{mode}:{page - 1}{suffix}"))
        nav.append(_button(f"{page + 1}/{pages}", "debt_view:noop"))
        if page < pages - 1:
            nav.append(_button("▶️", f"debt_view:{mode}:{page + 1}{suffix}"))
        rows.append(nav)
    rows.append([_button(_lt("btn_remind_debtors", lang), f"debt_remind_all{suffix}")])
    if group_key:
        back = [_button(_lt("btn_debtors_back", lang), "debt_view:compact:0")]
        if is_admin:
            back.insert(0, _button(_lt("btn_debtors_pdf_group", lang), f"debt_pdf:{group_key}"))
        rows.append(back)
    elif is_admin:
        rows.append([_button(t("btn_back", lang), "hub:pay")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _get_debtor_views(
    user_id: int, lang: str, refresh: bool = False
) -> Optional[dict[str, Any]]:
    now_ts = datetime.now().timestamp()
    cached = _debtor_view_cache.get(user_id)
    if (
        not refresh
        and cached is not None
        and now_ts - cached[0] < _DEBTOR_VIEW_TTL_SECONDS
        and cached[1].get("lang") == lang
    ):
        return cached[1]
    views = await _build_debtor_views(user_id, lang)
    if views is not None:
        views["lang"] = lang
        _debtor_view_cache[user_id] = (now_ts, views)
    return views


@router.message(F.text.in_(DEBTORS_MENU_TEXTS))
async def cmd_debtors_list(message: Message) -> None:
    """⚠️ Qarzdorlar: compact view by default, with 🔼 Qisqacha / 📄 Batafsil toggle."""
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    views = await _get_debtor_views(user_id, lang, refresh=True)
    if views is None:
        return
    if views.get("empty"):
        await message.answer(t("debtors_empty", lang))
        return
    pages = views["compact"]
    await message.answer(
        pages[0],
        reply_markup=_debtors_view_kb(
            "compact", 0, len(pages), lang, views["groups"], is_admin=await _is_admin(user_id)
        ),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


@router.callback_query(F.data.startswith("debt_pdf:"))
async def cb_debtors_pdf(callback: CallbackQuery) -> None:
    """📄 PDF yuklab olish / 📄 Shu guruh PDF."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    if not await _is_admin(user_id):
        await callback.answer(debtors_report.tx("forbidden", await get_user_lang(user_id)), show_alert=True)
        return
    await callback.answer()
    key = (callback.data or "").split(":", 1)[1]
    await debtors_report.send_pdf(callback.message, user_id, "" if key == "all" else key)


@router.callback_query(F.data.startswith("debt_view:"))
async def cb_debtors_view_toggle(callback: CallbackQuery) -> None:
    """🔼 Qisqacha / 📄 Batafsil / page switch — updates the SAME message (edit_text)."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    parts = (callback.data or "").split(":")
    if len(parts) not in {3, 4} or parts[1] not in {"compact", "detailed"}:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    mode = parts[1]
    try:
        page = max(0, int(parts[2]))
    except ValueError:
        page = 0
    views = await _get_debtor_views(user_id, lang)
    if views is None:
        await callback.answer()
        return
    if views.get("empty"):
        await callback.message.edit_text(t("debtors_empty", lang))
        await callback.answer()
        return
    group_key = parts[3] if len(parts) == 4 else ""
    pages = _view_pages(views, mode, group_key, lang)
    if not pages:
        # Everyone in that group has paid meanwhile: back to all groups.
        group_key, pages = "", views[mode]
    page = min(page, len(pages) - 1)
    try:
        await callback.message.edit_text(
            pages[page],
            reply_markup=_debtors_view_kb(
                mode, page, len(pages), lang, views["groups"], group_key, await _is_admin(user_id)
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as exc:
        if "message is not modified" not in str(exc):
            logger.warning("Debtors view edit failed: %s", exc)
    await callback.answer()


def _debt_amount_lines(items: list[dict[str, Any]], lang: str) -> str:
    """'Umumiy oylik to‘lov' / 'To‘langan summa' / 'Qolgan qarz' lines of a debt reminder."""
    remaining = sum(int(it.get("total") or 0) for it in items)
    paid = sum(int(it.get("paid") or 0) for it in items)
    gross = sum(int(it.get("gross") or 0) for it in items) or remaining + paid
    return "\n".join(
        [
            debt_text("gross_line", lang, amount=_format_uzs(max(gross, remaining + paid))),
            debt_text("paid_line", lang, amount=_format_uzs(paid)),
            debt_text("remaining_line", lang, amount=_format_uzs(remaining)),
        ]
    )


def _format_parent_debt_reminder_text(
    grouped_by_group: dict[str, list[dict[str, Any]]],
    target_lang: str,
    card_number: str,
    card_owner: str,
) -> str:
    if len(grouped_by_group) == 1:
        items = next(iter(grouped_by_group.values()))
        group_name = items[0]["group_name"]
        fee = items[0]["fee"]
        if len(items) == 1:
            it = items[0]
            return (
                t(
                    "reminder_weekly_debt_parent",
                    target_lang,
                    student_name=html.escape(it["student_name"]),
                    group=html.escape(group_name),
                    debts=html.escape(it["debts_raw"]),
                    card_number=html.escape(card_number),
                    card_owner=html.escape(card_owner),
                )
                + "\n\n"
                + _debt_amount_lines([it], target_lang)
                + "\n\n"
                + debt_closing(target_lang)
            )

        child_lines = "\n".join(
            f"{idx}. <b>{html.escape(it['student_name'])}</b> — "
            f"<i>{html.escape(it['debts_raw'])}</i> "
            f"({it['months']} {'ой' if target_lang == 'cyrl' else 'oy'} = "
            f"<b>{_format_uzs(it['total'])} {_money_currency(target_lang)}</b>)"
            for idx, it in enumerate(items, start=1)
        )
        return _lt(
            "reminder_parent_same_group",
            target_lang,
            group=html.escape(group_name),
            fee=_format_uzs(fee),
            child_count=len(items),
            children_lines=child_lines,
            amount_lines=_debt_amount_lines(items, target_lang),
            card_number=html.escape(card_number),
            card_owner=html.escape(card_owner),
        )

    group_blocks: list[str] = []
    all_items: list[dict[str, Any]] = []
    for items in grouped_by_group.values():
        all_items.extend(items)
        group_name = items[0]["group_name"]
        fee = items[0]["fee"]
        group_sum = sum(it["total"] for it in items)
        child_lines = "\n".join(
            f"   • <b>{html.escape(it['student_name'])}</b> — "
            f"<i>{html.escape(it['debts_raw'])}</i> "
            f"({it['months']} {'ой' if target_lang == 'cyrl' else 'oy'} = "
            f"<b>{_format_uzs(it['total'])} {_money_currency(target_lang)}</b>)"
            for it in items
        )
        if target_lang == "cyrl":
            block = (
                f"📚 <b>{html.escape(group_name)}</b> "
                f"(Ойлик тўлов: <b>{_format_uzs(fee)} сўм</b>)\n"
                f"{child_lines}\n"
                f"   💰 Гуруҳ жами: <b>{_format_uzs(group_sum)} сўм</b>"
            )
        else:
            block = (
                f"📚 <b>{html.escape(group_name)}</b> "
                f"(Oylik to‘lov: <b>{_format_uzs(fee)} so'm</b>)\n"
                f"{child_lines}\n"
                f"   💰 Guruh jami: <b>{_format_uzs(group_sum)} so'm</b>"
            )
        group_blocks.append(block)

    return _lt(
        "reminder_parent_multi_group",
        target_lang,
        groups_blocks="\n\n".join(group_blocks),
        amount_lines=_debt_amount_lines(all_items, target_lang),
        card_number=html.escape(card_number),
        card_owner=html.escape(card_owner),
    )


@router.callback_query(F.data.startswith("debt_remind_all"))
@delivery.reports_to_actor
async def cb_remind_all_debtors(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)

    authorized, debtors, group_fees = await _fetch_authorized_debtors_and_fees(
        user_id
    )
    if not authorized:
        await callback.answer(t("link_group_no_permission", lang), show_alert=True)
        return
    # "debt_remind_all:<group>" of a single-group list reminds that group only.
    group_key = str(callback.data or "").partition(":")[2]
    if group_key:
        debtors = [d for d in debtors if debtor_group_key(d.get("Guruh")) == group_key]
    if not debtors:
        await callback.answer(t("debtors_empty", lang), show_alert=True)
        return

    sheets = get_sheets_manager()
    all_students = await sheets.a_get_all_students()
    default_fee = _get_default_monthly_fee()
    card_number, card_owner = _get_payment_card_info()
    # Teacher-initiated reminders are signed by the teacher; admin ones officially.
    actor_teacher_name = (
        "" if await _is_admin(user_id) else await _resolve_actor_teacher_name(user_id, None)
    )

    # Map normalized parent phone -> known parent chat IDs across all students
    phone_to_parent_cids: dict[str, set[int]] = {}
    for row in all_students:
        for chat_col, tel_col in (
            ("Otasi_Chat_ID", "Otasi_Tel"),
            ("Onasi_Chat_ID", "Onasi_Tel"),
            ("OtaOna_Chat_ID", "OtaOna_Tel"),
        ):
            c_id = _parse_chat_id(row.get(chat_col))
            p_key = _normalize_phone_key(row.get(tel_col))
            if c_id is not None and p_key:
                phone_to_parent_cids.setdefault(p_key, set()).add(c_id)

    parent_buckets: dict[int, dict[str, list[dict[str, Any]]]] = {}
    parent_meta: dict[int, dict[str, Any]] = {}
    parent_cids_by_student: dict[str, set[int]] = {}
    student_entries: dict[int, list[dict[str, Any]]] = {}

    legacy_map_local = {
        str(d.get("Talaba_ID", "")).strip(): list(d.get("_legacy_rows") or [])
        for d in debtors
    }
    try:
        child_debts = await compute_children_debts(
            sheets, debtors, group_fees, default_fee, legacy_map=legacy_map_local
        )
    except Exception:
        logger.exception("Failed computing combined debts for reminders")
        child_debts = []
    child_by_sid = {c["student_id"]: c for c in child_debts}

    for d in debtors:
        stu_id = str(d.get("Talaba_ID", "")).strip()
        stu_name = d.get("F.I.O.", "").strip() or stu_id
        group_name = d.get("Guruh", "").strip()
        debts_raw = d.get("Qarzdor_Oylar", "").strip()
        child_debt = child_by_sid.get(stu_id)
        months = (
            child_debt["total_months"] if child_debt else _count_debt_months(debts_raw)
        )
        fee = group_fees.get(group_name.lower(), default_fee)
        total = child_debt["total_sum"] if child_debt else months * fee
        # Same rule as every Qarzdorlar list: remind only when TOTAL debt > 0.
        if months <= 0 or int(total or 0) <= 0:
            continue

        stats = await _resolve_debtor_stats(sheets, d, group_name)
        cycle_title = str(stats.get("cycle_title") or "").strip()
        debts_display = (
            f"{debts_raw} ({cycle_title})"
            if debts_raw.isdigit() and cycle_title
            else debts_raw
        )

        paid_sum = int(child_debt.get("paid_sum") or 0) if child_debt else 0
        item = {
            "student_id": stu_id,
            "student_name": stu_name,
            "group_name": group_name,
            "debts_raw": debts_display,
            "months": months,
            "fee": fee,
            "total": total,
            "paid": paid_sum,
            "gross": total + paid_sum,
            "stu_tel": d.get("Talaba_Tel", "").strip(),
            "stu_tg": d.get("Talaba_TG", "").strip(),
            "total_held_lessons": stats["total_held_lessons"],
            "attended_lessons": stats["attended_lessons"],
            "missed_lessons": stats["missed_lessons"],
        }

        stu_cid = _parse_chat_id(d.get("Talaba_Chat_ID"))

        seen_parents_for_student: set[int] = set()
        seen_item_keys_for_parent: set[tuple[int, str, str]] = set()
        for col, role_latn, role_cyrl, tel_col, name_col in (
            ("Otasi_Chat_ID", "Otasi", "Отаси", "Otasi_Tel", "Otasi_FIO"),
            ("Onasi_Chat_ID", "Onasi", "Онаси", "Onasi_Tel", "Onasi_FIO"),
            ("OtaOna_Chat_ID", "Ota-ona", "Ота-она", "OtaOna_Tel", "Otasi_FIO"),
        ):
            candidate_cids: list[int] = []
            direct_cid = _parse_chat_id(d.get(col))
            if direct_cid is not None:
                candidate_cids.append(direct_cid)
            else:
                p_key = _normalize_phone_key(d.get(tel_col))
                if p_key and p_key in phone_to_parent_cids:
                    candidate_cids.extend(sorted(phone_to_parent_cids[p_key]))

            for p_cid in candidate_cids:
                if p_cid in seen_parents_for_student:
                    continue
                seen_parents_for_student.add(p_cid)
                parent_cids_by_student.setdefault(stu_id, set()).add(p_cid)

                dedup_item_key = (p_cid, stu_id, group_name.lower())
                if dedup_item_key in seen_item_keys_for_parent:
                    continue
                seen_item_keys_for_parent.add(dedup_item_key)

                grp_map = parent_buckets.setdefault(p_cid, {})
                grp_map.setdefault(group_name.lower(), []).append(item)

                meta = parent_meta.setdefault(
                    p_cid,
                    {
                        "chat_id": p_cid,
                        "role_latn": role_latn,
                        "role_cyrl": role_cyrl,
                        "name": str(d.get(name_col, "")).strip(),
                        "phone": str(d.get(tel_col, "")).strip(),
                        "children": [],
                    },
                )
                if not meta["phone"]:
                    meta["phone"] = str(d.get(tel_col, "")).strip()
                if not meta["name"]:
                    meta["name"] = str(d.get(name_col, "")).strip()
                meta["children"].append(f"{stu_name} ({group_name})")

        if stu_cid is not None and stu_cid not in parent_cids_by_student.get(stu_id, set()):
            student_entries.setdefault(stu_cid, []).append(item)

        # 🔗 Linked family bot users: separate, clearly titled debt reminder.
        try:
            from app.announcements import family_debt_details

            if await family_links.links_for_student(stu_id):
                await family_links.notify_family_links(
                    callback.bot,
                    stu_id,
                    "reminder",
                    student_name=stu_name,
                    group=group_name,
                    amount=int(total),
                    details=family_debt_details(child_by_sid.get(stu_id) or {}),
                    exclude=[stu_cid, user_id, *parent_cids_by_student.get(stu_id, set())],
                )
        except Exception:
            logger.exception("Family debt reminder failed for %s", stu_id)

    notified_students_lines: list[str] = []
    notified_parents_lines: list[str] = []
    stu_sent = 0
    par_sent = 0

    # 1. Send private reminders to Students (skipping any chat_id already handled as parent for same student)
    for stu_cid, s_items in student_entries.items():
        if stu_cid in parent_buckets:
            s_items = [
                it
                for it in s_items
                if stu_cid not in parent_cids_by_student.get(it["student_id"], set())
            ]
            if not s_items:
                continue

        s_lang = await get_user_lang(stu_cid)
        s_prefix = (
            dual_role_header("student", s_lang)
            if await has_dual_student_parent_role(stu_cid)
            else ""
        )
        s_children = [
            child_by_sid[it["student_id"]]
            for it in s_items
            if it["student_id"] in child_by_sid
        ]
        if s_children:
            s_short, s_detailed = build_debt_notice(
                s_children,
                s_lang,
                audience="student",
                card_number=card_number,
                card_owner=card_owner,
                recipient_name=s_items[0]["student_name"],
                prefix=s_prefix,
                teacher_name=actor_teacher_name,
            )
        else:
            grouped_stu: dict[str, list[dict[str, Any]]] = {}
            for it in s_items:
                grouped_stu.setdefault(it["group_name"].lower(), []).append(it)
            s_short = s_detailed = f"{s_prefix}" + _format_parent_debt_reminder_text(
                grouped_stu, s_lang, card_number, card_owner
            )

        try:
            delivered = await send_expandable_notice(
                callback.bot, stu_cid, s_short, s_detailed, s_lang
            )
            if not delivered:
                raise RuntimeError("Telegram delivery failed")
            stu_sent += 1
            first = s_items[0]
            tel_link = _format_tel_link(first["stu_tel"])
            tg_link = _format_tg_link(
                first["stu_tg"],
                stu_cid,
                fallback_label="Telegram",
            )
            for x in s_items:
                stats_str = _format_lesson_attendance_stats(
                    x["total_held_lessons"],
                    x["attended_lessons"],
                    x["missed_lessons"],
                    lang,
                )
                notified_students_lines.append(
                    f"• <b>{html.escape(x['student_name'])}</b> ({html.escape(x['group_name'])}) — "
                    f"<i>{html.escape(x['debts_raw'])}</i> | "
                    f"<b>{_format_uzs(x['total'])} {_money_currency(lang)}</b>\n"
                    f"  {stats_str}\n"
                    f"  📞 {tel_link} | 💬 {tg_link}"
                )
        except Exception:
            logger.exception(
                "Failed to send debt reminder to student chat_id=%s", stu_cid
            )

    # 2. Send strictly ONE combined private reminder per parent_chat_id
    for p_cid, grouped_by_group in parent_buckets.items():
        p_lang = await get_user_lang(p_cid)
        p_children = [
            child_by_sid[it["student_id"]]
            for grp_items in grouped_by_group.values()
            for it in grp_items
            if it["student_id"] in child_by_sid
        ]
        p_prefix = (
            dual_role_header(
                "parent",
                p_lang,
                [
                    str(it.get("student_name") or "")
                    for grp_items in grouped_by_group.values()
                    for it in grp_items
                ],
            )
            if await has_dual_student_parent_role(p_cid)
            else ""
        )
        if p_children:
            p_short, p_detailed = build_debt_notice(
                p_children,
                p_lang,
                audience="parent",
                card_number=card_number,
                card_owner=card_owner,
                prefix=p_prefix,
                teacher_name=actor_teacher_name,
            )
        else:
            msg_text = _format_parent_debt_reminder_text(
                grouped_by_group, p_lang, card_number, card_owner
            )
            p_short = p_detailed = _safe_truncate_html_lines(
                f"{p_prefix}{msg_text}", limit=4085
            )

        try:
            delivered = await send_expandable_notice(
                callback.bot, p_cid, p_short, p_detailed, p_lang
            )
            if not delivered:
                raise RuntimeError("Telegram delivery failed")
            par_sent += 1
            meta = parent_meta[p_cid]
            p_name = meta.get("name", "")
            if not p_name:
                db_p = await get_user(p_cid)
                if db_p and db_p.get("full_name"):
                    p_name = str(db_p["full_name"]).strip()
            role_lbl = meta["role_cyrl"] if p_lang == "cyrl" else meta["role_latn"]
            if not p_name:
                p_name = meta["role_cyrl"] if lang == "cyrl" else meta["role_latn"]
            else:
                p_name = f"{p_name} ({role_lbl})"

            grand_p = sum(
                it["total"]
                for grp_items in grouped_by_group.values()
                for it in grp_items
            )
            tel_link = _format_tel_link(meta.get("phone", ""))
            tg_link = _format_tg_link("", p_cid, fallback_label="Telegram")
            child_detail_lines: list[str] = []
            for grp_items in grouped_by_group.values():
                for it in grp_items:
                    stats_str = _format_lesson_attendance_stats(
                        it["total_held_lessons"],
                        it["attended_lessons"],
                        it["missed_lessons"],
                        lang,
                    )
                    child_detail_lines.append(
                        f"  ↳ <b>{html.escape(it['student_name'])}</b> ({html.escape(it['group_name'])}) — "
                        f"<i>{html.escape(it['debts_raw'])}</i> | "
                        f"<b>{_format_uzs(it['total'])} {_money_currency(lang)}</b>\n"
                        f"     {stats_str}"
                    )
            notified_parents_lines.append(
                f"• <b>{html.escape(p_name)}</b> "
                f"(<b>{_format_uzs(grand_p)} {_money_currency(lang)}</b>)\n"
                + "\n".join(child_detail_lines)
                + f"\n  📞 {tel_link} | 💬 {tg_link}"
            )
        except Exception:
            logger.exception(
                "Failed to send debt reminder to parent chat_id=%s", p_cid
            )

    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    short_text = _lt(
        "reminder_sent_report_short",
        lang,
        stu_sent=stu_sent,
        par_sent=par_sent,
        total_sent=stu_sent + par_sent,
    )
    detailed_text = _lt(
        "reminder_sent_report_detailed",
        lang,
        stu_sent=stu_sent,
        par_sent=par_sent,
        student_lines="\n".join(notified_students_lines) if notified_students_lines else "—",
        parent_lines="\n".join(notified_parents_lines) if notified_parents_lines else "—",
    )

    notif_id = f"debt_{uuid.uuid4().hex[:12]}"
    await save_notification_details(notif_id, short_text, detailed_text)

    await callback.message.answer(
        short_text,
        reply_markup=_debt_report_toggle_kb(notif_id, is_detailed=False, lang=lang),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("debt_rep_toggle:"))
async def cb_debt_report_toggle(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message or not callback.data:
        await callback.answer()
        return
    parts = callback.data.split(":", 2)
    if len(parts) != 3:
        await callback.answer()
        return

    notif_id = parts[1]
    is_detailed = bool(int(parts[2])) if parts[2].isdigit() else False
    lang = await get_user_lang(callback.from_user.id)

    record = await get_notification_details(notif_id)
    if not record:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    raw_text = record["detailed_text"] if is_detailed else record["short_text"]
    text = _safe_truncate_html_lines(raw_text, limit=3950)
    await callback.message.edit_text(
        text,
        reply_markup=_debt_report_toggle_kb(notif_id, is_detailed=is_detailed, lang=lang),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    await callback.answer()