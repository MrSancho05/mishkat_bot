import asyncio
import html
import logging
import re
import secrets
from typing import Any, Optional

import aiosqlite
from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.handlers.undo import with_undo
from app.services import undo
from app.db_conn import connect as db_connect
from app.services import group_start, hub_nav, join_requests, money_input, teacher_contacts
from app.services.money_input import format_amount as _money_format_amount
from app import database
from app.scheduler import schedule_group_initial_notice
from app.config import ADMIN_IDS, DB_PATH, STUDENT_SHEET_NAME, SUPPORT_PHONE
from app.utils import (
    format_clickable_person,
    format_clickable_phone,
    format_clickable_telegram,
    make_group_join_slug,
)
from app.database import (
    AUDIT_STUDENT_DELETED,
    AUDIT_STUDENT_RESTORED,
    AUDIT_STUDENT_TO_RESERVE,
    add_legacy_debts_split,
    plan_debt_split,
    compute_student_debt_summary,
    sync_student_debt_everywhere,
    create_parent_batch_invite,
    delete_legacy_debt,
    get_legacy_debt,
    get_legacy_debts,
    get_user,
    get_user_lang,
    log_audit_event,
    set_legacy_debt_paid,
)
from app.keyboards import (
    balance_inline_markup,
    confirm_delete_student_kb,
    enroll_choice_kb,
    get_main_menu_kb,
    groups_inline_kb,
    parent_batch_more_kb,
    parent_batch_type_kb,
    step_nav_inline_kb,
    student_actions_kb,
    student_links_menu_kb,
    student_payments_menu_kb,
    student_add_method_kb,
    student_edit_fields_kb,
    student_root_menu_kb,
    student_transfer_keep_kb,
    students_list_kb,
)
from app.debt_view import format_total_debt_from_summary, format_uzs, get_group_monthly_fee
from app.services.debt_queue import legacy_fifo_head
from app.services.legacy_dates import analysis_block as legacy_analysis_block
from app.services.period_span import span_from_row, spanned_months_label, to_date
from app.locales import button_texts, format_full_weekdays, t
from app.sheets import (
    COLOR_HEADER_GRAY,
    RESERVE_GROUP_NAME,
    STUDENT_HEADERS,
    _cell_bg_request,
    _col_letter,
    get_sheets_manager,
)
from app.states import LegacyDebtStates, StudentAddStates, StudentManageStates

logger = logging.getLogger(__name__)

router = Router(name="students")

PLACEHOLDER_TEXT = "Ma'lumot kiritilmagan"
NO_PHONE_VALUES = {"", "yo'q", "yoq", "йўқ", PLACEHOLDER_TEXT.lower()}

EXTENDED_STUDENT_COLUMNS = [
    "Otasi_FIO",
    "Otasi_Tel",
    "Otasi_Chat_ID",
    "Onasi_FIO",
    "Onasi_Tel",
    "Onasi_Chat_ID",
]

RESERVE_MENU_TEXTS = button_texts("btn_archive_group")


class _FallbackAttachDeviceStates(StatesGroup):
    entering_phone = State()


ATTACH_DEVICE_PHONE_STATE = getattr(
    StudentManageStates,
    "attaching_device_phone",
    _FallbackAttachDeviceStates.entering_phone,
)

_LOCAL_STU_TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "root_title": "👥 <b>Talabalar bo‘limi</b>\nKerakli amalni tanlang:",
        "no_groups": "ℹ️ Sizga biriktirilgan guruhlar topilmadi.",
        "no_permission": "❌ Sizda ushbu amalni bajarish huquqi yo‘q.",
        "select_group_add": "➕ Yangi talaba qo‘shiladigan guruhni tanlang:",
        "select_group_manage": "👤 Talabalarni ko‘rish uchun guruhni tanlang:",
        "invite_links_info": (
            "🔗 <b>Taklif havolalari ({group})</b>\n\n"
            "🎓 <b>Talaba o‘zi qo‘shilishi uchun havola:</b>\n"
            "<code>https://t.me/{bot_username}?start=join_{group_slug}</code>\n\n"
            "👨‍👩‍👧 <b>Ota-ona qo‘shilishi uchun:</b>\n"
            "Talaba so‘rovi tasdiqlangach avtomatik shaxsiy <code>?start=par_ID</code> havolasi yaratiladi. "
            "Telefoni yo‘q kichik yoshdagi talabalar uchun pastdagi «👨‍👩‍👧 Ota-ona orqali taklif havola» "
            "tugmasini bosing — ota-ona bir nechta farzandini birdan qo‘sha oladi."
        ),
        "teacher_invite_only_info": (
            "🔗 <b>{group} — taklif havolalari</b>\n\n"
            "Qaysi havola kerak? Tugmani bosing:\n"
            "🎓 <b>Talaba uchun</b> — o‘z telefoni / Telegrami bor talaba.\n"
            "👨‍👩‍👧 <b>Ota-ona orqali</b> — telefoni yo‘q kichik yoshdagi talaba: ota-ona bir yoki bir nechta "
            "farzandini qo‘shadi va barcha xabarlar ota-onaga keladi."
        ),
        "invite_student_link": (
            "🎓 <b>{group} — Talaba uchun taklif havola</b>\n\n"
            "Talaba havola orqali kirib, F.I.O. va telefon raqamini yuboradi, so‘ng siz tasdiqlaysiz:\n\n"
            "<code>{link}</code>"
        ),
        "invite_parent_link": (
            "👨‍👩‍👧 <b>{group} — Ota-ona orqali taklif havola</b>\n\n"
            "Ota-ona havola orqali kirib, o‘zini va bir yoki bir nechta farzandini yozadi, telefonini yuboradi. "
            "Siz tasdiqlagach, yo‘qlama, mavzu, uyga vazifa va to‘lov xabarlari ota-onaning Telegramiga keladi:\n\n"
            "<code>{link}</code>"
        ),
        "btn_invite_student": "🎓 Talaba uchun taklif havola",
        "btn_invite_parent": "👨‍👩‍👧 Ota-ona orqali taklif havola",
        "links_card": (
            "🔗 <b>{full_name}</b> (<code>{student_id}</code>) uchun taklif havolalari:\n\n"
            "🎓 Talaba uchun:\n<code>https://t.me/{bot_username}?start=stu_{student_id}</code>\n\n"
            "👨‍👩‍👧 Ota-ona uchun:\n<code>https://t.me/{bot_username}?start=par_{student_id}</code>"
        ),
        "links_card_parent_only": (
            "🔗 <b>{full_name}</b> (<code>{student_id}</code>) uchun taklif havolasi:\n\n"
            "👨‍👩‍👧 Ota-ona uchun:\n<code>https://t.me/{bot_username}?start=par_{student_id}</code>"
        ),
        "no_students_in_group": "ℹ️ <b>{group}</b> guruhida talabalar topilmadi.",
        "select_student": "👤 Talabani tanlang (<b>{group}</b>):",
        "student_card": (
            "👤 <b>Talaba kartasi</b>\n\n"
            "🆔 ID: <code>{student_id}</code>\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📊 Status: <b>{status}</b>\n"
            "📞 Talaba tel: {stu_phone}\n"
            "✈️ Talaba TG: {stu_tg}\n"
            "🧔‍♂️ Otasi: {father_info}\n"
            "🧕 Onasi: {mother_info}\n"
            "⚠️ Qarzdorlik: <b>{debts}</b>"
        ),
        "choose_edit_field": "✏️ Qaysi ma'lumotni o‘zgartirmoqchisiz?",
        "enter_new_value": "📝 <b>{field}</b> uchun yangi qiymatni kiriting:",
        "select_new_group": "📚 Yangi guruhni tanlang:",
        "updated_ok": "✅ Ma'lumot yangilandi!",
        "moved_to_reserve": (
            "🗄 Talaba «Zahira guruhi»ga o‘tkazildi. Barcha ma'lumotlari saqlab qolindi."
        ),
        "moved_to_reserve_detail": (
            "🗄 <b>{full_name}</b> «Zahira guruhi»ga o‘tkazildi.\n"
            "📚 Sobiq guruh: <b>{old_group}</b> (jadvaldan olib tashlandi)\n"
            "📨 Xabar yuborildi: talaba — <b>{stu_sent}</b>, ota-ona — <b>{par_sent}</b>"
        ),
        "reserve_notify_student": (
            "⏸ Hurmatli <b>{talaba_ismi}</b>,\n\n"
            "Siz <b>{guruh_nomi}</b> guruhidagi darslarga qatnashmay qo'yganingiz sababli "
            "vaqtincha o'quv markazimizning «Zaxira ro'yxati»ga o'tkazildingiz.\n\n"
            "📌 Barcha ma'lumotlaringiz tizimda saqlanib qolindi — o'qishni davom ettirishni "
            "istasangiz, xohlagan vaqtingizda mashg'ulotlarga qayta qo'shilishingiz mumkin.\n"
            "📞 Darslarga qaytish yoki savollaringiz bo'yicha ma'muriyatimizga murojaat qiling: "
            "{aloqa_raqami}\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "reserve_notify_parent": (
            "⏸ Assalomu alaykum, hurmatli <b>{ota_ona_ismi}</b>!\n\n"
            "Farzandingiz <b>{talaba_ismi}</b> <b>{guruh_nomi}</b> guruhidagi darslarga "
            "qatnashmay qo'ygani sababli vaqtincha o'quv markazimizning «Zaxira ro'yxati»ga "
            "o'tkazildi.\n\n"
            "📌 Farzandingizning barcha ma'lumotlari tizimda saqlanib qolindi — o'qishni davom "
            "ettirish istagi bo'lsa, istalgan vaqtda guruhga qayta tiklanishi mumkin.\n"
            "📞 Qo'shimcha ma'lumot olish yoki darslarga qaytish uchun ma'muriyatimiz bilan "
            "bog'laning: {aloqa_raqami}\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "btn_legacy_add": "➕ Qarz qo‘shish",
        "btn_legacy_list": "📜 Avvalgi qarzlar",
        "legacy_card_line": "📜 Avvalgi qarzlar: <b>{months} oy — {amount} so'm</b>",
        "legacy_enter_label": (
            "➕ <b>{full_name}</b> uchun <b>avvalgi (tizimdan oldingi) qarz</b> qo‘shish\n\n"
            "1️⃣ Qarzdor bo‘lgan o‘quv oyi / sikl nomini kiriting "
            "(masalan: <code>Sentabr 2026</code> yoki <code>Sentabr–Oktabr 2026</code>):"
        ),
        "legacy_enter_dates": (
            "2️⃣ Ushbu sikldagi dars sanalarini kiriting (vergul bilan), masalan:\n"
            "<code>02.09.2026, 04.09.2026, 06.09.2026</code>\n\n"
            "yoki davr ko‘rinishida: <code>01.09.2026 – 30.09.2026</code>.\n"
            "Sanalar noma'lum bo‘lsa, «⏭ O‘tkazib yuborish» tugmasini bosing."
        ),
        "legacy_enter_months": (
            "3️⃣ Necha oylik qarz? (masalan: <code>3</code>)\n"
            "yoki umumiy summani kiriting (masalan: <code>1275000</code>) — "
            "u guruhning oylik to‘lovi bo‘yicha alohida oylarga bo‘linadi."
        ),
        "legacy_enter_amount": (
            "4️⃣ Umumiy qarz summasini kiriting (so'mda).\n"
            "Guruhning oylik to‘lovi bo‘yicha taklif: <b>{suggested} so'm</b> — "
            "uni qabul qilish uchun «✅ {suggested}» tugmasini bosing."
        ),
        "legacy_invalid_number": "❌ Iltimos, faqat musbat raqam kiriting.",
        "legacy_confirm": (
            "📋 <b>Avvalgi qarzni tasdiqlang:</b>\n\n"
            "👤 Talaba: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 Sikl: <b>{label}</b>\n"
            "📅 Dars sanalari: <i>{dates}</i>\n"
            "🔢 Oylar soni: <b>{months}</b>\n"
            "💰 Summa: <b>{amount} so'm</b>"
        ),
        "legacy_saved": "✅ Avvalgi qarz saqlandi! Endi u barcha qarzdorlik xabarlarida hisobga olinadi.",
        "legacy_list_header": "📜 <b>{full_name}</b> — avvalgi (tizimdan oldingi) qarzlar:",
        "legacy_list_empty": "ℹ️ <b>{full_name}</b> uchun avvalgi qarzlar kiritilmagan.",
        "legacy_list_item": "{idx}. <b>{idx}-eski oy qarzi</b> — <b>{amount} so'm</b> {status}",
        "legacy_list_source": "   🏷 {label}",
        "legacy_list_dates": "   📅 {dates}",
        "legacy_list_partial": "   💳 To‘langan: {paid} so'm (dastlab {original} so'm)",
        "legacy_list_rest": "🧮 Qolgan: <b>{months} oy — {amount} so'm</b>",
        "legacy_fifo_lock": "🔒 Avval #{idx} to‘lansin",
        "btn_legacy_locked": "🔒 #{idx}",
        "legacy_split_title": "🧾 Alohida oylar (guruh oylik to‘lovi: <b>{fee} so'm</b>):",
        "legacy_split_line": "   {n}-eski oy qarzi — <b>{amount} so'm</b>",
        "btn_legacy_add_after": "➕ Eski qarz qo‘shish",
        "legacy_status_paid": "✅ to‘langan",
        "legacy_status_unpaid": "❗️ to‘lanmagan",
        "btn_legacy_mark_paid": "✅ #{idx} to‘landi",
        "btn_legacy_mark_unpaid": "↩️ #{idx} qaytarish",
        "btn_legacy_delete": "🗑 #{idx}",
        "btn_legacy_back_card": "⬅️ Talaba kartasiga",
        "btn_legacy_dates": "📅 Sanalarni tahlil / kiritish",
        "btn_legacy_back_list": "⬅️ Avvalgi qarzlarga",
        "legacy_dates_pick": "👇 Qaysi eski oyning sanalarini kiritasiz? (#1, #2 …)",
        "legacy_dates_enter": (
            "📅 <b>#{idx}-eski oy</b> ({amount} so'm) uchun sanani kiriting.\n\n"
            "• Faqat boshlanish sanasi: <code>15.10.2026</code> yoki <code>15-oktabr</code> — "
            "tugash sanasi va oy(lar) guruh dars jadvali bo‘yicha avtomatik hisoblanadi.\n"
            "• Aniq oraliq: <code>15.10.2026 - 12.11.2026</code>"
        ),
        "legacy_dates_invalid": "❌ Sana tushunarsiz. Masalan: <code>15.10.2026</code> yoki <code>15.10.2026 - 12.11.2026</code>",
        "legacy_dates_preview": "🗓 #{idx}-eski oy: <b>{range}</b> · <b>{label}</b>",
        "legacy_dates_cascade_q": "Keyingi eski oylar (#{next_idx}–#{last_idx}) sanalari ham ketma-ket avtomatik hisoblansinmi?",
        "btn_legacy_cascade_yes": "✅ Ha, keyingilarga ham",
        "btn_legacy_cascade_no": "1️⃣ Faqat shu oy",
        "legacy_dates_saved": "✅ Sanalar saqlandi ({count} ta oy).",
        "legacy_paid_ok": "✅ Avvalgi qarz to‘langan deb belgilandi.",
        "legacy_unpaid_ok": "↩️ Avvalgi qarz yana to‘lanmagan holatga qaytarildi.",
        "legacy_deleted_ok": "🗑 Avvalgi qarz yozuvi o‘chirildi.",
        "legacy_paid_notify": (
            "✅ <b>To‘lov qabul qilindi!</b>\n\n"
            "👤 <b>{full_name}</b> bo‘yicha avvalgi qarz (<b>{label}</b>, {amount} so'm) "
            "to‘langan deb belgilandi. Rahmat!\n\n"
            "<i>Mishkat NTM Ma'muriyati</i>"
        ),
        "confirm_delete": "⚠️ Haqiqatan ham <b>{full_name}</b> (<code>{student_id}</code>) ni bazadan va guruh jadvalidan o‘chirmoqchimisiz?",
        "deleted_ok": "🗑 Talaba (<code>{student_id}</code>) bazadan va guruh jadvalidan o‘chirildi.",
        "deleted_purged": (
            "🗑 Talaba <b>{full_name}</b> (<code>{student_id}</code>) tizimdan to‘liq o‘chirildi.\n"
            "• Baza_Talabalar va barcha guruh jadvallaridan olib tashlandi: <b>{cycle_rows} ta</b> jadval qatori.\n"
            "• Botdagi talaba hisobi: <b>{student_state}</b>.\n"
            "• Farzandi qolmagan ota-onalar botdan to‘liq tozalandi: <b>{parents_purged} ta</b>.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "purge_state_deleted": "to‘liq o‘chirildi",
        "purge_state_updated": "talaba roli olib tashlandi (boshqa rol saqlandi)",
        "purge_state_none": "o‘zgarishsiz",
        "action_cancelled": "❌ Amal bekor qilindi.",
        "none_val": "Kiritilmagan",
        "reserve_header": (
            "🗄 <b>Zaxira guruhi (O‘qimayapti)</b>\n"
            "Jami talabalar: <b>{total} ta</b>\n\n"
            "Guruhga qaytarish uchun talaba tugmasini bosing:"
        ),
        "reserve_empty": "ℹ️ Hozircha 🗄 Zaxira guruhida (O‘qimayapti) talabalar mavjud emas.",
        "reserve_item": (
            "{idx}. <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "   📚 Avvalgi guruh: <b>{group}</b> | ⚠️ Qarz: <b>{debts}</b>\n"
            "   📞 Talaba: {stu_phone} | ✈️ {stu_tg}\n"
            "   🧔‍♂️ Otasi: {father_info}\n"
            "   🧕 Onasi: {mother_info}"
        ),
        "btn_restore_to_group": "♻️ Guruhga qaytarish",
        "restore_select_group": (
            "♻️ <b>{full_name}</b> (<code>{student_id}</code>) ni qaysi guruhga "
            "qaytarmoqchisiz?"
        ),
        "restore_success_admin": (
            "✅ <b>Talaba zaxiradan guruhga qaytarildi!</b>\n\n"
            "👤 Talaba: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📚 Yangi guruh: <b>{group}</b>\n"
            "📊 Status: <b>O‘qiyapti 🟢</b>"
        ),
        "restore_notify_student": (
            "▶️ Hurmatli <b>{talaba_ismi}</b>,\n\n"
            "Xushxabar! Siz yana <b>{guruh_nomi}</b> guruhidagi mashg'ulotlarga qayta "
            "tiklandingiz.\n\n"
            "🗓 Dars kunlari: <b>{dars_kunlari}</b>\n"
            "👨‍🏫 Guruh ustozi: <b>{oqituvchi_ismi}</b>\n\n"
            "O'qishlaringizda ulkan muvaffaqiyatlar tilaymiz!\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "restore_notify_parent": (
            "▶️ Assalomu alaykum, hurmatli <b>{ota_ona_ismi}</b>!\n\n"
            "Xushxabar! Farzandingiz <b>{talaba_ismi}</b> yana <b>{guruh_nomi}</b> "
            "guruhidagi mashg'ulotlarga qayta tiklandi.\n\n"
            "🗓 Dars kunlari: <b>{dars_kunlari}</b>\n"
            "👨‍🏫 Guruh ustozi: <b>{oqituvchi_ismi}</b>\n\n"
            "Farzandingizga o'qishlarida ulkan muvaffaqiyatlar tilaymiz!\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "restore_notify_teacher": (
            "♻️ <b>Guruhingizga talaba tiklandi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "👤 Talaba: <b>{full_name}</b> (<code>{student_id}</code>)"
        ),
        "pb_choose_parent_type": (
            "👨‍👩‍👧‍👦 <b>Ota-ona orqali farzand(lar) qo‘shish (1/5)</b>\n\n"
            "Ma'lumotlari kiritiladigan ota-onani tanlang:"
        ),
        "pb_enter_parent_name": (
            "👨‍👩‍👧‍👦 <b>{parent_label}ning F.I.O. si (2/5)</b>\n\n"
            "<b>{parent_label}</b>ning <b>F.I.O.</b> sini kiriting (masalan: <i>Aliyev Olim</i>):"
        ),
        "pb_invalid_name": "❌ Iltimos, F.I.O. ni to‘g‘ri kiriting:",
        "pb_enter_parent_phone": (
            "📱 <b>{parent_label} telefon raqami (3/5)</b>\n\n"
            "{parent_label}: <b>{parent_name}</b>\n"
            "Telefon raqamini kiriting (masalan: <code>+998901234567</code>):"
        ),
        "pb_invalid_phone": "❌ Noto‘g‘ri telefon raqami. Qaytadan kiriting:",
        "pb_enter_child_name": (
            "👶 <b>{num}-farzand ma'lumoti (4/5)</b>\n\n"
            "Farzandning <b>F.I.O.</b> sini kiriting:"
        ),
        "pb_select_child_group": (
            "📚 <b>{child_name}</b> qaysi guruhga qo‘shilsin?"
        ),
        "pb_added_list": (
            "👨‍👩‍👧‍👦 <b>{parent_label}:</b> {parent_name} ({parent_phone})\n\n"
            "<b>Qo‘shiladigan farzandlar ro‘yxati:</b>\n{children_lines}\n\n"
            "Yana farzand qo‘shasizmi yoki yakunlaysizmi?"
        ),
        "pb_finished": (
            "✅ <b>Barcha farzandlar muvaffaqiyatli qo‘shildi!</b>\n\n"
            "👨‍👩‍👧‍👦 {parent_label}: <b>{parent_name}</b> ({parent_phone})\n\n"
            "<b>Qo‘shilgan farzandlar:</b>\n{children_lines}\n\n"
            "🔗 <b>Ota-ona uchun yagona taklif havolasi:</b>\n"
            "<code>https://t.me/{bot_username}?start=parbatch_{invite_code}</code>\n\n"
            "<i>Ota-ona ushbu bitta havola orqali kirib barcha farzandlariga avtomatik ulanadi!</i>"
        ),
        "pb_single_direct_link": (
            "\n\n🔗 <b>Shaxsiy ota-ona havolasi:</b>\n"
            "<code>https://t.me/{bot_username}?start=par_{student_id}</code>"
        ),
        "attach_device_prompt": (
            "📱 <b>Talabaga qurilma/havola biriktirish</b>\n\n"
            "👤 Talaba: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📚 Guruh: <b>{group}</b>\n\n"
            "Talabaning yangi telefon raqamini kiriting (masalan: <code>+998901234567</code>) "
            "yoki pastdagi «Raqamsiz havola berish» tugmasini bosing:"
        ),
        "attach_device_invalid_phone": (
            "❌ Noto‘g‘ri telefon raqami. Masalan: <code>+998901234567</code> ko‘rinishida kiriting "
            "yoki «Raqamsiz havola berish» tugmasini bosing:"
        ),
        "btn_attach_skip_phone": "📵 Raqamsiz havola",
        "attach_device_ready": (
            "✅ <b>Talaba uchun ulanish havolasi tayyor!</b>\n\n"
            "👤 Talaba: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📞 Telefon: <b>{phone}</b>\n\n"
            "🔗 <a href=\"https://t.me/{bot_username}?start=stu_{student_id}\">Talabani ulash havolasi</a>\n"
            "<code>https://t.me/{bot_username}?start=stu_{student_id}</code>\n\n"
            "<i>Ushbu havolani talabaga yuboring. Talaba havolani ochganda uning Telegram "
            "hisobi mavjud kartasiga avtomatik biriktiriladi!</i>"
        ),
    },
    "cyrl": {
        "root_title": "👥 <b>Талабалар бўлими</b>\nКеракли амални танланг:",
        "no_groups": "ℹ️ Сизга бириктирилган гуруҳлар топилмади.",
        "no_permission": "❌ Сизда ушбу амални бажариш ҳуқуқи йўқ.",
        "select_group_add": "➕ Янги талаба қўшиладиган гуруҳни танланг:",
        "select_group_manage": "👤 Талабаларни кўриш учун гуруҳни танланг:",
        "invite_links_info": (
            "🔗 <b>Таклиф ҳаволалари ({group})</b>\n\n"
            "🎓 <b>Талаба ўзи қўшилиши учун ҳавола:</b>\n"
            "<code>https://t.me/{bot_username}?start=join_{group_slug}</code>\n\n"
            "👨‍👩‍👧 <b>Ота-она қўшилиши учун:</b>\n"
            "Талаба сўрови тасдиқлангач автоматик шахсий <code>?start=par_ID</code> ҳаволаси яратилади. "
            "Телефони йўқ кичик ёшдаги талабалар учун пастдаги «👨‍👩‍👧 Ота-она орқали таклиф ҳавола» "
            "тугмасини босинг — ота-она бир нечта фарзандини бирдан қўша олади."
        ),
        "teacher_invite_only_info": (
            "🔗 <b>{group} — таклиф ҳаволалари</b>\n\n"
            "Қайси ҳавола керак? Тугмани босинг:\n"
            "🎓 <b>Талаба учун</b> — ўз телефони / Telegram'и бор талаба.\n"
            "👨‍👩‍👧 <b>Ота-она орқали</b> — телефони йўқ кичик ёшдаги талаба: ота-она бир ёки бир нечта "
            "фарзандини қўшади ва барча хабарлар ота-онага келади."
        ),
        "invite_student_link": (
            "🎓 <b>{group} — Талаба учун таклиф ҳавола</b>\n\n"
            "Талаба ҳавола орқали кириб, Ф.И.О. ва телефон рақамини юборади, сўнг сиз тасдиқлайсиз:\n\n"
            "<code>{link}</code>"
        ),
        "invite_parent_link": (
            "👨‍👩‍👧 <b>{group} — Ота-она орқали таклиф ҳавола</b>\n\n"
            "Ота-она ҳавола орқали кириб, ўзини ва бир ёки бир нечта фарзандини ёзади, телефонини юборади. "
            "Сиз тасдиқлагач, йўқлама, мавзу, уйга вазифа ва тўлов хабарлари ота-онанинг Telegram'ига келади:\n\n"
            "<code>{link}</code>"
        ),
        "btn_invite_student": "🎓 Талаба учун таклиф ҳавола",
        "btn_invite_parent": "👨‍👩‍👧 Ота-она орқали таклиф ҳавола",
        "links_card": (
            "🔗 <b>{full_name}</b> (<code>{student_id}</code>) учун таклиф ҳаволалари:\n\n"
            "🎓 Талаба учун:\n<code>https://t.me/{bot_username}?start=stu_{student_id}</code>\n\n"
            "👨‍👩‍👧 Ота-она учун:\n<code>https://t.me/{bot_username}?start=par_{student_id}</code>"
        ),
        "links_card_parent_only": (
            "🔗 <b>{full_name}</b> (<code>{student_id}</code>) учун таклиф ҳаволаси:\n\n"
            "👨‍👩‍👧 Ота-она учун:\n<code>https://t.me/{bot_username}?start=par_{student_id}</code>"
        ),
        "no_students_in_group": "ℹ️ <b>{group}</b> гуруҳида талабалар топилмади.",
        "select_student": "👤 Талабани танланг (<b>{group}</b>):",
        "student_card": (
            "👤 <b>Талаба картаси</b>\n\n"
            "🆔 ID: <code>{student_id}</code>\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📊 Статус: <b>{status}</b>\n"
            "📞 Талаба тел: {stu_phone}\n"
            "✈️ Талаба ТГ: {stu_tg}\n"
            "🧔‍♂️ Отаси: {father_info}\n"
            "🧕 Онаси: {mother_info}\n"
            "⚠️ Қарздорлик: <b>{debts}</b>"
        ),
        "choose_edit_field": "✏️ Қайси маълумотни ўзгартирмоқчисиз?",
        "enter_new_value": "📝 <b>{field}</b> учун янги қийматни киритинг:",
        "select_new_group": "📚 Янги гуруҳни танланг:",
        "updated_ok": "✅ Маълумот янгиланди!",
        "moved_to_reserve": (
            "🗄 Талаба «Захира гуруҳи»га ўтказилди. Барча маълумотлари сақлаб қолинди."
        ),
        "moved_to_reserve_detail": (
            "🗄 <b>{full_name}</b> «Захира гуруҳи»га ўтказилди.\n"
            "📚 Собиқ гуруҳ: <b>{old_group}</b> (жадвалдан олиб ташланди)\n"
            "📨 Хабар юборилди: талаба — <b>{stu_sent}</b>, ота-она — <b>{par_sent}</b>"
        ),
        "reserve_notify_student": (
            "⏸ Ҳурматли <b>{talaba_ismi}</b>,\n\n"
            "Сиз <b>{guruh_nomi}</b> гуруҳидаги дарсларга қатнашмай қўйганингиз сабабли "
            "вақтинча ўқув марказимизнинг «Захира рўйхати»га ўтказилдингиз.\n\n"
            "📌 Барча маълумотларингиз тизимда сақланиб қолинди — ўқишни давом эттиришни "
            "истасангиз, хоҳлаган вақтингизда машғулотларга қайта қўшилишингиз мумкин.\n"
            "📞 Дарсларга қайтиш ёки саволларингиз бўйича маъмуриятимизга мурожаат қилинг: "
            "{aloqa_raqami}\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "reserve_notify_parent": (
            "⏸ Ассалому алайкум, ҳурматли <b>{ota_ona_ismi}</b>!\n\n"
            "Фарзандингиз <b>{talaba_ismi}</b> <b>{guruh_nomi}</b> гуруҳидаги дарсларга "
            "қатнашмай қўйгани сабабли вақтинча ўқув марказимизнинг «Захира рўйхати»га "
            "ўтказилди.\n\n"
            "📌 Фарзандингизнинг барча маълумотлари тизимда сақланиб қолинди — ўқишни давом "
            "эттириш истаги бўлса, исталган вақтда гуруҳга қайта тикланиши мумкин.\n"
            "📞 Қўшимча маълумот олиш ёки дарсларга қайтиш учун маъмуриятимизга мурожаат "
            "қилинг: {aloqa_raqami}\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "btn_legacy_add": "➕ Қарз қўшиш",
        "btn_legacy_list": "📜 Аввалги қарзлар",
        "legacy_card_line": "📜 Аввалги қарзлар: <b>{months} ой — {amount} сўм</b>",
        "legacy_enter_label": (
            "➕ <b>{full_name}</b> учун <b>аввалги (тизимдан олдинги) қарз</b> қўшиш\n\n"
            "1️⃣ Қарздор бўлган ўқув ойи / цикл номини киритинг "
            "(масалан: <code>Сентябрь 2026</code>):"
        ),
        "legacy_enter_dates": (
            "2️⃣ Ушбу циклдаги дарс саналарини киритинг (вергул билан), масалан:\n"
            "<code>02.09.2026, 04.09.2026, 06.09.2026</code>\n\n"
            "ёки давр кўринишида: <code>01.09.2026 – 30.09.2026</code>.\n"
            "Саналар номаълум бўлса, «⏭ Ўтказиб юбориш» тугмасини босинг."
        ),
        "legacy_enter_months": (
            "3️⃣ Неча ойлик қарз? (масалан: <code>3</code>)\n"
            "ёки умумий суммани киритинг (масалан: <code>1275000</code>) — "
            "у гуруҳнинг ойлик тўлови бўйича алоҳида ойларга бўлинади."
        ),
        "legacy_enter_amount": (
            "4️⃣ Умумий қарз суммасини киритинг (сўмда).\n"
            "Гуруҳнинг ойлик тўлови бўйича таклиф: <b>{suggested} сўм</b> — "
            "уни қабул қилиш учун «✅ {suggested}» тугмасини босинг."
        ),
        "legacy_invalid_number": "❌ Илтимос, фақат мусбат рақам киритинг.",
        "legacy_confirm": (
            "📋 <b>Аввалги қарзни тасдиқланг:</b>\n\n"
            "👤 Талаба: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Цикл: <b>{label}</b>\n"
            "📅 Дарс саналари: <i>{dates}</i>\n"
            "🔢 Ойлар сони: <b>{months}</b>\n"
            "💰 Сумма: <b>{amount} сўм</b>"
        ),
        "legacy_saved": "✅ Аввалги қарз сақланди! Энди у барча қарздорлик хабарларида ҳисобга олинади.",
        "legacy_list_header": "📜 <b>{full_name}</b> — аввалги (тизимдан олдинги) қарзлар:",
        "legacy_list_empty": "ℹ️ <b>{full_name}</b> учун аввалги қарзлар киритилмаган.",
        "legacy_list_item": "{idx}. <b>{idx}-эски ой қарзи</b> — <b>{amount} сўм</b> {status}",
        "legacy_list_source": "   🏷 {label}",
        "legacy_list_dates": "   📅 {dates}",
        "legacy_list_partial": "   💳 Тўланган: {paid} сўм (дастлаб {original} сўм)",
        "legacy_list_rest": "🧮 Қолган: <b>{months} ой — {amount} сўм</b>",
        "legacy_fifo_lock": "🔒 Аввал #{idx} тўлансин",
        "btn_legacy_locked": "🔒 #{idx}",
        "legacy_split_title": "🧾 Алоҳида ойлар (гуруҳ ойлик тўлови: <b>{fee} сўм</b>):",
        "legacy_split_line": "   {n}-эски ой қарзи — <b>{amount} сўм</b>",
        "btn_legacy_add_after": "➕ Эски қарз қўшиш",
        "legacy_status_paid": "✅ тўланган",
        "legacy_status_unpaid": "❗️ тўланмаган",
        "btn_legacy_mark_paid": "✅ #{idx} тўланди",
        "btn_legacy_mark_unpaid": "↩️ #{idx} қайтариш",
        "btn_legacy_delete": "🗑 #{idx}",
        "btn_legacy_back_card": "⬅️ Талаба картасига",
        "btn_legacy_dates": "📅 Саналарни таҳлил / киритиш",
        "btn_legacy_back_list": "⬅️ Аввалги қарзларга",
        "legacy_dates_pick": "👇 Қайси эски ойнинг саналарини киритасиз? (#1, #2 …)",
        "legacy_dates_enter": (
            "📅 <b>#{idx}-эски ой</b> ({amount} сўм) учун санани киритинг.\n\n"
            "• Фақат бошланиш санаси: <code>15.10.2026</code> ёки <code>15-октябр</code> — "
            "тугаш санаси ва ой(лар) гуруҳ дарс жадвали бўйича автоматик ҳисобланади.\n"
            "• Аниқ оралиқ: <code>15.10.2026 - 12.11.2026</code>"
        ),
        "legacy_dates_invalid": "❌ Сана тушунарсиз. Масалан: <code>15.10.2026</code> ёки <code>15.10.2026 - 12.11.2026</code>",
        "legacy_dates_preview": "🗓 #{idx}-эски ой: <b>{range}</b> · <b>{label}</b>",
        "legacy_dates_cascade_q": "Кейинги эски ойлар (#{next_idx}–#{last_idx}) саналари ҳам кетма-кет автоматик ҳисоблансинми?",
        "btn_legacy_cascade_yes": "✅ Ҳа, кейингиларга ҳам",
        "btn_legacy_cascade_no": "1️⃣ Фақат шу ой",
        "legacy_dates_saved": "✅ Саналар сақланди ({count} та ой).",
        "legacy_paid_ok": "✅ Аввалги қарз тўланган деб белгиланди.",
        "legacy_unpaid_ok": "↩️ Аввалги қарз яна тўланмаган ҳолатга қайтарилди.",
        "legacy_deleted_ok": "🗑 Аввалги қарз ёзуви ўчирилди.",
        "legacy_paid_notify": (
            "✅ <b>Тўлов қабул қилинди!</b>\n\n"
            "👤 <b>{full_name}</b> бўйича аввалги қарз (<b>{label}</b>, {amount} сўм) "
            "тўланган деб белгиланди. Раҳмат!\n\n"
            "<i>Мишкат НТМ Маъмурияти</i>"
        ),
        "confirm_delete": "⚠️ Ҳақиқатан ҳам <b>{full_name}</b> (<code>{student_id}</code>) ни базадан ва гуруҳ жадвалидан ўчирмоқчимисиз?",
        "deleted_ok": "🗑 Талаба (<code>{student_id}</code>) базадан ва гуруҳ жадвалидан ўчирилди.",
        "deleted_purged": (
            "🗑 Талаба <b>{full_name}</b> (<code>{student_id}</code>) тизимдан тўлиқ ўчирилди.\n"
            "• Baza_Talabalar ва барча гуруҳ жадвалларидан олиб ташланди: <b>{cycle_rows} та</b> жадвал қатори.\n"
            "• Ботдаги талаба ҳисоби: <b>{student_state}</b>.\n"
            "• Фарзанди қолмаган ота-оналар ботдан тўлиқ тозаланди: <b>{parents_purged} та</b>.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "purge_state_deleted": "тўлиқ ўчирилди",
        "purge_state_updated": "талаба роли олиб ташланди (бошқа рол сақланди)",
        "purge_state_none": "ўзгаришсиз",
        "action_cancelled": "❌ Амал бекор қилинди.",
        "none_val": "Киритилмаган",
        "reserve_header": (
            "🗄 <b>Захира гуруҳи (Ўқимаяпти)</b>\n"
            "Жами талабалар: <b>{total} та</b>\n\n"
            "Гуруҳга қайтариш учун талаба тугмасини босинг:"
        ),
        "reserve_empty": "ℹ️ Ҳозирча 🗄 Захира гуруҳида (Ўқимаяпти) талабалар мавжуд эмас.",
        "reserve_item": (
            "{idx}. <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "   📚 Аввалги гуруҳ: <b>{group}</b> | ⚠️ Қарз: <b>{debts}</b>\n"
            "   📞 Талаба: {stu_phone} | ✈️ {stu_tg}\n"
            "   🧔‍♂️ Отаси: {father_info}\n"
            "   🧕 Онаси: {mother_info}"
        ),
        "btn_restore_to_group": "♻️ Гуруҳга қайтариш",
        "restore_select_group": (
            "♻️ <b>{full_name}</b> (<code>{student_id}</code>) ни қайси гуруҳга "
            "қайтармоқчисиз?"
        ),
        "restore_success_admin": (
            "✅ <b>Талаба захирадан гуруҳга қайтарилди!</b>\n\n"
            "👤 Талаба: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📚 Янги гуруҳ: <b>{group}</b>\n"
            "📊 Статус: <b>Ўқияпти 🟢</b>"
        ),
        "restore_notify_student": (
            "▶️ Ҳурматли <b>{talaba_ismi}</b>,\n\n"
            "Хушхабар! Сиз яна <b>{guruh_nomi}</b> гуруҳидаги машғулотларга қайта "
            "тикландингиз.\n\n"
            "🗓 Дарс кунлари: <b>{dars_kunlari}</b>\n"
            "👨‍🏫 Гуруҳ устози: <b>{oqituvchi_ismi}</b>\n\n"
            "Ўқишларингизда улкан муваффақиятлар тилаймиз!\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "restore_notify_parent": (
            "▶️ Ассалому алайкум, ҳурматли <b>{ota_ona_ismi}</b>!\n\n"
            "Хушхабар! Фарзандингиз <b>{talaba_ismi}</b> яна <b>{guruh_nomi}</b> "
            "гуруҳидаги машғулотларга қайта тикланди.\n\n"
            "🗓 Дарс кунлари: <b>{dars_kunlari}</b>\n"
            "👨‍🏫 Гуруҳ устози: <b>{oqituvchi_ismi}</b>\n\n"
            "Фарзандингизга ўқишларида улкан муваффақиятлар тилаймиз!\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "restore_notify_teacher": (
            "♻️ <b>Гуруҳингизга талаба тикланди</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "👤 Талаба: <b>{full_name}</b> (<code>{student_id}</code>)"
        ),
        "pb_choose_parent_type": (
            "👨‍👩‍👧‍👦 <b>Ота-она орқали фарзанд(лар) қўшиш (1/5)</b>\n\n"
            "Маълумотлари киритиладиган ота-онани танланг:"
        ),
        "pb_enter_parent_name": (
            "👨‍👩‍👧‍👦 <b>{parent_label}нинг Ф.И.О. си (2/5)</b>\n\n"
            "<b>{parent_label}</b>нинг <b>Ф.И.О.</b> сини киритинг (масалан: <i>Алиев Олим</i>):"
        ),
        "pb_invalid_name": "❌ Илтимос, Ф.И.О. ни тўғри киритинг:",
        "pb_enter_parent_phone": (
            "📱 <b>{parent_label} телефон рақами (3/5)</b>\n\n"
            "{parent_label}: <b>{parent_name}</b>\n"
            "Телефон рақамини киритинг (масалан: <code>+998901234567</code>):"
        ),
        "pb_invalid_phone": "❌ Нотўғри телефон рақами. Қайтадан киритинг:",
        "pb_enter_child_name": (
            "👶 <b>{num}-фарзанд маълумоти (4/5)</b>\n\n"
            "Фарзанднинг <b>Ф.И.О.</b> сини киритинг:"
        ),
        "pb_select_child_group": (
            "📚 <b>{child_name}</b> қайси гуруҳга қўшилсин?"
        ),
        "pb_added_list": (
            "👨‍👩‍👧‍👦 <b>{parent_label}:</b> {parent_name} ({parent_phone})\n\n"
            "<b>Қўшиладиган фарзандлар рўйхати:</b>\n{children_lines}\n\n"
            "Яна фарзанд қўшасизми ёки якунлайсизми?"
        ),
        "pb_finished": (
            "✅ <b>Барча фарзандлар муваффақиятли қўшилди!</b>\n\n"
            "👨‍👩‍👧‍👦 {parent_label}: <b>{parent_name}</b> ({parent_phone})\n\n"
            "<b>Қўшилган фарзандлар:</b>\n{children_lines}\n\n"
            "🔗 <b>Ота-она учун ягона таклиф ҳаволаси:</b>\n"
            "<code>https://t.me/{bot_username}?start=parbatch_{invite_code}</code>\n\n"
            "<i>Ота-она ушбу битта ҳавола орқали кириб барча фарзандларига автоматик уланади!</i>"
        ),
        "pb_single_direct_link": (
            "\n\n🔗 <b>Шахсий ота-она ҳаволаси:</b>\n"
            "<code>https://t.me/{bot_username}?start=par_{student_id}</code>"
        ),
        "attach_device_prompt": (
            "📱 <b>Талабага қурилма/ҳавола бириктириш</b>\n\n"
            "👤 Талаба: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📚 Гуруҳ: <b>{group}</b>\n\n"
            "Талабанинг янги телефон рақамини киритинг (масалан: <code>+998901234567</code>) "
            "ёки пастдаги «Рақамсиз ҳавола бериш» тугмасини босинг:"
        ),
        "attach_device_invalid_phone": (
            "❌ Нотўғри телефон рақами. Масалан: <code>+998901234567</code> кўринишида киритинг "
            "ёки «Рақамсиз ҳавола бериш» тугмасини босинг:"
        ),
        "btn_attach_skip_phone": "📵 Рақамсиз ҳавола",
        "attach_device_ready": (
            "✅ <b>Талаба учун уланиш ҳаволаси тайёр!</b>\n\n"
            "👤 Талаба: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📞 Телефон: <b>{phone}</b>\n\n"
            "🔗 <a href=\"https://t.me/{bot_username}?start=stu_{student_id}\">Талабани улаш ҳаволаси</a>\n"
            "<code>https://t.me/{bot_username}?start=stu_{student_id}</code>\n\n"
            "<i>Ушбу ҳаволани талабага юборинг. Талаба ҳаволани очганда унинг Telegram "
            "ҳисоби мавжуд картасига автоматик бириктирилади!</i>"
        ),
    },
}


def _st(key: str, lang: str, **kwargs: Any) -> str:
    safe = lang if lang in _LOCAL_STU_TEXTS else "latn"
    txt = _LOCAL_STU_TEXTS[safe][key]
    return txt.format(**kwargs) if kwargs else txt


def _pb_parent_type(data: dict[str, Any]) -> str:
    """'father' / 'mother' chosen by the admin for a phone-less student's parent."""
    return "mother" if str(data.get("batch_parent_type") or "") == "mother" else "father"


def _pb_parent_label(data: dict[str, Any], lang: str) -> str:
    key = "parent_label_mother" if _pb_parent_type(data) == "mother" else "parent_label_father"
    return t(key, lang)


def _slugify_group_name(group_name: str) -> str:
    return make_group_join_slug(group_name)


def _student_has_device(student: dict[str, Any]) -> bool:
    chat_id = str(student.get("Talaba_Chat_ID") or "").strip()
    return bool(chat_id and chat_id != PLACEHOLDER_TEXT)


def _normalize_phone_input(raw_phone: str) -> Optional[str]:
    digits = re.sub(r"[^\d]", "", (raw_phone or "").strip())
    if len(digits) < 7 or len(digits) > 15:
        return None
    compact = re.sub(r"[^\d+]", "", raw_phone.strip())
    if re.fullmatch(r"\d{9}", compact):
        compact = f"+998{compact}"
    elif re.fullmatch(r"998\d{9}", compact):
        compact = f"+{compact}"
    elif not compact.startswith("+"):
        compact = f"+{compact}"
    return compact


def _attach_device_kb(student_id: str, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=_st("btn_attach_skip_phone", lang),
                    callback_data=f"attach_stu_skip:{student_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=t("btn_back", lang),
                    callback_data=f"attach_stu_back:{student_id}",
                ),
                InlineKeyboardButton(
                    text=t("btn_cancel", lang),
                    callback_data="stu_act:cancel",
                ),
            ],
        ]
    )


def _format_clickable_phone(raw_phone: str, fallback: str) -> str:
    cleaned = str(raw_phone or "").strip()
    if not cleaned or cleaned == PLACEHOLDER_TEXT:
        return html.escape(fallback)
    return format_clickable_phone(cleaned, fallback=html.escape(fallback))


def _format_clickable_tg(
    raw_tg: str,
    fallback: str,
    chat_id: Optional[str | int] = None,
) -> str:
    return format_clickable_telegram(raw_tg, chat_id, fallback=html.escape(fallback))



def _format_parent_contact_info(
    fio: str,
    phone: str,
    chat_id: str,
    none_val: str,
    lang: str,
    viewer_user_id: Optional[int] = None,
) -> str:
    clean_fio = fio.strip() if fio and fio.strip() != PLACEHOLDER_TEXT else ""
    clean_phone = phone.strip() if phone and phone.strip() != PLACEHOLDER_TEXT else ""
    clean_cid = chat_id.strip()

    parts: list[str] = []
    if clean_fio:
        name_html = f"<b>{format_clickable_person(clean_fio, clean_cid if clean_cid.isdigit() else None)}</b>"
        if viewer_user_id is not None and clean_cid == str(viewer_user_id):
            name_html = f"{name_html} {t('self_marker', lang)}"
        parts.append(name_html)

    if clean_phone:
        parts.append(_format_clickable_phone(clean_phone, none_val))
    elif not clean_fio and not clean_cid.isdigit():
        parts.append(html.escape(none_val))

    if clean_cid.isdigit():
        parts.append(_format_clickable_tg("", none_val, chat_id=clean_cid))
        if not clean_fio and viewer_user_id is not None and clean_cid == str(viewer_user_id):
            parts.append(t("self_marker", lang))

    return " | ".join(parts) if parts else html.escape(none_val)


async def _is_admin(user_id: int) -> bool:
    if user_id in ADMIN_IDS:
        return True
    db_fn = getattr(database, "is_admin", None)
    if callable(db_fn):
        try:
            if await db_fn(user_id):
                return True
        except Exception:
            pass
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


async def _get_role_and_groups(
    user_id: int, include_unlisted_student_groups: bool = False
) -> tuple[str | None, list[dict]]:
    sheets = get_sheets_manager()
    if await _is_admin(user_id):
        if hasattr(sheets, "a_get_groups_for_role"):
            groups = await sheets.a_get_groups_for_role(user_id, is_admin=True)
        else:
            groups = await asyncio.to_thread(sheets.get_all_groups)

        if include_unlisted_student_groups:
            seen_lower = {
                str(g.get("Guruh_Nomi") or "").strip().lower()
                for g in groups
                if str(g.get("Guruh_Nomi") or "").strip()
            }
            all_students = await sheets.a_get_all_students()
            for stu in all_students:
                stu_grp = str(stu.get("Guruh") or "").strip()
                if (
                    stu_grp
                    and not stu_grp.lower().startswith("zaxira")
                    and stu_grp.lower() not in seen_lower
                ):
                    seen_lower.add(stu_grp.lower())
                    groups.append({"Guruh_Nomi": stu_grp})
        return "admin", groups

    t_groups = await join_requests.teacher_groups(user_id, sheets)
    if t_groups:
        return "teacher", t_groups
    return None, []


async def _may_add_to(user_id: int, *group_names: str) -> bool:
    """
    Admin: any group. Ustoz: only while every named group is assigned to them
    (checked again on each step: callback data and old forms are not trusted).
    """
    if await _is_admin(user_id):
        return True
    _role, groups = await _get_role_and_groups(user_id)
    own = {str(g.get("Guruh_Nomi") or "").strip().lower() for g in groups}
    return bool(own) and all(str(n or "").strip().lower() in own for n in group_names)


async def _can_manage_student_device(user_id: int, student: dict[str, Any]) -> bool:
    if await _is_admin(user_id):
        return True
    stu_group = str(student.get("Guruh") or "").strip().lower()
    if not stu_group:
        return False
    role, t_groups = await _get_role_and_groups(user_id)
    if role == "teacher":
        return any(
            str(g.get("Guruh_Nomi") or "").strip().lower() == stu_group
            for g in t_groups
        )
    return False


def _ensure_extended_student_headers_sync() -> None:
    sheets = get_sheets_manager()
    with sheets._lock:
        ws = sheets._get_or_create_worksheet(
            STUDENT_SHEET_NAME, headers=STUDENT_HEADERS, rows=500, cols=18
        )
        headers = ws.row_values(1) or list(STUDENT_HEADERS)
        missing = [c for c in EXTENDED_STUDENT_COLUMNS if c not in headers]
        if missing:
            if ws.col_count < len(headers) + len(missing):
                ws.resize(cols=len(headers) + len(missing))
            start_col = len(headers)
            ws.update(
                f"{_col_letter(start_col)}1",
                [missing],
                value_input_option="USER_ENTERED",
            )
            sheets._get_spreadsheet().batch_update(
                {
                    "requests": [
                        _cell_bg_request(
                            ws.id,
                            0,
                            1,
                            start_col,
                            start_col + len(missing),
                            COLOR_HEADER_GRAY,
                            bold=True,
                        )
                    ]
                }
            )


async def _attach_student_device_safe(
    student_id: str, new_phone: Optional[str]
) -> Optional[dict[str, Any]]:
    sheets = get_sheets_manager()
    if hasattr(sheets, "a_attach_student_device_info"):
        return await sheets.a_attach_student_device_info(
            student_id=student_id, new_phone=new_phone
        )
    if hasattr(sheets, "attach_student_device_info"):
        return await asyncio.to_thread(
            sheets.attach_student_device_info, student_id, new_phone
        )
    if new_phone:
        await asyncio.to_thread(
            sheets.update_student, student_id, {"Talaba_Tel": new_phone}
        )
    return await sheets.a_get_student_by_id(student_id)


async def _cleanup_deleted_student_sqlite(
    student_id: str, deleted_student: Optional[dict[str, Any]] = None
) -> None:
    sheets = get_sheets_manager()
    clean_sid = student_id.strip()

    stu_cid_str = (
        str(deleted_student.get("Talaba_Chat_ID") or "").strip()
        if deleted_student
        else ""
    )
    parent_cids: list[str] = []
    if deleted_student:
        for col in ("Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
            val = str(deleted_student.get(col) or "").strip()
            if val and val not in parent_cids:
                parent_cids.append(val)

    async with db_connect(DB_PATH) as db:
        if stu_cid_str.isdigit():
            remaining = await sheets.a_get_students_by_chat_id(stu_cid_str)
            if remaining:
                next_sid = remaining[0]["Talaba_ID"]
                await db.execute(
                    "UPDATE users SET role = 'student', linked_student_id = ? "
                    "WHERE telegram_id = ? AND (linked_student_id = ? OR linked_student_id IS NULL);",
                    (next_sid, int(stu_cid_str), clean_sid),
                )
            else:
                await db.execute(
                    "UPDATE users SET role = NULL, linked_student_id = NULL "
                    "WHERE telegram_id = ? AND role = 'student';",
                    (int(stu_cid_str),),
                )

        for p_cid in parent_cids:
            if not p_cid.isdigit():
                continue
            remaining_children = await sheets.a_get_children_by_parent_chat_id(
                p_cid
            )
            if remaining_children:
                next_sid = remaining_children[0]["Talaba_ID"]
                await db.execute(
                    "UPDATE users SET role = 'parent', linked_student_id = ? "
                    "WHERE telegram_id = ? AND linked_student_id = ?;",
                    (next_sid, int(p_cid), clean_sid),
                )
            else:
                await db.execute(
                    "UPDATE users SET role = NULL, linked_student_id = NULL "
                    "WHERE telegram_id = ? AND role = 'parent';",
                    (int(p_cid),),
                )

        await db.execute(
            "UPDATE users SET role = NULL, linked_student_id = NULL WHERE linked_student_id = ?;",
            (clean_sid,),
        )
        try:
            await db.execute(
                "DELETE FROM parent_meta WHERE student_id = ?;",
                (clean_sid,),
            )
        except Exception:
            pass
        await db.commit()


def _format_legacy_card_line(
    legacy_rows: Optional[list[dict[str, Any]]], lang: str
) -> str:
    rows = [r for r in (legacy_rows or []) if not int(r.get("is_paid") or 0)]
    if not rows:
        return ""
    months = sum(max(1, int(r.get("months") or 1)) for r in rows)
    amount = sum(max(0, int(r.get("amount") or 0)) for r in rows)
    return _st(
        "legacy_card_line",
        lang,
        months=months,
        amount=_money_format_amount(amount),
    )


def _norm_cid(raw: Any) -> Optional[int]:
    val = str(raw or "").strip()
    if re.fullmatch(r"-?\d+(?:\.0+)?", val):
        num = int(val.split(".", 1)[0])
        return num if num != 0 else None
    return None


def _phone_key(raw: Any) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) < 7:
        return ""
    if len(digits) == 9:
        return f"998{digits}"
    return digits


_PARENT_NOTICE_COLUMNS = (
    ("Otasi_Chat_ID", "Otasi_Tel", "Otasi_FIO", "parent_label_father"),
    ("Onasi_Chat_ID", "Onasi_Tel", "Onasi_FIO", "parent_label_mother"),
    ("OtaOna_Chat_ID", "OtaOna_Tel", "Otasi_FIO", "role_parent"),
)


def _clean_sheet_name(raw: Any) -> str:
    val = str(raw or "").strip()
    return "" if val == PLACEHOLDER_TEXT else val


async def _collect_parent_notice_targets(
    student: dict[str, Any],
) -> list[tuple[int, str, str]]:
    """
    Parent recipients of a student's notices as (chat_id, sheet_name, label_key).
    Each chat is addressed by ITS OWN name: Otasi_FIO for the father's chat,
    Onasi_FIO for the mother's chat. Sibling rows that share the same parent phone
    contribute the parent chat bound there. Student chat ids are never included.
    """
    targets: dict[int, tuple[str, str]] = {}

    def _add_row(row: dict[str, Any], only_phones: Optional[set[str]] = None) -> None:
        for cid_col, tel_col, name_col, label_key in _PARENT_NOTICE_COLUMNS:
            p_cid = _norm_cid(row.get(cid_col))
            if p_cid is None or p_cid in targets:
                continue
            if only_phones is not None and _phone_key(row.get(tel_col)) not in only_phones:
                continue
            name = _clean_sheet_name(row.get(name_col))
            if not name and cid_col == "OtaOna_Chat_ID":
                name = _clean_sheet_name(row.get("Onasi_FIO"))
            targets[p_cid] = (name, label_key)

    _add_row(student)
    src_phones = {
        _phone_key(student.get(col)) for col in ("Otasi_Tel", "Onasi_Tel", "OtaOna_Tel")
    } - {""}
    if src_phones:
        try:
            for row in await get_sheets_manager().a_get_all_students():
                row_phones = {
                    _phone_key(row.get(col))
                    for col in ("Otasi_Tel", "Onasi_Tel", "OtaOna_Tel")
                } - {""}
                if src_phones & row_phones:
                    _add_row(row, only_phones=src_phones)
        except Exception:
            logger.exception("Failed resolving sibling parent chat ids for notice")
    return [(cid, name, key) for cid, (name, key) in targets.items()]


def _center_phone_html() -> str:
    return _format_clickable_phone(SUPPORT_PHONE, "—")


async def _group_teacher_name(sheets: Any, group: Optional[dict[str, Any]]) -> str:
    """Official name of the group's teacher ('—' when it cannot be resolved)."""
    if not group:
        return "—"
    teacher: Optional[dict[str, Any]] = None
    try:
        t_id = str(group.get("Ustoz_ID") or "").strip()
        if t_id:
            teacher = await sheets.a_get_teacher_by_id(t_id)
        if not teacher:
            t_cid = str(group.get("Ustoz_Chat_ID") or "").strip()
            if t_cid:
                teacher = await sheets.a_get_teacher_by_chat_id(t_cid)
    except Exception:
        logger.exception("Failed resolving group teacher name")
    name = str((teacher or {}).get("F.I.O.") or "").strip()
    return name or "—"


async def _notify_reserve_move(
    bot: Any,
    student: dict[str, Any],
    old_group: str,
    actor_user_id: int,
) -> tuple[int, int]:
    """
    Zaxira notice (student stopped attending). Strict role routing:
    * the student-addressed text goes ONLY to the student's own Talaba_Chat_ID;
    * every parent chat receives ONLY the parent-addressed text, greeted by that
      parent's own name (Otasi_FIO / Onasi_FIO).
    Returns (student_sent, parents_sent).
    """
    full_name = str(student.get("F.I.O.") or student.get("Talaba_ID") or "").strip()
    stu_cid = _norm_cid(student.get("Talaba_Chat_ID"))
    parent_targets = await _collect_parent_notice_targets(student)

    stu_sent = 0
    par_sent = 0
    if stu_cid is not None:
        try:
            s_lang = await database.get_user_lang(stu_cid)
            await bot.send_message(
                chat_id=stu_cid,
                text=_st(
                    "reserve_notify_student",
                    s_lang,
                    talaba_ismi=html.escape(full_name),
                    guruh_nomi=html.escape(old_group),
                    aloqa_raqami=_center_phone_html(),
                ),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            stu_sent += 1
        except Exception as exc:
            logger.warning(
                "Reserve notice to student chat_id=%s failed: %s", stu_cid, exc
            )
    for p_cid, p_name, label_key in parent_targets:
        if p_cid == stu_cid:
            continue
        try:
            p_lang = await database.get_user_lang(p_cid)
            await bot.send_message(
                chat_id=p_cid,
                text=_st(
                    "reserve_notify_parent",
                    p_lang,
                    ota_ona_ismi=html.escape(p_name or t(label_key, p_lang)),
                    talaba_ismi=html.escape(full_name),
                    guruh_nomi=html.escape(old_group),
                    aloqa_raqami=_center_phone_html(),
                ),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            par_sent += 1
        except Exception as exc:
            logger.warning(
                "Reserve notice to parent chat_id=%s failed: %s", p_cid, exc
            )
    return stu_sent, par_sent


async def _notify_restore_from_reserve(
    bot: Any,
    restored: dict[str, Any],
    new_group: str,
    actor_user_id: int,
) -> tuple[int, int]:
    """
    Restoration notice (Zaxira -> active group). Same strict routing as the
    reserve notice: student text only to Talaba_Chat_ID, parent text (with the
    parent's own name) only to parent chats. Includes lesson days + group teacher.
    Returns (student_sent, parents_sent).
    """
    sheets = get_sheets_manager()
    full_name = str(restored.get("F.I.O.") or restored.get("Talaba_ID") or "").strip()
    stu_cid = _norm_cid(restored.get("Talaba_Chat_ID"))
    group_obj = await sheets.a_get_group(new_group) if new_group else None
    teacher_name = await _group_teacher_name(sheets, group_obj)
    days_raw = str((group_obj or {}).get("Dars_Kunlari") or "").strip()
    parent_targets = await _collect_parent_notice_targets(restored)

    stu_sent = 0
    par_sent = 0
    if stu_cid is not None and stu_cid != actor_user_id:
        try:
            s_lang = await database.get_user_lang(stu_cid)
            await bot.send_message(
                chat_id=stu_cid,
                text=_st(
                    "restore_notify_student",
                    s_lang,
                    talaba_ismi=html.escape(full_name),
                    guruh_nomi=html.escape(new_group),
                    dars_kunlari=html.escape(format_full_weekdays(days_raw, s_lang) or "—"),
                    oqituvchi_ismi=html.escape(teacher_name),
                ),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            stu_sent += 1
        except Exception as exc:
            logger.warning(
                "Restore notice to student chat_id=%s failed: %s", stu_cid, exc
            )
    for p_cid, p_name, label_key in parent_targets:
        if p_cid == stu_cid or p_cid == actor_user_id:
            continue
        try:
            p_lang = await database.get_user_lang(p_cid)
            await bot.send_message(
                chat_id=p_cid,
                text=_st(
                    "restore_notify_parent",
                    p_lang,
                    ota_ona_ismi=html.escape(p_name or t(label_key, p_lang)),
                    talaba_ismi=html.escape(full_name),
                    guruh_nomi=html.escape(new_group),
                    dars_kunlari=html.escape(format_full_weekdays(days_raw, p_lang) or "—"),
                    oqituvchi_ismi=html.escape(teacher_name),
                ),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            par_sent += 1
        except Exception as exc:
            logger.warning(
                "Restore notice to parent chat_id=%s failed: %s", p_cid, exc
            )
    return stu_sent, par_sent


async def _format_student_card_full(
    student: dict[str, Any],
    lang: str,
    viewer_user_id: Optional[int] = None,
) -> str:
    """Student card + pre-system (legacy) debt summary + previous group line.
    The debt line comes from the single debt engine (cycles + old months)."""
    summary: Optional[dict[str, Any]] = None
    try:
        summary = await compute_student_debt_summary(
            str(student.get("Talaba_ID") or ""), student=student
        )
        if not int(summary.get("total_debt_amount") or 0):
            summary["fully_paid"] = bool(
                await database.count_payment_history(str(student.get("Talaba_ID") or ""))
            )
    except Exception:
        logger.exception("Debt summary failed for student card")
        summary = None
    card = _format_student_card(
        student, lang, viewer_user_id=viewer_user_id, debt_summary=summary
    )
    try:
        legacy_rows = await get_legacy_debts(str(student.get("Talaba_ID") or ""))
    except Exception:
        logger.exception("Failed loading legacy debts for card")
        legacy_rows = []
    extra = _format_legacy_card_line(legacy_rows, lang)
    sobiq = str(student.get("Sobiq_Guruh") or "").strip()
    if sobiq and str(student.get("Guruh") or "").strip().lower() == RESERVE_GROUP_NAME.lower():
        extra_sobiq = (
            f"📚 Собиқ гуруҳ: <b>{html.escape(sobiq)}</b>"
            if lang == "cyrl"
            else f"📚 Sobiq guruh: <b>{html.escape(sobiq)}</b>"
        )
        extra = f"{extra}\n{extra_sobiq}" if extra else extra_sobiq
    return f"{card}\n{extra}" if extra else card


def _summary_debt_labels(summary: dict[str, Any], lang: str) -> str:
    """'Noyabr 2026 (01.11 – 28.11); Avvalgi qarz: 2 oy' from the debt engine."""
    from app.debt_view import format_cycle_title

    spans = {}
    for cycle in (summary.get("child") or {}).get("cycles") or []:
        days = sorted(d for d in map(to_date, cycle.get("dates") or []) if d)
        if days:
            start, end = days[0], days[-1]
            spans[str(cycle.get("title") or "").strip()] = (
                f"{spanned_months_label(start, end, lang)} ({start:%d.%m} – {end:%d.%m})"
            )
    parts = [
        spans.get(str(x).strip()) or html.unescape(format_cycle_title(str(x), lang))
        for x in summary.get("unpaid_cycle_labels") or [] if str(x).strip()
    ]
    cycle_months = int(summary.get("cycle_unpaid_months") or 0)
    if not parts and cycle_months > 0:
        parts.append(str(cycle_months))
    legacy_months = int(summary.get("legacy_unpaid_months") or 0)
    if legacy_months > 0:
        parts.append(
            f"Аввалги қарз: {legacy_months} ой"
            if lang == "cyrl"
            else f"Avvalgi qarz: {legacy_months} oy"
        )
    if parts:
        return "; ".join(parts)
    if summary.get("fully_paid"):
        return "✅ Тўлиқ тўланган" if lang == "cyrl" else "✅ To‘liq to‘langan"
    return "0"


def _format_student_card(
    student: dict[str, Any],
    lang: str,
    viewer_user_id: Optional[int] = None,
    debt_summary: Optional[dict[str, Any]] = None,
) -> str:
    none_val = _st("none_val", lang)
    stu_cid = str(student.get("Talaba_Chat_ID") or "").strip()
    full_name_disp = format_clickable_person(
        str(student.get("F.I.O.") or ""), stu_cid if stu_cid.isdigit() else None
    )
    if viewer_user_id is not None and stu_cid == str(viewer_user_id):
        full_name_disp = f"{full_name_disp} {t('self_marker', lang)}"

    stu_phone_html = _format_clickable_phone(
        str(student.get("Talaba_Tel") or ""), none_val
    )
    stu_tg_html = _format_clickable_tg(
        str(student.get("Talaba_TG") or ""), none_val, chat_id=stu_cid
    )

    father_phone = (
        str(student.get("Otasi_Tel") or "").strip()
        or str(student.get("OtaOna_Tel") or "").strip()
    )
    father_cid = (
        str(student.get("Otasi_Chat_ID") or "").strip()
        or str(student.get("OtaOna_Chat_ID") or "").strip()
    )
    father_info = _format_parent_contact_info(
        str(student.get("Otasi_FIO") or ""),
        father_phone,
        father_cid,
        none_val,
        lang,
        viewer_user_id=viewer_user_id,
    )

    mother_info = _format_parent_contact_info(
        str(student.get("Onasi_FIO") or ""),
        str(student.get("Onasi_Tel") or ""),
        str(student.get("Onasi_Chat_ID") or ""),
        none_val,
        lang,
        viewer_user_id=viewer_user_id,
    )

    return _st(
        "student_card",
        lang,
        student_id=html.escape(str(student.get("Talaba_ID") or "")),
        full_name=full_name_disp,
        group=html.escape(str(student.get("Guruh") or "")),
        status=html.escape(str(student.get("Status") or "")),
        stu_phone=stu_phone_html,
        stu_tg=stu_tg_html,
        father_info=father_info,
        mother_info=mother_info,
        debts=html.escape(
            _summary_debt_labels(debt_summary, lang)
            if debt_summary is not None
            else str(student.get("Qarzdor_Oylar") or none_val)
        ),
    ) + (
        "\n" + format_total_debt_from_summary(debt_summary, lang)
        if debt_summary is not None and int(debt_summary.get("total_debt_amount") or 0) > 0
        else ""
    )


def _chunk_reserve_items(
    header: str, blocks: list[str], max_len: int = 3800
) -> list[str]:
    if not blocks:
        return [header]
    chunks: list[str] = []
    cur = header
    for blk in blocks:
        candidate = f"{cur}\n\n{blk}"
        if len(candidate) > max_len and cur != header:
            chunks.append(cur)
            cur = blk
        else:
            cur = candidate
    if cur:
        chunks.append(cur)
    return chunks


async def _show_reserve_students_panel(
    target_msg: Message,
    state: FSMContext,
    lang: str,
    edit: bool = False,
    from_stu_menu: bool = False,
    viewer_user_id: Optional[int] = None,
) -> None:
    sheets = get_sheets_manager()
    reserve_students = await sheets.a_get_reserve_students()
    if not reserve_students:
        await state.clear()
        back_kb = (
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=t("btn_back", lang), callback_data="res_back:root"
                        )
                    ]
                ]
            )
            if from_stu_menu
            else None
        )
        await (target_msg.edit_text if edit else target_msg.answer)(
            _st("reserve_empty", lang),
            reply_markup=back_kb,
            parse_mode="HTML",
        )
        return

    await state.set_state(StudentManageStates.select_reserve_student)
    none_val = _st("none_val", lang)
    header = _st("reserve_header", lang, total=len(reserve_students))
    blocks: list[str] = []
    kb_rows: list[list[InlineKeyboardButton]] = []
    restore_label = _st("btn_restore_to_group", lang)

    for idx, stu in enumerate(reserve_students, start=1):
        sid = str(stu.get("Talaba_ID") or "").strip()
        full_name = str(stu.get("F.I.O.") or "").strip() or sid
        stu_cid = str(stu.get("Talaba_Chat_ID") or "").strip()
        prev_group = (
            str(stu.get("Sobiq_Guruh") or "").strip()
            or str(stu.get("Guruh") or "").strip()
            or "—"
        )
        debts = str(stu.get("Qarzdor_Oylar") or "").strip() or "0"
        stu_phone_html = _format_clickable_phone(
            str(stu.get("Talaba_Tel") or ""), none_val
        )
        stu_tg_html = _format_clickable_tg(
            str(stu.get("Talaba_TG") or ""), none_val, chat_id=stu_cid
        )
        father_info = _format_parent_contact_info(
            str(stu.get("Otasi_FIO") or ""),
            str(stu.get("Otasi_Tel") or "") or str(stu.get("OtaOna_Tel") or ""),
            str(stu.get("Otasi_Chat_ID") or "") or str(stu.get("OtaOna_Chat_ID") or ""),
            none_val,
            lang,
            viewer_user_id=viewer_user_id,
        )
        mother_info = _format_parent_contact_info(
            str(stu.get("Onasi_FIO") or ""),
            str(stu.get("Onasi_Tel") or ""),
            str(stu.get("Onasi_Chat_ID") or ""),
            none_val,
            lang,
            viewer_user_id=viewer_user_id,
        )
        blocks.append(
            _st(
                "reserve_item",
                lang,
                idx=idx,
                full_name=format_clickable_person(
                    full_name, stu_cid if stu_cid.isdigit() else None
                ),
                student_id=html.escape(sid),
                group=html.escape(prev_group),
                debts=html.escape(debts),
                stu_phone=stu_phone_html,
                stu_tg=stu_tg_html,
                father_info=father_info,
                mother_info=mother_info,
            )
        )
        kb_rows.append(
            [
                InlineKeyboardButton(
                    text=f"{restore_label} ({full_name})",
                    callback_data=f"res_restore:{sid}",
                )
            ]
        )

    if from_stu_menu:
        kb_rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn_back", lang), callback_data="res_back:root"
                ),
                InlineKeyboardButton(
                    text=t("btn_cancel", lang), callback_data="stu_act:cancel"
                ),
            ]
        )
    else:
        kb_rows.append(
            [
                InlineKeyboardButton(
                    text=t("btn_cancel", lang), callback_data="stu_act:cancel"
                )
            ]
        )

    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    chunks = _chunk_reserve_items(header, blocks)

    if len(chunks) == 1:
        await (target_msg.edit_text if edit else target_msg.answer)(
            chunks[0],
            reply_markup=kb,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    else:
        await (target_msg.edit_text if edit else target_msg.answer)(
            chunks[0], parse_mode="HTML", disable_web_page_preview=True
        )
        for pos, ch in enumerate(chunks[1:], start=1):
            await target_msg.answer(
                ch,
                reply_markup=(kb if pos == len(chunks) - 1 else None),
                parse_mode="HTML",
                disable_web_page_preview=True,
            )


# ======================================================================
# Entry Points (Admin & Teacher) + Reserve Group
# ======================================================================


@router.message(
    F.text.in_(button_texts("menu_admin_students"))
)
async def admin_students_menu(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await message.answer(_st("no_permission", lang), parse_mode="HTML")
        return
    await state.clear()
    await message.answer(
        _st("root_title", lang),
        reply_markup=student_root_menu_kb(lang),
        parse_mode="HTML",
    )


@router.message(F.text.in_(RESERVE_MENU_TEXTS))
async def admin_reserve_group_menu(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await message.answer(_st("no_permission", lang), parse_mode="HTML")
        return
    await state.clear()
    await _show_reserve_students_panel(
        message,
        state,
        lang,
        edit=False,
        from_stu_menu=False,
        viewer_user_id=user_id,
    )


@router.message(F.text.in_(button_texts("menu_teacher_add_student")))
async def teacher_add_student_direct(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    role, groups = await _get_role_and_groups(user_id)
    if role not in {"admin", "teacher"}:
        return
    if not groups:
        await message.answer(_st("no_groups", lang), parse_mode="HTML")
        return
    await state.clear()
    await state.update_data(
        stu_entry_role="admin_direct" if role == "admin" else "teacher_direct"
    )
    await state.set_state(StudentAddStates.selecting_group)
    await message.answer(
        _st("select_group_add", lang),
        reply_markup=groups_inline_kb(
            groups,
            "stu_add_grp",
            lang,
            include_back=(role == "admin"),
            include_cancel=True,
        ),
        parse_mode="HTML",
    )


@router.callback_query((F.data == "tch_add") | F.data.startswith("tch_add:"))
async def cb_teacher_add_student(callback: CallbackQuery, state: FSMContext) -> None:
    """👥 Guruhlarim → ➕ Talaba qo'shish (all own groups, or one preselected)."""
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    _role, groups = await _get_role_and_groups(user_id)
    _, _, key = str(callback.data).partition(":")
    group = teacher_contacts.find_group(groups, key) if key else None
    if not groups or (key and group is None):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    await callback.answer()
    await state.clear()
    hub_nav.forget(callback.message)
    await state.update_data(stu_entry_role="teacher_hub")
    if group is not None:
        await state.update_data(group_name=str(group["Guruh_Nomi"]).strip())
        await state.set_state(StudentAddStates.choosing_method)
        await callback.message.edit_text(
            f"📚 <b>{html.escape(str(group['Guruh_Nomi']).strip())}</b>\n\n"
            + t("student_add_choose_method", lang),
            reply_markup=student_add_method_kb(lang, back_cb="stu_add_method:back"),
            parse_mode="HTML",
        )
        return
    await state.set_state(StudentAddStates.selecting_group)
    await callback.message.edit_text(
        _st("select_group_add", lang),
        reply_markup=groups_inline_kb(
            groups, "stu_add_grp", lang, include_back=True, include_cancel=True
        ),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("stu_menu:"))
async def student_root_menu_cb(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    action = (callback.data or "").split(":", 1)[1]
    if action == "cancel":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return

    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return

    if action == "reserve":
        await state.clear()
        await _show_reserve_students_panel(
            callback.message,
            state,
            lang,
            edit=True,
            from_stu_menu=True,
            viewer_user_id=user_id,
        )
        await callback.answer()
        return

    _, groups = await _get_role_and_groups(
        user_id, include_unlisted_student_groups=(action == "manage")
    )
    if not groups:
        await callback.message.edit_text(_st("no_groups", lang), parse_mode="HTML")
        await callback.answer()
        return

    await state.update_data(stu_entry_role="admin_menu")
    if action == "add":
        await state.set_state(StudentAddStates.selecting_group)
        await callback.message.edit_text(
            _st("select_group_add", lang),
            reply_markup=groups_inline_kb(
                groups, "stu_add_grp", lang, include_back=True, include_cancel=True
            ),
            parse_mode="HTML",
        )
    elif action == "manage":
        await state.set_state(StudentManageStates.selecting_group)
        await callback.message.edit_text(
            _st("select_group_manage", lang),
            reply_markup=groups_inline_kb(
                groups, "stu_mng_grp", lang, include_back=True, include_cancel=True
            ),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data == "res_back:root")
async def cb_reserve_back_root(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    await state.clear()
    await callback.message.edit_text(
        _st("root_title", lang),
        reply_markup=student_root_menu_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("res_restore:"))
async def cb_reserve_restore_start(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 1)[1].strip()
    sheets = get_sheets_manager()
    student = await sheets.a_get_student_by_id(sid)
    if not student:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    groups = await asyncio.to_thread(sheets.get_all_groups)
    if not groups:
        await callback.answer(_st("no_groups", lang), show_alert=True)
        return

    await state.update_data(restore_student_id=sid)
    await state.set_state(StudentManageStates.select_restore_group)
    await callback.message.edit_text(
        _st(
            "restore_select_group",
            lang,
            full_name=html.escape(str(student.get("F.I.O.") or "")),
            student_id=html.escape(sid),
        ),
        reply_markup=groups_inline_kb(
            groups, "res_grp", lang, include_back=True, include_cancel=True
        ),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentManageStates.select_restore_group),
    F.data.startswith("res_grp:"),
)
async def cb_reserve_restore_group_selected(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    val = (callback.data or "").split(":", 1)[1].strip()
    if val == "__cancel__":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return
    if val == "__back__":
        await _show_reserve_students_panel(
            callback.message,
            state,
            lang,
            edit=True,
            from_stu_menu=True,
            viewer_user_id=user_id,
        )
        await callback.answer()
        return

    sid = str((await state.get_data()).get("restore_student_id") or "").strip()
    if not sid:
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
        await callback.answer()
        return

    student = await get_sheets_manager().a_get_student_by_id(sid) or {}
    if await _ask_transfer_start(
        callback, state, lang, flow="restore", sid=sid, group_name=val,
        student_name=str(student.get("F.I.O.") or "").strip() or sid,
    ):
        await callback.answer()
        return
    await _finish_restore(callback, state, lang, sid, val, None)


async def execute_restore(
    sheets: Any, sid: str, group_name: str, start_mode: Optional[str], lang: str
) -> tuple[dict[str, Any], str]:
    """Reserve -> group incl. the start choice: (student, note for the Admin)."""
    info = await group_start.load_start_info(sheets, group_name)
    restored = await sheets.a_restore_student_from_reserve(sid, group_name)
    note = await _apply_start_choice_safe(
        sheets, str(restored.get("Guruh") or group_name).strip(), sid, start_mode, info, True, lang
    )
    return restored, note


async def _finish_restore(
    callback: CallbackQuery,
    state: FSMContext,
    lang: str,
    sid: str,
    val: str,
    start_mode: Optional[str],
) -> None:
    user_id = callback.from_user.id
    sheets = get_sheets_manager()
    try:
        restored, start_note = await execute_restore(sheets, sid, val, start_mode, lang)
    except Exception:
        logger.exception("Error restoring student %s to group %s", sid, val)
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
        await callback.answer()
        return

    full_name = str(restored.get("F.I.O.") or "").strip() or sid
    new_group = str(restored.get("Guruh") or val).strip()

    await log_audit_event(
        actor_id=user_id,
        action=AUDIT_STUDENT_RESTORED,
        target=f"{full_name} ({sid}) | {new_group}",
        details=f"Talaba: {full_name}; Guruh: {new_group}",
        actor_name=callback.from_user.full_name or "",
    )
    await _notify_restore_from_reserve(callback.bot, restored, new_group, user_id)

    grp_obj = await sheets.a_get_group(new_group)
    t_raw = str(grp_obj.get("Ustoz_Chat_ID") or "" if grp_obj else "").strip()
    if t_raw.isdigit() and int(t_raw) != user_id:
        try:
            t_lang = await get_user_lang(int(t_raw))
            await callback.bot.send_message(
                chat_id=int(t_raw),
                text=_st(
                    "restore_notify_teacher",
                    t_lang,
                    group=html.escape(new_group),
                    full_name=html.escape(full_name),
                    student_id=html.escape(sid),
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

    await state.clear()
    back_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_archive_group", lang),
                    callback_data="stu_menu:reserve",
                )
            ]
        ]
    )
    await callback.message.edit_text(
        _st(
            "restore_success_admin",
            lang,
            full_name=html.escape(full_name),
            student_id=html.escape(sid),
            group=html.escape(new_group),
        )
        + (f"\n\n{start_note}" if start_note else ""),
        reply_markup=back_kb,
        parse_mode="HTML",
    )
    await callback.answer()


# ======================================================================
# 1. ADD NEW STUDENT FLOW (Invite Link & Multi-Child Parent Batch Only)
# ======================================================================


@router.callback_query(
    StateFilter(StudentAddStates.selecting_group), F.data.startswith("stu_add_grp:")
)
async def stu_add_group_selected(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    group_name = (callback.data or "").split(":", 1)[1]
    data = await state.get_data()

    if group_name == "__cancel__":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return

    if group_name == "__back__":
        await state.clear()
        if data.get("stu_entry_role") == "teacher_hub":
            from app.handlers.hubs import render

            await callback.answer()
            text, kb = await render(user_id, "teach", lang)
            await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
            return
        if await _is_admin(user_id) and data.get("stu_entry_role") == "admin_menu":
            await callback.message.edit_text(
                _st("root_title", lang),
                reply_markup=student_root_menu_kb(lang),
                parse_mode="HTML",
            )
        else:
            await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return

    if not await _may_add_to(user_id, group_name):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return

    await state.update_data(group_name=group_name)
    await state.set_state(StudentAddStates.choosing_method)
    await callback.message.edit_text(
        t("student_add_choose_method", lang),
        reply_markup=student_add_method_kb(lang, back_cb="stu_add_method:back"),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentAddStates.choosing_method), F.data.startswith("stu_add_method:")
)
async def stu_add_method_selected(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    choice = (callback.data or "").split(":", 1)[1]
    data = await state.get_data()

    if choice == "cancel":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return

    chosen = [data["group_name"]] if choice != "back" and data.get("group_name") else []
    if not await _may_add_to(user_id, *chosen):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return

    if choice == "back":
        _, groups = await _get_role_and_groups(user_id)
        await state.set_state(StudentAddStates.selecting_group)
        await callback.message.edit_text(
            _st("select_group_add", lang),
            reply_markup=groups_inline_kb(
                groups, "stu_add_grp", lang, include_back=True, include_cancel=True
            ),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if choice == "invite":
        group_name = data["group_name"]
        entry_role = data.get("stu_entry_role", "admin_menu")
        bot_me = await callback.bot.get_me()
        group_slug = _slugify_group_name(group_name)
        await state.clear()
        nav = step_nav_inline_kb(
            lang,
            back_cb=f"stu_add_invite_back:{entry_role}:{group_name}",
            cancel_cb="stu_add_cancel",
        )
        await callback.message.edit_text(
            _st(
                "invite_links_info",
                lang,
                group=html.escape(group_name),
                bot_username=bot_me.username,
                group_slug=group_slug,
            ),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=invite_kind_kb(group_name, lang).inline_keyboard
                + nav.inline_keyboard
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        await callback.answer()
        return

    if choice == "parent_batch":
        await state.update_data(batch_children=[], batch_parent_type=None)
        await state.set_state(StudentAddStates.parent_batch_type)
        await callback.message.edit_text(
            _st("pb_choose_parent_type", lang),
            reply_markup=parent_batch_type_kb(lang),
            parse_mode="HTML",
        )
        await callback.answer()


def invite_kind_kb(group_name: str, lang: str) -> InlineKeyboardMarkup:
    """🎓 Talaba uchun / 👨‍👩‍👧 Ota-ona orqali taklif havola (teacher + admin)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=_st("btn_invite_student", lang), callback_data=f"stu_inv:stu:{group_name}")],
            [InlineKeyboardButton(text=_st("btn_invite_parent", lang), callback_data=f"stu_inv:par:{group_name}")],
        ]
    )


@router.callback_query(F.data.startswith("stu_inv:"))
async def cb_invite_link_kind(callback: CallbackQuery) -> None:
    await callback.answer()
    if not callback.from_user or not callback.message:
        return
    from app.handlers.parent_join import parent_invite_link, student_invite_link

    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    _, kind, group_name = (callback.data or "").split(":", 2)
    if not await _may_add_to(user_id, group_name):
        await callback.message.answer(_st("no_permission", lang))
        return
    bot_me = await callback.bot.get_me()
    if kind == "par":
        text = _st(
            "invite_parent_link",
            lang,
            group=html.escape(group_name),
            link=html.escape(parent_invite_link(bot_me.username, group_name)),
        )
    else:
        text = _st(
            "invite_student_link",
            lang,
            group=html.escape(group_name),
            link=html.escape(student_invite_link(bot_me.username, group_name)),
        )
    await callback.message.answer(text, parse_mode="HTML", disable_web_page_preview=True)


@router.callback_query(F.data.startswith("stu_add_invite_back:"))
async def stu_add_invite_back(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    _, entry_role, group_name = (callback.data or "").split(":", 2)
    if not await _may_add_to(user_id, group_name):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    await state.update_data(stu_entry_role=entry_role, group_name=group_name)
    await state.set_state(StudentAddStates.choosing_method)
    await callback.message.edit_text(
        t("student_add_choose_method", lang),
        reply_markup=student_add_method_kb(lang, back_cb="stu_add_method:back"),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.in_({"stu_add_cancel", "stu_add:cancel"}))
async def stu_add_cancel_cb(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.from_user and callback.message:
        lang = await get_user_lang(callback.from_user.id)
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
    await callback.answer()


@router.message(
    StateFilter(
        StudentAddStates,
        StudentManageStates,
        _FallbackAttachDeviceStates,
    ),
    F.text.in_({t("btn_cancel", "latn"), t("btn_cancel", "cyrl"), "/cancel"}),
)
async def stu_global_text_cancel(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    is_adm = await _is_admin(user_id)
    await state.clear()
    await message.answer(
        _st("action_cancelled", lang),
        reply_markup=get_main_menu_kb("admin" if is_adm else "teacher", lang),
    )


@router.callback_query(StateFilter(StudentAddStates), F.data.startswith("stu_add_back:"))
async def stu_add_step_back(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _may_add_to(user_id, *await _form_groups(state)):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    target = (callback.data or "").split(":", 1)[1]
    data = await state.get_data()

    if target == "method":
        await state.set_state(StudentAddStates.choosing_method)
        await callback.message.edit_text(
            t("student_add_choose_method", lang),
            reply_markup=student_add_method_kb(lang, back_cb="stu_add_method:back"),
            parse_mode="HTML",
        )
    elif target == "pb_parent_type":
        await state.set_state(StudentAddStates.parent_batch_type)
        await callback.message.edit_text(
            _st("pb_choose_parent_type", lang),
            reply_markup=parent_batch_type_kb(lang),
            parse_mode="HTML",
        )
    elif target == "pb_parent_name":
        await state.set_state(StudentAddStates.parent_batch_name)
        await callback.message.edit_text(
            _st("pb_enter_parent_name", lang, parent_label=_pb_parent_label(data, lang)),
            reply_markup=step_nav_inline_kb(
                lang, back_cb="stu_add_back:pb_parent_type", cancel_cb="stu_add_cancel"
            ),
            parse_mode="HTML",
        )
    elif target == "pb_parent_phone":
        await state.set_state(StudentAddStates.parent_batch_phone)
        await callback.message.edit_text(
            _st(
                "pb_enter_parent_phone",
                lang,
                parent_label=_pb_parent_label(data, lang),
                parent_name=html.escape(data.get("batch_parent_name", "")),
            ),
            reply_markup=step_nav_inline_kb(
                lang,
                back_cb="stu_add_back:pb_parent_name",
                cancel_cb="stu_add_cancel",
            ),
            parse_mode="HTML",
        )
    await callback.answer()


# --- Multi-Child Phone-less Parent Batch Handlers ---


@router.callback_query(
    StateFilter(StudentAddStates.parent_batch_type), F.data.startswith("pb_type:")
)
async def pb_parent_type_selected(callback: CallbackQuery, state: FSMContext) -> None:
    """Step 1: admin picks 🧔 Otasi or 🧕 Onasi BEFORE any parent details are asked."""
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _may_add_to(user_id, *await _form_groups(state)):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    choice = (callback.data or "").split(":", 1)[1].strip()
    if choice not in {"father", "mother"}:
        await callback.answer()
        return
    await state.update_data(batch_parent_type=choice)
    await state.set_state(StudentAddStates.parent_batch_name)
    data = await state.get_data()
    await callback.message.edit_text(
        _st("pb_enter_parent_name", lang, parent_label=_pb_parent_label(data, lang)),
        reply_markup=step_nav_inline_kb(
            lang, back_cb="stu_add_back:pb_parent_type", cancel_cb="stu_add_cancel"
        ),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(StateFilter(StudentAddStates.parent_batch_name))
async def pb_parent_name_entered(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    if not await _may_add_to(user_id, *await _form_groups(state)):
        await state.clear()
        await message.answer(_st("no_permission", lang), parse_mode="HTML")
        return
    parent_name = " ".join((message.text or "").strip().split())
    if not parent_name or len(parent_name) < 2:
        await message.answer(
            _st("pb_invalid_name", lang),
            reply_markup=step_nav_inline_kb(
                lang, back_cb="stu_add_back:pb_parent_type", cancel_cb="stu_add_cancel"
            ),
            parse_mode="HTML",
        )
        return
    await state.update_data(batch_parent_name=parent_name)
    await state.set_state(StudentAddStates.parent_batch_phone)
    pb_data = await state.get_data()
    await message.answer(
        _st(
            "pb_enter_parent_phone",
            lang,
            parent_label=_pb_parent_label(pb_data, lang),
            parent_name=html.escape(parent_name),
        ),
        reply_markup=step_nav_inline_kb(
            lang,
            back_cb="stu_add_back:pb_parent_name",
            cancel_cb="stu_add_cancel",
        ),
        parse_mode="HTML",
    )


@router.message(StateFilter(StudentAddStates.parent_batch_phone))
async def pb_parent_phone_entered(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    if not await _may_add_to(user_id, *await _form_groups(state)):
        await state.clear()
        await message.answer(_st("no_permission", lang), parse_mode="HTML")
        return
    compact = _normalize_phone_input(message.text or "")
    if not compact:
        await message.answer(
            _st("pb_invalid_phone", lang),
            reply_markup=step_nav_inline_kb(
                lang,
                back_cb="stu_add_back:pb_parent_name",
                cancel_cb="stu_add_cancel",
            ),
            parse_mode="HTML",
        )
        return

    await state.update_data(batch_parent_phone=compact, batch_children=[])
    await state.set_state(StudentAddStates.parent_batch_child_name)
    await message.answer(
        _st("pb_enter_child_name", lang, num=1),
        reply_markup=step_nav_inline_kb(
            lang,
            back_cb="stu_add_back:pb_parent_phone",
            cancel_cb="stu_add_cancel",
        ),
        parse_mode="HTML",
    )


@router.message(StateFilter(StudentAddStates.parent_batch_child_name))
async def pb_child_name_entered(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    if not await _may_add_to(user_id, *await _form_groups(state)):
        await state.clear()
        await message.answer(_st("no_permission", lang), parse_mode="HTML")
        return
    child_name = " ".join((message.text or "").strip().split())
    if not child_name or len(child_name) < 2:
        await message.answer(
            _st("pb_invalid_name", lang),
            reply_markup=step_nav_inline_kb(lang, cancel_cb="stu_add_cancel"),
            parse_mode="HTML",
        )
        return
    _, groups = await _get_role_and_groups(user_id)
    if not groups:
        await state.clear()
        await message.answer(_st("no_groups", lang), parse_mode="HTML")
        return

    await state.update_data(pb_pending_child_name=child_name)
    await state.set_state(StudentAddStates.parent_batch_child_group)
    await message.answer(
        _st("pb_select_child_group", lang, child_name=html.escape(child_name)),
        reply_markup=groups_inline_kb(
            groups, "pb_grp", lang, include_back=True, include_cancel=True
        ),
        parse_mode="HTML",
    )


@router.callback_query(
    StateFilter(StudentAddStates.parent_batch_child_group),
    F.data.startswith("pb_grp:"),
)
async def pb_child_group_selected(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _may_add_to(user_id, *await _form_groups(state)):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    val = (callback.data or "").split(":", 1)[1].strip()
    data = await state.get_data()

    if val == "__cancel__":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return
    if val == "__back__":
        num = len(data.get("batch_children", [])) + 1
        await state.set_state(StudentAddStates.parent_batch_child_name)
        await callback.message.edit_text(
            _st("pb_enter_child_name", lang, num=num),
            reply_markup=step_nav_inline_kb(lang, cancel_cb="stu_add_cancel"),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    child_name = str(data.get("pb_pending_child_name") or "").strip()
    if not child_name:
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
        await callback.answer()
        return

    if not await _may_add_to(user_id, val):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return

    children = list(data.get("batch_children", []))
    children.append({"full_name": child_name, "group_name": val})
    await state.update_data(batch_children=children, pb_pending_child_name=None)
    await state.set_state(StudentAddStates.parent_batch_add_more)

    children_lines = "\n".join(
        f"{idx}. <b>{html.escape(c['full_name'])}</b> — 📚 <b>{html.escape(c['group_name'])}</b>"
        for idx, c in enumerate(children, start=1)
    )
    await callback.message.edit_text(
        _st(
            "pb_added_list",
            lang,
            parent_label=_pb_parent_label(data, lang),
            parent_name=html.escape(data.get("batch_parent_name", "")),
            parent_phone=_format_clickable_phone(
                data.get("batch_parent_phone", ""), "—"
            ),
            children_lines=children_lines,
        ),
        reply_markup=parent_batch_more_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentAddStates.parent_batch_add_more),
    F.data.startswith("parent_batch:"),
)
async def pb_add_more_or_finish(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _may_add_to(user_id, *await _form_groups(state)):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    action = (callback.data or "").split(":", 1)[1].strip()
    data = await state.get_data()
    children = list(data.get("batch_children", []))

    if action == "more":
        await state.set_state(StudentAddStates.parent_batch_child_name)
        await callback.message.edit_text(
            _st("pb_enter_child_name", lang, num=len(children) + 1),
            reply_markup=step_nav_inline_kb(lang, cancel_cb="stu_add_cancel"),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if action == "finish":
        if not children:
            await state.clear()
            await callback.message.edit_text(t("error_generic", lang))
            await callback.answer()
            return
        await state.update_data(batch_enroll_modes={})
        if await _pb_ask_next_enroll_choice(callback, state, lang):
            await callback.answer()
            return
        await _pb_finish_creation(callback, state, lang)
        await callback.answer()


async def _form_groups(state: FSMContext) -> list[str]:
    """Every group the running add-student form is about to write into."""
    data = await state.get_data()
    names = [str(c.get("group_name") or "") for c in data.get("batch_children") or []]
    return [n for n in [str(data.get("group_name") or ""), *names] if n]


async def _pb_children_needing_choice(
    children: list[dict[str, Any]], modes: dict[str, str]
) -> list[tuple[int, dict[str, Any], dict[str, Any]]]:
    """[(index, child, elapsed_info)] of children whose group already has elapsed lessons."""
    sheets = get_sheets_manager()
    cache: dict[str, dict[str, Any]] = {}
    pending: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for idx, child in enumerate(children):
        if str(idx) in modes:
            continue
        group_name = str(child.get("group_name") or "").strip()
        if group_name not in cache:
            cache[group_name] = await group_start.load_start_info(sheets, group_name)
        if group_start.needs_start_choice(cache[group_name]):
            pending.append((idx, child, cache[group_name]))
    return pending


async def _pb_ask_next_enroll_choice(
    callback: CallbackQuery, state: FSMContext, lang: str
) -> bool:
    """Shows the 📚 / 🆕 choice for the next child that needs one; False when none left."""
    data = await state.get_data()
    children = list(data.get("batch_children", []))
    modes = dict(data.get("batch_enroll_modes") or {})
    pending = await _pb_children_needing_choice(children, modes)
    if not pending:
        return False
    idx, child, info = pending[0]
    await state.update_data(batch_enroll_idx=idx)
    await state.set_state(StudentAddStates.parent_batch_enroll_choice)
    await callback.message.edit_text(
        group_start.start_choice_text(
            info,
            str(child.get("group_name") or ""),
            str(child.get("full_name") or ""),
            lang,
        ),
        reply_markup=enroll_choice_kb(
            "pb_enroll:full", "pb_enroll:new", lang
        ),
        parse_mode="HTML",
    )
    return True


@router.callback_query(
    StateFilter(StudentAddStates.parent_batch_enroll_choice),
    F.data.startswith("pb_enroll:"),
)
async def pb_enroll_choice_selected(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _may_add_to(user_id, *await _form_groups(state)):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    mode = (callback.data or "").split(":", 1)[1].strip()
    if mode not in {"full", "new"}:
        await callback.answer()
        return
    data = await state.get_data()
    modes = dict(data.get("batch_enroll_modes") or {})
    idx = data.get("batch_enroll_idx")
    if idx is None:
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
        await callback.answer()
        return
    modes[str(idx)] = mode
    await state.update_data(batch_enroll_modes=modes, batch_enroll_idx=None)
    if await _pb_ask_next_enroll_choice(callback, state, lang):
        await callback.answer()
        return
    await _pb_finish_creation(callback, state, lang)
    await callback.answer()


def _family_link_after_add_kb(
    created: list[tuple[str, str]], lang: str
) -> InlineKeyboardMarkup:
    """[ 🔗 Qarindoshiga biriktirish ] | [ ✅ Tayyor (Keyinroq) ] after ➕ Talaba qo‘shish."""
    from app.services.fin_texts import ft as fin_ft

    rows: list[list[InlineKeyboardButton]] = []
    for sid, name in created:
        label = fin_ft("fam_btn_link", lang)
        if len(created) > 1:
            label = f"{label}: {name[:24]}"
        rows.append([
            InlineKeyboardButton(text=label, callback_data=f"fam:start:{sid}"),
            InlineKeyboardButton(
                text=_st("btn_legacy_add_after", lang), callback_data=f"legacy:add:{sid}"
            ),
        ])
    rows.append([InlineKeyboardButton(text=fin_ft("fam_btn_later", lang), callback_data="fam:later")])
    if len(created) == 1 and rows:
        # [ 🔗 Qarindoshiga biriktirish | ✅ Tayyor (Keyinroq) ] + [ ➕ Eski qarz qo‘shish ]
        rows = [[rows[0][0], rows[1][0]], [rows[0][1]]]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _pb_finish_creation(
    callback: CallbackQuery, state: FSMContext, lang: str
) -> None:
    data = await state.get_data()
    children = list(data.get("batch_children", []))
    modes: dict[str, str] = dict(data.get("batch_enroll_modes") or {})
    parent_name = str(data.get("batch_parent_name") or "").strip()
    parent_phone = str(data.get("batch_parent_phone") or "").strip()
    parent_type = _pb_parent_type(data)
    is_mother = parent_type == "mother"
    sheets = get_sheets_manager()
    user_id = callback.from_user.id
    if not await _may_add_to(user_id, *[str(c.get("group_name") or "") for c in children]):
        await state.clear()
        await callback.message.edit_text(_st("no_permission", lang), parse_mode="HTML")
        return
    is_admin = await _is_admin(user_id)

    try:
        await asyncio.to_thread(_ensure_extended_student_headers_sync)
        created_ids: list[str] = []
        created_lines: list[str] = []
        for idx, child in enumerate(children, start=1):
            new_stu = await sheets.a_add_student(
                full_name=child["full_name"],
                group_name=child["group_name"],
                student_phone="Yo'q",
                student_tg="",
                parent_phone=parent_phone,
                status="O'qiyapti",
                # Strict column routing: a mother is NEVER stored as Otasi_*.
                father_name="" if is_mother else parent_name,
                father_phone="" if is_mother else parent_phone,
                mother_name=parent_name if is_mother else "",
                mother_phone=parent_phone if is_mother else "",
            )
            sid = str(new_stu.get("Talaba_ID") or "").strip()
            if not sid:
                continue
            created_ids.append(sid)
            enroll = await sheets.a_enroll_student_in_active_cycle(
                child["group_name"],
                sid,
                child["full_name"],
                modes.get(str(idx - 1)),
            )
            schedule_group_initial_notice(callback.bot, child["group_name"])
            line = (
                f"{idx}. <b>{html.escape(child['full_name'])}</b> "
                f"(<code>{html.escape(sid)}</code>) — 📚 <b>{html.escape(child['group_name'])}</b>"
            )
            if enroll.get("mode") == "full" and group_start.needs_start_choice(enroll):
                line += "\n   " + t(
                    "enroll_result_full",
                    lang,
                    marked=int(enroll.get("marked") or 0),
                    amount=format_uzs(
                            await get_group_monthly_fee(sheets, child["group_name"])
                        ),
                ).replace("\n", "\n   ")
            elif enroll.get("mode") == "new" and group_start.needs_start_choice(enroll):
                line += "\n   " + t(
                    "enroll_result_new",
                    lang,
                    remaining=int(enroll.get("remaining_lessons") or 0),
                    amount=format_uzs(int(enroll.get("custom_amount") or 0)),
                ).replace("\n", "\n   ")
            created_lines.append(line)

        if not created_ids:
            await state.clear()
            await callback.message.edit_text(t("error_generic", lang))
            return

        invite_code = secrets.token_hex(5).upper()
        await create_parent_batch_invite(
            invite_code=invite_code,
            parent_name=parent_name,
            parent_phone=parent_phone,
            student_ids=created_ids,
            parent_type=parent_type,
        )

        bot_info = await callback.bot.get_me()
        await state.clear()
        text = _st(
            "pb_finished",
            lang,
            parent_label=_pb_parent_label(data, lang),
            parent_name=html.escape(parent_name),
            parent_phone=_format_clickable_phone(parent_phone, "—"),
            children_lines="\n".join(created_lines),
            bot_username=bot_info.username,
            invite_code=invite_code,
        )
        if len(created_ids) == 1:
            text += _st(
                "pb_single_direct_link",
                lang,
                bot_username=bot_info.username,
                student_id=created_ids[0],
            )
        await callback.message.edit_text(
            text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            # 🔗 family link and old debts stay Admin tools.
            reply_markup=_family_link_after_add_kb(
                [(sid, str(children[i]["full_name"]) if i < len(children) else sid)
                 for i, sid in enumerate(created_ids)],
                lang,
            ) if is_admin else InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text=teacher_contacts.tx("back", lang), callback_data=teacher_contacts.BACK
                )
            ]]),
        )
    except Exception:
        logger.exception("Error finishing parent_batch student creation")
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))




# ======================================================================
# 2. ATTACH DEVICE / INVITE LINK LATER (attach_stu_device:{student_id})
# ======================================================================


@router.callback_query(F.data.startswith("attach_stu_device:"))
async def cb_attach_student_device(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    sid = (callback.data or "").split(":", 1)[1].strip()
    sheets = get_sheets_manager()

    try:
        student = await sheets.a_get_student_by_id(sid)
    except Exception:
        logger.exception("Error fetching student %s in attach_stu_device", sid)
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    if not student:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    if not await _can_manage_student_device(user_id, student):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return

    full_name = str(student.get("F.I.O.") or "").strip() or sid
    group_name = str(student.get("Guruh") or "").strip() or "—"

    await state.update_data(attach_student_id=sid)
    await state.set_state(ATTACH_DEVICE_PHONE_STATE)
    await callback.message.edit_text(
        _st(
            "attach_device_prompt",
            lang,
            full_name=html.escape(full_name),
            student_id=html.escape(sid),
            group=html.escape(group_name),
        ),
        reply_markup=_attach_device_kb(sid, lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("attach_stu_back:"))
async def cb_attach_student_device_back(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    sid = (callback.data or "").split(":", 1)[1].strip()
    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student:
        await state.clear()
        await callback.answer()
        return
    if not await _can_manage_student_device(user_id, student):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    await state.update_data(student_id=sid)
    await state.set_state(StudentManageStates.viewing_student)
    await callback.message.edit_text(
        await _format_student_card_full(student, lang, viewer_user_id=user_id),
        reply_markup=student_actions_kb(
            sid,
            student.get("Status", "O'qiyapti"),
            lang,
        ),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("attach_stu_skip:"))
async def cb_attach_student_device_skip(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    sid = (callback.data or "").split(":", 1)[1].strip()
    sheets = get_sheets_manager()

    try:
        student = await sheets.a_get_student_by_id(sid)
        if not student:
            await state.clear()
            await callback.answer(t("error_generic", lang), show_alert=True)
            return
        if not await _can_manage_student_device(user_id, student):
            await state.clear()
            await callback.answer(_st("no_permission", lang), show_alert=True)
            return

        updated = await _attach_student_device_safe(sid, new_phone=None)
        final_student = updated or student
        full_name = str(final_student.get("F.I.O.") or "").strip() or sid
        phone_disp = str(final_student.get("Talaba_Tel") or "").strip() or _st(
            "none_val", lang
        )

        bot_info = await callback.bot.get_me()
        await state.clear()
        await callback.message.edit_text(
            _st(
                "attach_device_ready",
                lang,
                full_name=html.escape(full_name),
                student_id=html.escape(sid),
                phone=html.escape(phone_disp),
                bot_username=bot_info.username,
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception:
        logger.exception("Error skipping phone in attach_stu_device for %s", sid)
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
    await callback.answer()


@router.message(StateFilter(ATTACH_DEVICE_PHONE_STATE))
async def msg_attach_student_device_phone(
    message: Message, state: FSMContext
) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    data = await state.get_data()
    sid = str(data.get("attach_student_id") or "").strip()
    if not sid:
        await state.clear()
        await message.answer(t("error_generic", lang))
        return

    sheets = get_sheets_manager()
    try:
        student = await sheets.a_get_student_by_id(sid)
        if not student:
            await state.clear()
            await message.answer(t("error_generic", lang))
            return
        if not await _can_manage_student_device(user_id, student):
            await state.clear()
            await message.answer(_st("no_permission", lang), parse_mode="HTML")
            return

        normalized_phone = _normalize_phone_input(message.text or "")
        if not normalized_phone:
            await message.answer(
                _st("attach_device_invalid_phone", lang),
                reply_markup=_attach_device_kb(sid, lang),
                parse_mode="HTML",
            )
            return

        updated = await _attach_student_device_safe(sid, new_phone=normalized_phone)
        final_student = updated or student
        full_name = str(final_student.get("F.I.O.") or "").strip() or sid

        bot_info = await message.bot.get_me()
        await state.clear()
        await message.answer(
            _st(
                "attach_device_ready",
                lang,
                full_name=html.escape(full_name),
                student_id=html.escape(sid),
                phone=html.escape(normalized_phone),
                bot_username=bot_info.username,
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception:
        logger.exception("Error attaching phone in attach_stu_device for %s", sid)
        await state.clear()
        await message.answer(t("error_generic", lang))


async def execute_student_field_update(
    sid: str, field_name: str, new_val: str
) -> Optional[dict[str, Any]]:
    """
    "✏️ Tahrirlash" core shared by the inline editor and the AI assistant:
    updates Baza_Talabalar, syncs the change into every {Group}_{Year} sheet
    and (for F.I.O.) the student's SQLite user name. Returns the fresh row.
    """
    if field_name == "Talaba_TG" and new_val and not new_val.startswith("@"):
        new_val = f"@{new_val}"

    sheets = get_sheets_manager()
    await asyncio.to_thread(_ensure_extended_student_headers_sync)
    student_before = await sheets.a_get_student_by_id(sid)
    old_fio = (
        str(student_before.get("F.I.O.") or "").strip() if student_before else ""
    )

    updates: dict[str, Any] = {field_name: new_val}
    if field_name == "Otasi_Tel" and student_before:
        if not str(student_before.get("OtaOna_Tel") or "").strip():
            updates["OtaOna_Tel"] = new_val

    await asyncio.to_thread(sheets.update_student, sid, updates)
    new_fio = new_val if field_name == "F.I.O." else old_fio
    await sheets.a_sync_student_across_all_sheets(
        sid,
        old_fio=old_fio,
        new_fio=new_fio,
        updated_fields=updates,
    )

    if field_name == "F.I.O." and student_before:
        stu_cid_str = str(student_before.get("Talaba_Chat_ID") or "").strip()
        if stu_cid_str.isdigit():
            try:
                async with db_connect(DB_PATH) as db:
                    await db.execute(
                        "UPDATE users SET full_name = ? WHERE telegram_id = ?;",
                        (new_val, int(stu_cid_str)),
                    )
                    await db.commit()
            except Exception:
                pass

    return await sheets.a_get_student_by_id(sid)


async def _apply_start_choice_safe(
    sheets: Any,
    group_name: str,
    sid: str,
    mode: Optional[str],
    info: dict[str, Any],
    prorate: bool,
    lang: str,
) -> str:
    """Applies 📅 / 🆕 after the student was moved; the text for the Admin.

    The move itself is already saved, so a failure here is reported, not raised.
    """
    try:
        result = await sheets.a_apply_start_choice(group_name, sid, mode, info, prorate=prorate)
    except Exception:
        logger.exception("Start choice failed for %s in %s", sid, group_name)
        return t("start_mark_failed", lang) if mode else ""
    return group_start.start_result_lines(result, lang)


async def _ask_transfer_start(
    callback: CallbackQuery,
    state: FSMContext,
    lang: str,
    *,
    flow: str,
    sid: str,
    group_name: str,
    student_name: str,
) -> bool:
    """
    Shows 📅 Oy boshidan / 🆕 Bugundan / ❌ when the target group already has
    held lessons; False (nothing shown) otherwise. ``flow``: move | dual | restore.
    """
    info = await group_start.load_start_info(get_sheets_manager(), group_name)
    if not group_start.needs_start_choice(info):
        return False
    await state.update_data(start_flow=flow, start_sid=sid, start_group=group_name)
    await state.set_state(StudentManageStates.choosing_start)
    await callback.message.edit_text(
        group_start.start_choice_text(info, group_name, student_name, lang),
        reply_markup=group_start.transfer_start_kb(lang),
        parse_mode="HTML",
    )
    return True


@router.callback_query(
    StateFilter(StudentManageStates.choosing_start), F.data.startswith("transfer_start:")
)
async def cb_transfer_start_selected(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    choice = (callback.data or "").split(":", 1)[1]
    if choice == "cancel":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return
    mode = group_start.START_MODES.get(choice)
    data = await state.get_data()
    flow = str(data.get("start_flow") or "")
    sid = str(data.get("start_sid") or "").strip()
    group_name = str(data.get("start_group") or "").strip()
    if not mode or not sid or not group_name:
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
        await callback.answer()
        return
    if flow == "restore":
        await _finish_restore(callback, state, lang, sid, group_name, mode)
    else:
        await _finish_transfer(callback, state, lang, sid, group_name, flow == "dual", mode)


async def execute_student_transfer(
    bot: Any,
    user_id: int,
    lang: str,
    sid: str,
    target_group: str,
    keep_in_old_group: bool,
    start_mode: Optional[str] = None,
) -> dict[str, Any]:
    """
    "🔄 Guruhni o‘zgartirish" core (inline flow + AI assistant): transfer or
    dual-enroll in Sheets, start the new group's initial notice timer, sync the
    student across sheets and notify the student, father, mother, the new and
    (on a move) the old teacher. ``start_mode``: "full" (📅 Oy boshidan) / "new"
    (🆕 Bugundan) / None (no held lesson yet). A move never changes what the
    student owes; a second group is a new enrollment and is billed like one.
    Returns {"ok", "admin_notice", ...}.
    """
    sheets = get_sheets_manager()
    start_info = await group_start.load_start_info(sheets, target_group)
    try:
        result = await sheets.a_transfer_or_enroll_student(
            sid, target_group, keep_in_old_group
        )
    except Exception:
        logger.exception("Error transferring student %s to %s", sid, target_group)
        return {"ok": False}

    old_group = result["old_group"]
    new_group = result["new_group"]
    new_student_id = result["new_student_id"]
    updated_student = result["student"]
    student_name = str(updated_student.get("F.I.O.") or "").strip()
    start_note = await _apply_start_choice_safe(
        sheets, new_group, new_student_id, start_mode, start_info, keep_in_old_group, lang
    )
    schedule_group_initial_notice(bot, new_group)

    await sheets.a_sync_student_across_all_sheets(
        new_student_id,
        old_fio=student_name,
        new_fio=student_name,
        updated_fields={"Guruh": new_group},
    )

    stu_cid_str = str(updated_student.get("Talaba_Chat_ID") or "").strip()
    if stu_cid_str.isdigit() and int(stu_cid_str) != user_id:
        try:
            s_cid = int(stu_cid_str)
            s_lang = await get_user_lang(s_cid)
            s_key = (
                "stu_transfer_notify_dual_student"
                if keep_in_old_group
                else "stu_transfer_notify_move_student"
            )
            await bot.send_message(
                chat_id=s_cid,
                text=t(
                    s_key,
                    s_lang,
                    student_name=html.escape(student_name),
                    old_group=html.escape(old_group),
                    new_group=html.escape(new_group),
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

    notified_parents: set[int] = set()
    father_cid_str = str(updated_student.get("Otasi_Chat_ID") or "").strip()
    if father_cid_str.isdigit() and int(father_cid_str) != user_id:
        f_cid = int(father_cid_str)
        notified_parents.add(f_cid)
        try:
            f_lang = await get_user_lang(f_cid)
            f_name = (
                str(updated_student.get("Otasi_FIO") or "").strip()
                or t("parent_label_father", f_lang)
            )
            f_key = (
                "stu_transfer_notify_dual_father"
                if keep_in_old_group
                else "stu_transfer_notify_move_father"
            )
            await bot.send_message(
                chat_id=f_cid,
                text=t(
                    f_key,
                    f_lang,
                    parent_name=html.escape(f_name),
                    student_name=html.escape(student_name),
                    old_group=html.escape(old_group),
                    new_group=html.escape(new_group),
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

    mother_cid_str = str(updated_student.get("Onasi_Chat_ID") or "").strip()
    if mother_cid_str.isdigit() and int(mother_cid_str) != user_id:
        m_cid = int(mother_cid_str)
        if m_cid not in notified_parents:
            notified_parents.add(m_cid)
            try:
                m_lang = await get_user_lang(m_cid)
                m_name = (
                    str(updated_student.get("Onasi_FIO") or "").strip()
                    or t("parent_label_mother", m_lang)
                )
                m_key = (
                    "stu_transfer_notify_dual_mother"
                    if keep_in_old_group
                    else "stu_transfer_notify_move_mother"
                )
                await bot.send_message(
                    chat_id=m_cid,
                    text=t(
                        m_key,
                        m_lang,
                        parent_name=html.escape(m_name),
                        student_name=html.escape(student_name),
                        old_group=html.escape(old_group),
                        new_group=html.escape(new_group),
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass

    legacy_parent_cid_str = str(
        updated_student.get("OtaOna_Chat_ID") or ""
    ).strip()
    if legacy_parent_cid_str.isdigit() and int(legacy_parent_cid_str) != user_id:
        p_cid = int(legacy_parent_cid_str)
        if p_cid not in notified_parents:
            try:
                p_lang = await get_user_lang(p_cid)
                p_key = (
                    "stu_transfer_notify_dual_father"
                    if keep_in_old_group
                    else "stu_transfer_notify_move_father"
                )
                await bot.send_message(
                    chat_id=p_cid,
                    text=t(
                        p_key,
                        p_lang,
                        parent_name=t("role_parent", p_lang),
                        student_name=html.escape(student_name),
                        old_group=html.escape(old_group),
                        new_group=html.escape(new_group),
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass

    new_grp_obj = await sheets.a_get_group(new_group)
    new_t_cid_str = (
        str(new_grp_obj.get("Ustoz_Chat_ID") or "").strip()
        if new_grp_obj
        else ""
    )
    if new_t_cid_str.isdigit() and int(new_t_cid_str) != user_id:
        try:
            nt_cid = int(new_t_cid_str)
            nt_lang = await get_user_lang(nt_cid)
            await bot.send_message(
                chat_id=nt_cid,
                text=t(
                    "stu_transfer_notify_new_teacher",
                    nt_lang,
                    new_group=html.escape(new_group),
                    student_name=html.escape(student_name),
                    student_id=html.escape(new_student_id),
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass

    if not keep_in_old_group and old_group:
        old_grp_obj = await sheets.a_get_group(old_group)
        old_t_cid_str = (
            str(old_grp_obj.get("Ustoz_Chat_ID") or "").strip()
            if old_grp_obj
            else ""
        )
        if (
            old_t_cid_str.isdigit()
            and int(old_t_cid_str) != user_id
            and old_t_cid_str != new_t_cid_str
        ):
            try:
                ot_cid = int(old_t_cid_str)
                ot_lang = await get_user_lang(ot_cid)
                await bot.send_message(
                    chat_id=ot_cid,
                    text=t(
                        "stu_transfer_notify_old_teacher_moved",
                        ot_lang,
                        student_name=html.escape(student_name),
                        old_group=html.escape(old_group),
                        new_group=html.escape(new_group),
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass

    if keep_in_old_group:
        admin_notice = t(
            "stu_transfer_success_dual_admin",
            lang,
            student_name=html.escape(student_name),
            old_group=html.escape(old_group),
            new_group=html.escape(new_group),
            new_student_id=html.escape(new_student_id),
        )
    else:
        admin_notice = t(
            "stu_transfer_success_move_admin",
            lang,
            student_name=html.escape(student_name),
            student_id=html.escape(new_student_id),
            old_group=html.escape(old_group),
            new_group=html.escape(new_group),
        )
    if start_note:
        admin_notice += f"\n\n{start_note}"

    return {
        "ok": True,
        "admin_notice": admin_notice,
        "new_student_id": new_student_id,
        "new_group": new_group,
        "old_group": old_group,
        "student": updated_student,
    }


async def execute_student_delete(
    user_id: int, actor_name: str, lang: str, sid: str
) -> str:
    """
    "🗑 Talabani o‘chirish" core (inline flow + AI assistant): full Google
    Sheets purge (Baza_Talabalar + every {Group}_{Year}), prorated overrides,
    Audit_Log, SQLite purge incl. orphaned parents. Returns the result text.
    """
    sheets = get_sheets_manager()
    student_before = await sheets.a_get_student_by_id(sid)
    # Sheets purge (Baza_Talabalar + every {Group}_{Year} worksheet); the
    # returned payload says which parents are left without any child.
    payload = await sheets.a_purge_student_completely(sid)
    if payload.get("deleted"):
        del_name = str(payload.get("student_name") or sid)
        del_group = str((student_before or {}).get("Guruh") or "").strip() or "—"
        try:
            await database.delete_cycle_overrides(student_id=sid)
        except Exception:
            logger.exception("Could not drop prorated overrides of %s", sid)
        await log_audit_event(
            actor_id=user_id,
            action=AUDIT_STUDENT_DELETED,
            target=f"{del_name} ({payload.get('student_id') or sid}) | {del_group}",
            details=(
                f"Talaba: {del_name}; Guruh: {del_group}; "
                f"O'chirilgan sikl qatorlari: {int(payload.get('removed_cycle_rows') or 0)}"
            ),
            actor_name=actor_name or "",
        )
        stu_cid = payload.get("student_chat_id")
        # A student with another enrollment (same chat id) keeps the student role.
        purge_stu_cid = None if payload.get("student_has_other_enrollments") else stu_cid
        db_result = await database.purge_student_and_orphaned_parents(
            str(payload.get("student_id") or sid),
            purge_stu_cid,
            list(payload.get("orphaned_parent_chat_ids") or []),
        )
        # Re-point still-valid users (remaining enrollments / other children).
        await _cleanup_deleted_student_sqlite(sid, student_before)
        state_key = {
            "deleted": "purge_state_deleted",
            "updated": "purge_state_updated",
        }.get(str(db_result.get("student_user")), "purge_state_none")
        parents_purged = sum(
            1 for v in (db_result.get("parents") or {}).values() if v == "deleted"
        )
        return _st(
                "deleted_purged",
                lang,
                full_name=html.escape(str(payload.get("student_name") or sid)),
                student_id=html.escape(str(payload.get("student_id") or sid)),
                cycle_rows=int(payload.get("removed_cycle_rows") or 0),
                student_state=_st(state_key, lang),
                parents_purged=parents_purged,
            )
    return t("error_generic", lang)


# ======================================================================
# 3. MANAGE EXISTING STUDENTS (Admin Unrestricted Visibility: Status, Edit, Transfer, Links, Delete)
# ======================================================================


@router.callback_query(
    StateFilter(StudentManageStates.selecting_group), F.data.startswith("stu_mng_grp:")
)
async def stu_mng_group_selected(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    group_name = (callback.data or "").split(":", 1)[1]

    if group_name == "__cancel__":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return
    if group_name == "__back__":
        await state.clear()
        await callback.message.edit_text(
            _st("root_title", lang),
            reply_markup=student_root_menu_kb(lang),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    sheets = get_sheets_manager()
    students = await asyncio.to_thread(
        sheets.get_all_students, group_name=group_name, active_only=False
    )
    if not students:
        _, groups = await _get_role_and_groups(
            user_id, include_unlisted_student_groups=True
        )
        await callback.message.edit_text(
            _st("no_students_in_group", lang, group=html.escape(group_name)),
            reply_markup=groups_inline_kb(
                groups, "stu_mng_grp", lang, include_back=True, include_cancel=True
            ),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    await state.update_data(group_name=group_name)
    await state.set_state(StudentManageStates.selecting_student)
    await callback.message.edit_text(
        _st("select_student", lang, group=html.escape(group_name)),
        reply_markup=students_list_kb(
            students, "stu_sel", lang, include_back=True, include_cancel=True
        ),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentManageStates.selecting_student), F.data.startswith("stu_sel:")
)
async def stu_mng_student_selected(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 1)[1]

    if sid == "__cancel__":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return
    if sid == "__back__":
        _, groups = await _get_role_and_groups(
            user_id, include_unlisted_student_groups=True
        )
        await state.set_state(StudentManageStates.selecting_group)
        await callback.message.edit_text(
            _st("select_group_manage", lang),
            reply_markup=groups_inline_kb(
                groups, "stu_mng_grp", lang, include_back=True, include_cancel=True
            ),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    await state.update_data(student_id=sid)
    await state.set_state(StudentManageStates.viewing_student)
    await callback.message.edit_text(
        await _format_student_card_full(student, lang, viewer_user_id=user_id),
        reply_markup=student_actions_kb(
            sid,
            student.get("Status", "O'qiyapti"),
            lang,
        ),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentManageStates.viewing_student), F.data.startswith("stu_act:")
)
async def stu_mng_action_clicked(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    parts = (callback.data or "").split(":")
    action = parts[1]

    if action == "cancel":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return
    if action == "back":
        group_name = (await state.get_data()).get("group_name", "")
        students = await asyncio.to_thread(
            get_sheets_manager().get_all_students,
            group_name=group_name,
            active_only=False,
        )
        await state.set_state(StudentManageStates.selecting_student)
        await callback.message.edit_text(
            _st("select_student", lang, group=html.escape(group_name)),
            reply_markup=students_list_kb(
                students, "stu_sel", lang, include_back=True, include_cancel=True
            ),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    sid = parts[2]
    sheets = get_sheets_manager()
    student = await sheets.a_get_student_by_id(sid)
    if not student:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return

    if action == "status":
        old_fio = str(student.get("F.I.O.") or "").strip()
        new_status = (
            "O'qimayapti" if student.get("Status") == "O'qiyapti" else "O'qiyapti"
        )
        reserve_note = ""
        cap = None
        if new_status == "O'qimayapti":
            # Move to "Zahira guruhi": remove from old {Group}_{Year} sheets,
            # keep the Baza_Talabalar row, save Sobiq_Guruh / Izoh, notify
            # the student AND parent(s).
            try:
                async with undo.capture(student_id=sid) as cap:
                    move_res = await sheets.a_move_student_to_reserve(sid)
            except Exception:
                logger.exception("Failed moving student %s to reserve", sid)
                await callback.answer(t("error_generic", lang), show_alert=True)
                return
            old_group = str(move_res.get("old_group") or "").strip() or "—"
            await log_audit_event(
                actor_id=user_id,
                action=AUDIT_STUDENT_TO_RESERVE,
                target=f"{old_fio or sid} ({sid}) | {old_group}",
                details=f"Talaba: {old_fio or sid}; Eski guruh: {old_group}",
                actor_name=callback.from_user.full_name or "",
            )
            stu_sent, par_sent = await _notify_reserve_move(
                callback.bot, move_res.get("student") or student, old_group, user_id
            )
            reserve_note = _st(
                "moved_to_reserve_detail",
                lang,
                full_name=html.escape(old_fio or sid),
                old_group=html.escape(old_group),
                stu_sent=stu_sent,
                par_sent=par_sent,
            )
        else:
            cur_group = str(student.get("Guruh") or "").strip()
            sobiq = str(student.get("Sobiq_Guruh") or "").strip()
            restored = False
            if cur_group.lower() == RESERVE_GROUP_NAME.lower() and sobiq:
                if await sheets.a_get_group(sobiq):
                    if await _ask_transfer_start(
                        callback, state, lang, flow="restore", sid=sid,
                        group_name=sobiq, student_name=old_fio or sid,
                    ):
                        await callback.answer()
                        return
                    try:
                        async with undo.capture(student_id=sid) as cap:
                            restored_stu, _note = await execute_restore(
                                sheets, sid, sobiq, None, lang
                            )
                        restored = True
                    except Exception:
                        logger.exception("Failed restoring %s to %s", sid, sobiq)
                    else:
                        await log_audit_event(
                            actor_id=user_id,
                            action=AUDIT_STUDENT_RESTORED,
                            target=f"{old_fio or sid} ({sid}) | {sobiq}",
                            details=f"Talaba: {old_fio or sid}; Guruh: {sobiq}",
                            actor_name=callback.from_user.full_name or "",
                        )
                        try:
                            await _notify_restore_from_reserve(
                                callback.bot,
                                restored_stu or student,
                                str((restored_stu or {}).get("Guruh") or sobiq).strip(),
                                user_id,
                            )
                        except Exception:
                            logger.exception("Restore notice failed for %s", sid)
            if not restored:
                await asyncio.to_thread(
                    sheets.update_student, sid, {"Status": new_status}
                )
                await sheets.a_sync_student_across_all_sheets(
                    sid,
                    old_fio=old_fio,
                    new_fio=old_fio,
                    updated_fields={"Status": new_status},
                )
        student = await sheets.a_get_student_by_id(sid)
        card_text = await _format_student_card_full(
            student, lang, viewer_user_id=user_id
        )
        if reserve_note:
            card_text = f"{reserve_note}\n\n{card_text}"
        token = undo.register(
            cap, "reserve", user_id,
            {"target": f"{old_fio or sid} ({sid})", "target_html": html.escape(old_fio or sid)},
        ) if cap is not None else None
        await callback.message.edit_text(
            card_text,
            reply_markup=with_undo(student_actions_kb(
                sid,
                new_status,
                lang,
            ), token, lang),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        await callback.answer(
            _st("moved_to_reserve", lang)
            if new_status == "O'qimayapti"
            else _st("updated_ok", lang),
            show_alert=(new_status == "O'qimayapti"),
        )
    elif action == "legacy_add":
        await state.update_data(
            legacy_sid=sid,
            legacy_name=str(student.get("F.I.O.") or sid),
            legacy_group=str(student.get("Guruh") or "").strip(),
            legacy_sobiq=str(student.get("Sobiq_Guruh") or "").strip(),
        )
        await state.set_state(LegacyDebtStates.entering_label)
        await callback.message.edit_text(
            _st(
                "legacy_enter_label",
                lang,
                full_name=html.escape(str(student.get("F.I.O.") or sid)),
            ),
            reply_markup=_legacy_nav_kb(lang),
            parse_mode="HTML",
        )
        await callback.answer()
    elif action == "legacy_list":
        await _show_legacy_list(callback.message, sid, lang, edit=True)
        await callback.answer()
    elif action == "edit":
        await state.set_state(StudentManageStates.editing_field)
        await callback.message.edit_text(
            _st("choose_edit_field", lang),
            reply_markup=student_edit_fields_kb(sid, lang),
            parse_mode="HTML",
        )
        await callback.answer()
    elif action == "links":
        bot_info = await callback.bot.get_me()
        stu_phone_raw = str(student.get("Talaba_Tel") or "").strip().lower()
        link_key = (
            "links_card_parent_only"
            if (stu_phone_raw in NO_PHONE_VALUES and not _student_has_device(student))
            else "links_card"
        )
        await callback.message.answer(
            _st(
                link_key,
                lang,
                full_name=html.escape(str(student.get("F.I.O.") or "")),
                student_id=html.escape(sid),
                bot_username=bot_info.username,
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        await callback.answer()
    elif action == "delete":
        await state.set_state(StudentManageStates.confirming_delete)
        await callback.message.edit_text(
            _st(
                "confirm_delete",
                lang,
                full_name=html.escape(str(student.get("F.I.O.") or "")),
                student_id=html.escape(sid),
            ),
            reply_markup=confirm_delete_student_kb(sid, lang),
            parse_mode="HTML",
        )
        await callback.answer()


@router.callback_query(F.data == "stu_act:cancel")
async def stu_mng_global_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.from_user and callback.message:
        lang = await get_user_lang(callback.from_user.id)
        await state.clear()
        try:
            await callback.message.edit_text(_st("action_cancelled", lang))
        except Exception:
            pass
    await callback.answer()


@router.callback_query(
    StateFilter(
        StudentManageStates.editing_field,
        StudentManageStates.entering_new_value,
        StudentManageStates.selecting_new_group,
    ),
    F.data.startswith("stu_field_back:"),
)
async def stu_edit_field_back(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 1)[1]
    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student:
        await state.clear()
        await callback.answer()
        return
    await state.set_state(StudentManageStates.viewing_student)
    await callback.message.edit_text(
        _format_student_card(student, lang, viewer_user_id=user_id),
        reply_markup=student_actions_kb(
            sid,
            student.get("Status", "O'qiyapti"),
            lang,
        ),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    await callback.answer()


@router.callback_query(
    StateFilter(
        StudentManageStates.entering_new_value,
        StudentManageStates.selecting_new_group,
    ),
    F.data.startswith("stu_edit_fields_back:"),
)
async def stu_edit_back_to_fields(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 1)[1]
    await state.set_state(StudentManageStates.editing_field)
    await callback.message.edit_text(
        _st("choose_edit_field", lang),
        reply_markup=student_edit_fields_kb(sid, lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentManageStates.editing_field), F.data.startswith("stu_field:")
)
async def stu_edit_field_selected(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    _, sid, field_name = (callback.data or "").split(":", 2)
    await state.update_data(student_id=sid, edit_field=field_name)

    if field_name == "Guruh":
        _, groups = await _get_role_and_groups(user_id)
        await state.set_state(StudentManageStates.selecting_new_group)
        await callback.message.edit_text(
            _st("select_new_group", lang),
            reply_markup=groups_inline_kb(
                groups, "stu_new_grp", lang, include_back=True, include_cancel=True
            ),
            parse_mode="HTML",
        )
    else:
        await state.set_state(StudentManageStates.entering_new_value)
        await callback.message.edit_text(
            _st("enter_new_value", lang, field=html.escape(field_name)),
            reply_markup=step_nav_inline_kb(
                lang, back_cb=f"stu_edit_fields_back:{sid}", cancel_cb="stu_act:cancel"
            ),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentManageStates.selecting_new_group),
    F.data.startswith("stu_new_grp:"),
)
async def stu_edit_new_group_selected(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    new_group = (callback.data or "").split(":", 1)[1]
    data = await state.get_data()
    sid = data["student_id"]

    if new_group == "__cancel__":
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
        await callback.answer()
        return
    if new_group == "__back__":
        await state.set_state(StudentManageStates.editing_field)
        await callback.message.edit_text(
            _st("choose_edit_field", lang),
            reply_markup=student_edit_fields_kb(sid, lang),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    sheets = get_sheets_manager()
    student = await sheets.a_get_student_by_id(sid)
    if not student:
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
        await callback.answer()
        return

    old_group = str(student.get("Guruh") or "").strip()
    if old_group.lower() == new_group.strip().lower():
        await state.set_state(StudentManageStates.viewing_student)
        await callback.message.edit_text(
            _format_student_card(student, lang, viewer_user_id=user_id),
            reply_markup=student_actions_kb(
                sid,
                student.get("Status", "O'qiyapti"),
                lang,
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        await callback.answer()
        return

    await state.update_data(
        student_id=sid,
        target_group=new_group.strip(),
        old_group=old_group,
    )
    await state.set_state(StudentManageStates.confirm_keep_in_old_group)
    await callback.message.edit_text(
        t(
            "stu_transfer_keep_question",
            lang,
            student_name=html.escape(str(student.get("F.I.O.") or "")),
            old_group=html.escape(old_group),
            new_group=html.escape(new_group.strip()),
        ),
        reply_markup=student_transfer_keep_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentManageStates.confirm_keep_in_old_group),
    F.data.startswith("transfer_keep:"),
)
async def stu_transfer_keep_confirmed(
    callback: CallbackQuery, state: FSMContext
) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    choice = (callback.data or "").split(":", 1)[1]
    keep_in_old_group = choice == "yes"

    data = await state.get_data()
    sid = str(data.get("student_id") or "").strip()
    target_group = str(data.get("target_group") or "").strip()
    if not sid or not target_group:
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
        await callback.answer()
        return

    student = await get_sheets_manager().a_get_student_by_id(sid) or {}
    if await _ask_transfer_start(
        callback,
        state,
        lang,
        flow="dual" if keep_in_old_group else "move",
        sid=sid,
        group_name=target_group,
        student_name=str(student.get("F.I.O.") or "").strip() or sid,
    ):
        await callback.answer()
        return
    await _finish_transfer(callback, state, lang, sid, target_group, keep_in_old_group, None)


async def _finish_transfer(
    callback: CallbackQuery,
    state: FSMContext,
    lang: str,
    sid: str,
    target_group: str,
    keep_in_old_group: bool,
    start_mode: Optional[str],
) -> None:
    user_id = callback.from_user.id
    transfer = await execute_student_transfer(
        callback.bot, user_id, lang, sid, target_group, keep_in_old_group, start_mode
    )
    if not transfer["ok"]:
        await state.clear()
        await callback.message.edit_text(t("error_generic", lang))
        await callback.answer()
        return
    admin_notice = transfer["admin_notice"]
    new_student_id = transfer["new_student_id"]
    new_group = transfer["new_group"]
    updated_student = transfer["student"]

    await state.update_data(student_id=new_student_id, group_name=new_group)
    await state.set_state(StudentManageStates.viewing_student)
    card_text = _format_student_card(updated_student, lang, viewer_user_id=user_id)
    await callback.message.edit_text(
        f"{admin_notice}\n\n{card_text}",
        reply_markup=student_actions_kb(
            new_student_id,
            updated_student.get("Status", "O'qiyapti"),
            lang,
        ),
        parse_mode="HTML",
        disable_web_page_preview=True,
    )
    await callback.answer(_st("updated_ok", lang))


@router.message(StateFilter(StudentManageStates.entering_new_value))
async def stu_edit_new_value_entered(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await message.answer(_st("no_permission", lang), parse_mode="HTML")
        return
    new_val = (message.text or "").strip()
    data = await state.get_data()
    sid = data["student_id"]
    field_name = data["edit_field"]

    student = await execute_student_field_update(sid, field_name, new_val)
    await state.set_state(StudentManageStates.viewing_student)

    await message.answer(_st("updated_ok", lang), parse_mode="HTML")
    if student:
        await message.answer(
            _format_student_card(student, lang, viewer_user_id=user_id),
            reply_markup=student_actions_kb(
                sid,
                student.get("Status", "O'qiyapti"),
                lang,
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )


@router.callback_query(
    StateFilter(StudentManageStates.confirming_delete),
    F.data.startswith("stu_del_cancel:"),
)
async def stu_delete_cancelled(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 1)[1]
    student = await get_sheets_manager().a_get_student_by_id(sid)
    await state.set_state(StudentManageStates.viewing_student)
    if student:
        await callback.message.edit_text(
            _format_student_card(student, lang, viewer_user_id=user_id),
            reply_markup=student_actions_kb(
                sid,
                student.get("Status", "O'qiyapti"),
                lang,
            ),
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    await callback.answer()


@router.callback_query(
    StateFilter(StudentManageStates.confirming_delete),
    F.data.startswith("stu_del_confirm:"),
)
async def stu_delete_confirmed(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 1)[1]
    result_text = await execute_student_delete(
        user_id, callback.from_user.full_name or "", lang, sid
    )
    await state.clear()
    await callback.message.edit_text(result_text, parse_mode="HTML")
    await callback.answer()


# ======================================================================
# PRE-SYSTEM (LEGACY) DEBTS — "➕ Avvalgi qarz qo'shish" / "📜 Avvalgi qarzlar"
# ======================================================================

_LEGACY_DATE_RE = re.compile(r"\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?")


def _fmt_sum(amount: int) -> str:
    return _money_format_amount(amount)


def _legacy_nav_kb(
    lang: str, include_skip: bool = False, suggested: Optional[int] = None
) -> InlineKeyboardMarkup:
    action_buttons: list[InlineKeyboardButton] = []
    if suggested:
        action_buttons.append(
            InlineKeyboardButton(
                text=f"✅ {_fmt_sum(suggested)}",
                callback_data="legacy:use_suggested",
            )
        )
    if include_skip:
        action_buttons.append(
            InlineKeyboardButton(
                text="⏭ Ўтказиб юбориш" if lang == "cyrl" else "⏭ O‘tkazib yuborish",
                callback_data="legacy:skip_dates",
            )
        )
    cancel_button = InlineKeyboardButton(
        text=t("btn_cancel", lang), callback_data="legacy:cancel"
    )
    if len(action_buttons) == 1:
        rows = [[action_buttons[0], cancel_button]]
    else:
        rows = [action_buttons] if action_buttons else []
        rows.append([cancel_button])
    return balance_inline_markup(InlineKeyboardMarkup(inline_keyboard=rows))


def _legacy_confirm_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Тасдиқлаш" if lang == "cyrl" else "✅ Tasdiqlash",
                    callback_data="legacy:save",
                ),
                InlineKeyboardButton(
                    text=t("btn_cancel", lang), callback_data="legacy:cancel"
                ),
            ],
        ]
    )


def _parse_positive_int(raw: str) -> Optional[int]:
    cleaned = (raw or "").strip().lower()
    for suffix in ("so'm", "so'm", "som", "sum", "сўм", "uzs"):
        cleaned = cleaned.replace(suffix, "")
    cleaned = re.sub(r"[\s,._]", "", cleaned)
    if not cleaned.isdigit():
        return None
    val = int(cleaned)
    return val if val > 0 else None


def _normalize_legacy_dates(raw: str) -> str:
    text = " ".join((raw or "").split())
    if not text:
        return ""
    found = _LEGACY_DATE_RE.findall(text)
    if len(found) == 2 and re.search(r"[–—-]\s*\d", text) and "," not in text:
        return f"{found[0]} – {found[1]}"
    if found:
        return ", ".join(found)
    return text[:300]


async def _resolve_student_fee(student_group: str, sobiq_group: str) -> int:
    sheets = get_sheets_manager()
    for g_name in (student_group, sobiq_group):
        if not g_name:
            continue
        grp = await sheets.a_get_group(g_name)
        if grp:
            digits = re.sub(r"[^\d]", "", str(grp.get("Oylik_Tolov_Summa") or ""))
            if digits and int(digits) > 0:
                return int(digits)
    from app.debt_view import default_monthly_fee

    # Unconfigured group -> the silent default fee (425,000 so'm).
    return default_monthly_fee()


async def _remember_card(state: FSMContext, sid: str, student: dict[str, Any]) -> None:
    """The card's buttons work from here (⬅️ Orqaga returns to the group list)."""
    await state.set_state(StudentManageStates.viewing_student)
    await state.update_data(student_id=sid)
    if not (await state.get_data()).get("group_name"):
        await state.update_data(group_name=str(student.get("Guruh") or ""))


@router.callback_query(F.data.startswith("stu_card:"))
async def cb_student_card_menu(callback: CallbackQuery, state: FSMContext) -> None:
    """💳 To‘lovlar / 🔗 Bog‘lash: the card stays, only its buttons change."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    _, section, sid = (callback.data or "").split(":", 2)
    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    await _remember_card(state, sid, student)
    if section == "link":
        from app.services import family_links

        keyboard = student_links_menu_kb(
            sid,
            lang,
            has_device=_student_has_device(student),
            has_family_links=bool(await family_links.links_for_student(sid)),
        )
    else:
        keyboard = student_payments_menu_kb(sid, lang)
    await callback.message.edit_reply_markup(reply_markup=keyboard)
    await callback.answer()


async def _show_student_card_after_legacy(
    message: Message,
    state: FSMContext,
    sid: str,
    lang: str,
    viewer_user_id: int,
    notice: str = "",
    edit: bool = True,
) -> None:
    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student:
        await state.clear()
        await (message.edit_text if edit else message.answer)(t("error_generic", lang))
        return
    await _remember_card(state, sid, student)
    card = await _format_student_card_full(student, lang, viewer_user_id=viewer_user_id)
    text = f"{notice}\n\n{card}" if notice else card
    kb = student_actions_kb(
        sid,
        student.get("Status", "O'qiyapti"),
        lang,
    )
    try:
        await (message.edit_text if edit else message.answer)(
            text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True
        )
    except Exception:
        await message.answer(
            text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True
        )


def render_legacy_list(
    full_name: str, rows: list[dict[str, Any]], lang: str, sid: str
) -> tuple[str, InlineKeyboardMarkup]:
    """
    📜 One numbered line per old month (chronological). FIFO lock: only the
    oldest unpaid month gets "✅ #N to‘landi"; newer unpaid months show
    "🔒 #M" until #N is paid.
    """
    kb_rows: list[list[InlineKeyboardButton]] = []
    if not rows:
        text = _st("legacy_list_empty", lang, full_name=html.escape(full_name))
    else:
        head, head_idx = legacy_fifo_head(rows)
        lines = [_st("legacy_list_header", lang, full_name=html.escape(full_name))]
        rest_months = rest_sum = 0
        for idx, row in enumerate(rows, start=1):
            is_paid = bool(int(row.get("is_paid") or 0))
            remaining = max(0, int(row.get("amount") or 0))
            original = max(remaining, int(row.get("original_amount") or 0))
            paid_part = max(0, int(row.get("paid_amount") or 0))
            item = [
                _st(
                    "legacy_list_item",
                    lang,
                    idx=idx,
                    amount=_fmt_sum(original if is_paid else remaining),
                    status=_st(
                        "legacy_status_paid" if is_paid else "legacy_status_unpaid", lang
                    ),
                )
            ]
            label = str(row.get("cycle_label") or "").strip()
            if label:
                item.append(_st("legacy_list_source", lang, label=html.escape(label)))
            dates = str(row.get("lesson_dates") or "").strip()
            if dates:
                item.append(_st("legacy_list_dates", lang, dates=html.escape(dates)))
            if not is_paid and paid_part > 0:
                item.append(
                    _st(
                        "legacy_list_partial",
                        lang,
                        paid=_fmt_sum(paid_part),
                        original=_fmt_sum(original),
                    )
                )
            lines.append("\n".join(item))
            if is_paid:
                toggle = InlineKeyboardButton(
                    text=_st("btn_legacy_mark_unpaid", lang, idx=idx),
                    callback_data=f"legacy:paid:{row['id']}:0",
                )
            elif head is not None and int(row["id"]) == int(head["id"]):
                toggle = InlineKeyboardButton(
                    text=_st("btn_legacy_mark_paid", lang, idx=idx),
                    callback_data=f"legacy:paid:{row['id']}:1",
                )
            else:
                toggle = InlineKeyboardButton(
                    text=_st("btn_legacy_locked", lang, idx=idx),
                    callback_data=f"legacy:lock:{head_idx}",
                )
            if not is_paid:
                rest_months += 1
                rest_sum += remaining
            kb_rows.append(
                [
                    toggle,
                    InlineKeyboardButton(
                        text=_st("btn_legacy_delete", lang, idx=idx),
                        callback_data=f"legacy:del:{row['id']}",
                    ),
                ]
            )
        if rest_months:
            lines.append(
                _st("legacy_list_rest", lang, months=rest_months, amount=_fmt_sum(rest_sum))
            )
        lines.append(legacy_analysis_block(rows, lang))
        text = "\n\n".join(lines)
        kb_rows.append(
            [
                InlineKeyboardButton(
                    text=_st("btn_legacy_dates", lang),
                    callback_data=f"legacy:dates:{sid}",
                )
            ]
        )
    kb_rows.append(
        [
            InlineKeyboardButton(
                text=_st("btn_legacy_add", lang),
                callback_data=f"legacy:add:{sid}",
            ),
            InlineKeyboardButton(
                text=_st("btn_legacy_back_card", lang),
                callback_data=f"legacy:card:{sid}",
            ),
        ]
    )
    return text, InlineKeyboardMarkup(inline_keyboard=kb_rows)


async def _show_legacy_list(
    message: Message, sid: str, lang: str, edit: bool = True, notice: str = ""
) -> None:
    student = await get_sheets_manager().a_get_student_by_id(sid)
    full_name = str((student or {}).get("F.I.O.") or sid)
    rows = await get_legacy_debts(sid, include_paid=True)
    text, kb = render_legacy_list(full_name, rows, lang, sid)
    if notice:
        text = f"{notice}\n\n{text}"
    try:
        await (message.edit_text if edit else message.answer)(
            text, reply_markup=kb, parse_mode="HTML"
        )
    except Exception:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("legacy:lock:"))
async def cb_legacy_locked(callback: CallbackQuery) -> None:
    """🔒 A newer old month tapped while an older one is still unpaid."""
    lang = await get_user_lang(callback.from_user.id) if callback.from_user else "latn"
    try:
        head_idx = int((callback.data or "").split(":")[2])
    except (IndexError, ValueError):
        head_idx = 1
    await callback.answer(_st("legacy_fifo_lock", lang, idx=head_idx), show_alert=True)


# ---- 📅 Old-debt month dates: analysis + entry --------------------------------


def _legacy_dates_pick_kb(sid: str, rows: list[dict[str, Any]], lang: str) -> InlineKeyboardMarkup:
    picks = [
        InlineKeyboardButton(text=f"#{idx}", callback_data=f"legacy:dpick:{sid}:{idx}")
        for idx in range(1, len(rows) + 1)
    ]
    kb_rows = [picks[i:i + 4] for i in range(0, len(picks), 4)]
    kb_rows.append(
        [
            InlineKeyboardButton(
                text=_st("btn_legacy_back_list", lang), callback_data=f"legacy:dlist:{sid}"
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=kb_rows)


@router.callback_query(F.data.startswith("legacy:dates:"))
async def cb_legacy_dates(callback: CallbackQuery, state: FSMContext) -> None:
    """📅 Sanalarni tahlil / kiritish: analysis + #1, #2 … picker."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 2)[2].strip()
    rows = await get_legacy_debts(sid, include_paid=True)
    student = await get_sheets_manager().a_get_student_by_id(sid)
    full_name = str((student or {}).get("F.I.O.") or sid)
    await state.update_data(student_id=sid, legacy_sid=sid)
    text = (
        f"👤 <b>{html.escape(full_name)}</b>\n\n"
        f"{legacy_analysis_block(rows, lang)}\n\n{_st('legacy_dates_pick', lang)}"
    )
    try:
        await callback.message.edit_text(
            text, reply_markup=_legacy_dates_pick_kb(sid, rows, lang), parse_mode="HTML"
        )
    except Exception:
        await callback.message.answer(
            text, reply_markup=_legacy_dates_pick_kb(sid, rows, lang), parse_mode="HTML"
        )
    await callback.answer()


@router.callback_query(F.data.startswith("legacy:dlist:"))
async def cb_legacy_dates_back(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 2)[2].strip()
    await state.set_state(StudentManageStates.viewing_student)
    await state.update_data(student_id=sid)
    await _show_legacy_list(callback.message, sid, lang, edit=True)
    await callback.answer()


@router.callback_query(F.data.startswith("legacy:dpick:"))
async def cb_legacy_dates_pick(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    parts = (callback.data or "").split(":")
    try:
        sid, idx = parts[2].strip(), int(parts[3])
    except (IndexError, ValueError):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    rows = await get_legacy_debts(sid, include_paid=True)
    if not 1 <= idx <= len(rows):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    row = rows[idx - 1]
    amount = int(row.get("amount") or 0) if not int(row.get("is_paid") or 0) else max(
        int(row.get("amount") or 0), int(row.get("original_amount") or 0)
    )
    await state.update_data(
        student_id=sid, legacy_sid=sid, legacy_dates_idx=idx, legacy_then_pay=None
    )
    await state.set_state(LegacyDebtStates.entering_period)
    await callback.message.edit_text(
        _st("legacy_dates_enter", lang, idx=idx, amount=_fmt_sum(amount)),
        reply_markup=_legacy_nav_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


async def _legacy_dates_save(
    target: Message, state: FSMContext, lang: str, cascade: bool, edit: bool
) -> None:
    from app.services.legacy_dates import apply_legacy_dates
    from app.services.period_span import to_date as _to_date

    data = await state.get_data()
    sid = str(data.get("legacy_sid") or "").strip()
    idx = int(data.get("legacy_dates_idx") or 0)
    start = _to_date(data.get("legacy_dates_start"))
    end = _to_date(data.get("legacy_dates_end"))
    from app.services import debt_queue
    from app.services.fin_texts import ft as fin_ft

    updated = await apply_legacy_dates(sid, idx, start, end, cascade=cascade)
    await state.set_state(StudentManageStates.viewing_student)
    await state.update_data(
        student_id=sid, legacy_dates_idx=None, legacy_dates_start=None, legacy_dates_end=None
    )
    then = data.get("legacy_then_pay") or {}
    if then and updated:
        # 🛡 Came from the dates-missing guard: straight back to confirmation.
        row = next(
            (r for r in updated if int(r.get("id") or 0) == int(then.get("debt_id") or 0)), updated[0]
        )
        text = fin_ft(
            "legacy_dates_ready", lang, period=html.escape(debt_queue.legacy_dated_label(row, lang))
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[
                InlineKeyboardButton(text=fin_ft("btn_legacy_confirm_now", lang), callback_data="legacy:payresume"),
                InlineKeyboardButton(
                    text=fin_ft("btn_legacy_guard_cancel", lang),
                    callback_data=f"legacy:gcancel:{int(then.get('debt_id') or 0)}",
                ),
            ]]
        )
        try:
            await (target.edit_text if edit else target.answer)(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            await target.answer(text, reply_markup=kb, parse_mode="HTML")
        return
    await _show_legacy_list(
        target, sid, lang, edit=edit,
        notice=_st("legacy_dates_saved", lang, count=len(updated)),
    )
    # 🔄 Already-paid months: history was re-labelled; the family is told
    # only if the Admin taps the single optional button (no auto spam).
    for row in updated:
        if int(row.get("history_synced") or 0) <= 0:
            continue
        await target.answer(
            fin_ft(
                "legacy_history_synced", lang,
                period=html.escape(debt_queue.legacy_dated_label(row, lang)),
            ),
            reply_markup=debt_queue.clarify_kb(int(row["id"]), lang),
            parse_mode="HTML",
        )


@router.message(LegacyDebtStates.entering_period, F.text)
async def msg_legacy_dates_period(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await state.clear()
        return
    from app.services.legacy_dates import plan_spans, student_group
    from app.services.period_span import parse_period_input, period_dash, spanned_months_label

    start, end = parse_period_input(message.text or "")
    if start is None:
        await message.answer(
            _st("legacy_dates_invalid", lang), reply_markup=_legacy_nav_kb(lang), parse_mode="HTML"
        )
        return
    data = await state.get_data()
    sid = str(data.get("legacy_sid") or "").strip()
    idx = int(data.get("legacy_dates_idx") or 0)
    rows = await get_legacy_debts(sid, include_paid=True)
    student = await get_sheets_manager().a_get_student_by_id(sid)
    group = await student_group(student)
    plan = plan_spans(group, rows, idx, start, end, cascade=False)
    if not plan:
        await message.answer(
            _st("legacy_dates_invalid", lang), reply_markup=_legacy_nav_kb(lang), parse_mode="HTML"
        )
        return
    span = plan[0][1]
    await state.update_data(
        legacy_dates_start=start.isoformat(),
        legacy_dates_end=end.isoformat() if end else None,
    )
    if idx >= len(rows):
        await _legacy_dates_save(message, state, lang, cascade=False, edit=False)
        return
    preview = _st(
        "legacy_dates_preview",
        lang,
        idx=idx,
        range=period_dash(span["start"], span["end"]),
        label=html.escape(spanned_months_label(span["start"], span["end"], lang)),
    )
    await state.set_state(LegacyDebtStates.confirming_period)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=_st("btn_legacy_cascade_yes", lang), callback_data="legacy:dcasc:1"
                ),
                InlineKeyboardButton(
                    text=_st("btn_legacy_cascade_no", lang), callback_data="legacy:dcasc:0"
                ),
            ],
            [InlineKeyboardButton(text=t("btn_cancel", lang), callback_data="legacy:cancel")],
        ]
    )
    await message.answer(
        f"{preview}\n\n"
        + _st("legacy_dates_cascade_q", lang, next_idx=idx + 1, last_idx=len(rows)),
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(LegacyDebtStates.confirming_period, F.data.startswith("legacy:dcasc:"))
async def cb_legacy_dates_cascade(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    if not await _is_admin(callback.from_user.id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    cascade = (callback.data or "").endswith(":1")
    await _legacy_dates_save(callback.message, state, lang, cascade=cascade, edit=True)
    await callback.answer()


@router.callback_query(F.data == "legacy:cancel")
async def cb_legacy_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    sid = str((await state.get_data()).get("legacy_sid") or "").strip()
    await state.update_data(legacy_then_pay=None)
    if sid and await _is_admin(user_id):
        await _show_student_card_after_legacy(
            callback.message, state, sid, lang, user_id, notice=_st("action_cancelled", lang)
        )
    else:
        await state.clear()
        await callback.message.edit_text(_st("action_cancelled", lang))
    await callback.answer()


# ---- 🛡 Old-debt confirmation guard: dates first, then confirm ---------------


async def _show_legacy_dates_guard(
    message: Message, result: dict[str, Any], lang: str, mode: str = "c", cancel_cb: str = "",
    can_edit: bool = True,
) -> None:
    """⚠️ dates missing -> [📅 Sanalarni kiritish] [❌ Bekor qilish]; nothing is confirmed."""
    from app.services import debt_queue

    debt = await get_legacy_debt(int(result.get("debt_id") or 0)) or {}
    text = debt_queue.dates_missing_text(result, lang, str(debt.get("student_name") or ""))
    kb = debt_queue.dates_missing_kb(
        int(result.get("debt_id") or 0), lang, mode=mode, cancel_cb=cancel_cb, can_edit=can_edit
    )
    try:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("legacy:gdates:"))
async def cb_legacy_guard_dates(callback: CallbackQuery, state: FSMContext) -> None:
    """📅 Sanalarni kiritish from the guard: date entry, then back to confirming."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    parts = (callback.data or "").split(":")
    try:
        debt_id = int(parts[2])
    except (IndexError, ValueError):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    mode = parts[3] if len(parts) > 3 and parts[3] in ("c", "f") else "c"
    debt = await get_legacy_debt(debt_id)
    if not debt:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    from app.services import debt_queue

    sid = str(debt.get("student_id") or "")
    idx = await debt_queue.legacy_index(sid, debt_id)
    if idx <= 0:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    data = await state.get_data()
    then = {"mode": mode, "debt_id": debt_id, "sid": sid}
    if mode == "f":
        then.update(
            group=str(data.get("fifo_pending_group") or debt.get("group_name") or ""),
            amount=data.get("fifo_pending_amount"),
        )
    amount = int(debt.get("amount") or 0) if not int(debt.get("is_paid") or 0) else max(
        int(debt.get("amount") or 0), int(debt.get("original_amount") or 0)
    )
    await state.update_data(
        student_id=sid, legacy_sid=sid, legacy_dates_idx=idx, legacy_then_pay=then
    )
    await state.set_state(LegacyDebtStates.entering_period)
    await callback.message.edit_text(
        _st("legacy_dates_enter", lang, idx=idx, amount=_fmt_sum(amount)),
        reply_markup=_legacy_nav_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("legacy:gcancel:"))
async def cb_legacy_guard_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    """❌ Bekor qilish: nothing confirmed, nothing sent."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    from app.services.fin_texts import ft as fin_ft

    await state.update_data(legacy_then_pay=None, fifo_pending_amount=None, fifo_pending_group=None)
    try:
        debt_id = int((callback.data or "").split(":")[2])
    except (IndexError, ValueError):
        debt_id = 0
    debt = await get_legacy_debt(debt_id) if debt_id else None
    if debt and await _is_admin(user_id):
        await state.set_state(StudentManageStates.viewing_student)
        await _show_legacy_list(
            callback.message, str(debt.get("student_id") or ""), lang, edit=True,
            notice=fin_ft("legacy_guard_cancelled", lang),
        )
    else:
        await callback.message.edit_text(fin_ft("legacy_guard_cancelled", lang))
    await callback.answer()


@router.callback_query(F.data == "legacy:payresume")
async def cb_legacy_pay_resume(callback: CallbackQuery, state: FSMContext) -> None:
    """✅ To‘lovni tasdiqlash after the dates were saved from the guard."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    from app.services import debt_queue

    data = await state.get_data()
    then = dict(data.get("legacy_then_pay") or {})
    await state.update_data(legacy_then_pay=None, fifo_pending_amount=None, fifo_pending_group=None)
    debt = await get_legacy_debt(int(then.get("debt_id") or 0)) if then else None
    if not debt:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    actor_name = callback.from_user.full_name or ""
    sid = str(debt.get("student_id") or "")
    if then.get("mode") == "f":
        amount = then.get("amount")
        res = await debt_queue.settle_fifo(
            callback.bot, user_id, actor_name,
            str(then.get("group") or debt.get("group_name") or ""), sid,
            int(amount) if amount else None,
        )
        if res.get("reason") == "dates_missing":
            await state.update_data(
                fifo_pending_amount=amount, fifo_pending_group=then.get("group")
            )
            await _show_legacy_dates_guard(callback.message, res, lang, mode="f")
        else:
            await callback.message.edit_text(debt_queue.render_settlement(res, lang), parse_mode="HTML")
        await callback.answer()
        return
    if int(debt.get("is_paid") or 0):
        await _show_legacy_list(callback.message, sid, lang, edit=True)
        await callback.answer()
        return
    res = await _legacy_close_fifo(callback.bot, user_id, actor_name, debt, int(debt["id"]))
    if res.get("reason") == "dates_missing":
        await _show_legacy_dates_guard(callback.message, res, lang, mode="c")
        await callback.answer()
        return
    if not res.get("ok"):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    await state.set_state(StudentManageStates.viewing_student)
    await _show_legacy_list(callback.message, sid, lang, edit=True, notice=_st("legacy_paid_ok", lang))
    await callback.answer()


@router.callback_query(F.data.startswith("legacy:clarify:"))
async def cb_legacy_send_clarified(callback: CallbackQuery) -> None:
    """📨 Talabaga aniqlashtirilgan tasdiq yuborish (optional, Admin-triggered)."""
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    try:
        debt_id = int((callback.data or "").split(":")[2])
    except (IndexError, ValueError):
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    from app.services import debt_queue
    from app.services.fin_texts import ft as fin_ft

    sent = await debt_queue.send_legacy_clarification(callback.bot, debt_id, actor_id=user_id)
    note = fin_ft("legacy_clarified_sent", lang, count=sent) if sent else fin_ft("legacy_clarified_none", lang)
    try:
        await callback.message.edit_text(
            f"{callback.message.html_text or ''}\n\n{note}".strip(), parse_mode="HTML"
        )
    except Exception:
        await callback.message.answer(note, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("legacy:add:"))
async def cb_legacy_add_from_list(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 2)[2].strip()
    student = await get_sheets_manager().a_get_student_by_id(sid)
    if not student:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    await state.update_data(
        student_id=sid,
        legacy_sid=sid,
        legacy_name=str(student.get("F.I.O.") or sid),
        legacy_group=str(student.get("Guruh") or "").strip(),
        legacy_sobiq=str(student.get("Sobiq_Guruh") or "").strip(),
    )
    await state.set_state(LegacyDebtStates.entering_label)
    await callback.message.edit_text(
        _st(
            "legacy_enter_label",
            lang,
            full_name=html.escape(str(student.get("F.I.O.") or sid)),
        ),
        reply_markup=_legacy_nav_kb(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(LegacyDebtStates.entering_label, F.text)
async def msg_legacy_label(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await state.clear()
        return
    label = " ".join((message.text or "").split())
    if not label or label.startswith("/") or len(label) > 120:
        await message.answer(
            _st("legacy_invalid_number", lang) if not label else "❌",
            reply_markup=_legacy_nav_kb(lang),
        )
        return
    await state.update_data(legacy_label=label)
    await state.set_state(LegacyDebtStates.entering_dates)
    await message.answer(
        _st("legacy_enter_dates", lang),
        reply_markup=_legacy_nav_kb(lang, include_skip=True),
        parse_mode="HTML",
    )


async def _legacy_ask_months(target: Message, state: FSMContext, lang: str) -> None:
    await state.set_state(LegacyDebtStates.entering_months)
    await target.answer(
        _st("legacy_enter_months", lang),
        reply_markup=_legacy_nav_kb(lang),
        parse_mode="HTML",
    )


@router.callback_query(LegacyDebtStates.entering_dates, F.data == "legacy:skip_dates")
async def cb_legacy_skip_dates(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    await state.update_data(legacy_dates="")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _legacy_ask_months(callback.message, state, lang)
    await callback.answer()


@router.message(LegacyDebtStates.entering_dates, F.text)
async def msg_legacy_dates(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await state.clear()
        return
    await state.update_data(legacy_dates=_normalize_legacy_dates(message.text or ""))
    await _legacy_ask_months(message, state, lang)


@router.message(LegacyDebtStates.entering_months, F.text)
async def msg_legacy_months(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await state.clear()
        return
    months = _parse_positive_int(message.text or "")
    if months is None or 60 < months < 1000:
        await message.answer(
            _st("legacy_invalid_number", lang), reply_markup=_legacy_nav_kb(lang)
        )
        return
    data = await state.get_data()
    fee = await _resolve_student_fee(
        str(data.get("legacy_group") or ""), str(data.get("legacy_sobiq") or "")
    )
    if months >= 1000:
        # A lump sum ("1275000") -> split by the group's monthly fee.
        await state.update_data(
            legacy_months=len(plan_debt_split(fee, months)),
            legacy_suggested=months,
            legacy_fee=fee,
        )
        await _legacy_show_confirm(message, state, lang, months)
        return
    suggested = months * fee
    await state.update_data(legacy_months=months, legacy_suggested=suggested, legacy_fee=fee)
    await state.set_state(LegacyDebtStates.entering_amount)
    await message.answer(
        _st("legacy_enter_amount", lang, suggested=_fmt_sum(suggested)),
        reply_markup=_legacy_nav_kb(lang, suggested=suggested),
        parse_mode="HTML",
    )


async def _legacy_show_confirm(
    target: Message, state: FSMContext, lang: str, amount: int
) -> None:
    data = await state.get_data()
    fee = int(data.get("legacy_fee") or 0) or await _resolve_student_fee(
        str(data.get("legacy_group") or ""), str(data.get("legacy_sobiq") or "")
    )
    parts = plan_debt_split(fee, amount)
    await state.update_data(legacy_amount=amount, legacy_fee=fee, legacy_months=len(parts))
    data = await state.get_data()
    await state.set_state(LegacyDebtStates.confirming)
    group_disp = str(data.get("legacy_group") or "—")
    if group_disp.lower() == RESERVE_GROUP_NAME.lower() and data.get("legacy_sobiq"):
        group_disp = f"{group_disp} ({data.get('legacy_sobiq')})"
    split_lines = [_st("legacy_split_title", lang, fee=_fmt_sum(fee))] + [
        _st("legacy_split_line", lang, n=i, amount=_fmt_sum(part))
        for i, part in enumerate(parts, start=1)
    ]
    await target.answer(
        _st(
            "legacy_confirm",
            lang,
            full_name=html.escape(str(data.get("legacy_name") or "")),
            student_id=html.escape(str(data.get("legacy_sid") or "")),
            group=html.escape(group_disp),
            label=html.escape(str(data.get("legacy_label") or "—")),
            dates=html.escape(str(data.get("legacy_dates") or "—")),
            months=int(data.get("legacy_months") or 1),
            amount=_fmt_sum(amount),
        )
        + "\n\n"
        + "\n".join(split_lines),
        reply_markup=_legacy_confirm_kb(lang),
        parse_mode="HTML",
    )


@router.callback_query(LegacyDebtStates.entering_amount, F.data == "legacy:use_suggested")
async def cb_legacy_use_suggested(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    lang = await get_user_lang(callback.from_user.id)
    suggested = int((await state.get_data()).get("legacy_suggested") or 0)
    if suggested <= 0:
        await callback.answer(_st("legacy_invalid_number", lang), show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _legacy_show_confirm(callback.message, state, lang, suggested)
    await callback.answer()


@router.message(LegacyDebtStates.entering_amount, F.text)
async def msg_legacy_amount(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    if not await _is_admin(message.from_user.id):
        await state.clear()
        return

    async def _apply(amount: int) -> None:
        await _legacy_show_confirm(message, state, lang, amount)

    outcome = await money_input.handle_amount_input(
        message, message.from_user.id, lang, message.text, "legacy_amount", _apply,
        state=await state.get_state(), max_amount=1_000_000_000,
    )
    if outcome == "invalid":
        suggested = int((await state.get_data()).get("legacy_suggested") or 0)
        await message.answer(
            _st("legacy_invalid_number", lang),
            reply_markup=_legacy_nav_kb(lang, suggested=suggested or None),
        )


@money_input.register_money_resolver("legacy_amount")
async def _resolve_legacy_amount(target, state, user, lang, amount, context) -> None:
    await _legacy_show_confirm(target, state, lang, amount)


@router.callback_query(LegacyDebtStates.confirming, F.data == "legacy:save")
async def cb_legacy_save(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await state.clear()
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    data = await state.get_data()
    sid = str(data.get("legacy_sid") or "").strip()
    if not sid:
        await state.clear()
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    group_name = str(data.get("legacy_group") or "").strip()
    if group_name.lower() == RESERVE_GROUP_NAME.lower() and data.get("legacy_sobiq"):
        group_name = str(data.get("legacy_sobiq"))
    try:
        # Split by the group's monthly fee -> one row per month
        # ("1-eski oy", "2-eski oy" ...); never one lumped row.
        await add_legacy_debts_split(
            student_id=sid,
            cycle_label=str(data.get("legacy_label") or ""),
            total_amount=int(data.get("legacy_amount") or 0),
            months=int(data.get("legacy_months") or 1),
            lesson_dates=str(data.get("legacy_dates") or ""),
            student_name=str(data.get("legacy_name") or ""),
            group_name=group_name,
            created_by=user_id,
            monthly_fee=int(data.get("legacy_fee") or 0) or None,
        )
        from app.services import debt_queue

        await debt_queue.sync_legacy_sheet(sid, str(data.get("legacy_name") or ""), group_name)
        await sync_student_debt_everywhere(sid, reason="old debt added")
    except Exception:
        logger.exception("Failed saving legacy debt for %s", sid)
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    await state.update_data(
        legacy_label=None, legacy_dates=None, legacy_months=None, legacy_amount=None
    )
    await _show_student_card_after_legacy(
        callback.message, state, sid, lang, user_id, notice=_st("legacy_saved", lang)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("legacy:card:"))
async def cb_legacy_back_to_card(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    sid = (callback.data or "").split(":", 2)[2].strip()
    await _show_student_card_after_legacy(callback.message, state, sid, lang, user_id)
    await callback.answer()


async def _notify_legacy_paid(bot: Any, debt: dict[str, Any], applied: Optional[int] = None) -> None:
    """
    🧾 FIFO receipt of a closed legacy month -> student, parents and linked
    family bot users: amount deducted, which old month was closed, date/time
    and the remaining old months / amount.
    """
    from app.services import debt_queue

    student = await get_sheets_manager().a_get_student_by_id(str(debt.get("student_id") or ""))
    if not student:
        return
    count, total = await debt_queue.remaining_old_after(student)
    if applied is None:
        applied = debt.get("fifo_applied")
    amount = int(applied if applied is not None else (debt.get("original_amount") or debt.get("amount") or 0))
    label = str(debt.get("fifo_label") or "") or debt_queue.ft("fifo_old_label", "latn", n=1)
    settlement = {
        "label": label,
        "label_latn": label,
        "label_cyrl": debt_queue.ft("fifo_old_label", "cyrl", n=int(debt.get("fifo_index") or 1)),
        "source": str(debt.get("cycle_label") or "—"),
        "applied": amount,
        "remaining": 0,
        "closed": True,
        "span": span_from_row(debt),
        "kind": "legacy",
        "row": debt,
    }
    group_name = str(debt.get("group_name") or student.get("Guruh") or "")
    await debt_queue.send_old_debt_receipt(bot, student, group_name, settlement, count, total)


@router.callback_query(F.data.startswith("legacy:paid:"))
async def cb_legacy_toggle_paid(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    parts = (callback.data or "").split(":")
    try:
        debt_id = int(parts[2])
        paid = parts[3] == "1"
    except (IndexError, ValueError):
        await callback.answer()
        return
    debt = await get_legacy_debt(debt_id)
    if not debt:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    notice = _st("legacy_paid_ok" if paid else "legacy_unpaid_ok", lang)
    sid = str(debt.get("student_id") or "")
    if paid:
        if int(debt.get("is_paid") or 0):
            await callback.answer()
            return
        # Strict FIFO: only the oldest unpaid month (#N) can be marked paid.
        all_rows = await get_legacy_debts(sid, include_paid=True)
        head, head_idx = legacy_fifo_head(all_rows)
        if head is None or int(head["id"]) != debt_id:
            await callback.answer(
                _st("legacy_fifo_lock", lang, idx=head_idx or 1), show_alert=True
            )
            await _show_legacy_list(callback.message, sid, lang, edit=True)
            return
        res = await _legacy_close_fifo(
            callback.bot, user_id, callback.from_user.full_name or "", debt, debt_id
        )
        if res.get("reason") == "dates_missing":
            await _show_legacy_dates_guard(callback.message, res, lang, mode="c")
            await callback.answer()
            return
        if not res.get("ok"):
            await callback.answer(t("error_generic", lang), show_alert=True)
            return
    else:
        await set_legacy_debt_paid(debt_id, False)
        await _legacy_unpaid_history(
            user_id, callback.from_user.full_name or "", debt, bot=callback.bot
        )
    await _show_legacy_list(
        callback.message,
        str(debt.get("student_id") or ""),
        lang,
        edit=True,
        notice=notice,
    )
    await callback.answer()


async def _legacy_close_fifo(
    bot: Any, actor_id: int, actor_name: str, debt: dict[str, Any], requested_id: int
) -> dict[str, Any]:
    """Closes the OLDEST unpaid legacy month (FIFO) + history + receipt."""
    from app.services import debt_queue

    sid = str(debt.get("student_id") or "")
    before = await get_legacy_debts(sid)
    queue = debt_queue.build_queue([], before)
    res = await debt_queue.close_legacy_head(actor_id, actor_name, sid, requested_id)
    if not res.get("ok"):
        return res
    for lng in ("latn", "cyrl"):
        res["lock_notice_" + lng] = debt_queue.lock_notice(queue, lng)
    closed = dict(res["row"] or {})
    closed["fifo_label"] = res.get("label") or ""
    closed["fifo_index"] = 1
    closed["fifo_applied"] = int(res.get("applied") or 0)
    await _notify_legacy_paid(bot, closed)
    return res


async def _legacy_unpaid_history(
    actor_id: int, actor_name: str, debt: dict[str, Any], bot: Any = None
) -> None:
    """"↩️ To‘lanmagan" on a paid legacy month -> negative history row, the
    balance is re-synced everywhere (Qarzdor_Oylar, caches), then the acting
    Admin decides with 2 buttons whether the family is told."""
    sid = str(debt.get("student_id") or "")
    if not int(debt.get("is_paid") or 0):
        await sync_student_debt_everywhere(sid, reason="old month reverted")
        return
    from app.services import payment_history
    from app.services.fin_texts import ft as fin_ft

    amount = int(debt.get("paid_amount") or debt.get("original_amount") or debt.get("amount") or 0)
    span = span_from_row(debt)
    from app.services.debt_queue import legacy_source

    waived = await database.mark_payment_rows_reverted(sid, actor_name, legacy_debt_id=int(debt.get("id") or 0))
    amount = max(0, amount - waived)

    for part, kind in ((amount, "revert"), (waived, "waive_revert")):
        if not part:
            continue
        await payment_history.record_payment(
            str(debt.get("student_id") or ""),
            -part,
            fin_ft("hist_revert_label", "latn", period=legacy_source(debt, "latn")),
            actor_id=actor_id,
            actor_name=actor_name,
            actor_role="Admin",
            student_name=str(debt.get("student_name") or ""),
            group_name=str(debt.get("group_name") or ""),
            period_start=span.get("start"),
            period_end=span.get("end"),
            legacy_debt_id=int(debt.get("id") or 0),
            kind=kind,
        )
    await sync_student_debt_everywhere(sid, reason="old month reverted")
    if bot is not None:
        from app.handlers.payments import _span_payload, send_revert_notify_prompt

        await send_revert_notify_prompt(
            bot,
            actor_id,
            {
                "kind": "legacy",
                "student_id": sid,
                "student_name": str(debt.get("student_name") or sid),
                "group_name": str(debt.get("group_name") or ""),
                "label": str(debt.get("cycle_label") or "—"),
                "amount": amount,
                "debt_id": int(debt.get("id") or 0),
                "span": _span_payload(span),
            },
        )


@router.callback_query(F.data.startswith("legacy:del:"))
async def cb_legacy_delete(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        await callback.answer()
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    if not await _is_admin(user_id):
        await callback.answer(_st("no_permission", lang), show_alert=True)
        return
    try:
        debt_id = int((callback.data or "").split(":")[2])
    except (IndexError, ValueError):
        await callback.answer()
        return
    debt = await get_legacy_debt(debt_id)
    if not debt:
        await callback.answer(t("error_generic", lang), show_alert=True)
        return
    await delete_legacy_debt(debt_id)
    from app.services import debt_queue

    await debt_queue.sync_legacy_sheet(str(debt.get("student_id") or ""))
    await sync_student_debt_everywhere(str(debt.get("student_id") or ""), reason="old debt deleted")
    await _show_legacy_list(
        callback.message,
        str(debt.get("student_id") or ""),
        lang,
        edit=True,
        notice=_st("legacy_deleted_ok", lang),
    )
    await callback.answer()
