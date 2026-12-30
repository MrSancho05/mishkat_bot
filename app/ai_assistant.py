"""
Mishkat AI assistant (Google Gemini via the google-genai SDK).

* Serves the ``admin``, ``teacher``, ``student`` and ``parent`` roles (current
  active role) with full button-to-voice parity. Guests never reach Gemini,
  so no API quota is spent on them.
* Voice / audio / video notes go DIRECTLY to Gemini as audio parts (no
  intermediate "Eshitdim" echo in the chat). The conversation memory stores a
  structured summary of each voice turn (intent, group, student, draft ids)
  so short follow-ups ("Vali ham", "Ha", "Tasdiq") resolve.
* Replies are forced into the user's SAVED script (Lotin / Кирилл) with
  app.services.uz_script — never Russian.
* Strictly limited to Mishkat NTM operations; anything
  else is rejected in one sentence (often locally, without an API call).
* Read tools query Google Sheets / SQLite through the existing helpers.
* Write tools NEVER change data: they create a pending draft (10-minute TTL,
  bound to the creator's chat) shown as a card with "✅ Tasdiqlash" /
  "❌ Bekor qilish". Only the confirm button runs the existing sheets.py /
  database.py logic (incl. Audit_Log and notifications) — see execute_draft().
"""

import asyncio
import contextlib
import difflib
import html
import json
import logging
import re
import secrets
import time as _time
from collections import deque
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Optional

from app.services import delivery
from app.services.money_input import format_amount as _money_format_amount
from app import database
from app.locales import format_uz_date_list
from app.config import (
    ADMIN_IDS,
    AI_ENABLED,
    DEFAULT_GROUP_FEE,
    GEMINI_API_KEY,
    GEMINI_FALLBACK_MODEL,
    GEMINI_PRIMARY_MODEL,
    GEMINI_TEXT_MODEL,
)
from app.database import (
    AUDIT_GROUP_EDITED,
    AUDIT_STUDENT_RESTORED,
    AUDIT_STUDENT_TO_RESERVE,
    create_ai_draft,
    get_group_topics_history,
    get_lead,
    get_recent_leads,
    get_teacher_by_telegram_id,
    get_user,
    is_dynamic_admin,
    log_audit_event,
    mark_lead_contacted,
    save_lesson_topic,
)
from app.services import group_start, money_input
from app.services.uz_script import enforce_script
from app.sheets import RESERVE_GROUP_NAME, get_sheets_manager, parse_weekdays
from app.utils import (
    format_clickable_person,
    format_clickable_phone,
    AGREED_LESSON_TIME,
    LESSON_DAY_ABBR,
    format_lesson_time_display,
    is_agreed_lesson_time,
    normalize_session_times,
    now_tashkent,
    parse_lesson_sessions,
    tashkent_now_str,
    today_tashkent,
)

logger = logging.getLogger(__name__)

AI_ROLES = {"admin", "teacher", "student", "parent"}
# Staff roles get the full data/draft tool set; students and parents get the
# read-only "open my menu section" tools that mirror their own buttons.
STAFF_AI_ROLES = {"admin", "teacher"}
# Minimum spacing between two turns of the same user. Turns that come faster
# are QUEUED (per-user lock), never dropped.
RATE_LIMIT_SECONDS = 1.0
MAX_CONCURRENT_REQUESTS = 2
MAX_OUTPUT_TOKENS = 1200
TEMPERATURE = 0.2
MEMORY_TURNS = 4
MEMORY_TTL_SECONDS = 600
DRAFT_TTL_MINUTES = 10
# Chained commands ("hamma keldi faqat Ali kelmadi, keyin Aliga qarz qo'sh...")
# may need several tool calls in sequence within one user turn.
MAX_TOOL_ROUNDS = 8
# Errors on the primary model that trigger an immediate retry on the fallback.
FALLBACK_STATUS_CODES = {429, 503, 404}
# When BOTH models report a short per-minute burst (429), the request waits in
# this invisible retry ladder (seconds) while the thinking bubble keeps moving.
BURST_RETRY_DELAYS = (5, 12, 25, 45)
THINKING_STAGES = ("think_1", "think_2", "think_3")
MAX_VOICE_BYTES = 15 * 1024 * 1024
TOOL_RESULT_CHAR_LIMIT = 12000
# Voice / audio / video-note turns: longer media is refused, and the whole
# turn (transcription + tools) is capped so the user gets a clean retry prompt.
MAX_MEDIA_SECONDS = 35
MEDIA_TURN_TIMEOUT_SECONDS = 35.0
# Long lists in tool results are trimmed to this many items (plus a count).
TOOL_LIST_ITEM_LIMIT = 60

OFF_TOPIC_REPLY = {
    "latn": (
        "⚠️ Men faqat Mishkat o'quv markazi guruhlari, dars jadvali, to'lovlar va "
        "talabalar bo'yicha ishga oid savollarga javob beraman."
    ),
    "cyrl": (
        "⚠️ Мен фақат Мишкат ўқув маркази гуруҳлари, дарс жадвали, тўловлар ва "
        "талабалар бўйича ишга оид саволларга жавоб бераман."
    ),
}

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "busy_wait": "⏳ Iltimos, 1 soniya kutib qayta yozing.",
        "media_too_long": "⚠️ Ovozli xabar {limit} soniyadan oshmasin. Qisqaroq qilib qayta yuboring (masalan: «Kids 2 hamma keldi»).",
        "media_timeout": "⏳ Javob o‘z vaqtida tayyor bo‘lmadi. Iltimos, buyruqni qisqaroq qilib qayta yuboring.",
        "btn_confirm_all": "✅ Hammasini tasdiqlash ({n} ta)",
        "btn_cancel_all": "❌ Hammasini bekor qilish",
        "batch_prompt": "🧾 <b>{n} ta qoralama</b> tayyor. Hammasini bir tugma bilan tasdiqlashingiz yoki har birini alohida ko‘rib chiqishingiz mumkin.",
        "batch_result": "✅ Bajarildi: <b>{ok}</b> ta | ⚠️ Xato: <b>{failed}</b> ta",
        "batch_cancelled": "❌ {n} ta qoralama bekor qilindi. Hech narsa o‘zgartirilmadi.",
        "batch_empty": "ℹ️ Tasdiqlanmagan qoralama qolmadi.",
        "no_pending_draft": "ℹ️ Tasdiqlanadigan qoralama yo‘q.",
        "voice_confirmed": "✅ Ovozli tasdiq qabul qilindi.",
        "signature": "Mishkat NTM Ma’muriyati",
        "lang_switched": "✅ Til o‘zgartirildi: Lotin yozuvi.",
        "think_1": "🧠 Tahlil qilyapman...",
        "think_2": "🔍 Ma'lumotlarni tekshiryapman...",
        "think_3": "⚙️ Tayyorlayapman...",
        "api_busy": "⏳ AI yordamchi hozir band. Birozdan so‘ng qayta urinib ko‘ring.",
        "api_error": "⚠️ AI yordamchi vaqtincha ishlamayapti. Bot menyusidan foydalaning.",
        "empty_answer": "ℹ️ Savolni aniqroq yozib ko‘ring (masalan: guruh yoki talaba nomi bilan).",
        "voice_too_big": "⚠️ Ovozli xabar juda katta (15 MB dan oshmasin).",
        "draft_hint": "Ma’lumotlar faqat «✅ Tasdiqlash» bosilgandan keyin o‘zgaradi.",
        "btn_confirm": "✅ Tasdiqlash",
        "btn_cancel": "❌ Bekor qilish",
        "draft_expired": "⌛️ Bu qoralama eskirgan (10 daqiqa). So‘rovni qayta yuboring.",
        "draft_done": "ℹ️ Bu qoralama allaqachon ko‘rib chiqilgan.",
        "draft_forbidden": "⛔️ Bu qoralama sizga tegishli emas.",
        "draft_not_found": "ℹ️ Qoralama topilmadi.",
        "draft_cancelled": "❌ Bekor qilindi. Hech narsa o‘zgartirilmadi.",
        "no_permission": "⛔️ Bu amal uchun ruxsatingiz yo‘q.",
        "exec_failed": "⚠️ Amalni bajarib bo‘lmadi: {reason}",
        "title_schedule": "🗓 <b>Dars jadvalini o‘zgartirish (qoralama)</b>",
        "title_payment": "💳 <b>To‘lovni tasdiqlash (qoralama)</b>",
        "title_to_zaxira": "⏸ <b>Talabani Zaxiraga o‘tkazish (qoralama)</b>",
        "title_restore": "▶️ <b>Talabani darsga tiklash (qoralama)</b>",
        "title_lead": "📞 <b>Lid bilan bog‘lanildi (qoralama)</b>",
        "title_topic": "📝 <b>Dars mavzusini saqlash (qoralama)</b>",
        "done_schedule": "✅ <b>{group}</b> guruhi jadvali yangilandi. Xabar yuborildi: {sent} ta.",
        "done_payment": "✅ <b>{student}</b> ({group}) — <b>{cycle}</b> to‘lovi tasdiqlandi.",
        "done_payment_partial": "🟡 <b>{student}</b> ({group}) — <b>{cycle}</b>: qisman to‘lov saqlandi. To‘langan: <b>{paid} so'm</b>, qolgan qarz: <b>{remaining} so'm</b>.",
        "done_payment_partial_edit": "✏️ <b>{student}</b> ({group}) — <b>{cycle}</b>: qisman to‘lov o‘zgartirildi. To‘langan: <b>{paid} so'm</b>, qolgan qarz: <b>{remaining} so'm</b>.",
        "done_to_zaxira": "✅ <b>{student}</b> Zaxiraga o‘tkazildi (avvalgi guruh: {group}).",
        "done_restore": "✅ <b>{student}</b> <b>{group}</b> guruhiga tiklandi.",
        "done_lead": "✅ Lid #{lead_id} ({name}) «Bog'lanildi» deb belgilandi.",
        "done_topic": (
            "✅ <b>{group}</b> — {date} mavzusi saqlandi. U 30 daqiqadan so‘ng "
            "avtomatik e’lon qilinadi."
        ),
        "done_topic_published": "✅ <b>{group}</b> — {date} mavzusi saqlandi va e’lon qilindi (yuborildi: {sent}).",
        "done_student_edit": "✅ <b>{student}</b>: {field} → <b>{value}</b>",
        "done_device_link": "📱 <b>{student}</b> uchun qurilmaga ulash havolasi:\n<code>{link}</code>",
        "done_group_update": "✅ <b>{group}</b> guruhi yangilandi: {parts}",
        "done_group_delete": "🗑 <b>{group}</b> guruhi o‘chirildi (talabalar Zahira guruhiga o‘tkazildi).",
        "done_teacher_invite": "🔗 Ustoz taklif havolasi ({group}):\n<code>{link}</code>",
        "link_group_hint": "👥 Telegram guruhini ulash uchun guruh chatida yuboring:\n<code>/link_group {group}</code>",
        "done_attendance_clear": "🧹 <b>{group}</b> — {date} yo‘qlamasi tozalandi. O‘tilgan darslar: {count}.",
        "done_topic_delete": "🗑 <b>{group}</b> — {date} dars mavzusi o‘chirildi.",
        "done_legacy_add": "📜 <b>{student}</b> uchun avvalgi qarz qo‘shildi: <b>{amount} so'm</b>.",
        "done_legacy_edit": "📜 Avvalgi qarz #{debt_id} yangilandi.",
        "done_legacy_delete": "🗑 Avvalgi qarz #{debt_id} o‘chirildi.",
        "done_legacy_dates": "📅 <b>{student}</b>: eski qarz sanalari saqlandi ({count} ta oy).",
        "done_lead_delete": "🗑 Lid #{lead_id} ({name}) o‘chirildi.",
        "done_debt_notice": "🔔 Qarz eslatmasi yuborildi: talabalar — <b>{students}</b>, ota-onalar — <b>{parents}</b> (jami {total}).",
        "debt_notice_skipped": "ℹ️ Qarzi yo‘q, yuborilmadi: {names}",
        "done_admin_invite": "👑 Admin taklif havolasi (bir martalik):\n<code>{link}</code>",
        "done_admin_delete": "🗑 <b>{name}</b> adminlar ro‘yxatidan olib tashlandi.",
        "done_observer_invite": "👁 Kuzatuvchi taklif havolasi (bir martalik):\n<code>{link}</code>",
        "done_observer_assign": "👁 <b>{name}</b> (<code>{tg_id}</code>) kuzatuvchi etib tayinlandi.",
        "done_observer_remove": "🗑 <b>{name}</b> kuzatuvchilar ro‘yxatidan olib tashlandi.",
        "lbl_group": "📚 Guruh",
        "lbl_student": "👤 Talaba",
        "lbl_cycle": "🗓 Sikl",
        "lbl_amount": "💰 Summa",
        "lbl_time": "⏰ Dars vaqti",
        "lbl_days": "📆 Dars kunlari",
        "lbl_count": "🔢 Oylik darslar",
        "lbl_date": "📅 Sana",
        "lbl_topic": "📝 Mavzu",
        "lbl_plan": "📋 Reja",
        "lbl_lead": "📞 Lid",
        "lbl_target": "➡️ Guruh",
    },
    "cyrl": {
        "busy_wait": "⏳ Илтимос, 1 сония кутиб қайта ёзинг.",
        "media_too_long": "⚠️ Овозли хабар {limit} сониядан ошмасин. Қисқароқ қилиб қайта юборинг (масалан: «Кидс 2 ҳамма келди»).",
        "media_timeout": "⏳ Жавоб ўз вақтида тайёр бўлмади. Илтимос, буйруқни қисқароқ қилиб қайта юборинг.",
        "btn_confirm_all": "✅ Ҳаммасини тасдиқлаш ({n} та)",
        "btn_cancel_all": "❌ Ҳаммасини бекор қилиш",
        "batch_prompt": "🧾 <b>{n} та қоралама</b> тайёр. Ҳаммасини бир тугма билан тасдиқлашингиз ёки ҳар бирини алоҳида кўриб чиқишингиз мумкин.",
        "batch_result": "✅ Бажарилди: <b>{ok}</b> та | ⚠️ Хато: <b>{failed}</b> та",
        "batch_cancelled": "❌ {n} та қоралама бекор қилинди. Ҳеч нарса ўзгартирилмади.",
        "batch_empty": "ℹ️ Тасдиқланмаган қоралама қолмади.",
        "no_pending_draft": "ℹ️ Тасдиқланадиган қоралама йўқ.",
        "voice_confirmed": "✅ Овозли тасдиқ қабул қилинди.",
        "signature": "Мишкат НТМ Маъмурияти",
        "lang_switched": "✅ Тил ўзгартирилди: Кирилл ёзуви.",
        "think_1": "🧠 Таҳлил қиляпман...",
        "think_2": "🔍 Маълумотларни текширяпман...",
        "think_3": "⚙️ Тайёрлаяпман...",
        "api_busy": "⏳ AI ёрдамчи ҳозир банд. Бироздан сўнг қайта уриниб кўринг.",
        "api_error": "⚠️ AI ёрдамчи вақтинча ишламаяпти. Бот менюсидан фойдаланинг.",
        "empty_answer": "ℹ️ Саволни аниқроқ ёзиб кўринг (масалан: гуруҳ ёки талаба номи билан).",
        "voice_too_big": "⚠️ Овозли хабар жуда катта (15 MB дан ошмасин).",
        "draft_hint": "Маълумотлар фақат «✅ Тасдиқлаш» босилгандан кейин ўзгаради.",
        "btn_confirm": "✅ Тасдиқлаш",
        "btn_cancel": "❌ Бекор қилиш",
        "draft_expired": "⌛️ Бу қоралама эскирган (10 дақиқа). Сўровни қайта юборинг.",
        "draft_done": "ℹ️ Бу қоралама аллақачон кўриб чиқилган.",
        "draft_forbidden": "⛔️ Бу қоралама сизга тегишли эмас.",
        "draft_not_found": "ℹ️ Қоралама топилмади.",
        "draft_cancelled": "❌ Бекор қилинди. Ҳеч нарса ўзгартирилмади.",
        "no_permission": "⛔️ Бу амал учун рухсатингиз йўқ.",
        "exec_failed": "⚠️ Амални бажариб бўлмади: {reason}",
        "title_schedule": "🗓 <b>Дарс жадвалини ўзгартириш (қоралама)</b>",
        "title_payment": "💳 <b>Тўловни тасдиқлаш (қоралама)</b>",
        "title_to_zaxira": "⏸ <b>Талабани Захирага ўтказиш (қоралама)</b>",
        "title_restore": "▶️ <b>Талабани дарсга тиклаш (қоралама)</b>",
        "title_lead": "📞 <b>Лид билан боғланилди (қоралама)</b>",
        "title_topic": "📝 <b>Дарс мавзусини сақлаш (қоралама)</b>",
        "done_schedule": "✅ <b>{group}</b> гуруҳи жадвали янгиланди. Хабар юборилди: {sent} та.",
        "done_payment": "✅ <b>{student}</b> ({group}) — <b>{cycle}</b> тўлови тасдиқланди.",
        "done_payment_partial": "🟡 <b>{student}</b> ({group}) — <b>{cycle}</b>: қисман тўлов сақланди. Тўланган: <b>{paid} сўм</b>, қолган қарз: <b>{remaining} сўм</b>.",
        "done_payment_partial_edit": "✏️ <b>{student}</b> ({group}) — <b>{cycle}</b>: қисман тўлов ўзгартирилди. Тўланган: <b>{paid} сўм</b>, қолган қарз: <b>{remaining} сўм</b>.",
        "done_to_zaxira": "✅ <b>{student}</b> Захирага ўтказилди (аввалги гуруҳ: {group}).",
        "done_restore": "✅ <b>{student}</b> <b>{group}</b> гуруҳига тикланди.",
        "done_lead": "✅ Лид #{lead_id} ({name}) «Боғланилди» деб белгиланди.",
        "done_topic": (
            "✅ <b>{group}</b> — {date} мавзуси сақланди. У 30 дақиқадан сўнг "
            "автоматик эълон қилинади."
        ),
        "done_topic_published": "✅ <b>{group}</b> — {date} мавзуси сақланди ва эълон қилинди (юборилди: {sent}).",
        "done_student_edit": "✅ <b>{student}</b>: {field} → <b>{value}</b>",
        "done_device_link": "📱 <b>{student}</b> учун қурилмага улаш ҳаволаси:\n<code>{link}</code>",
        "done_group_update": "✅ <b>{group}</b> гуруҳи янгиланди: {parts}",
        "done_group_delete": "🗑 <b>{group}</b> гуруҳи ўчирилди (талабалар Захира гуруҳига ўтказилди).",
        "done_teacher_invite": "🔗 Устоз таклиф ҳаволаси ({group}):\n<code>{link}</code>",
        "link_group_hint": "👥 Telegram гуруҳини улаш учун гуруҳ чатида юборинг:\n<code>/link_group {group}</code>",
        "done_attendance_clear": "🧹 <b>{group}</b> — {date} йўқламаси тозаланди. Ўтилган дарслар: {count}.",
        "done_topic_delete": "🗑 <b>{group}</b> — {date} дарс мавзуси ўчирилди.",
        "done_legacy_add": "📜 <b>{student}</b> учун аввалги қарз қўшилди: <b>{amount} сўм</b>.",
        "done_legacy_edit": "📜 Аввалги қарз #{debt_id} янгиланди.",
        "done_legacy_delete": "🗑 Аввалги қарз #{debt_id} ўчирилди.",
        "done_legacy_dates": "📅 <b>{student}</b>: эски қарз саналари сақланди ({count} та ой).",
        "done_lead_delete": "🗑 Лид #{lead_id} ({name}) ўчирилди.",
        "done_debt_notice": "🔔 Қарз эслатмаси юборилди: талабалар — <b>{students}</b>, ота-оналар — <b>{parents}</b> (жами {total}).",
        "debt_notice_skipped": "ℹ️ Қарзи йўқ, юборилмади: {names}",
        "done_admin_invite": "👑 Админ таклиф ҳаволаси (бир марталик):\n<code>{link}</code>",
        "done_admin_delete": "🗑 <b>{name}</b> админлар рўйхатидан олиб ташланди.",
        "done_observer_invite": "👁 Кузатувчи таклиф ҳаволаси (бир марталик):\n<code>{link}</code>",
        "done_observer_assign": "👁 <b>{name}</b> (<code>{tg_id}</code>) кузатувчи этиб тайинланди.",
        "done_observer_remove": "🗑 <b>{name}</b> кузатувчилар рўйхатидан олиб ташланди.",
        "lbl_group": "📚 Гуруҳ",
        "lbl_student": "👤 Талаба",
        "lbl_cycle": "🗓 Цикл",
        "lbl_amount": "💰 Сумма",
        "lbl_time": "⏰ Дарс вақти",
        "lbl_days": "📆 Дарс кунлари",
        "lbl_count": "🔢 Ойлик дарслар",
        "lbl_date": "📅 Сана",
        "lbl_topic": "📝 Мавзу",
        "lbl_plan": "📋 Режа",
        "lbl_lead": "📞 Лид",
        "lbl_target": "➡️ Гуруҳ",
    },
}


# Internal failure codes -> human text. Raw codes / exception messages are
# never shown to users ("Zero raw English errors").
FAIL_REASONS: dict[str, tuple[str, str]] = {
    "future_date": ("kelajakdagi sana uchun yo‘qlama qilib bo‘lmaydi", "келажакдаги сана учун йўқлама қилиб бўлмайди"),
    "student_not_found": ("talaba topilmadi", "талаба топилмади"),
    "transfer_failed": ("talabani ko‘chirib bo‘lmadi", "талабани кўчириб бўлмади"),
    "group_not_found": ("guruh topilmadi", "гуруҳ топилмади"),
    "topic_not_found": ("bu sana uchun mavzu topilmadi", "бу сана учун мавзу топилмади"),
    "legacy_debt_not_found": ("eski qarz yozuvi topilmadi", "эски қарз ёзуви топилмади"),
    "already_paid": ("bu sikl allaqachon to‘langan", "бу цикл аллақачон тўланган"),
    "not_paid_yet": ("bu sikl hali to‘lanmagan", "бу цикл ҳали тўланмаган"),
    "cycle_not_found": ("sikl topilmadi", "цикл топилмади"),
    "no_permission": ("bu amal uchun ruxsat yo‘q", "бу амал учун рухсат йўқ"),
    "sheets_failed": ("Google Sheets bilan aloqa uzildi, birozdan so‘ng qayta urinib ko‘ring", "Google Sheets билан алоқа узилди, бироздан сўнг қайта уриниб кўринг"),
    "date_not_in_cycle": ("bu sana joriy sikl jadvalida yo‘q", "бу сана жорий цикл жадвалида йўқ"),
    "needs_extra": ("bu sana joriy sikl jadvalida yo‘q", "бу сана жорий цикл жадвалида йўқ"),
    "failed": ("sanani jadvalga qo‘shib bo‘lmadi", "санани жадвалга қўшиб бўлмади"),
    "internal": ("texnik nosozlik, birozdan so‘ng qayta urinib ko‘ring", "техник носозлик, бироздан сўнг қайта уриниб кўринг"),
}


def friendly_reason(code: Any, lang: str) -> str:
    pair = FAIL_REASONS.get(str(code or "").strip()) or FAIL_REASONS["internal"]
    return pair[1] if lang == "cyrl" else pair[0]


def tr(key: str, lang: str, **kwargs: Any) -> str:
    table = TEXTS.get(lang) or TEXTS["latn"]
    template = table.get(key) or TEXTS["latn"].get(key, key)
    if key == "exec_failed" and "reason" in kwargs:
        kwargs = {**kwargs, "reason": friendly_reason(html.unescape(str(kwargs["reason"])), lang)}
    return template.format(**kwargs) if kwargs else template


# ----------------------------------------------------------------------
# Role gate, script detection, trivial / off-topic pre-filters
# ----------------------------------------------------------------------


async def resolve_ai_role(user_id: int) -> Optional[str]:
    """
    'admin' / 'teacher' when the user's CURRENT active role is one of them,
    otherwise None (students, parents, guests, and staff who switched their
    active role to student / parent never reach Gemini).
    """
    # 👁 Kuzatuvchi accounts are read-only and never reach the AI.
    if user_id not in ADMIN_IDS:
        try:
            if await database.is_observer(user_id):
                return None
        except Exception:
            logger.debug("[AI] observer check failed for %s", user_id, exc_info=True)
    db_user = await get_user(user_id)
    active = str((db_user or {}).get("active_role") or (db_user or {}).get("role") or "")
    if active in {"student", "parent"}:
        return active
    if active == "guest":
        return None
    is_admin_user = user_id in ADMIN_IDS
    if not is_admin_user:
        try:
            is_admin_user = await is_dynamic_admin(user_id)
        except Exception:
            is_admin_user = False
    if is_admin_user:
        return "teacher" if active == "teacher" else "admin"
    if active == "teacher":
        return "teacher"
    if await get_teacher_by_telegram_id(user_id):
        return "teacher"
    # Teachers registered only in Google Sheets (Ustozlar / Guruhlar.Ustoz_Chat_ID).
    try:
        if await asyncio.to_thread(get_sheets_manager().is_teacher, user_id):
            return "teacher"
    except Exception:
        logger.exception("[AI] Sheets teacher lookup failed for %s", user_id)
    return None


def detect_script(text: str, fallback: str = "latn") -> str:
    cyr = len(re.findall(r"[Ѐ-ӿ]", text or ""))
    lat = len(re.findall(r"[A-Za-z]", text or ""))
    if cyr == 0 and lat == 0:
        return fallback if fallback in {"latn", "cyrl"} else "latn"
    return "cyrl" if cyr > lat else "latn"


def is_trivial(text: str) -> bool:
    """'+', '-', '.', '?', 'ok', emoji-only... -> no API call."""
    cleaned = (text or "").strip()
    if len(cleaned) <= 2:
        return True
    return not any(ch.isalnum() for ch in cleaned)


_WORK_HINT_RE = re.compile(
    r"guruh|гуруҳ|talaba|талаба|o.quvchi|ўқувчи|dars|дарс|to.lov|тўлов|qarz|қарз|"
    r"ustoz|устоз|lid|лид|mavzu|мавзу|jadval|жадвал|yo.qlama|йўқлама|sikl|цикл|"
    r"zaxira|захира|ota-ona|ота-она|kurs|курс|mishkat|мишкат|bot|бот|admin|админ|"
    r"student|group|lesson|payment|debt|teacher|schedule|attendance",
    re.IGNORECASE,
)
_OFF_TOPIC_RE = re.compile(
    r"ob-?havo|об-?ҳаво|weather|hazil|ҳазил|latifa|латифа|anekdot|анекдот|joke|"
    r"she.r yoz|шеър ёз|poem|futbol|футбол|football|kino|кино|film|фильм|movie|"
    r"retsept|рецепт|recipe|yangilik|янгилик|\bnews\b|siyosat|сиёсат|politic|"
    r"python|javascript|\bjava\b|\bc\+\+|\bcode\b|kod yoz|код ёз|programm|"
    r"bitcoin|kripto|крипто|crypto|valyuta kursi|dollar kursi|horoscope|munajjim|"
    r"tarjima qil|translate|qo.shiq|қўшиқ|\bsong\b|o.yin|ўйин|\bgame\b",
    re.IGNORECASE,
)


def looks_off_topic(text: str) -> bool:
    """Obvious non-work requests are rejected locally (zero tokens)."""
    cleaned = text or ""
    return bool(_OFF_TOPIC_RE.search(cleaned)) and not _WORK_HINT_RE.search(cleaned)


# ----------------------------------------------------------------------
# Rate limits & short conversation memory
# ----------------------------------------------------------------------

_last_request_at: dict[int, float] = {}
_memory: dict[int, tuple[float, deque]] = {}
_semaphore: Optional[asyncio.Semaphore] = None


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    return _semaphore


def check_and_mark_rate_limit(user_id: int) -> bool:
    """True = allowed now (and the slot is taken); False = too soon."""
    now_ts = _time.monotonic()
    last = _last_request_at.get(user_id)
    if last is not None and now_ts - last < RATE_LIMIT_SECONDS:
        return False
    _last_request_at[user_id] = now_ts
    return True


_user_locks: dict[int, asyncio.Lock] = {}


@contextlib.asynccontextmanager
async def user_turn(user_id: int):
    """
    Per-user queue: turns of the same user run one after another, at least
    RATE_LIMIT_SECONDS apart. A fast second message WAITS instead of being
    dropped ("⏳ kutib qayta yozing" is no longer needed).
    """
    lock = _user_locks.get(user_id)
    if lock is None:
        lock = _user_locks[user_id] = asyncio.Lock()
    async with lock:
        last = _last_request_at.get(user_id)
        if last is not None:
            wait = RATE_LIMIT_SECONDS - (_time.monotonic() - last)
            if wait > 0:
                await asyncio.sleep(wait)
        _last_request_at[user_id] = _time.monotonic()
        try:
            yield
        finally:
            _last_request_at[user_id] = _time.monotonic()


def _history(user_id: int) -> list[tuple[str, str]]:
    entry = _memory.get(user_id)
    if not entry:
        return []
    ts, turns = entry
    if _time.monotonic() - ts > MEMORY_TTL_SECONDS:
        _memory.pop(user_id, None)
        return []
    return list(turns)


def _remember(user_id: int, user_text: str, model_text: str) -> None:
    entry = _memory.get(user_id)
    turns = entry[1] if entry and _time.monotonic() - entry[0] <= MEMORY_TTL_SECONDS else None
    if turns is None:
        turns = deque(maxlen=MEMORY_TURNS)
    turns.append((user_text[:600], model_text[:600]))
    _memory[user_id] = (_time.monotonic(), turns)


# user_id -> (monotonic ts, group name): the last group the user worked with,
# so short follow-ups ("Vali ham", "mavzu: Present Simple") need no group.
_last_group: dict[int, tuple[float, str]] = {}


def remember_group(user_id: int, group_name: str) -> None:
    if group_name:
        _last_group[user_id] = (_time.monotonic(), str(group_name))


# user_id -> (monotonic ts, student id): the student just talked about, for
# "qolganini yopib qo'y" / "shu to'lovni bekor qil".
_last_student: dict[int, tuple[float, str]] = {}


def remember_student(user_id: int, student_id: str) -> None:
    if student_id:
        _last_student[user_id] = (_time.monotonic(), str(student_id))


def last_student(user_id: int) -> str:
    entry = _last_student.get(user_id)
    if not entry or _time.monotonic() - entry[0] > MEMORY_TTL_SECONDS:
        return ""
    return entry[1]


def last_group(user_id: int) -> str:
    entry = _last_group.get(user_id)
    if not entry or _time.monotonic() - entry[0] > MEMORY_TTL_SECONDS:
        return ""
    return entry[1]


_TURN_SLOT_KEYS: tuple[tuple[str, str], ...] = (
    ("group", "guruh"),
    ("group_name", "guruh"),
    ("student", "talaba"),
    ("student_name", "talaba"),
    ("name", "shaxs"),
    ("person", "shaxs"),
    ("query", "so‘rov"),
    ("date", "sana"),
    ("section", "bo‘lim"),
    ("script", "yozuv"),
    ("decision", "qaror"),
)


def summarize_turn(
    tool_calls: list[tuple[str, dict[str, Any]]], drafts: list[dict[str, Any]], voice: bool = True
) -> str:
    """
    Structured memory line of one turn (stored instead of a bare
    '[ovozli xabar]' placeholder), e.g.
    '[ovozli buyruq] niyat: prepare_attendance; guruh: Kids 2; talaba: Ali; qoralama: 3f2a1b'.
    """
    intents: list[str] = []
    slots: dict[str, list[str]] = {}

    def _add(label: str, value: Any) -> None:
        text = " ".join(str(value or "").split())[:60]
        if text and text not in slots.setdefault(label, []):
            slots[label].append(text)

    for name, args in tool_calls:
        if name and name not in intents:
            intents.append(name)
        for key, label in _TURN_SLOT_KEYS:
            _add(label, (args or {}).get(key))
    for d in drafts:
        payload = d.get("payload") or {}
        _add("guruh", payload.get("group"))
        _add("talaba", payload.get("student_name"))
    parts = ["niyat: " + (", ".join(intents[:6]) if intents else "suhbat")]
    for label in ("guruh", "talaba", "shaxs", "so‘rov", "sana", "bo‘lim", "yozuv", "qaror"):
        if slots.get(label):
            parts.append(f"{label}: " + ", ".join(slots[label][:5]))
    draft_ids = [str(d.get("draft_id")) for d in drafts if d.get("draft_id")]
    if draft_ids:
        parts.append("qoralama: " + ", ".join(draft_ids[:6]))
    head = "[ovozli buyruq]" if voice else "[buyruq]"
    return f"{head} " + "; ".join(parts)


def summarize_drafts(drafts: list[dict[str, Any]]) -> str:
    """Compact memory line of the drafts of one turn: '[qoralama: attendance Kids 2 (Vali ❌)]'."""
    parts: list[str] = []
    for d in drafts:
        payload = d.get("payload") or {}
        bits = [str(d.get("action") or "")]
        for key in ("group", "student_name", "date_dmy", "date_full", "topic", "field", "value", "kind"):
            val = payload.get(key)
            if val:
                bits.append(str(val)[:60])
        if d.get("action") == "attendance":
            names = payload.get("names") or {}
            absent = [names.get(sid, sid) for sid, mark in (payload.get("marks") or {}).items() if mark == "❌"]
            bits.append("kelmadi: " + (", ".join(absent[:10]) if absent else "yo'q"))
        parts.append(" ".join(bits))
    return "[qoralama: " + "; ".join(parts) + "]" if parts else ""


# ----------------------------------------------------------------------
# Tool context & lookup helpers
# ----------------------------------------------------------------------


class ToolContext:
    def __init__(
        self, user_id: int, role: str, lang: str, actor_name: str, bot: Any = None
    ) -> None:
        self.bot = bot
        self.user_id = user_id
        self.role = role
        self.lang = lang
        self.actor_name = actor_name
        self.drafts: list[dict[str, Any]] = []
        # Native Telegram contact cards ("📞 Call") and HTML info cards that the
        # handler sends next to the model's text answer.
        self.contacts: list[dict[str, str]] = []
        self.info_cards: list[str] = []
        # Set when the user switched their bot language (handler re-sends menu).
        self.menu_lang: Optional[str] = None
        # Button sections ("📅 Dars jadvali", "💳 To‘lovlarim"...) the handler
        # opens with the SAME code as the reply-keyboard buttons.
        self.menu_sections: list[str] = []
        # Voice/text "Ha / Tasdiq / Bekor / Hammasini tasdiqla" for an open
        # draft card: {"confirm": bool, "all": bool}; the handler runs it with
        # the same atomic claim as the card buttons.
        self.pending_decision: Optional[dict[str, bool]] = None
        # Admin just named a student / group / keyword: the handler opens the
        # same action card as the typed quick search.
        self.lookup: str = ""
        self.debtors_report: Optional[dict[str, Any]] = None
        # Every tool dispatched this turn (name + key args) -> structured memory.
        self.turn_log: list[tuple[str, dict[str, Any]]] = []
        self._groups: Optional[list[dict[str, Any]]] = None
        self._students: Optional[list[dict[str, Any]]] = None

    async def groups(self) -> list[dict[str, Any]]:
        """Groups this user may touch: all for admin, only own for teacher."""
        if self._groups is None:
            sheets = get_sheets_manager()
            self._groups = await asyncio.to_thread(
                sheets.get_groups_for_role, self.user_id, self.role == "admin"
            )
        return self._groups

    async def group_names_lower(self) -> set[str]:
        return {str(g.get("Guruh_Nomi") or "").strip().lower() for g in await self.groups()}

    async def students(self) -> list[dict[str, Any]]:
        """Students visible to this user (teacher: only their groups)."""
        if self._students is None:
            sheets = get_sheets_manager()
            rows = await asyncio.to_thread(sheets.get_all_students, None, False)
            if self.role != "admin":
                allowed = await self.group_names_lower()
                rows = [
                    s for s in rows if str(s.get("Guruh") or "").strip().lower() in allowed
                ]
            self._students = rows
        return self._students


# Uzbek / Russian Cyrillic -> Uzbek Latin, so "Кидс 2" == "Kids 2" and
# "Алиев" == "Aliyev"-ish (the fuzzy matcher absorbs the remaining 1-letter gaps).
_CYR_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "j", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "'",
    "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya", "ў": "o'", "қ": "q",
    "ғ": "g'", "ҳ": "h",
}
_CYR_TABLE = str.maketrans(_CYR_TO_LAT)


def translit_to_latin(text: Any) -> str:
    """Lower-cased Uzbek Latin form of `text` (Cyrillic letters transliterated)."""
    return str(text or "").casefold().translate(_CYR_TABLE)


def _norm(text: Any) -> str:
    cleaned = str(text or "").replace("’", "'").replace("‘", "'").replace("ʻ", "'").replace("ʼ", "'")
    return " ".join(translit_to_latin(cleaned).split())


async def _match_group(ctx: ToolContext, query: str) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    groups = await ctx.groups()
    q = _norm(query)
    if not q:
        return None, {"error": "group_required", "available_groups": _names(groups)}
    by_name = {_norm(g.get("Guruh_Nomi")): g for g in groups}
    if q in by_name:
        return by_name[q], {}
    contains = [g for key, g in by_name.items() if q in key or key in q]
    if len(contains) == 1:
        return contains[0], {}
    close = difflib.get_close_matches(q, list(by_name), n=3, cutoff=0.6)
    if len(close) == 1:
        return by_name[close[0]], {}
    candidates = [by_name[c]["Guruh_Nomi"] for c in close] or [g["Guruh_Nomi"] for g in contains]
    if candidates:
        return None, {"error": "ambiguous_group", "candidates": candidates[:5]}
    return None, {
        "error": "group_not_found_or_not_allowed",
        "available_groups": _names(groups),
    }


def _lesson_today_groups(groups: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    out = []
    for g in groups:
        if today.weekday() not in parse_weekdays(g.get("Dars_Kunlari", "")):
            continue
        start_raw = str(g.get("Boshlanish_Sanasi") or "").strip().lstrip("'")
        try:
            if start_raw and datetime.strptime(start_raw, "%d.%m.%Y").date() > today:
                continue
        except ValueError:
            pass
        out.append(g)
    return out


def _session_starts_today(group: dict[str, Any], today: date) -> list[int]:
    """Lesson start times of `group` today, as minutes after midnight."""
    uniform, per_day = parse_lesson_sessions(group.get("Dars_Vaqti"))
    times = uniform if uniform is not None else per_day.get(today.weekday(), [])
    out: list[int] = []
    for value in times or []:
        m = re.match(r"(\d{1,2}):(\d{2})", str(value))
        if m:
            out.append(int(m.group(1)) * 60 + int(m.group(2)))
    return out


async def default_group(ctx: "ToolContext") -> tuple[Optional[dict[str, Any]], str]:
    """
    Slot default when the user did not name a group (attendance, topic,
    homework, cancel / extra lesson). Order:
      1. the user's single active (not frozen) group;
      2. the lesson running NOW (30 min before start .. 2.5 h after), or the
         single lesson group of today (Asia/Tashkent);
      3. the last group mentioned in this conversation (memory, 10 min);
      4. nothing -> the caller asks "Qaysi guruh?".
    """
    from app.services import group_freeze

    groups = [
        g
        for g in await ctx.groups()
        if str(g.get("Guruh_Nomi") or "").strip()
        and str(g.get("Guruh_Nomi")).strip().lower() != RESERVE_GROUP_NAME.lower()
    ]
    try:
        frozen_keys = await group_freeze.frozen_group_keys()
    except Exception:
        frozen_keys = set()
    active = []
    for g in groups:
        try:
            if await group_freeze.is_group_frozen(g.get("Guruh_Nomi"), g, frozen_keys):
                continue
        except Exception:
            logger.debug("freeze check failed", exc_info=True)
        active.append(g)
    if len(active) == 1:
        return active[0], "single_group"
    now = now_tashkent()
    today = now.date()
    todays = _lesson_today_groups(active, today)
    now_min = now.hour * 60 + now.minute
    running = [
        g for g in todays if any(start - 30 <= now_min <= start + 150 for start in _session_starts_today(g, today))
    ]
    if len(running) == 1:
        return running[0], "lesson_now"
    if len(todays) == 1:
        return todays[0], "only_lesson_today"
    remembered = _norm(last_group(ctx.user_id))
    if remembered:
        for g in active:
            if _norm(g.get("Guruh_Nomi")) == remembered:
                return g, "last_mentioned"
    return None, ""


async def _match_group_or_default(
    ctx: "ToolContext", query: str
) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """_match_group, but an EMPTY group falls back to default_group()."""
    if _norm(query):
        return await _match_group(ctx, query)
    grp, how = await default_group(ctx)
    if grp is not None:
        logger.info("[AI] group default user=%s -> %s (%s)", ctx.user_id, grp.get("Guruh_Nomi"), how)
        return grp, {"defaulted_from": how}
    return None, {
        "error": "group_required",
        "ask": "Qaysi guruh?",
        "available_groups": _names(await ctx.groups()),
    }


def _names(groups: list[dict[str, Any]]) -> list[str]:
    return [str(g.get("Guruh_Nomi") or "") for g in groups][:40]


def _name_match_score(q_tokens: list[str], name_parts: list[str]) -> float:
    """
    Every typed word must match a DIFFERENT part of the name: a prefix
    ("Ali Val" -> "Ali Valiyev") or a close spelling (>= 0.8, "Valiev" ->
    "Valiyev"). Word order is free. "Vali Aliyev" therefore never matches
    "Ali Valiyev". Returns 0 when not matched, else a score in (0, 1].
    """
    if not q_tokens or not name_parts:
        return 0.0
    remaining = list(name_parts)
    total = 0.0
    for tok in q_tokens:
        best_idx, best_score = -1, 0.0
        for idx, part in enumerate(remaining):
            if part == tok:
                score = 1.0
            elif part.startswith(tok) and len(tok) >= 2:
                score = 0.9
            else:
                score = difflib.SequenceMatcher(None, tok, part).ratio()
                if score < 0.8:
                    score = 0.0
            if score > best_score:
                best_idx, best_score = idx, score
        if best_idx < 0:
            return 0.0
        total += best_score
        remaining.pop(best_idx)
    # Prefer names whose every part was mentioned ("Ali Valiyev" over "Ali Valiyev Karim").
    return total / len(q_tokens) - 0.01 * len(remaining)


def _fuzzy_pick(
    query: str, students: list[dict[str, Any]]
) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """Talaba_ID / phone / fuzzy F.I.O. match inside `students`."""
    q = _norm(query)
    if not q:
        return None, {"error": "student_required"}
    for s in students:
        if _norm(s.get("Talaba_ID")) == q:
            return s, {}
    q_digits = re.sub(r"\D", "", q)
    if len(q_digits) >= 7:
        phone_hits = [
            s
            for s in students
            if q_digits[-9:] in re.sub(r"\D", "", str(s.get("Talaba_Tel") or ""))
        ]
        if len(phone_hits) == 1:
            return phone_hits[0], {}
    scored: list[tuple[float, dict[str, Any]]] = []
    q_tokens = q.split()
    for s in students:
        name = _norm(s.get("F.I.O."))
        if not name:
            continue
        score = _name_match_score(q_tokens, name.split())
        if score > 0:
            scored.append((score, s))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return None, {"error": "student_not_found_or_not_allowed", "query": query}
    best = scored[0]
    ties = [s for r, s in scored if r >= best[0] - 0.02]
    if len(ties) > 1:
        return None, {
            "error": "ambiguous_student",
            "query": query,
            "candidates": [
                f"{s.get('F.I.O.')} ({s.get('Talaba_ID')}, {s.get('Guruh')})" for s in ties[:6]
            ],
        }
    return best[1], {}


async def _match_student(
    ctx: ToolContext, query: str, group_name: str = ""
) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    students = await ctx.students()
    if group_name:
        g_key = group_name.strip().lower()
        scoped = [
            s
            for s in students
            if str(s.get("Guruh") or "").strip().lower() == g_key
            or str(s.get("Sobiq_Guruh") or "").strip().lower() == g_key
        ]
        students = scoped or students
    student, err = _fuzzy_pick(query, students)
    if student:
        remember_student(ctx.user_id, str(student.get("Talaba_ID") or ""))
    return student, err


def _parse_lesson_date(raw: str) -> Optional[date]:
    text = _norm(raw)
    today = today_tashkent()
    if text in {"bugun", "бугун", "today"}:
        return today
    if text in {"ertaga", "эртага", "tomorrow"}:
        return today + timedelta(days=1)
    if text in {"kecha", "кеча", "yesterday"}:
        return today - timedelta(days=1)
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})", text)
    if m:
        try:
            return date(today.year, int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def _fmt_money(amount: Any) -> str:
    return _money_format_amount(amount)


# ----------------------------------------------------------------------
# READ tools
# ----------------------------------------------------------------------


async def tool_list_groups(ctx: ToolContext) -> dict[str, Any]:
    groups = await ctx.groups()
    students = await ctx.students()
    active_by_group: dict[str, int] = {}
    for s in students:
        if str(s.get("Status") or "").strip() == "O'qiyapti":
            key = str(s.get("Guruh") or "").strip().lower()
            active_by_group[key] = active_by_group.get(key, 0) + 1
    teacher_names = await _teacher_name_map()
    return {
        "groups": [
            {
                "name": g.get("Guruh_Nomi"),
                "teacher": teacher_names.get(str(g.get("Ustoz_ID") or "").strip())
                or teacher_names.get(str(g.get("Ustoz_Chat_ID") or "").strip())
                or "",
                "days": g.get("Dars_Kunlari"),
                "time": format_lesson_time_display(g.get("Dars_Vaqti"), "latn"),
                "monthly_lessons": g.get("Oylik_Dars_Soni"),
                "lessons_done": g.get("Otilgan_Dars_Hisoblagich"),
                "lessons_per_day": g.get("Kunlik_Dars_Soni") or "1",
                "monthly_fee": g.get("Oylik_Tolov_Summa"),
                "start_date": g.get("Boshlanish_Sanasi"),
                "group_chat_linked": bool(str(g.get("Guruh_TG_Chat_ID") or "").strip()),
                "active_students": active_by_group.get(
                    str(g.get("Guruh_Nomi") or "").strip().lower(), 0
                ),
            }
            for g in groups
        ]
    }


def _strip_html_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", str(text or ""))


def _debt_raw_total_months(raw: Any) -> int:
    """Cycle months + old-debt token months of a Qarzdor_Oylar cell."""
    from app.services.debt_raw import total_months

    return total_months(raw)


async def _teacher_name_map() -> dict[str, str]:
    try:
        teachers = await asyncio.to_thread(get_sheets_manager().get_all_teachers, False)
    except Exception:
        return {}
    result: dict[str, str] = {}
    for tch in teachers:
        name = str(tch.get("F.I.O.") or "").strip()
        for key in (tch.get("Ustoz_ID"), tch.get("Chat_ID"), tch.get("Ustoz_Chat_ID")):
            if str(key or "").strip():
                result[str(key).strip()] = name
    return result


async def tool_group_details(ctx: ToolContext, group: str = "") -> dict[str, Any]:
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    name = grp["Guruh_Nomi"]
    sheets = get_sheets_manager()
    roster = [
        {
            "id": s.get("Talaba_ID"),
            "name": s.get("F.I.O."),
            "phone": s.get("Talaba_Tel"),
            "debt_months_raw": s.get("Qarzdor_Oylar"),
            "debt_months_total": _debt_raw_total_months(s.get("Qarzdor_Oylar")),
        }
        for s in await ctx.students()
        if str(s.get("Guruh") or "").strip().lower() == name.strip().lower()
        and str(s.get("Status") or "").strip() == "O'qiyapti"
    ]
    try:
        dates = await asyncio.to_thread(sheets.get_cycle_dates_with_status, name)
    except Exception:
        dates = []
    return {
        "group": name,
        "days": grp.get("Dars_Kunlari"),
        "time": format_lesson_time_display(grp.get("Dars_Vaqti"), "latn"),
        "monthly_lessons": grp.get("Oylik_Dars_Soni"),
        "lessons_done": grp.get("Otilgan_Dars_Hisoblagich"),
        "monthly_fee": grp.get("Oylik_Tolov_Summa"),
        "active_students": roster,
        "active_cycle_lessons": [
            {
                "date": d.get("label") or d.get("date_str"),
                "status": "cancelled"
                if d.get("is_cancelled")
                else ("held" if d.get("is_marked") else "pending"),
            }
            for d in dates
        ],
    }


async def tool_list_students(
    ctx: ToolContext, status: str = "active", group: str = ""
) -> dict[str, Any]:
    rows = await ctx.students()
    if group:
        grp, err = await _match_group(ctx, group)
        if not grp:
            return err
        key = grp["Guruh_Nomi"].strip().lower()
        rows = [
            s
            for s in rows
            if str(s.get("Guruh") or "").strip().lower() == key
            or str(s.get("Sobiq_Guruh") or "").strip().lower() == key
        ]
    status = (status or "active").lower()
    if status == "active":
        rows = [s for s in rows if str(s.get("Status") or "").strip() == "O'qiyapti"]
    elif status == "zaxira":
        rows = [
            s
            for s in rows
            if str(s.get("Guruh") or "").strip().lower() == RESERVE_GROUP_NAME.lower()
            or str(s.get("Status") or "").strip() != "O'qiyapti"
        ]
    return {
        "count": len(rows),
        "students": [
            {
                "id": s.get("Talaba_ID"),
                "name": s.get("F.I.O."),
                "group": s.get("Guruh"),
                "former_group": s.get("Sobiq_Guruh") or "",
                "status": s.get("Status"),
                "phone": s.get("Talaba_Tel"),
            }
            for s in rows[:80]
        ],
        "truncated": len(rows) > 80,
    }


async def tool_list_debtors(ctx: ToolContext, group: str = "") -> dict[str, Any]:
    from app.debt_view import compute_children_debts, load_group_fees
    from app.handlers.payments import _augment_debtors_with_legacy

    sheets = get_sheets_manager()
    allowed: Optional[set[str]] = None if ctx.role == "admin" else await ctx.group_names_lower()
    if group:
        grp, err = await _match_group(ctx, group)
        if not grp:
            return err
        allowed = {grp["Guruh_Nomi"].strip().lower()}
    debtors = await asyncio.to_thread(sheets.get_debtors, None)
    if allowed is not None:
        debtors = [
            d
            for d in debtors
            if str(d.get("Guruh") or "").strip().lower() in allowed
            or str(d.get("Sobiq_Guruh") or "").strip().lower() in allowed
        ]
    debtors = await _augment_debtors_with_legacy(sheets, debtors, allowed)
    group_fees, default_fee = await load_group_fees(sheets)
    legacy_map = {
        str(d.get("Talaba_ID") or "").strip(): list(d.get("_legacy_rows") or [])
        for d in debtors
    }
    children = await compute_children_debts(
        sheets, debtors, group_fees, default_fee, legacy_map=legacy_map
    )
    from app.database import _summary_from_child
    from app.debt_view import format_total_debt_from_summary

    # The single debt engine: a debtor is anyone whose TOTAL debt > 0.
    summaries = [_summary_from_child(c) for c in children]
    rows = [s for s in summaries if s["total_debt_amount"] > 0]
    rows.sort(key=lambda s: -int(s["total_debt_amount"]))
    lang = "cyrl" if getattr(ctx, "lang", "latn") == "cyrl" else "latn"
    return {
        "count": len(rows),
        "total_debt_uzs": sum(int(s["total_debt_amount"]) for s in rows),
        "debtors": [
            {
                "id": s["student_id"],
                "name": s["name"],
                "group": s["group"],
                "months": s["total_unpaid_months"],
                "debt_uzs": s["total_debt_amount"],
                "current_months": s["cycle_unpaid_months"],
                "current_debt_uzs": s["cycle_unpaid_amount"],
                "old_months": s["legacy_unpaid_months"],
                "old_debt_uzs": s["legacy_unpaid_amount"],
                "unpaid_cycles": list(s["unpaid_cycle_labels"]),
                "legacy_debts": [item["label"] for item in s["legacy_items"]],
                "display": _strip_html_tags(format_total_debt_from_summary(s, lang)),
            }
            for s in rows[:60]
        ],
    }


async def tool_list_leads(ctx: ToolContext, only_new: bool = True, limit: int = 15) -> dict[str, Any]:
    rows = await get_recent_leads(max(5, min(int(limit or 15), 40)) * 3)
    if only_new:
        rows = [r for r in rows if str(r.get("status") or "") != "contacted"]
    rows = rows[: max(1, min(int(limit or 15), 40))]
    return {
        "leads": [
            {
                "id": r.get("id"),
                "name": r.get("full_name"),
                "phone": r.get("phone"),
                "course": r.get("course_name"),
                "status": "Bog'lanildi" if r.get("status") == "contacted" else "Yangi",
                "created_at": r.get("created_at"),
            }
            for r in rows
        ]
    }


async def tool_list_teachers(ctx: ToolContext) -> dict[str, Any]:
    sheets = get_sheets_manager()
    teachers = await asyncio.to_thread(sheets.get_all_teachers, False)
    groups = await asyncio.to_thread(sheets.get_all_groups)
    return {
        "teachers": [
            {
                "id": tch.get("Ustoz_ID"),
                "name": tch.get("F.I.O."),
                "phone": tch.get("Telefon"),
                "username": tch.get("TG_Username"),
                "status": tch.get("Status"),
                "groups": [
                    g.get("Guruh_Nomi")
                    for g in groups
                    if str(g.get("Ustoz_ID") or "").strip() == str(tch.get("Ustoz_ID") or "").strip()
                    or (
                        str(tch.get("Chat_ID") or "").strip()
                        and str(g.get("Ustoz_Chat_ID") or "").strip()
                        == str(tch.get("Chat_ID") or "").strip()
                    )
                ],
            }
            for tch in teachers
        ]
    }


async def tool_list_lesson_topics(ctx: ToolContext, group: str = "", limit: int = 8) -> dict[str, Any]:
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    rows = await get_group_topics_history(grp["Guruh_Nomi"], limit=max(1, min(int(limit or 8), 20)))
    return {
        "group": grp["Guruh_Nomi"],
        "topics": [
            {
                "date": r.get("lesson_date"),
                "topic": r.get("topic"),
                "plan": str(r.get("plan") or "")[:200],
                "published": bool(r.get("is_published")),
            }
            for r in rows
        ],
    }


# ----------------------------------------------------------------------
# WRITE tools -> drafts only
# ----------------------------------------------------------------------


async def _make_draft(ctx: ToolContext, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    draft_id = secrets.token_hex(6)
    await create_ai_draft(draft_id, ctx.user_id, action, payload, ttl_minutes=DRAFT_TTL_MINUTES)
    ctx.drafts.append({"draft_id": draft_id, "action": action, "payload": payload})
    if payload.get("group"):
        remember_group(ctx.user_id, str(payload["group"]))
    return {
        "draft_created": True,
        "draft_id": draft_id,
        "note": "Nothing changed yet. The user must press ✅ Tasdiqlash on the card.",
    }


async def _ai_money(
    ctx: ToolContext,
    tool: str,
    args: dict[str, Any],
    field: str,
    raw: Any,
    summary: str = "",
    max_amount: int = money_input.MAX_AMOUNT,
) -> tuple[Optional[int], Optional[dict[str, Any]]]:
    """
    Smart money input for AI tools: (exact amount, None) or (None, result to
    return). A bare short number ("Ali 300 to'ladi") creates a "money_choice"
    card with the same [✅ Ha, 300,000 so'm] [🔹 Yo'q, 300 so'm] buttons; the
    tap re-runs `tool` with the chosen exact amount and completes it at once.
    """
    parsed = money_input.parse_money(raw, max_amount)
    if parsed.amount is not None:
        return parsed.amount, None
    if parsed.short is None:
        return None, {"error": "invalid_amount", "hint": "e.g. 300000, '300 ming', '1.5 mln'"}
    clean_args = {k: v for k, v in args.items() if v not in (None, "", [], {})}
    clean_args.pop(field, None)
    result = await _make_draft(
        ctx,
        "money_choice",
        {
            "tool": tool,
            "args": clean_args,
            "field": field,
            "short": parsed.short,
            "summary": summary,
        },
    )
    result["note"] = (
        "Short amount: the user must tap whether 000 is added (card buttons). "
        "Tell them in one short line; nothing is changed yet."
    )
    return None, result


def _validate_schedule(
    grp: dict[str, Any], lesson_time: str = "", lesson_days: str = "", lesson_count: int = 0
) -> dict[str, Any]:
    """
    Validates a schedule change against the group's current values. Returns
    {"group", "old", "new", "changed"} or {"error": ...}. Nothing is written.
    """
    old_days = parse_weekdays(grp.get("Dars_Kunlari", ""))
    new_days = parse_weekdays(lesson_days) if lesson_days else old_days
    if lesson_days and not new_days:
        return {"error": "invalid_days", "hint": "Use: Du, Se, Chor, Pay, Ju, Shan, Yak"}
    if not new_days:
        return {"error": "group_has_no_days"}
    old_count = int(str(grp.get("Oylik_Dars_Soni") or "12").strip() or 12)
    new_count = int(lesson_count or 0) or old_count
    if new_count not in {8, 12}:
        return {"error": "lesson_count_must_be_8_or_12"}
    daily = 2 if str(grp.get("Kunlik_Dars_Soni") or "1").strip() == "2" else 1
    raw_time = (lesson_time or "").strip()
    new_time = str(grp.get("Dars_Vaqti") or "").strip()
    if raw_time:
        if is_agreed_lesson_time(raw_time):
            new_time = AGREED_LESSON_TIME
        else:
            uniform = normalize_session_times(raw_time, daily)
            if uniform:
                new_time = uniform
            else:
                _u, per_day = parse_lesson_sessions(raw_time)
                if not per_day:
                    return {
                        "error": "invalid_time",
                        "hint": "Uniform '14:00' (double lessons '10:00 / 11:30') or "
                        "per-day 'Du 14:00, Chor 15:30'",
                    }
                new_time = ", ".join(
                    f"{LESSON_DAY_ABBR[idx]} {' / '.join(per_day[idx])}" for idx in sorted(per_day)
                )
    _uni, per_day_now = parse_lesson_sessions(new_time)
    if per_day_now and not all(d in per_day_now for d in new_days):
        return {
            "error": "per_day_time_missing_for_some_days",
            "hint": "Give a time for every lesson day, e.g. 'Du 14:00, Chor 15:30'",
        }
    from app.handlers.groups_info import _format_days_from_indices

    payload = {
        "group": grp["Guruh_Nomi"],
        "old": {
            "time": grp.get("Dars_Vaqti") or "",
            "days": grp.get("Dars_Kunlari") or "",
            "count": str(old_count),
        },
        "new": {
            "time": new_time,
            "days": _format_days_from_indices(new_days, "latn"),
            "days_idx": new_days,
            "count": new_count,
        },
    }
    payload["changed"] = not (
        payload["new"]["time"] == payload["old"]["time"]
        and new_days == old_days
        and new_count == old_count
    )
    return payload


async def tool_prepare_schedule_update(
    ctx: ToolContext,
    group: str = "",
    lesson_time: str = "",
    lesson_days: str = "",
    lesson_count: int = 0,
) -> dict[str, Any]:
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    payload = _validate_schedule(grp, lesson_time, lesson_days, lesson_count)
    if payload.get("error"):
        return payload
    if not payload.pop("changed"):
        return {"error": "nothing_changes"}
    payload["plan"] = await _schedule_plan(grp["Guruh_Nomi"], payload["new"])
    return await _make_draft(ctx, "schedule", payload)


async def _schedule_plan(group_name: str, new: dict[str, Any]) -> dict[str, Any]:
    """Preview for the card: time-only (dates kept) or completed vs. new remaining dates."""
    try:
        plan = await asyncio.to_thread(
            get_sheets_manager().preview_schedule_change,
            group_name,
            int(new["count"]),
            list(new["days_idx"]),
            str(new["time"]),
        )
    except Exception:
        logger.exception("[AI] schedule preview failed for %r", group_name)
        return {}
    return {
        "rebuild": bool(plan.get("rebuild")),
        "preserved": list(plan.get("preserved") or []) if plan.get("rebuild") else [],
        "upcoming": list(plan.get("upcoming") or []),
    }


async def _fifo_payment_draft(
    ctx: ToolContext,
    stu: dict[str, Any],
    grp_name: str,
    cycles: list[dict[str, Any]],
    amount_raw: Any,
) -> Optional[dict[str, Any]]:
    """
    🔒 FIFO lock for the AI: while the student has an old unpaid month
    ("1-eski oy" ...) the current month is never confirmed directly — a
    "payment_fifo" draft settles the oldest month first (overpayment spills
    into the next months). Returns None when there is no old debt.
    """
    from app.handlers.payments import _get_default_monthly_fee
    from app.services import debt_queue

    sid = str(stu["Talaba_ID"])
    group_row = next(
        (g for g in await ctx.groups() if g["Guruh_Nomi"].strip().lower() == grp_name.lower()),
        {},
    )
    fee_digits = re.sub(r"\D", "", str(group_row.get("Oylik_Tolov_Summa") or ""))
    try:
        legacy_rows = await database.get_legacy_debts(sid)
    except Exception:
        legacy_rows = []
    queue = debt_queue.build_queue(
        cycles, legacy_rows, int(fee_digits) if fee_digits else None, _get_default_monthly_fee()
    )
    if not queue["old_count"]:
        return None
    pay: Optional[int] = None
    if amount_raw not in (None, ""):
        pay, early = await _ai_money(
            ctx,
            "prepare_payment_confirmation",
            {"student": sid, "group": grp_name},
            "amount",
            amount_raw,
            summary=f"👤 {stu.get('F.I.O.') or ''} — {grp_name}",
        )
        if early is not None:
            return early
    head = queue["head"]
    total = int(pay) if pay else int(head["due"])
    left = total
    plan: list[dict[str, Any]] = []
    for item in queue["items"]:
        if left <= 0:
            break
        applied = min(left, int(item["due"]))
        left -= applied
        plan.append({
            "old_index": item.get("old_index"),
            "label": item["label"],
            "source": item["source"],
            "applied": applied,
            "remaining": int(item["due"]) - applied,
        })
        if applied < int(item["due"]):
            break
    return await _make_draft(
        ctx,
        "payment_fifo",
        {
            "student_id": sid,
            "student_name": str(stu.get("F.I.O.") or ""),
            "group": grp_name,
            "amount": total,
            "old_count": queue["old_count"],
            "old_sum": queue["old_sum"],
            "head_due": int(head["due"]),
            "plan": plan,
            "leftover": max(0, left),
        },
    )


async def tool_prepare_payment_confirmation(
    ctx: ToolContext, student: str = "", group: str = "", cycle: str = "", amount: Any = None
) -> dict[str, Any]:
    from app.database import get_partial_payment
    from app.handlers.payments import _fetch_full_cycle_history_sync

    amount_raw = amount
    grp_name = ""
    if group:
        grp, err = await _match_group(ctx, group)
        if not grp:
            return err
        grp_name = grp["Guruh_Nomi"]
    stu, err = await _match_student(ctx, student, grp_name)
    if not stu:
        return err
    grp_name = grp_name or str(stu.get("Guruh") or "").strip()
    if grp_name.strip().lower() not in await ctx.group_names_lower():
        return {"error": "group_not_allowed"}
    cycles = await asyncio.to_thread(
        _fetch_full_cycle_history_sync, grp_name, str(stu["Talaba_ID"])
    )
    fifo = await _fifo_payment_draft(ctx, stu, grp_name, cycles, amount_raw)
    if fifo is not None:
        return fifo
    unpaid = [c for c in cycles if not c.get("is_paid")]
    if not unpaid:
        return {"error": "no_unpaid_cycle", "student": stu.get("F.I.O.")}
    chosen = None
    if cycle:
        q = _norm(cycle)
        chosen = next((c for c in unpaid if q in _norm(c.get("cycle_title"))), None)
        if chosen is None:
            return {
                "error": "cycle_not_found",
                "unpaid_cycles": [c["cycle_title"] for c in unpaid],
            }
    else:
        unpaid.sort(key=lambda c: int(c.get("cycle_number") or 0))
        chosen = unpaid[0]
    group_row = next(
        (g for g in await ctx.groups() if g["Guruh_Nomi"].strip().lower() == grp_name.lower()),
        {},
    )
    fee_digits = re.sub(r"\D", "", str(group_row.get("Oylik_Tolov_Summa") or ""))
    amount = int(chosen["prorated_amount"]) if chosen.get("prorated_amount") else (
        int(fee_digits) if fee_digits else 0
    )
    due = amount
    partial = await get_partial_payment(str(stu["Talaba_ID"]), chosen["cycle_title"])
    already = int(partial["paid_amount"]) if partial else 0
    remaining = max(0, due - already)
    paid_now: Optional[int] = None
    if amount_raw not in (None, ""):
        paid_now, early = await _ai_money(
            ctx,
            "prepare_payment_confirmation",
            {"student": str(stu["Talaba_ID"]), "group": grp_name, "cycle": chosen["cycle_title"]},
            "amount",
            amount_raw,
            summary=f"👤 {stu.get('F.I.O.') or ''} — {grp_name}, {chosen['cycle_title']}",
        )
        if early is not None:
            return early
    payload = {
        "student_id": str(stu["Talaba_ID"]),
        "student_name": str(stu.get("F.I.O.") or ""),
        "group": grp_name,
        "cycle_title": chosen["cycle_title"],
        "amount": remaining if already else amount,
        "other_unpaid": [c["cycle_title"] for c in unpaid if c is not chosen],
    }
    if paid_now and paid_now < remaining:
        # "Ali 300 ming to'ladi" -> partial payment (Qisman to'lov).
        payload.update(
            amount=paid_now,
            due_amount=due,
            paid_before=already,
            paid_after=already + paid_now,
            remaining_after=max(0, remaining - paid_now),
        )
        return await _make_draft(ctx, "payment_partial", payload)
    return await _make_draft(ctx, "payment", payload)


async def tool_prepare_partial_payment_edit(
    ctx: ToolContext, student: str = "", group: str = "", cycle: str = "", amount: Any = None
) -> dict[str, Any]:
    """
    "Alining qisman to'lovini 350 mingga o'zgartir": OVERWRITES the paid sum of a
    partially paid cycle; remaining = monthly fee - new paid sum.
    """
    from app.database import get_partial_payment
    from app.handlers.payments import _fetch_full_cycle_history_sync

    grp_name = ""
    if group:
        grp, err = await _match_group(ctx, group)
        if not grp:
            return err
        grp_name = grp["Guruh_Nomi"]
    stu, err = await _match_student(ctx, student, grp_name)
    if not stu:
        return err
    grp_name = grp_name or str(stu.get("Guruh") or "").strip()
    if grp_name.strip().lower() not in await ctx.group_names_lower():
        return {"error": "group_not_allowed"}
    sid = str(stu["Talaba_ID"])
    cycles = await asyncio.to_thread(_fetch_full_cycle_history_sync, grp_name, sid)
    with_partial: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for c in cycles:
        if c.get("is_paid"):
            continue
        part = await get_partial_payment(sid, c["cycle_title"])
        if part and int(part.get("paid_amount") or 0) > 0:
            with_partial.append((c, part))
    if not with_partial:
        return {"error": "no_partial_payment", "student": stu.get("F.I.O.")}
    chosen, part = with_partial[-1]
    if cycle:
        q = _norm(cycle)
        match = next(((c, p) for c, p in with_partial if q in _norm(c.get("cycle_title"))), None)
        if match is None:
            return {
                "error": "cycle_not_found",
                "partial_cycles": [c["cycle_title"] for c, _p in with_partial],
            }
        chosen, part = match
    if amount in (None, ""):
        return {"error": "amount_required"}
    new_paid, early = await _ai_money(
        ctx,
        "prepare_partial_payment_edit",
        {"student": sid, "group": grp_name, "cycle": chosen["cycle_title"]},
        "amount",
        amount,
        summary=f"✏️ {stu.get('F.I.O.') or ''} — {grp_name}, {chosen['cycle_title']}",
    )
    if early is not None:
        return early
    group_row = next(
        (g for g in await ctx.groups() if g["Guruh_Nomi"].strip().lower() == grp_name.lower()),
        {},
    )
    fee_digits = re.sub(r"\D", "", str(group_row.get("Oylik_Tolov_Summa") or ""))
    due = int(chosen["prorated_amount"]) if chosen.get("prorated_amount") else (
        int(fee_digits) if fee_digits else int(part.get("due_amount") or 0)
    )
    payload = {
        "student_id": sid,
        "student_name": str(stu.get("F.I.O.") or ""),
        "group": grp_name,
        "cycle_title": chosen["cycle_title"],
        "due_amount": due,
        "old_paid": int(part["paid_amount"]),
        "amount": int(new_paid),
        "remaining_after": max(0, due - int(new_paid)),
        "closes_cycle": int(new_paid) >= due > 0,
    }
    return await _make_draft(ctx, "payment_partial_edit", payload)


async def tool_prepare_student_status(
    ctx: ToolContext,
    student: str = "",
    action: str = "",
    target_group: str = "",
    enroll_mode: str = "",
) -> dict[str, Any]:
    action = (action or "").strip().lower()
    if action not in {"to_zaxira", "restore"}:
        return {"error": "action_must_be_to_zaxira_or_restore"}
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    cur_group = str(stu.get("Guruh") or "").strip()
    if action == "to_zaxira":
        if cur_group.lower() == RESERVE_GROUP_NAME.lower():
            return {"error": "already_in_zaxira"}
        payload = {"student_id": str(stu["Talaba_ID"]), "student_name": stu.get("F.I.O."), "group": cur_group}
        return await _make_draft(ctx, "to_zaxira", payload)
    target = target_group or str(stu.get("Sobiq_Guruh") or "").strip()
    if not target:
        return {"error": "target_group_required"}
    grp, err = await _match_group(ctx, target)
    if not grp:
        return err
    mode = _enroll_mode(enroll_mode)
    if not mode:
        early = await _start_mode_question(grp["Guruh_Nomi"])
        if early:
            return early
    payload = {
        "student_id": str(stu["Talaba_ID"]),
        "student_name": stu.get("F.I.O."),
        "group": grp["Guruh_Nomi"],
        "enroll_mode": mode,
    }
    return await _make_draft(ctx, "restore", payload)


async def tool_prepare_lead_contacted(ctx: ToolContext, lead: str = "") -> dict[str, Any]:
    query = str(lead or "").strip().lstrip("#")
    row: Optional[dict[str, Any]] = None
    if query.isdigit() and len(query) < 7:
        row = await get_lead(int(query))
    if row is None:
        rows = await get_recent_leads(120)
        q = _norm(query)
        q_digits = re.sub(r"\D", "", query)
        hits = [
            r
            for r in rows
            if (q and q in _norm(r.get("full_name")))
            or (len(q_digits) >= 7 and q_digits[-9:] in re.sub(r"\D", "", str(r.get("phone") or "")))
        ]
        if len(hits) > 1:
            return {
                "error": "ambiguous_lead",
                "candidates": [f"#{r['id']} {r.get('full_name')} {r.get('phone')}" for r in hits[:6]],
            }
        row = hits[0] if hits else None
    if not row:
        return {"error": "lead_not_found"}
    if str(row.get("status") or "") == "contacted":
        return {"error": "lead_already_contacted"}
    payload = {
        "lead_id": int(row["id"]),
        "name": row.get("full_name"),
        "phone": row.get("phone"),
        "course": row.get("course_name"),
    }
    return await _make_draft(ctx, "lead", payload)


async def tool_prepare_lesson_topic(
    ctx: ToolContext, group: str = "", date: str = "", topic: str = "", plan: str = ""
) -> dict[str, Any]:
    grp, err = await _match_group_or_default(ctx, group)
    if not grp:
        return err
    lesson_day = _parse_lesson_date(date or "bugun")
    if lesson_day is None:
        return {"error": "invalid_date", "hint": "DD.MM or DD.MM.YYYY"}
    clean_topic = " ".join(str(topic or "").split())
    if len(clean_topic) < 2:
        return {"error": "topic_required"}
    payload = {
        "group": grp["Guruh_Nomi"],
        "date": lesson_day.strftime("%d.%m"),
        "date_full": lesson_day.strftime("%d.%m.%Y"),
        "topic": clean_topic[:300],
        "plan": str(plan or "").strip()[:2000],
    }
    return await _make_draft(ctx, "topic", payload)


# ----------------------------------------------------------------------
# Extended tools: every button-menu capability of the admin / teacher roles
# ----------------------------------------------------------------------

STUDENT_EDITABLE_FIELDS = {
    "F.I.O.": "F.I.O.",
    "fio": "F.I.O.",
    "name": "F.I.O.",
    "Talaba_Tel": "Talaba_Tel",
    "phone": "Talaba_Tel",
    "Talaba_TG": "Talaba_TG",
    "telegram": "Talaba_TG",
    "Otasi_FIO": "Otasi_FIO",
    "father_name": "Otasi_FIO",
    "Otasi_Tel": "Otasi_Tel",
    "father_phone": "Otasi_Tel",
    "Onasi_FIO": "Onasi_FIO",
    "mother_name": "Onasi_FIO",
    "Onasi_Tel": "Onasi_Tel",
    "mother_phone": "Onasi_Tel",
}


def _active_roster(students: list[dict[str, Any]], group_name: str) -> list[dict[str, Any]]:
    key = group_name.strip().lower()
    return [
        s
        for s in students
        if str(s.get("Guruh") or "").strip().lower() == key
        and str(s.get("Status") or "").strip() == "O'qiyapti"
    ]


FEE_MAX_AMOUNT = 100_000_000


async def _match_teacher(query: str) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    teachers = await asyncio.to_thread(get_sheets_manager().get_all_teachers, False)
    q = _norm(query)
    if not q:
        return None, {"error": "teacher_required"}
    for tch in teachers:
        if q in {_norm(tch.get("Ustoz_ID")), _norm(tch.get("Chat_ID"))}:
            return tch, {}
    by_name = {_norm(tch.get("F.I.O.")): tch for tch in teachers if _norm(tch.get("F.I.O."))}
    hits = [tch for name, tch in by_name.items() if _name_match_score(q.split(), name.split()) > 0]
    if len(hits) == 1:
        return hits[0], {}
    close = difflib.get_close_matches(q, list(by_name), n=3, cutoff=0.6)
    if len(close) == 1 and not hits:
        return by_name[close[0]], {}
    cands = hits or [by_name[c] for c in close]
    if cands:
        return None, {
            "error": "ambiguous_teacher",
            "candidates": [f"{c.get('F.I.O.')} ({c.get('Ustoz_ID')})" for c in cands[:6]],
        }
    return None, {
        "error": "teacher_not_found",
        "teachers": [f"{t.get('F.I.O.')} ({t.get('Ustoz_ID')})" for t in teachers[:30]],
    }


async def tool_list_today_groups(ctx: ToolContext) -> dict[str, Any]:
    """Groups that have a lesson today (by Dars_Kunlari and start date)."""
    today = today_tashkent()
    groups = []
    for g in await ctx.groups():
        if today.weekday() not in parse_weekdays(g.get("Dars_Kunlari", "")):
            continue
        start_raw = str(g.get("Boshlanish_Sanasi") or "").strip().lstrip("'")
        try:
            if start_raw and datetime.strptime(start_raw, "%d.%m.%Y").date() > today:
                continue
        except ValueError:
            pass
        groups.append(
            {
                "name": g.get("Guruh_Nomi"),
                "time": format_lesson_time_display(g.get("Dars_Vaqti"), "latn"),
                "lessons_done": g.get("Otilgan_Dars_Hisoblagich"),
                "monthly_lessons": g.get("Oylik_Dars_Soni"),
            }
        )
    return {"date": today.strftime("%d.%m.%Y"), "groups": groups}


async def tool_group_contacts(ctx: ToolContext, group: str = "") -> dict[str, Any]:
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    roster = _active_roster(await ctx.students(), grp["Guruh_Nomi"])
    return {
        "group": grp["Guruh_Nomi"],
        "students": [
            {
                "name": s.get("F.I.O."),
                "phone": s.get("Talaba_Tel"),
                "telegram": s.get("Talaba_TG"),
                "father": s.get("Otasi_FIO"),
                "father_phone": s.get("Otasi_Tel"),
                "mother": s.get("Onasi_FIO"),
                "mother_phone": s.get("Onasi_Tel"),
                "bot_linked": bool(str(s.get("Talaba_Chat_ID") or "").strip()),
            }
            for s in roster
        ],
    }


async def tool_debtor_lesson_dates(ctx: ToolContext, student: str = "") -> dict[str, Any]:
    """Detailed debtor view: unpaid cycles with every lesson date + status."""
    from app.handlers.payments import _sync_collect_unpaid_cycles

    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    cycles = await asyncio.to_thread(
        _sync_collect_unpaid_cycles, get_sheets_manager(), [stu]
    )
    rows = cycles.get(str(stu.get("Talaba_ID") or "").strip(), [])
    return {
        "student": stu.get("F.I.O."),
        "group": stu.get("Guruh"),
        "unpaid_cycles": [
            {
                "cycle": c["title"],
                "lessons": [f"{label} {icon}" for label, icon in c["lessons"]],
                "dates_copy": ", ".join(label for label, _icon in c["lessons"]),
            }
            for c in rows
        ],
    }


async def tool_student_invite_link(ctx: ToolContext, group: str = "") -> dict[str, Any]:
    """Self-join link (?start=join_<slug>) of a group — read-only, no change."""
    from app.utils import make_group_join_slug

    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    if ctx.bot is None:
        return {"error": "bot_unavailable"}
    me = await ctx.bot.get_me()
    return {
        "group": grp["Guruh_Nomi"],
        "student_invite_link": f"https://t.me/{me.username}?start=join_{make_group_join_slug(grp['Guruh_Nomi'])}",
        "note": "Students and parents open this link to request joining the group.",
    }


async def tool_center_statistics(ctx: ToolContext) -> dict[str, Any]:
    sheets = get_sheets_manager()
    students = await asyncio.to_thread(sheets.get_all_students, None, False)
    groups = await asyncio.to_thread(sheets.get_all_groups)
    teachers = await asyncio.to_thread(sheets.get_all_teachers, False)
    leads = await get_recent_leads(500)
    debt = await tool_list_debtors(ctx)
    active = [s for s in students if str(s.get("Status") or "").strip() == "O'qiyapti"]
    return {
        "active_students": len(active),
        "reserve_students": len(students) - len(active),
        "groups": len(groups),
        "groups_without_teacher": [
            g.get("Guruh_Nomi")
            for g in groups
            if not str(g.get("Ustoz_ID") or g.get("Ustoz_Chat_ID") or "").strip()
        ],
        "teachers": len(teachers),
        "debtors": debt.get("count", 0),
        "total_debt_uzs": debt.get("total_debt_uzs", 0),
        "leads_new": sum(1 for r in leads if r.get("status") != "contacted"),
        "leads_contacted": sum(1 for r in leads if r.get("status") == "contacted"),
    }


async def tool_prepare_attendance(
    ctx: ToolContext,
    group: str = "",
    date: str = "bugun",
    absent: Optional[list[str]] = None,
    present: Optional[list[str]] = None,
    session: int = 0,
) -> dict[str, Any]:
    """
    Attendance draft: everyone ✅ except `absent`; when only `present` is
    given, everyone else is ❌. Today or a past lesson date of the active cycle.
    An omitted group uses default_group() ("Hamma keldi" with 1 group / 1
    lesson today).
    """
    grp, err = await _match_group_or_default(ctx, group)
    if not grp:
        return err
    from app.services import group_freeze

    if await group_freeze.is_group_frozen(grp["Guruh_Nomi"], grp):
        return {
            "error": "group_frozen",
            "message": "❄️ Ushbu guruh hozirda muzlatilgan",
            "group": grp["Guruh_Nomi"],
        }
    name = grp["Guruh_Nomi"]
    lesson_day = _parse_lesson_date(date or "bugun")
    today = today_tashkent()
    if lesson_day is None:
        return {"error": "invalid_date", "hint": "DD.MM, 'bugun' or 'kecha'"}
    if lesson_day > today:
        return {"error": "future_date_not_allowed"}
    sheets = get_sheets_manager()
    cat = await asyncio.to_thread(
        sheets.get_group_lesson_dates_categorized, name, today.strftime("%d.%m.%Y"), "latn"
    )
    if lesson_day == today:
        entries = list(cat.get("today_lessons") or [])
    else:
        entries = [
            e for e in cat.get("past_lessons") or [] if e.get("full_date") == lesson_day.isoformat()
        ]
    date_status = "present"
    if not entries:
        info = await asyncio.to_thread(sheets.classify_lesson_date, name, lesson_day)
        date_status = str(info.get("status") or "")
        if date_status == "present":
            # Column exists (e.g. an old numeric header) -> save works directly.
            entries = [{"session": None, "is_marked": False, "is_cancelled": False}]
        elif date_status in {"after_end", "inside", "before_start", "no_cycle"} and (
            today - lesson_day
        ).days <= 31:
            # Confirming the card opens the next cycle / adds an extra lesson.
            entries = [{"session": None, "is_marked": False, "is_cancelled": False}]
        else:
            return {
                "error": "not_a_lesson_date_of_active_cycle",
                "recent_lesson_dates": [e.get("full_date_dmy") for e in (cat.get("past_lessons") or [])[:8]],
            }
    with_session = [e for e in entries if e.get("session")]
    chosen = entries[0]
    if len(with_session) > 1:
        if int(session or 0) not in {1, 2}:
            return {"error": "double_lesson_day_session_required", "sessions": [1, 2]}
        chosen = next(e for e in with_session if int(e["session"]) == int(session))
    if chosen.get("is_cancelled"):
        return {"error": "lesson_cancelled"}
    roster = _active_roster(await ctx.students(), name)
    if not roster:
        return {"error": "no_active_students"}
    default_mark = "❌" if (present and not absent) else "✅"
    marks = {str(s["Talaba_ID"]): default_mark for s in roster}
    for query, mark in [(q, "❌") for q in (absent or [])] + [(q, "✅") for q in (present or [])]:
        hit, miss = _fuzzy_pick(str(query), roster)
        if not hit:
            miss["roster"] = [s.get("F.I.O.") for s in roster]
            return miss
        marks[str(hit["Talaba_ID"])] = mark
    payload = {
        "group": name,
        "date": lesson_day.isoformat(),
        "date_dmy": lesson_day.strftime("%d.%m.%Y"),
        "session": int(chosen.get("session") or 0) or None,
        "already_marked": bool(chosen.get("is_marked")),
        "date_status": date_status,
        "marks": marks,
        "names": {str(s["Talaba_ID"]): str(s.get("F.I.O.") or "") for s in roster},
    }
    return await _make_draft(ctx, "attendance", payload)


async def tool_prepare_payment_revert(
    ctx: ToolContext, student: str = "", group: str = "", cycle: str = ""
) -> dict[str, Any]:
    """Draft cancelling the latest payment still in force (partial or full,
    receipt, manual or a closed debt); ``cycle`` picks an older one by month."""
    from app.services import payment_ops

    grp_name = ""
    if group:
        grp, err = await _match_group(ctx, group)
        if not grp:
            return err
        grp_name = grp["Guruh_Nomi"]
    stu, err = await _match_student(ctx, student or last_student(ctx.user_id), grp_name)
    if not stu:
        return err
    allowed = await ctx.group_names_lower()
    own_group = str(stu.get("Guruh") or "").strip()
    if ctx.role != "admin" and (grp_name or own_group).strip().lower() not in allowed:
        return {"error": "group_not_allowed"}
    sid = str(stu["Talaba_ID"])
    payments = await payment_ops.visible_payments(ctx.user_id, sid)
    if cycle:
        q = _norm(cycle)
        payments = [
            p for p in payments
            if q in _norm(p.period("latn"))
            or any(q in _norm(part.title) for part in p.parts)
        ]
    if not payments:
        return {
            "error": "no_active_payment",
            "student": stu.get("F.I.O."),
            "say": payment_ops.tx("no_payment", ctx.lang, name=str(stu.get("F.I.O.") or "")),
        }
    chosen = payments[0]
    payload = {
        "student_id": sid,
        "student_name": str(stu.get("F.I.O.") or ""),
        "group": own_group if own_group.lower() in allowed else "",
        "key": chosen.key,
        "amount": chosen.amount,
        "period": {lang: chosen.period(lang) for lang in payment_ops.LANGS},
        "when": chosen.when,
        "waive": chosen.waive,
        "linked": [
            [name, {lang: part.period(lang) for lang in payment_ops.LANGS}, part.amount]
            for _other, name, part in await payment_ops.linked_payments(sid, chosen)
        ],
    }
    return await _make_draft(ctx, "payment_revert", payload)


async def tool_prepare_debt_close(
    ctx: ToolContext, student: str = "", group: str = ""
) -> dict[str, Any]:
    """Admin only: draft marking the whole remaining debt as fully paid."""
    from app.handlers.payments import _is_admin
    from app.services import payment_ops

    if ctx.role != "admin" or not await _is_admin(ctx.user_id):
        return {"error": "admin_only", "say": payment_ops.tx("no_permission", ctx.lang)}
    grp_name = ""
    if group:
        grp, err = await _match_group(ctx, group)
        if not grp:
            return err
        grp_name = grp["Guruh_Nomi"]
    stu, err = await _match_student(ctx, student or last_student(ctx.user_id), grp_name)
    if not stu:
        return err
    sid = str(stu["Talaba_ID"])
    account, parts = await payment_ops.close_plan(sid)
    total = sum(p.amount for p in parts)
    if total <= 0:
        return {
            "error": "no_debt",
            "student": account.name,
            "say": payment_ops.tx("no_debt", ctx.lang, name=account.name),
        }
    own_group = str(stu.get("Guruh") or "").strip()
    payload = {
        "student_id": sid,
        "student_name": account.name,
        "group": own_group if own_group.lower() in await ctx.group_names_lower() else "",
        "amount": total,
        "period": {lang: payment_ops.parts_period(parts, lang) for lang in payment_ops.LANGS},
    }
    return await _make_draft(ctx, "debt_close", payload)


async def tool_prepare_student_edit(
    ctx: ToolContext, student: str = "", field: str = "", value: str = ""
) -> dict[str, Any]:
    column = STUDENT_EDITABLE_FIELDS.get(str(field or "").strip()) or STUDENT_EDITABLE_FIELDS.get(
        _norm(field)
    )
    if not column:
        return {"error": "field_not_editable", "allowed": sorted(set(STUDENT_EDITABLE_FIELDS.values()))}
    new_val = " ".join(str(value or "").split())
    if not new_val:
        return {"error": "value_required"}
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    payload = {
        "student_id": str(stu["Talaba_ID"]),
        "student_name": str(stu.get("F.I.O.") or ""),
        "group": str(stu.get("Guruh") or ""),
        "field": column,
        "old_value": str(stu.get(column) or ""),
        "new_value": new_val[:120],
    }
    return await _make_draft(ctx, "student_edit", payload)


async def tool_prepare_device_link(
    ctx: ToolContext, student: str = "", phone: str = ""
) -> dict[str, Any]:
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    clean_phone = ""
    if phone:
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 7 or len(digits) > 15:
            return {"error": "invalid_phone"}
        clean_phone = phone.strip()
    payload = {
        "student_id": str(stu["Talaba_ID"]),
        "student_name": str(stu.get("F.I.O.") or ""),
        "group": str(stu.get("Guruh") or ""),
        "phone": clean_phone,
    }
    return await _make_draft(ctx, "device_link", payload)


def _start_mode_line(payload: dict[str, Any], lang: str) -> list[str]:
    from app.locales import t as locale_t

    key = {"full": "btn_enroll_full", "new": "btn_enroll_new"}.get(str(payload.get("enroll_mode") or ""))
    return [locale_t(key, lang)] if key else []


async def _start_mode_question(group_name: str) -> Optional[dict[str, Any]]:
    """The 📅 / 🆕 question when the group already has held lessons, else None."""
    info = await group_start.load_start_info(get_sheets_manager(), group_name)
    if not group_start.needs_start_choice(info):
        return None
    return {
        "error": "enroll_mode_required",
        "past_lessons": group_start.held_count(info),
        "cycle": info.get("cycle_title"),
        "ask": "Oy boshidan beri o'qiyaptimi yoki bugundan (yangi qo'shilgan)?",
    }


async def tool_prepare_student_transfer(
    ctx: ToolContext,
    student: str = "",
    target_group: str = "",
    keep_in_old_group: bool = False,
    enroll_mode: str = "",
) -> dict[str, Any]:
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    grp, err = await _match_group(ctx, target_group)
    if not grp:
        return err
    old_group = str(stu.get("Guruh") or "").strip()
    if old_group.lower() == grp["Guruh_Nomi"].strip().lower():
        return {"error": "already_in_this_group"}
    mode = _enroll_mode(enroll_mode)
    if not mode:
        early = await _start_mode_question(grp["Guruh_Nomi"])
        if early:
            return early
    payload = {
        "enroll_mode": mode,
        "student_id": str(stu["Talaba_ID"]),
        "student_name": str(stu.get("F.I.O.") or ""),
        "old_group": old_group,
        "group": grp["Guruh_Nomi"],
        "keep_in_old_group": bool(keep_in_old_group),
    }
    return await _make_draft(ctx, "student_transfer", payload)


async def tool_prepare_student_delete(ctx: ToolContext, student: str = "") -> dict[str, Any]:
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    payload = {
        "student_id": str(stu["Talaba_ID"]),
        "student_name": str(stu.get("F.I.O.") or ""),
        "group": str(stu.get("Guruh") or ""),
    }
    return await _make_draft(ctx, "student_delete", payload)


async def tool_prepare_group_create(
    ctx: ToolContext,
    name: str = "",
    teacher: str = "",
    lesson_count: int = 12,
    lesson_days: str = "",
    lesson_time: str = "",
    monthly_fee: str = "",
    lessons_per_day: int = 1,
    start_date: str = "",
) -> dict[str, Any]:
    from app.handlers.groups_info import _format_days_from_indices

    group_name = str(name or "").strip()
    if not group_name or group_name in {"__cancel__", "__back__"}:
        return {"error": "group_name_required"}
    if await asyncio.to_thread(get_sheets_manager().get_group, group_name):
        return {"error": "group_already_exists"}
    days = parse_weekdays(lesson_days)
    if not days:
        return {"error": "lesson_days_required", "hint": "Du, Se, Chor, Pay, Ju, Shan, Yak"}
    count = int(lesson_count or 12)
    if count not in {8, 12}:
        return {"error": "lesson_count_must_be_8_or_12"}
    daily = 2 if int(lessons_per_day or 1) >= 2 else 1
    raw_time = str(lesson_time or "").strip()
    if not raw_time or is_agreed_lesson_time(raw_time):
        time_value = AGREED_LESSON_TIME
    else:
        time_value = normalize_session_times(raw_time, daily) or ""
        if not time_value:
            _u, per_day = parse_lesson_sessions(raw_time)
            if not per_day or not all(d in per_day for d in days):
                return {"error": "invalid_time", "hint": "'14:00', '10:00 / 11:30' or 'Du 14:00, Chor 15:30'"}
            time_value = ", ".join(
                f"{LESSON_DAY_ABBR[i]} {' / '.join(per_day[i])}" for i in sorted(per_day)
            )
    fee = 0
    if monthly_fee not in (None, ""):
        fee, early = await _ai_money(
            ctx,
            "prepare_group_create",
            {"name": group_name, "teacher": teacher, "lesson_count": lesson_count,
             "lesson_days": lesson_days, "lesson_time": lesson_time,
             "lessons_per_day": lessons_per_day, "start_date": start_date},
            "monthly_fee",
            monthly_fee,
            summary=f"📚 {group_name} — oylik to'lov",
            max_amount=FEE_MAX_AMOUNT,
        )
        if early is not None:
            return early
    teacher_chat, teacher_label = "", ""
    if teacher:
        tch, err = await _match_teacher(teacher)
        if not tch:
            return err
        teacher_chat = str(tch.get("Chat_ID") or tch.get("Ustoz_Chat_ID") or "").strip()
        teacher_label = str(tch.get("F.I.O.") or tch.get("Ustoz_ID") or "").strip()
        if not teacher_chat:
            return {"error": "teacher_not_registered_in_bot", "teacher": teacher_label}
    start_iso = ""
    if start_date:
        parsed = _parse_lesson_date(start_date)
        if parsed is None:
            return {"error": "invalid_start_date"}
        start_iso = parsed.isoformat()
    payload = {
        "group": group_name,
        "teacher_chat_id": teacher_chat,
        "teacher_label": teacher_label,
        "lesson_count": count,
        "selected_days": days,
        "days_text": _format_days_from_indices(days, "latn"),
        "lesson_time": time_value,
        "monthly_fee": fee or DEFAULT_GROUP_FEE,
        "daily_lessons": daily,
        "start_date": start_iso,
    }
    return await _make_draft(ctx, "group_create", payload)


async def tool_prepare_group_update(
    ctx: ToolContext,
    group: str = "",
    new_name: str = "",
    teacher: str = "",
    monthly_fee: str = "",
    lesson_days: str = "",
    lesson_time: str = "",
    lesson_count: int = 0,
) -> dict[str, Any]:
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    payload: dict[str, Any] = {"group": grp["Guruh_Nomi"], "changes": {}}
    changes = payload["changes"]
    if lesson_days or lesson_time or lesson_count:
        sched = _validate_schedule(grp, lesson_time, lesson_days, lesson_count)
        if sched.get("error"):
            return sched
        if sched.pop("changed"):
            changes["schedule"] = {
                "old": sched["old"],
                "new": sched["new"],
                "plan": await _schedule_plan(grp["Guruh_Nomi"], sched["new"]),
            }
    if monthly_fee not in (None, ""):
        fee, early = await _ai_money(
            ctx,
            "edit_group_full",
            {"group": grp["Guruh_Nomi"], "new_name": new_name, "teacher": teacher,
             "lesson_days": lesson_days, "lesson_time": lesson_time, "lesson_count": lesson_count},
            "monthly_fee",
            monthly_fee,
            summary=f"📚 {grp['Guruh_Nomi']} — oylik to'lov",
            max_amount=FEE_MAX_AMOUNT,
        )
        if early is not None:
            return early
        changes["fee"] = {"old": str(grp.get("Oylik_Tolov_Summa") or ""), "new": fee}
    if teacher:
        tch, err = await _match_teacher(teacher)
        if not tch:
            return err
        changes["teacher"] = {
            "teacher_id": str(tch.get("Ustoz_ID") or tch.get("Chat_ID") or ""),
            "teacher_name": str(tch.get("F.I.O.") or ""),
        }
    clean_name = str(new_name or "").strip()
    if clean_name and clean_name != grp["Guruh_Nomi"]:
        existing = await asyncio.to_thread(get_sheets_manager().get_group, clean_name)
        if existing and existing["Guruh_Nomi"].strip().lower() != grp["Guruh_Nomi"].strip().lower():
            return {"error": "group_name_taken"}
        changes["name"] = {"old": grp["Guruh_Nomi"], "new": clean_name}
    if not changes:
        return {"error": "nothing_changes"}
    return await _make_draft(ctx, "group_update", payload)


async def tool_prepare_group_delete(ctx: ToolContext, group: str = "") -> dict[str, Any]:
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    roster = _active_roster(await ctx.students(), grp["Guruh_Nomi"])
    return await _make_draft(
        ctx, "group_delete", {"group": grp["Guruh_Nomi"], "active_students": len(roster)}
    )


async def tool_prepare_group_freeze(
    ctx: ToolContext, group: str = "", freeze: bool = True
) -> dict[str, Any]:
    """ADMIN ONLY: ❄️ freeze / unfreeze a group (draft card, same as the button)."""
    from app.services import group_freeze

    if ctx.role != "admin":
        return {"error": "admin_only"}
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    name = grp["Guruh_Nomi"]
    frozen_now = await group_freeze.is_group_frozen(name, grp)
    if frozen_now == bool(freeze):
        return {"error": "already_frozen" if freeze else "already_active", "group": name}
    return await _make_draft(ctx, "group_freeze", {"group": name, "freeze": bool(freeze)})


async def tool_prepare_group_unfreeze(ctx: ToolContext, group: str = "") -> dict[str, Any]:
    return await tool_prepare_group_freeze(ctx, group, freeze=False)


async def tool_prepare_teacher_invite(ctx: ToolContext, group: str = "") -> dict[str, Any]:
    linked = ""
    if group:
        grp, err = await _match_group(ctx, group)
        if not grp:
            return err
        linked = grp["Guruh_Nomi"]
    return await _make_draft(ctx, "teacher_invite", {"group": linked})


async def tool_prepare_teacher_assign(
    ctx: ToolContext, teacher: str = "", group: str = ""
) -> dict[str, Any]:
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    tch, err = await _match_teacher(teacher)
    if not tch:
        return err
    return await _make_draft(
        ctx,
        "teacher_assign",
        {
            "group": grp["Guruh_Nomi"],
            "teacher_id": str(tch.get("Ustoz_ID") or tch.get("Chat_ID") or ""),
            "teacher_name": str(tch.get("F.I.O.") or ""),
        },
    )


async def tool_prepare_teacher_delete(ctx: ToolContext, teacher: str = "") -> dict[str, Any]:
    tch, err = await _match_teacher(teacher)
    if not tch:
        return err
    return await _make_draft(
        ctx,
        "teacher_delete",
        {
            "teacher_id": str(tch.get("Ustoz_ID") or ""),
            "teacher_name": str(tch.get("F.I.O.") or ""),
        },
    )


# ----------------------------------------------------------------------
# Full CRUD additions: attendance clear, topic delete, legacy debts, lead delete
# ----------------------------------------------------------------------


async def tool_prepare_attendance_clear(
    ctx: ToolContext, group: str = "", date: str = "bugun", session: int = 0
) -> dict[str, Any]:
    """Draft: wipe a mistakenly logged lesson (today or past) back to unlogged."""
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    lesson_day = _parse_lesson_date(date or "bugun")
    if lesson_day is None:
        return {"error": "invalid_date"}
    if lesson_day > today_tashkent():
        return {"error": "future_date_not_allowed"}
    return await _make_draft(
        ctx,
        "attendance_clear",
        {
            "group": grp["Guruh_Nomi"],
            "date": lesson_day.isoformat(),
            "date_dmy": lesson_day.strftime("%d.%m.%Y"),
            "session": int(session or 0) or None,
        },
    )


async def tool_prepare_topic_delete(ctx: ToolContext, group: str = "", date: str = "") -> dict[str, Any]:
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    lesson_day = _parse_lesson_date(date or "bugun")
    if lesson_day is None:
        return {"error": "invalid_date"}
    existing = await database.get_lesson_topic(grp["Guruh_Nomi"], lesson_day.strftime("%d.%m"))
    if not existing:
        return {"error": "topic_not_found_for_date"}
    return await _make_draft(
        ctx,
        "topic_delete",
        {
            "group": grp["Guruh_Nomi"],
            "date": lesson_day.strftime("%d.%m"),
            "date_full": lesson_day.strftime("%d.%m.%Y"),
            "topic": str(existing.get("topic") or ""),
        },
    )


async def tool_list_legacy_debts(ctx: ToolContext, student: str = "") -> dict[str, Any]:
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    rows = await database.get_legacy_debts(str(stu["Talaba_ID"]))
    return {
        "student": stu.get("F.I.O."),
        "legacy_debts": [
            {
                "debt_id": r.get("id"),
                "label": r.get("cycle_label"),
                "dates": r.get("lesson_dates"),
                "months": r.get("months"),
                "amount_uzs": r.get("amount"),
                "paid": bool(r.get("is_paid")),
            }
            for r in rows
        ],
    }


async def tool_analyze_student_debts(ctx: ToolContext, student: str = "") -> dict[str, Any]:
    """📊 Eski qarzlar tahlili: unpaid old months, total, each month's exact
    DD.MM.YYYY — DD.MM.YYYY range + spanned month(s) (or 'Sana kiritilmagan')."""
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    from app.services.legacy_dates import analysis_data

    sid = str(stu["Talaba_ID"])
    rows = await database.get_legacy_debts(sid, include_paid=True)
    data = analysis_data(rows)
    try:
        summary = await database.compute_student_debt_summary(sid, student=stu)
    except Exception:
        logger.exception("[AI] debt summary failed for %s", sid)
        summary = {}
    return {
        "student": stu.get("F.I.O."),
        "student_id": sid,
        "group": stu.get("Guruh") or stu.get("Sobiq_Guruh") or "",
        "old_debt_analysis": data,
        "total_debt_uzs": int(summary.get("total_debt_amount") or 0),
        "current_cycle_debt_uzs": int(summary.get("cycle_unpaid_amount") or 0),
        "hint": "old months are numbered #1, #2 ... (oldest first); set dates with prepare_set_legacy_debt_dates",
    }


async def tool_prepare_set_legacy_debt_dates(
    ctx: ToolContext,
    student: str = "",
    index: int = 1,
    start_date: str = "",
    end_date: str = "",
    cascade: bool = False,
) -> dict[str, Any]:
    """DRAFT: exact dates of the #index old month ('1-eski qarzi 15-oktabrdan
    boshlangan'). A lone start -> end + month(s) from the group's schedule;
    cascade=True also fills every following old month back to back."""
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    from app.services.legacy_dates import plan_spans, student_group
    from app.services.period_span import parse_period_input, period_dash, spanned_months_label

    sid = str(stu["Talaba_ID"])
    rows = await database.get_legacy_debts(sid, include_paid=True)
    if not rows:
        return {"error": "legacy_debt_not_found", "hint": "the student has no old debts"}
    try:
        idx = int(str(index or 1).lstrip("#"))
    except (TypeError, ValueError):
        idx = 1
    if not 1 <= idx <= len(rows):
        return {"error": "legacy_debt_not_found", "hint": f"index must be 1..{len(rows)}"}
    start, end = parse_period_input(f"{start_date or ''} {end_date or ''}")
    if start is None:
        return {"error": "invalid_date", "hint": "start_date like 15.10.2026 or 15-oktabr"}
    group = await student_group(stu)
    plan = plan_spans(group, rows, idx, start, end, bool(cascade))
    if not plan:
        return {"error": "invalid_date"}
    order = {int(r["id"]): i for i, r in enumerate(rows, start=1)}
    items = [
        {
            "index": order.get(int(row["id"]), 0),
            "debt_id": int(row["id"]),
            "start": span["start"].strftime("%d.%m.%Y"),
            "end": span["end"].strftime("%d.%m.%Y"),
            "range": period_dash(span["start"], span["end"]),
            "label_latn": spanned_months_label(span["start"], span["end"], "latn"),
            "label_cyrl": spanned_months_label(span["start"], span["end"], "cyrl"),
        }
        for row, span in plan
    ]
    return await _make_draft(
        ctx,
        "legacy_dates",
        {
            "student_id": sid,
            "student_name": str(stu.get("F.I.O.") or ""),
            "index": idx,
            "start": start.isoformat(),
            "end": end.isoformat() if end else "",
            "cascade": bool(cascade),
            "items": items,
        },
    )


async def _ai_group_fee(ctx: ToolContext, group_name: str) -> int:
    """Exact monthly fee of a group (Oylik_Tolov_Summa, else the 425,000 default)."""
    from app.handlers.payments import _get_default_monthly_fee

    key = str(group_name or "").strip().lower()
    group_row = next(
        (g for g in await ctx.groups() if str(g.get("Guruh_Nomi") or "").strip().lower() == key),
        {},
    )
    fee_digits = re.sub(r"\D", "", str(group_row.get("Oylik_Tolov_Summa") or ""))
    return int(fee_digits) if fee_digits and int(fee_digits) > 0 else _get_default_monthly_fee()


async def tool_prepare_legacy_debt_add(
    ctx: ToolContext,
    student: str = "",
    amount: str = "",
    months: int = 1,
    label: str = "",
    dates: str = "",
) -> dict[str, Any]:
    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    group_name = str(stu.get("Guruh") or "").strip()
    if group_name.lower() == RESERVE_GROUP_NAME.lower() and stu.get("Sobiq_Guruh"):
        group_name = str(stu.get("Sobiq_Guruh"))
    fee = await _ai_group_fee(ctx, group_name)
    if amount in (None, ""):
        # "Alisherning eski 3 oylik qarzini qo'sh" -> months x the group's fee.
        amount = str(max(1, int(months or 1)) * fee)
    value, early = await _ai_money(
        ctx,
        "prepare_legacy_debt_add",
        {"student": str(stu["Talaba_ID"]), "months": months, "label": label, "dates": dates},
        "amount",
        amount,
        summary=f"📜 {stu.get('F.I.O.') or ''} — avvalgi qarz",
    )
    if early is not None:
        return early
    # "1,275,000 so'm" in a 425,000 group -> 3 separate one-month rows.
    parts = database.plan_debt_split(fee, value)
    return await _make_draft(
        ctx,
        "legacy_add",
        {
            "student_id": str(stu["Talaba_ID"]),
            "student_name": str(stu.get("F.I.O.") or ""),
            "group": group_name,
            "label": (label or "Avvalgi qarz").strip()[:120],
            "dates": str(dates or "").strip()[:300],
            "months": len(parts),
            "amount": value,
            "monthly_fee": fee,
            "parts": parts,
        },
    )


async def _legacy_row_for_ctx(ctx: ToolContext, debt_id: Any) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    try:
        row = await database.get_legacy_debt(int(str(debt_id).lstrip("#")))
    except (TypeError, ValueError):
        row = None
    if not row:
        return None, {"error": "legacy_debt_not_found", "hint": "use list_legacy_debts first"}
    return row, {}


async def tool_prepare_legacy_debt_edit(
    ctx: ToolContext,
    debt_id: str = "",
    amount: str = "",
    months: int = 0,
    label: str = "",
    dates: str = "",
) -> dict[str, Any]:
    row, err = await _legacy_row_for_ctx(ctx, debt_id)
    if not row:
        return err
    changes: dict[str, Any] = {}
    if amount not in (None, ""):
        value, early = await _ai_money(
            ctx,
            "prepare_legacy_debt_edit",
            {"debt_id": str(debt_id), "months": months, "label": label, "dates": dates},
            "amount",
            amount,
            summary=f"📜 #{debt_id} — avvalgi qarz",
        )
        if early is not None:
            return early
        changes["amount"] = value
    if months:
        changes["months"] = max(1, int(months))
    if label:
        changes["cycle_label"] = label.strip()[:120]
    if dates:
        changes["lesson_dates"] = dates.strip()[:300]
    if not changes:
        return {"error": "nothing_changes"}
    return await _make_draft(
        ctx,
        "legacy_edit",
        {
            "debt_id": int(row["id"]),
            "student_id": str(row.get("student_id") or ""),
            "student_name": str(row.get("student_name") or ""),
            "old": {
                "amount": row.get("amount"),
                "months": row.get("months"),
                "cycle_label": row.get("cycle_label"),
                "lesson_dates": row.get("lesson_dates"),
            },
            "changes": changes,
        },
    )


async def tool_prepare_legacy_debt_delete(ctx: ToolContext, debt_id: str = "") -> dict[str, Any]:
    row, err = await _legacy_row_for_ctx(ctx, debt_id)
    if not row:
        return err
    return await _make_draft(
        ctx,
        "legacy_delete",
        {
            "debt_id": int(row["id"]),
            "student_id": str(row.get("student_id") or ""),
            "student_name": str(row.get("student_name") or ""),
            "label": str(row.get("cycle_label") or ""),
            "amount": int(row.get("amount") or 0),
        },
    )


async def tool_prepare_lead_delete(ctx: ToolContext, lead: str = "") -> dict[str, Any]:
    query = str(lead or "").strip().lstrip("#")
    row = await get_lead(int(query)) if query.isdigit() and len(query) < 7 else None
    if row is None:
        q = _norm(query)
        q_digits = re.sub(r"\D", "", query)
        hits = [
            r
            for r in await get_recent_leads(200)
            if (q and q in _norm(r.get("full_name")))
            or (len(q_digits) >= 7 and q_digits[-9:] in re.sub(r"\D", "", str(r.get("phone") or "")))
        ]
        if len(hits) > 1:
            return {
                "error": "ambiguous_lead",
                "candidates": [f"#{r['id']} {r.get('full_name')} {r.get('phone')}" for r in hits[:6]],
            }
        row = hits[0] if hits else None
    if not row:
        return {"error": "lead_not_found"}
    return await _make_draft(
        ctx,
        "lead_delete",
        {
            "lead_id": int(row["id"]),
            "name": row.get("full_name"),
            "phone": row.get("phone"),
            "course": row.get("course_name"),
            "telegram_id": row.get("telegram_id"),
        },
    )


# ----------------------------------------------------------------------
# 📞 Call cards (native send_contact) and 👤 full info cards
# ----------------------------------------------------------------------


def normalize_uz_phone(raw: Any) -> str:
    """'90 123 45 67' / '998901234567' / '+998 (90) 123-45-67' -> '+998901234567'."""
    text = str(raw or "").strip()
    if not text or text in {"Ma'lumot kiritilmagan", "—", "-", "Yo'q", "yo'q"}:
        return ""
    digits = re.sub(r"\D", "", text)
    if len(digits) == 9:
        return f"+998{digits}"
    if len(digits) == 12 and digits.startswith("998"):
        return f"+{digits}"
    if 7 <= len(digits) <= 15:
        return f"+{digits}"
    return ""


def _split_name(full_name: str) -> tuple[str, str]:
    parts = " ".join(str(full_name or "").split()).split(" ", 1)
    return (parts[0] or "Mishkat"), (parts[1] if len(parts) > 1 else "")


def _tg_link(username: Any, chat_id: Any, label: str) -> str:
    user = str(username or "").strip().lstrip("@")
    if user and user != "Ma'lumot kiritilmagan" and re.fullmatch(r"[A-Za-z0-9_]{4,32}", user):
        return f'<a href="https://t.me/{html.escape(user)}">@{html.escape(user)}</a>'
    cid = re.sub(r"\D", "", str(chat_id or ""))
    if cid:
        return f'<a href="tg://user?id={cid}">{html.escape(label)}</a>'
    return "—"


async def tool_call_person(ctx: ToolContext, person: str = "", who: str = "student") -> dict[str, Any]:
    """
    "Ali Valiyevga telefon qil" / "Sardorning otasiga qo'ng'iroq qil": queues
    native Telegram contact cards (green 📞 Call button, works without saving).
    who: student | father | mother | parents | all. Admins can also call a
    teacher by name.
    """
    who = (who or "student").strip().lower()
    stu, err = await _match_student(ctx, person)
    targets: list[tuple[str, Any]] = []
    if stu:
        name = str(stu.get("F.I.O.") or "")
        if who in {"student", "all"}:
            targets.append((name, stu.get("Talaba_Tel")))
        if who in {"father", "parents", "all"}:
            targets.append((str(stu.get("Otasi_FIO") or "") or f"{name} (otasi)", stu.get("Otasi_Tel")))
        if who in {"mother", "parents", "all"}:
            targets.append((str(stu.get("Onasi_FIO") or "") or f"{name} (onasi)", stu.get("Onasi_Tel")))
        if who in {"parents", "all", "father"} and not normalize_uz_phone(stu.get("Otasi_Tel")):
            if normalize_uz_phone(stu.get("OtaOna_Tel")):
                targets.append((f"{name} (ota-onasi)", stu.get("OtaOna_Tel")))
    elif ctx.role == "admin":
        tch, terr = await _match_teacher(person)
        if not tch:
            return err if err.get("error") != "student_not_found_or_not_allowed" else terr
        targets.append((str(tch.get("F.I.O.") or ""), tch.get("Telefon")))
    else:
        return err
    sent = []
    for label, phone in targets:
        number = normalize_uz_phone(phone)
        if not number:
            continue
        first, last = _split_name(label)
        ctx.contacts.append({"phone_number": number, "first_name": first, "last_name": last})
        sent.append({"name": label, "phone": number})
    if not sent:
        return {"error": "no_phone_number_saved", "person": person, "who": who}
    return {"contact_cards_sent": sent, "note": "Native call cards are shown to the user; just confirm briefly."}


async def tool_get_student_info(ctx: ToolContext, student: str = "") -> dict[str, Any]:
    """Full info card (group, status, debt, clickable +998 numbers, TG links)."""
    from app.debt_view import compute_debt_details_map

    stu, err = await _match_student(ctx, student)
    if not stu:
        return err

    def esc(value: str) -> str:
        return html.escape(value, quote=False)

    sid = str(stu.get("Talaba_ID") or "")
    details = await compute_debt_details_map(get_sheets_manager(), [stu])
    child = details.get(sid) or {}
    total = int(child.get("total_sum") or 0)
    months = int(child.get("total_months") or 0)
    cy = ctx.lang == "cyrl"

    def phone_line(icon: str, label: str, name: Any, phone: Any, username: Any, chat_id: Any) -> str:
        number = normalize_uz_phone(phone)
        link = _tg_link(username, chat_id, "Telegram профил" if cy else "Telegram profil")
        shown_name = format_clickable_person(str(name or "").strip() or "—", chat_id)
        phone_html = format_clickable_phone(number, ctx.lang, fallback="—") if number else "—"
        return f"{icon} <b>{label}:</b> {shown_name}\n   📞 {phone_html} | 💬 {link}"

    status = str(stu.get("Status") or "")
    lines = [
        f"👤 <b>{format_clickable_person(str(stu.get('F.I.O.') or ''), stu.get('Talaba_Chat_ID'))}</b> ({esc(sid)})",
        f"📚 {'Гуруҳ' if cy else 'Guruh'}: <b>{esc(str(stu.get('Guruh') or '—'))}</b>",
        f"📌 {'Ҳолат' if cy else 'Holat'}: <b>{esc(status or '—')}</b>",
        (
            f"💰 {'Қарз' if cy else 'Qarz'}: <b>{_fmt_money(total)} so'm</b> ({months} {'ой' if cy else 'oy'})"
            if total > 0
            else f"✅ {'Қарзи йўқ' if cy else 'Qarzi yo‘q'}"
        ),
        "",
        phone_line("🎓", "Талаба" if cy else "Talaba", stu.get("F.I.O."), stu.get("Talaba_Tel"), stu.get("Talaba_TG"), stu.get("Talaba_Chat_ID")),
        phone_line("🧔‍♂️", "Отаси" if cy else "Otasi", stu.get("Otasi_FIO"), stu.get("Otasi_Tel"), "", stu.get("Otasi_Chat_ID")),
        phone_line("🧕", "Онаси" if cy else "Onasi", stu.get("Onasi_FIO"), stu.get("Onasi_Tel"), "", stu.get("Onasi_Chat_ID")),
    ]
    cycles = [str(c.get("title") or "") for c in child.get("cycles") or []] + list(child.get("extra_titles") or [])
    if cycles:
        lines.append(f"\n🗓 {'Тўланмаган' if cy else 'To‘lanmagan'}: {esc(', '.join(cycles))}")
    ctx.info_cards.append("\n".join(lines))
    return {
        "info_card_sent": True,
        "student": stu.get("F.I.O."),
        "group": stu.get("Guruh"),
        "debt_uzs": total,
        "note": "The full card with clickable numbers is shown to the user; answer in one short line.",
    }


# ----------------------------------------------------------------------
# Announcements, holiday shift, homework, targeted debt notices, admins, language
# ----------------------------------------------------------------------


async def _resolve_group_list(ctx: ToolContext, groups: Any) -> tuple[list[str], dict[str, Any]]:
    names = groups if isinstance(groups, list) else [groups] if groups else []
    names = [str(n).strip() for n in names if str(n).strip()]
    if not names:
        return [], {"error": "group_required"}
    if any(_norm(n) in {"all", "hammasi", "barcha", "barchasi", "барча", "ҳаммаси"} for n in names):
        if ctx.role != "admin":
            return [], {"error": "only_admin_can_send_to_all_groups"}
        return [str(g.get("Guruh_Nomi") or "") for g in await ctx.groups()], {}
    resolved: list[str] = []
    for name in names:
        grp, err = await _match_group(ctx, name)
        if not grp:
            return [], err
        if grp["Guruh_Nomi"] not in resolved:
            resolved.append(grp["Guruh_Nomi"])
    return resolved, {}


async def tool_publish_group_announcement(
    ctx: ToolContext,
    groups: Optional[list[str]] = None,
    text: str = "",
    mode: str = "general",
    date: str = "",
) -> dict[str, Any]:
    from app.handlers.announcements import parse_announcement_date

    names, err = await _resolve_group_list(ctx, groups)
    if not names:
        return err
    body = " ".join(str(text or "").split()) if "\n" not in str(text or "") else str(text).strip()
    if len(body) < 2:
        return {"error": "announcement_text_required"}
    mode = (mode or "general").strip().lower()
    if mode not in {"general", "holiday"}:
        return {"error": "mode_must_be_general_or_holiday"}
    payload: dict[str, Any] = {"groups": names, "group": names[0], "text": body[:3000], "mode": mode}
    if mode == "holiday":
        target = _parse_lesson_date(date) if date and _parse_lesson_date(date) else parse_announcement_date(date)
        if target is None:
            return {"error": "holiday_date_required", "hint": "DD.MM"}
        if target < today_tashkent():
            return {"error": "holiday_date_in_past"}
        payload["date"] = target.isoformat()
        payload["date_dmy"] = target.strftime("%d.%m.%Y")
    return await _make_draft(ctx, "announcement", payload)


async def tool_send_homework(
    ctx: ToolContext, group: str = "", text: str = "", date: str = ""
) -> dict[str, Any]:
    grp, err = await _match_group_or_default(ctx, group)
    if not grp:
        return err
    body = str(text or "").strip()
    if len(body) < 2:
        return {"error": "homework_text_required"}
    lesson_day = _parse_lesson_date(date) if date else today_tashkent()
    if lesson_day is None:
        return {"error": "invalid_date"}
    return await _make_draft(
        ctx,
        "homework",
        {
            "group": grp["Guruh_Nomi"],
            "text": body[:3000],
            "date": lesson_day.isoformat(),
            "date_dmy": lesson_day.strftime("%d.%m.%Y"),
        },
    )


async def tool_send_individual_debt_notice(
    ctx: ToolContext,
    students: Optional[list[str]] = None,
    group: str = "",
    all_debtors_in_group: bool = False,
) -> dict[str, Any]:
    picked: list[dict[str, Any]] = []
    if all_debtors_in_group:
        if not group:
            return {"error": "group_required"}
        debtors = await tool_list_debtors(ctx, group=group)
        if debtors.get("error"):
            return debtors
        by_id = {str(s.get("Talaba_ID")): s for s in await ctx.students()}
        picked = [by_id[str(d["id"])] for d in debtors.get("debtors", []) if str(d["id"]) in by_id]
    else:
        for query in students or []:
            stu, err = await _match_student(ctx, str(query), group)
            if not stu:
                return err
            if stu not in picked:
                picked.append(stu)
    if not picked:
        return {"error": "no_debtors_found"}
    return await _make_draft(
        ctx,
        "debt_notice",
        {
            "group": "",
            "student_ids": [str(s["Talaba_ID"]) for s in picked],
            "student_names": [str(s.get("F.I.O.") or "") for s in picked],
        },
    )


async def tool_list_admins(ctx: ToolContext) -> dict[str, Any]:
    rows = await database.get_all_dynamic_admins()
    return {
        "main_admins": [str(x) for x in ADMIN_IDS],
        "added_admins": [
            {"telegram_id": r.get("telegram_id"), "name": r.get("full_name"), "phone": r.get("phone")}
            for r in rows
        ],
    }


async def tool_prepare_admin_invite(ctx: ToolContext) -> dict[str, Any]:
    return await _make_draft(ctx, "admin_invite", {"group": ""})


async def tool_prepare_admin_delete(ctx: ToolContext, admin: str = "") -> dict[str, Any]:
    rows = await database.get_all_dynamic_admins()
    q = _norm(admin)
    hits = [
        r
        for r in rows
        if q
        and (
            q == _norm(r.get("telegram_id"))
            or _name_match_score(q.split(), _norm(r.get("full_name")).split()) > 0
        )
    ]
    if not hits:
        if q.isdigit() and int(q) in ADMIN_IDS:
            return {"error": "main_admin_cannot_be_removed"}
        return {"error": "admin_not_found", "added_admins": [r.get("full_name") for r in rows]}
    if len(hits) > 1:
        return {"error": "ambiguous_admin", "candidates": [f"{r.get('full_name')} ({r.get('telegram_id')})" for r in hits]}
    target = hits[0]
    if int(target["telegram_id"]) == ctx.user_id:
        return {"error": "cannot_remove_yourself"}
    return await _make_draft(
        ctx,
        "admin_delete",
        {"group": "", "telegram_id": int(target["telegram_id"]), "name": str(target.get("full_name") or "")},
    )


async def tool_list_observers(ctx: ToolContext) -> dict[str, Any]:
    rows = await database.list_observers()
    return {
        "observers": [
            {"telegram_id": r.get("telegram_id"), "name": r.get("full_name"), "since": str(r.get("created_at") or "")[:10]}
            for r in rows
        ],
        "mirrored_roles": ["Ustoz", "Talaba", "Ota-ona"],
        "never_mirrored": ["Admin", "group chats"],
    }


async def tool_prepare_observer_invite(ctx: ToolContext) -> dict[str, Any]:
    return await _make_draft(ctx, "observer_invite", {"group": ""})


async def tool_prepare_observer_assign(ctx: ToolContext, person: str = "") -> dict[str, Any]:
    from app.services import observers as observer_service

    query = str(person or "").strip()
    if not query:
        return {"error": "person_required"}
    hits = await observer_service.find_assignable_users(query)
    if not hits:
        if query.isdigit() and await observer_service.is_admin_account(int(query)):
            return {"error": "admin_cannot_be_observer"}
        return {"error": "user_not_found", "hint": "The person must have pressed /start in the bot. Or use prepare_observer_invite."}
    if len(hits) > 1:
        return {"error": "ambiguous_person", "candidates": [f"{h.get('full_name')} ({h.get('telegram_id')})" for h in hits[:8]]}
    target = hits[0]
    return await _make_draft(
        ctx,
        "observer_assign",
        {"group": "", "telegram_id": int(target["telegram_id"]), "name": str(target.get("full_name") or target["telegram_id"])},
    )


async def tool_prepare_observer_remove(ctx: ToolContext, observer: str = "") -> dict[str, Any]:
    rows = await database.list_observers()
    q = _norm(observer)
    hits = [
        r
        for r in rows
        if q
        and (
            q == _norm(r.get("telegram_id"))
            or _name_match_score(q.split(), _norm(r.get("full_name")).split()) > 0
        )
    ]
    if not hits and len(rows) == 1 and not q:
        hits = rows
    if not hits:
        return {"error": "observer_not_found", "observers": [r.get("full_name") for r in rows]}
    if len(hits) > 1:
        return {"error": "ambiguous_observer", "candidates": [f"{r.get('full_name')} ({r.get('telegram_id')})" for r in hits]}
    target = hits[0]
    return await _make_draft(
        ctx,
        "observer_remove",
        {"group": "", "telegram_id": int(target["telegram_id"]), "name": str(target.get("full_name") or target["telegram_id"])},
    )


async def tool_switch_language(ctx: ToolContext, script: str = "") -> dict[str, Any]:
    """Instant uz Latin <-> Cyrillic switch of the user's own bot language."""
    value = _norm(script)
    lang = "cyrl" if value in {"cyrl", "cyrillic", "kirill", "кирилл", "kirillcha", "кириллча"} else (
        "latn" if value in {"latn", "latin", "lotin", "лотин", "lotincha", "лотинча"} else ""
    )
    if not lang:
        return {"error": "script_must_be_latn_or_cyrl"}
    await database.set_user_lang(ctx.user_id, lang)
    ctx.lang = lang
    ctx.menu_lang = lang
    return {"language_switched": lang}


async def tool_decide_pending_drafts(
    ctx: ToolContext, decision: str = "", scope: str = "latest"
) -> dict[str, Any]:
    """
    Voice "Ha / Tasdiq / Bekor / Hammasini tasdiqla" for an OPEN draft card.
    Nothing runs here: the handler executes the decision after the reply with
    the same atomic claim as the ✅ / ❌ card buttons (no double execution).
    """
    value = _norm(decision)
    if value in {"confirm", "tasdiq", "tasdiqla", "ha", "тасдиқ", "ҳа"}:
        confirm = True
    elif value in {"cancel", "bekor", "bekor qil", "yo'q", "бекор", "йўқ"}:
        confirm = False
    else:
        return {"error": "decision_must_be_confirm_or_cancel"}
    if ctx.drafts:
        # A card created in THIS turn is never auto-confirmed: the user decides.
        return {"error": "user_must_confirm_new_card", "note": "Ask the user to press ✅ Tasdiqlash or say 'Tasdiq'."}
    latest = await database.get_latest_pending_ai_draft(ctx.user_id)
    if latest is None:
        return {"error": "no_pending_draft", "note": "Tell the user in ONE short line that there is no open card."}
    all_cards = _norm(scope) in {"all", "hammasi", "hammasini", "хаммаси", "ҳаммаси"}
    ctx.pending_decision = {"confirm": confirm, "all": all_cards}
    return {
        "queued": "confirm" if confirm else "cancel",
        "scope": "all" if all_cards else "latest",
        "latest_action": str(latest.get("action") or ""),
        "note": "The bot applies it and shows the result card itself. Reply with nothing or ONE short line.",
    }


# ----------------------------------------------------------------------
# 📜 To'lov tarixi + 🔗 Ota–Bola family links
# ----------------------------------------------------------------------


async def _own_history_students(ctx: ToolContext) -> list[dict[str, Any]]:
    """Talaba / Ota-ona: own record(s), children and linked relatives."""
    from app.handlers.payments import _find_role_linked_students_sync
    from app.services import family_links

    user = await database.get_user(ctx.user_id)
    fallback = (user or {}).get("linked_student_id")
    self_students, children = await asyncio.to_thread(
        _find_role_linked_students_sync, ctx.user_id, fallback
    )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for stu in [*self_students, *children]:
        sid = str(stu.get("Talaba_ID") or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            out.append({"Talaba_ID": sid, "F.I.O.": stu.get("F.I.O."), "Guruh": stu.get("Guruh"), "relation": ""})
    for link in await family_links.links_for_target(ctx.user_id):
        sid = str(link.get("student_id") or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            out.append({
                "Talaba_ID": sid,
                "F.I.O.": link.get("student_name"),
                "Guruh": link.get("group_name"),
                "relation": family_links.link_title(link, ctx.lang),
            })
    return out


async def tool_get_student_payment_history(
    ctx: ToolContext, student: str = "", limit: int = 10
) -> dict[str, Any]:
    """
    📜 To'lov tarixi: chronological confirmed payments (DD.MM.YYYY HH:MM,
    amount, settled month, who confirmed). Admin: any student; Talaba /
    Ota-ona: own record, children and linked relatives only.
    """
    from app.handlers.family_history import can_view_history
    from app.services import payment_history

    if ctx.role == "admin":
        if not str(student or "").strip():
            return {"error": "student_required"}
        stu, err = await _match_student(ctx, student)
        if not stu:
            return err
        targets = [{"Talaba_ID": stu["Talaba_ID"], "F.I.O.": stu.get("F.I.O."), "Guruh": stu.get("Guruh"), "relation": ""}]
    else:
        targets = await _own_history_students(ctx)
        if student:
            q = _norm(student)
            picked = [x for x in targets if q and (q in _norm(x.get("F.I.O.")) or _norm(x.get("F.I.O.")) in q)]
            targets = picked or targets
    if not targets:
        return {"error": "no_linked_student"}
    limit = max(1, min(int(limit or 10), 50))
    result: list[dict[str, Any]] = []
    for target in targets:
        sid = str(target["Talaba_ID"])
        if not await can_view_history(ctx.user_id, sid):
            continue
        rows = await payment_history.history_rows(sid, limit)
        all_rows = await database.list_payment_history(sid)
        result.append({
            "student": target.get("F.I.O."),
            "student_id": sid,
            "group": target.get("Guruh"),
            "relation": target.get("relation") or "",
            "payments": [
                {
                    "date_time": r.get("confirmed_at"),
                    "amount": f"{_fmt_money(abs(int(r.get('amount') or 0)))} so'm"
                    + (" (bekor qilindi)" if int(r.get("amount") or 0) < 0 else "")
                    + (" (to‘lovsiz yopilgan)" if r.get("kind") in payment_history.WAIVE_KINDS else ""),
                    "settled": r.get("target_period_label"),
                    "period": _history_period_text(r, ctx.lang),
                    "confirmed_by": f"{r.get('confirmed_by_name') or ''} ({r.get('confirmed_by_role') or ''})",
                }
                for r in rows
            ],
            "total_paid": _fmt_money(max(0, sum(
                int(r.get("amount") or 0) for r in all_rows if r.get("kind") not in payment_history.WAIVE_KINDS
            ))) + " so'm",
            "records": len(all_rows),
        })
    if not result:
        return {"error": "history_not_allowed"}
    return {"history": result, "note": "Chronological (oldest first); time is Asia/Tashkent."}


def _history_period_text(row: dict[str, Any], lang: str) -> str:
    """'Oktabr – Noyabr 2026 (15.10.2026 sanadan 12.11.2026 sanagacha ...)' or ''."""
    from app.services.period_span import period_full, span_from_row

    span = span_from_row(row)
    return period_full(span["start"], span["end"], lang) if span else ""


async def tool_prepare_link_family_debt(
    ctx: ToolContext,
    student: str = "",
    target: str = "",
    relation: str = "",
    action: str = "link",
) -> dict[str, Any]:
    """
    🔗 DRAFT linking a (usually bot-less) student record to an active bot user
    as a relative ('Otabek Karimovni Sanjarbekka otasi sifatida biriktir'),
    changing the relation ('Otabek akaning rolini amakisi qil') or unlinking.
    """
    from app.services import family_links
    from app.services.fin_texts import RELATION_ORDER, resolve_relation

    stu, err = await _match_student(ctx, student)
    if not stu:
        return err
    sid = str(stu["Talaba_ID"])
    mode = str(action or "link").strip().lower()
    if mode not in {"link", "update", "unlink"}:
        mode = "link"
    links = await database.get_family_links_for_student(sid)
    target_user: Optional[dict[str, Any]] = None
    if str(target or "").strip():
        found = await family_links.search_bot_users(target)
        if not found:
            return {"error": "target_bot_user_not_found", "hint": "the relative must be a registered Talaba or Ota-ona bot user"}
        exact = [u for u in found if _norm(u.get("full_name")) == _norm(target)]
        linked_ids = {int(lk["target_telegram_id"]) for lk in links}
        preferred = [u for u in found if int(u["telegram_id"]) in linked_ids]
        pool = exact or (preferred if mode != "link" else []) or found
        if len(pool) > 1:
            return {"error": "ambiguous_target", "candidates": [f"{u.get('full_name')} ({u['telegram_id']})" for u in pool[:8]]}
        target_user = pool[0]
    link: Optional[dict[str, Any]] = None
    if target_user is not None:
        link = next((lk for lk in links if int(lk["target_telegram_id"]) == int(target_user["telegram_id"])), None)
    elif mode in {"update", "unlink"} or links:
        if not links:
            return {"error": "no_family_link", "student": stu.get("F.I.O.")}
        if len(links) > 1:
            return {"error": "ambiguous_link", "links": [f"{lk['target_telegram_id']} ({lk.get('relation_label')})" for lk in links]}
        link = links[0]
        if mode == "link":
            mode = "update"
    if mode == "link" and target_user is None:
        return {"error": "target_required"}
    if mode in {"update", "unlink"} and link is None:
        return {"error": "no_family_link", "student": stu.get("F.I.O.")}
    target_id = int(target_user["telegram_id"]) if target_user else int(link["target_telegram_id"])
    target_name = (
        str(target_user.get("full_name") or target_id) if target_user
        else await family_links.target_display_name(target_id)
    )
    key, custom = "", ""
    if mode != "unlink":
        if not str(relation or "").strip():
            return {"error": "relation_required", "options": [*RELATION_ORDER, "custom text (Amakisi, Xolasi, Buvisi ...)"]}
        key, custom = resolve_relation(relation)
    elif link:
        key, custom = str(link.get("relation_key") or ""), str(link.get("relation_label") or "")
    return await _make_draft(
        ctx,
        "family_link",
        {
            "student_id": sid,
            "student_name": str(stu.get("F.I.O.") or ""),
            "group": str(stu.get("Guruh") or ""),
            "target_id": target_id,
            "target_name": target_name,
            "relation_key": key,
            "relation_label": custom,
            "mode": mode,
            "link_id": int(link["id"]) if link else None,
        },
    )


# role -> sections the user can open by voice/text (same handlers as buttons)
MENU_SECTIONS: dict[str, tuple[str, ...]] = {
    "student": ("my_group", "schedule", "payments", "profile", "switch_role"),
    "parent": ("schedule", "payments", "profile", "switch_role"),
    # 👨‍🏫 Ustoz: no extra sections — only the 4 core buttons exist.
    "teacher": (),
    "admin": ("my_groups", "profile"),
}


async def tool_open_menu_section(ctx: ToolContext, section: str = "") -> dict[str, Any]:
    """
    Opens one of the user's own menu sections exactly like the button does
    (e.g. a student's "💳 To‘lovlarim", a parent's children schedule).
    """
    value = str(section or "").strip().lower()
    allowed = MENU_SECTIONS.get(ctx.role, ())
    if value not in allowed:
        return {"error": "section_not_available_for_role", "allowed": list(allowed)}
    if value == "switch_role" and not await database.has_dual_student_parent_role(ctx.user_id):
        return {"error": "user_has_only_one_role"}
    if value not in ctx.menu_sections:
        ctx.menu_sections.append(value)
    return {"opened": value, "note": "The bot shows this section to the user right now."}


async def tool_open_action_card(ctx: ToolContext, query: str = "") -> dict[str, Any]:
    """The quick-search card (attendance / payment / edit / remind buttons)."""
    value = str(query or "").strip()
    if not value:
        return {"error": "query_required"}
    ctx.lookup = value
    return {"opened": value, "note": "The bot shows the card itself. Reply with nothing or one short line."}


async def tool_send_debtors_report(ctx: ToolContext, pdf: bool = False, group: str = "") -> dict[str, Any]:
    """The debtors list on screen, or its PDF document."""
    name = ""
    if str(group or "").strip():
        found, problem = await _match_group(ctx, group)
        if found is None:
            return problem
        name = str(found.get("Guruh_Nomi") or "").strip()
    ctx.debtors_report = {"pdf": bool(pdf), "group": name}
    return {"opened": "debtors_pdf" if pdf else "debtors_list", "note": "The bot sends it itself. Reply with nothing."}


# ----------------------------------------------------------------------
# Button-parity tools (voice): add student, cancel / extra lesson, group
# settings, legacy paid, remind all, approvals, role toggle, rollover,
# today's report, own profile, courses info
# ----------------------------------------------------------------------

_ENROLL_FULL_WORDS = {"full", "oy boshidan", "boshidan", "sikl boshidan", "to'liq", "toliq", "ой бошидан", "бошидан"}
_ENROLL_NEW_WORDS = {"new", "bugundan", "hozirdan", "endi", "yangi", "бугундан", "ҳозирдан", "hozirgi"}


def _enroll_mode(value: Any) -> str:
    text = _norm(value)
    if not text:
        return ""
    if text in {_norm(w) for w in _ENROLL_FULL_WORDS} or "boshidan" in text:
        return "full"
    if text in {_norm(w) for w in _ENROLL_NEW_WORDS} or "bugundan" in text:
        return "new"
    return ""


async def tool_prepare_add_student(
    ctx: ToolContext,
    student_name: str = "",
    group: str = "",
    phone: str = "",
    parent_phone: str = "",
    enroll_mode: str = "",
    old_debt_months: int = 0,
    old_debt_amount: str = "",
) -> dict[str, Any]:
    """
    ➕ Talaba qo'shish. Admin: a draft creating the student directly (same
    helpers as the admin button). Teacher: exactly like the button, only the
    group's self-join invite link is returned (no direct creation).
    """
    if ctx.role == "teacher":
        result = await tool_student_invite_link(ctx, group)
        if not result.get("error"):
            result["note"] = (
                "Teachers add students with this invite link (same as the button). "
                "Send it to the student or parent."
            )
        return result
    if ctx.role != "admin":
        return {"error": "tool_not_allowed_for_role"}
    name = " ".join(str(student_name or "").split())
    if len(name) < 3:
        return {"error": "student_full_name_required", "ask": "Talabaning ism-familiyasi?"}
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    gname = grp["Guruh_Nomi"]
    mode = _enroll_mode(enroll_mode)
    sheets = get_sheets_manager()
    try:
        elapsed = await sheets.a_get_active_cycle_elapsed_info(gname)
    except Exception:
        logger.exception("Elapsed-lesson lookup failed for %s", gname)
        elapsed = {}
    past = group_start.held_count(elapsed)
    if past > 0 and not mode:
        return {
            "error": "enroll_mode_required",
            "past_lessons": past,
            "cycle": (elapsed or {}).get("cycle_title"),
            "ask": "Oy boshidan (to'liq to'lov) yoki bugundan (qolgan darslar uchun)?",
        }
    stu_phone = normalize_uz_phone(phone) if phone else ""
    par_phone = normalize_uz_phone(parent_phone) if parent_phone else ""
    if phone and not stu_phone:
        return {"error": "invalid_phone", "hint": "+998 XX XXX XX XX"}
    if parent_phone and not par_phone:
        return {"error": "invalid_parent_phone", "hint": "+998 XX XXX XX XX"}
    payload: dict[str, Any] = {
        "group": gname,
        "student_name": name[:120],
        "phone": stu_phone,
        "parent_phone": par_phone,
        "enroll_mode": mode if past > 0 else "",
        "past_lessons": past,
    }
    if int(old_debt_months or 0) > 0 or old_debt_amount not in (None, ""):
        # Prior (pre-system) debt at enrollment -> split by the group's fee.
        fee = await _ai_group_fee(ctx, gname)
        raw_amount = old_debt_amount
        if raw_amount in (None, ""):
            raw_amount = str(max(1, int(old_debt_months or 1)) * fee)
        value, early = await _ai_money(
            ctx,
            "prepare_add_student",
            {"student_name": name, "group": gname, "phone": phone, "parent_phone": parent_phone,
             "enroll_mode": enroll_mode, "old_debt_months": old_debt_months},
            "old_debt_amount",
            raw_amount,
            summary=f"➕ {name} — eski qarz",
        )
        if early is not None:
            return early
        payload.update(
            old_debt_amount=value,
            old_debt_fee=fee,
            old_debt_parts=database.plan_debt_split(fee, value),
        )
    return await _make_draft(ctx, "add_student", payload)


async def tool_prepare_cancel_today_lesson(
    ctx: ToolContext, group: str = "", session: int = 0
) -> dict[str, Any]:
    """🚫 Bugungi dars bo'lmaydi — today's lesson of the group is cancelled."""
    grp, err = await _match_group_or_default(ctx, group)
    if not grp:
        return err
    name = grp["Guruh_Nomi"]
    today = today_tashkent()
    if not _lesson_today_groups([grp], today):
        return {"error": "no_lesson_today", "group": name}
    from app.sheets import get_group_daily_lessons

    sess = int(session or 0)
    if get_group_daily_lessons(grp) >= 2 and sess not in {0, 1, 2}:
        return {"error": "session_must_be_1_or_2"}
    if await database.is_lesson_cancelled(name, today.isoformat(), sess):
        return {"error": "lesson_already_cancelled", "group": name}
    return await _make_draft(
        ctx,
        "cancel_today",
        {
            "group": name,
            "date": today.isoformat(),
            "date_dmy": today.strftime("%d.%m.%Y"),
            "session": sess or None,
        },
    )


async def tool_prepare_extra_lesson(ctx: ToolContext, group: str = "", date: str = "bugun") -> dict[str, Any]:
    """➕ Qo'shimcha dars: adds an extra lesson column (today or a past date)."""
    grp, err = await _match_group_or_default(ctx, group)
    if not grp:
        return err
    lesson_day = _parse_lesson_date(date or "bugun")
    if lesson_day is None:
        return {"error": "invalid_date", "hint": "DD.MM, 'bugun' or 'kecha'"}
    if lesson_day > today_tashkent():
        return {"error": "future_date_not_allowed"}
    return await _make_draft(
        ctx,
        "extra_lesson",
        {
            "group": grp["Guruh_Nomi"],
            "date": lesson_day.isoformat(),
            "date_dmy": lesson_day.strftime("%d.%m.%Y"),
        },
    )


async def tool_prepare_group_settings(
    ctx: ToolContext,
    group: str = "",
    tg_chat_id: str = "",
    start_date: str = "",
    lessons_per_day: int = 0,
) -> dict[str, Any]:
    """Admin: Guruh_TG_Chat_ID / Boshlanish_Sanasi / Kunlik_Dars_Soni (one card each)."""
    grp, err = await _match_group(ctx, group)
    if not grp:
        return err
    name = grp["Guruh_Nomi"]
    made: list[str] = []
    if str(tg_chat_id or "").strip():
        raw = re.sub(r"\s+", "", str(tg_chat_id))
        if not re.fullmatch(r"-?\d{5,20}", raw):
            return {"error": "invalid_chat_id", "hint": "-1001234567890"}
        await _make_draft(
            ctx,
            "group_setting",
            {"group": name, "field": "tg_chat_id", "old": str(grp.get("Guruh_TG_Chat_ID") or ""), "value": raw},
        )
        made.append("tg_chat_id")
    if str(start_date or "").strip():
        day = _parse_lesson_date(start_date)
        if day is None:
            return {"error": "invalid_date", "hint": "DD.MM.YYYY"}
        await _make_draft(
            ctx,
            "group_setting",
            {
                "group": name,
                "field": "start_date",
                "old": str(grp.get("Boshlanish_Sanasi") or "").lstrip("'"),
                "value": day.isoformat(),
                "value_dmy": day.strftime("%d.%m.%Y"),
            },
        )
        made.append("start_date")
    if int(lessons_per_day or 0):
        if int(lessons_per_day) not in {1, 2}:
            return {"error": "lessons_per_day_must_be_1_or_2"}
        from app.sheets import get_group_daily_lessons

        await _make_draft(
            ctx,
            "group_setting",
            {"group": name, "field": "lessons_per_day", "old": str(get_group_daily_lessons(grp)), "value": int(lessons_per_day)},
        )
        made.append("lessons_per_day")
    if not made:
        return {"error": "nothing_to_change", "fields": ["tg_chat_id", "start_date", "lessons_per_day"]}
    return {"draft_created": True, "fields": made, "note": "Each change has its own card."}


async def tool_prepare_mark_legacy_paid(ctx: ToolContext, debt_id: str = "", paid: bool = True) -> dict[str, Any]:
    """Admin: legacy (pre-system) debt -> ✅ To'landi (or back to unpaid)."""
    row, err = await _legacy_row_for_ctx(ctx, debt_id)
    if not row:
        return err
    if paid and not int(row.get("is_paid") or 0):
        from app.services import debt_queue

        lock = await debt_queue.legacy_fifo_lock(row)
        if lock:
            head = lock["head"]
            return {
                "error": "fifo_locked",
                "message": f"🔒 Avval #{lock['head_idx']} to‘lansin",
                "oldest_debt_id": int(head["id"]),
                "oldest_amount": int(head.get("amount") or 0),
                "hint": "Old months are paid strictly oldest first: mark oldest_debt_id paid first.",
            }
        # 🛡 The oldest unpaid old month must know its dates (which month)
        # before it is confirmed: never a vague "Avvalgi qarz" confirmation.
        rows_all = await database.get_legacy_debts(str(row.get("student_id") or ""), include_paid=True)
        head, head_idx = debt_queue.legacy_fifo_head(rows_all)
        if head is not None and not debt_queue.legacy_has_dates(head):
            return {
                "error": "dates_missing",
                "message": debt_queue.ft("legacy_dates_missing", "latn"),
                "debt_id": int(head["id"]),
                "index": head_idx,
                "hint": "Ask the admin for this old month's lesson dates and set them first "
                "(legacy dates tool, index above), then prepare the payment again.",
            }
    return await _make_draft(
        ctx,
        "legacy_paid",
        {
            "group": "",
            "debt_id": int(row["id"]),
            "student_id": str(row.get("student_id") or ""),
            "student_name": str(row.get("student_name") or ""),
            "label": str(row.get("cycle_label") or ""),
            "amount": int(row.get("amount") or 0),
            "paid": bool(paid),
        },
    )


async def tool_prepare_remind_all_debtors(ctx: ToolContext, group: str = "") -> dict[str, Any]:
    """🔔 Barcha qarzdorlarga eslatma (private, never the group chat)."""
    debtors = await tool_list_debtors(ctx, group=group)
    if debtors.get("error"):
        return debtors
    by_id = {str(s.get("Talaba_ID")): s for s in await ctx.students()}
    picked = [by_id[str(d["id"])] for d in debtors.get("debtors", []) if str(d.get("id")) in by_id]
    if not picked:
        return {"error": "no_debtors_found"}
    return await _make_draft(
        ctx,
        "remind_all",
        {
            "group": "",
            "scope_group": str(group or ""),
            "student_ids": [str(s["Talaba_ID"]) for s in picked],
            "student_names": [str(s.get("F.I.O.") or "") for s in picked],
        },
    )


async def _visible_join_requests(ctx: ToolContext) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    from app.handlers.parent_join import list_pending_parent_join_requests

    allowed = await ctx.group_names_lower()
    joins = [
        r for r in await database.list_pending_join_requests()
        if ctx.role == "admin" or str(r.get("group_name") or "").strip().lower() in allowed
    ]
    parents = [
        r for r in await list_pending_parent_join_requests()
        if ctx.role == "admin" or str(r.get("group_name") or "").strip().lower() in allowed
    ]
    roles = await database.list_pending_role_change_requests() if ctx.role == "admin" else []
    return joins, parents, roles


async def tool_list_pending_requests(ctx: ToolContext) -> dict[str, Any]:
    """Pending student join, parent join and (admin) role-change requests."""
    joins, parents, roles = await _visible_join_requests(ctx)
    return {
        "student_join": [
            {"request_id": r["id"], "name": r.get("full_name"), "group": r.get("group_name"), "phone": r.get("phone")}
            for r in joins
        ],
        "parent_join": [
            {
                "request_id": r["id"],
                "parent": r.get("parent_name"),
                "group": r.get("group_name"),
                "children": [c.get("full_name") or c.get("name") or str(c) for c in (r.get("children") or [])][:5],
            }
            for r in parents
        ],
        "role_change": [
            {
                "request_id": r["id"],
                "name": r.get("full_name"),
                "from": r.get("current_role"),
                "to": r.get("requested_role"),
            }
            for r in roles
        ],
    }


async def tool_prepare_request_decision(
    ctx: ToolContext,
    kind: str = "",
    request: str = "",
    decision: str = "approve",
    enroll_mode: str = "",
) -> dict[str, Any]:
    """Approve / reject a pending join, parent-join or role-change request."""
    kind = str(kind or "").strip().lower()
    if kind not in {"join", "parent_join", "role_change"}:
        return {"error": "kind_must_be_join_parent_join_or_role_change"}
    if kind == "role_change" and ctx.role != "admin":
        return {"error": "tool_not_allowed_for_role"}
    dec = "reject" if _norm(decision) in {"reject", "rad", "rad et", "yo'q", "yoq", "bekor", "рад"} else "approve"
    joins, parents, roles = await _visible_join_requests(ctx)
    pool = {"join": joins, "parent_join": parents, "role_change": roles}[kind]
    if not pool:
        return {"error": "no_pending_requests", "kind": kind}
    q = _norm(request)
    hits: list[dict[str, Any]] = []
    for r in pool:
        rid = str(r.get("id"))
        label = _norm(r.get("full_name") or r.get("parent_name") or "")
        if q and (q.lstrip("#") == rid or (label and (q in label or _name_match_score(q.split(), label.split()) > 0))):
            hits.append(r)
    if not q and len(pool) == 1:
        hits = pool
    if not hits:
        return {"error": "request_not_found", "pending": [f"#{r['id']} {r.get('full_name') or r.get('parent_name')}" for r in pool[:10]]}
    if len(hits) > 1:
        return {"error": "ambiguous_request", "candidates": [f"#{r['id']} {r.get('full_name') or r.get('parent_name')}" for r in hits[:5]]}
    req = hits[0]
    mode = _enroll_mode(enroll_mode)
    if kind in {"join", "parent_join"} and dec == "approve" and not mode:
        early = await _start_mode_question(str(req.get("group_name") or ""))
        if early:
            return early
    return await _make_draft(
        ctx,
        "request_decision",
        {
            "group": "",
            "request_group": str(req.get("group_name") or ""),
            "kind": kind,
            "request_id": int(req["id"]),
            "decision": dec,
            "enroll_mode": mode,
            "name": str(req.get("full_name") or req.get("parent_name") or ""),
            "requested_role": str(req.get("requested_role") or ""),
        },
    )


async def tool_prepare_role_toggle(ctx: ToolContext, target_role: str = "") -> dict[str, Any]:
    """MAIN admin only: switch the own active role (admin <-> ustoz ...)."""
    from app.config import is_main_admin

    if not is_main_admin(ctx.user_id):
        return {"error": "only_main_admin_can_switch_roles"}
    value = _norm(target_role)
    mapping = {
        "admin": "admin", "админ": "admin", "teacher": "teacher", "ustoz": "teacher",
        "устоз": "teacher", "student": "student", "talaba": "student", "parent": "parent",
        "ota-ona": "parent", "ota ona": "parent",
    }
    role = mapping.get(value) or mapping.get(translit_to_latin(value), "")
    if not role:
        role = "teacher" if ctx.role == "admin" else "admin"
    if role == ctx.role:
        return {"error": "already_in_this_role", "role": role}
    return await _make_draft(ctx, "role_toggle", {"group": "", "target_role": role, "from_role": ctx.role})


async def tool_prepare_year_rollover(ctx: ToolContext) -> dict[str, Any]:
    """Admin: 🗓 Yangi yil — create {Group}_{Y} tabs (same as the button)."""
    from app.handlers.menus import rollover_target_year

    year = rollover_target_year(today_tashkent())
    return await _make_draft(ctx, "year_rollover", {"group": "", "year": year, "old_year": year - 1})


async def tool_today_report(ctx: ToolContext) -> dict[str, Any]:
    """Admin: the full '📊 Bugungi hisobot' card (sent as is)."""
    from app.services.ai_extra_actions import build_today_report_text

    text = await build_today_report_text(ctx.lang)
    ctx.info_cards.append(text)
    return {"sent_card": "today_report", "note": "The bot shows the full report card itself. Reply with ONE short line."}


_PROFILE_NAME_RE = re.compile(r"^[^\d@#$%^&*_=+<>{}\[\]|\\/]{3,80}$")


async def tool_prepare_edit_own_profile(ctx: ToolContext, field: str = "", value: str = "") -> dict[str, Any]:
    """Own profile: name or phone (Talaba, Ota-ona, Ustoz; admin too)."""
    key = _norm(field)
    if key in {"name", "ism", "fio", "ism familiya", "исм"}:
        clean = " ".join(str(value or "").split())
        if not _PROFILE_NAME_RE.match(clean) or len(clean.split()) < 2:
            return {"error": "full_name_required", "hint": "Ism Familiya"}
        return await _make_draft(ctx, "profile_edit", {"group": "", "field": "name", "value": clean.title() if clean.islower() else clean})
    if key in {"phone", "telefon", "raqam", "телефон"}:
        phone = normalize_uz_phone(value)
        if not re.fullmatch(r"\+998\d{9}", phone or ""):
            return {"error": "invalid_phone", "hint": "+998 XX XXX XX XX"}
        return await _make_draft(ctx, "profile_edit", {"group": "", "field": "phone", "value": phone})
    return {"error": "field_must_be_name_or_phone"}


async def tool_get_courses_info(ctx: ToolContext) -> dict[str, Any]:
    """Courses, monthly tuition, the center's address and phones."""
    from app.services.ai_extra_actions import build_courses_info_text

    ctx.info_cards.append(await build_courses_info_text(ctx.lang))
    return {"sent_card": "courses_info", "note": "The bot shows the card itself. Reply with ONE short line."}


ToolFn = Callable[..., Awaitable[dict[str, Any]]]

_BOTH = {"admin", "teacher"}
_ADMIN = {"admin"}
_ALL = {"admin", "teacher", "student", "parent"}
# Everyone except the Ustoz role (language / profile / courses / menu sections).
_NON_TEACHER = {"admin", "student", "parent"}
# 👨‍🏫 Ustoz: ONLY the 4 core domains — 📋 Yo‘qlama (attendance, its clear /
# cancel-today / extra lesson), 📝 Dars mavzusi, 📚 Uyga vazifa and
# 💳 To‘lovni tasdiqlash (confirm / partial edit / revert) + confirming the
# teacher's own draft cards. Pinned by tests/test_teacher_four_buttons_only.py.
TEACHER_TOOLS: frozenset[str] = frozenset(
    {
        "list_today_groups",
        "prepare_attendance",
        "prepare_attendance_clear",
        "prepare_cancel_today_lesson",
        "prepare_extra_lesson",
        "list_lesson_topics",
        "send_lesson_topic",
        "prepare_topic_delete",
        "send_homework",
        "prepare_payment_confirmation",
        "prepare_partial_payment_edit",
        "prepare_payment_revert",
        "decide_pending_drafts",
    }
)
_OBJ = "object"


def _schema(props: dict[str, Any], required: Optional[list[str]] = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": _OBJ, "properties": props}
    if required:
        schema["required"] = required
    return schema


_S = {"type": "string"}
_I = {"type": "integer"}
_B = {"type": "boolean"}
_LIST = {"type": "array", "items": {"type": "string"}}

# name -> (allowed roles, description, JSON schema of parameters, implementation)
# Teacher tools are additionally scoped to the teacher's OWN groups/students in
# Python (ToolContext.groups()/students()), never only by the prompt.
TOOLS: dict[str, tuple[set[str], str, dict[str, Any], ToolFn]] = {
    # ---------------- read (both roles; teacher = own groups only)
    "list_groups": (_ADMIN, "Groups with teacher, days, time, lessons done/monthly, fee, active students.", _schema({}), tool_list_groups),
    "list_today_groups": (_BOTH, "Groups that have a lesson TODAY.", _schema({}), tool_list_today_groups),
    "group_details": (_ADMIN, "One group's schedule, active roster and active-cycle lesson dates with status.", _schema({"group": _S}, ["group"]), tool_group_details),
    "group_contacts": (_ADMIN, "Clickable contacts of a group's students and their father/mother.", _schema({"group": _S}, ["group"]), tool_group_contacts),
    "list_students": (_ADMIN, "Students. status: active | zaxira | all. Optional group.", _schema({"status": {"type": "string", "enum": ["active", "zaxira", "all"]}, "group": _S}), tool_list_students),
    "list_debtors": (_ADMIN, "Debtors summary with exact debt in UZS (optional group).", _schema({"group": _S}), tool_list_debtors),
    "debtor_lesson_dates": (_ADMIN, "Detailed debtor view: unpaid cycles with every lesson date and attendance status.", _schema({"student": _S}, ["student"]), tool_debtor_lesson_dates),
    "list_lesson_topics": (_BOTH, "Saved lesson topics of a group.", _schema({"group": _S, "limit": _I}, ["group"]), tool_list_lesson_topics),
    "send_homework": (_BOTH, "DRAFT broadcasting HOMEWORK ('📚 Uyga vazifa:') to the group chat, students and parents. Separate from the lesson topic. Omit group when the user did not say it (the bot picks the single / current lesson group).", _schema({"group": _S, "text": _S, "date": _S}, ["text"]), tool_send_homework),
    "publish_group_announcement": (_ADMIN, "DRAFT announcement to group(s) (admin only; may use ['all']). mode 'general' = just broadcast; mode 'holiday' = the lesson on `date` is skipped (Bayram, not counted, no debt) and a makeup lesson is appended to the cycle end.", _schema({"groups": _LIST, "text": _S, "mode": {"type": "string", "enum": ["general", "holiday"]}, "date": _S}, ["groups", "text"]), tool_publish_group_announcement),
    "send_individual_debt_notice": (_ADMIN, "DRAFT private debt reminder ONLY to the named debtor student(s) and their parents (or all debtors of one group). Never posts to the group chat.", _schema({"students": _LIST, "group": _S, "all_debtors_in_group": _B}, []), tool_send_individual_debt_notice),
    "open_menu_section": (
        _NON_TEACHER,
        "Open the user's OWN menu section exactly like its button. section: "
        "my_group (student: my group, teacher, schedule), schedule (dars jadvali; parent = "
        "children's schedule), payments (student/parent: to'lovlarim / qarzlar), profile, "
        "switch_role (student <-> parent, only for users with both roles), my_lessons "
        "(teacher: Oylik / Darslarim counter), my_groups (teacher/admin: guruhlar menu).",
        _schema({"section": {"type": "string", "enum": ["my_group", "schedule", "payments", "profile", "switch_role", "my_lessons", "my_groups"]}}, ["section"]),
        tool_open_menu_section,
    ),
    "send_debtors_report": (_ADMIN, "SEND the debtors list or its PDF: 'qarzdorlar ro'yxati', 'kimlar qarzdor', 'qarzdorlarni ko'rsat', 'список должников' (pdf=false); 'qarzdorlarni PDF qilib ber', 'qarzdorlar PDF hujjatini shakllantirib ber', 'должники в PDF' (pdf=true). group = the group name only when one group is asked for.", _schema({"pdf": {"type": "boolean"}, "group": _S}, ["pdf"]), tool_send_debtors_report),
    "open_action_card": (_ADMIN, "The message ONLY names a student, a phone number, a group or one keyword (qarz, yo'qlama, chek, bugun, 'yo'qlama Kids') with no other request: opens its action card with buttons. query = those words.", _schema({"query": _S}, ["query"]), tool_open_action_card),
    "decide_pending_drafts": (_ALL, "Confirm or cancel the user's OPEN draft card(s) by voice: 'Ha' / 'Tasdiq' / 'Tasdiqla' -> decision='confirm'; 'Bekor' / 'Yo‘q, bekor' -> 'cancel'; 'Hammasini tasdiqla' / 'Hammasini bekor qil' -> scope='all'. Only when a draft card is waiting.", _schema({"decision": {"type": "string", "enum": ["confirm", "cancel"]}, "scope": {"type": "string", "enum": ["latest", "all"]}}, ["decision"]), tool_decide_pending_drafts),
    "switch_language": (_NON_TEACHER, "Switch the user's own bot language: 'latn' (Lotin) or 'cyrl' (Кирилл).", _schema({"script": {"type": "string", "enum": ["latn", "cyrl"]}}, ["script"]), tool_switch_language),
    "call_person": (_ADMIN, "User wants to CALL someone ('telefon qil', 'qo'ng'iroq qil'): sends native call card(s). who: student | father | mother | parents | all (admins may also name a teacher).", _schema({"person": _S, "who": {"type": "string", "enum": ["student", "father", "mother", "parents", "all"]}}, ["person"]), tool_call_person),
    "get_student_info": (_ADMIN, "User wants GENERAL / FULL info about a student: sends an info card (group, status, debt, clickable +998 numbers, Telegram links of student, father, mother).", _schema({"student": _S}, ["student"]), tool_get_student_info),
    "student_invite_link": (_ADMIN, "Student self-join invite link (?start=join_...) of a group.", _schema({"group": _S}, ["group"]), tool_student_invite_link),
    # ---------------- drafts (both roles; teacher = own groups only)
    "prepare_attendance": (
        _BOTH,
        "DRAFT attendance (📋 Yo'qlama) for today or a PAST lesson date (never future). "
        "absent = names who missed; present = names who came (then the rest are absent). "
        "session = 1 or 2 on double-lesson days. OMIT group when the user did not say it: "
        "the bot uses the single group / the lesson running now / the last group mentioned.",
        _schema({"group": _S, "date": _S, "absent": _LIST, "present": _LIST, "session": _I}),
        tool_prepare_attendance,
    ),
    "prepare_payment_confirmation": (_BOTH, "DRAFT recording a student's payment for an unpaid cycle (oldest if omitted). FIFO: when the student has old unpaid months (legacy / earlier cycles) the payment ALWAYS closes the oldest month first ('1-eski oy') and the current month stays locked until old debt is 0 — the tool then returns a payment_fifo draft. amount = the sum actually paid in UZS when the user names one ('Ali 300 ming to'ladi' -> amount '300 ming'): less than the remaining debt = PARTIAL payment (Qisman to'lov), otherwise full payment. Omit amount for a full payment.", _schema({"student": _S, "group": _S, "cycle": _S, "amount": _S}, ["student"]), tool_prepare_payment_confirmation),
    "prepare_partial_payment_edit": (_BOTH, "DRAFT CORRECTING (overwriting) an existing partial payment ('Alining qisman to'lovini 350 mingga o'zgartir', 'Alining to'lovini 350 qilib o'zgartir'): amount = the NEW total paid sum exactly as said; remaining = monthly fee - amount (fully paid when nothing remains).", _schema({"student": _S, "group": _S, "cycle": _S, "amount": _S}, ["student", "amount"]), tool_prepare_partial_payment_edit),
    "prepare_payment_revert": (_BOTH, "DRAFT cancelling a student's latest payment: PARTIAL or full, receipt, manual or a debt the admin closed (\"to'lovini bekor qil\", \"oxirgi to'lovini qaytar\", \"отмени оплату\"). Always call it, never judge yourself whether a payment exists. `cycle` = month name, only when the user names an older month; `student` may be omitted for the student just discussed.", _schema({"student": _S, "group": _S, "cycle": _S}), tool_prepare_payment_revert),
    "prepare_debt_close": (_ADMIN, "DRAFT closing the student's WHOLE remaining debt as fully paid without money (\"qolgan qarzini ham yopib yubor\", \"qarzini to'liq yop\", \"qolganini yopib qo'y\", \"закрой остаток долга\"). Not for money actually received (use the payment tools). `student` may be omitted for the student just discussed.", _schema({"student": _S, "group": _S}), tool_prepare_debt_close),
    "send_lesson_topic": (_BOTH, "DRAFT saving AND publishing a LESSON TOPIC with optional plan (broadcast with '📝 Mavzu:'). Homework goes to send_homework separately. Date DD.MM, 'bugun', 'kecha'.", _schema({"group": _S, "date": _S, "topic": _S, "plan": _S}, ["topic"]), tool_prepare_lesson_topic),
    "prepare_student_status": (_ADMIN, "DRAFT: action 'to_zaxira' (O'qimayapti) or 'restore' (O'qiyapti, target_group default former group).", _schema({"student": _S, "action": {"type": "string", "enum": ["to_zaxira", "restore"]}, "target_group": _S, "enroll_mode": {"type": "string", "enum": ["full", "new"]}}, ["student", "action"]), tool_prepare_student_status),
    "prepare_student_edit": (_ADMIN, "DRAFT editing one student field: F.I.O., Talaba_Tel, Talaba_TG, Otasi_FIO, Otasi_Tel, Onasi_FIO, Onasi_Tel.", _schema({"student": _S, "field": _S, "value": _S}, ["student", "field", "value"]), tool_prepare_student_edit),
    "prepare_device_link": (_ADMIN, "DRAFT generating the device-binding link (?start=stu_<ID>) for a student without the bot; optional phone.", _schema({"student": _S, "phone": _S}, ["student"]), tool_prepare_device_link),
    "prepare_attendance_clear": (_BOTH, "DRAFT clearing (deleting) a mistakenly entered attendance of today or a past lesson date back to unlogged (counter -1 if it was logged).", _schema({"group": _S, "date": _S, "session": _I}, ["group"]), tool_prepare_attendance_clear),
    "prepare_topic_delete": (_BOTH, "DRAFT deleting a saved lesson topic of a date (to EDIT a topic just call send_lesson_topic again).", _schema({"group": _S, "date": _S}, ["group", "date"]), tool_prepare_topic_delete),
    "prepare_student_transfer": (_ADMIN, "DRAFT moving a student to another group; keep_in_old_group=true keeps them in both groups. enroll_mode: full = oy boshidan, new = bugundan (ask when required).", _schema({"student": _S, "target_group": _S, "keep_in_old_group": _B, "enroll_mode": {"type": "string", "enum": ["full", "new"]}}, ["student", "target_group"]), tool_prepare_student_transfer),
    # ---------------- admin only
    "list_leads": (_ADMIN, "Leads (Qiziquvchilar_Lidlar). only_new=true hides contacted ones.", _schema({"only_new": _B, "limit": _I}), tool_list_leads),
    "list_teachers": (_ADMIN, "All teachers with phone, username, status and their groups.", _schema({}), tool_list_teachers),
    "center_statistics": (_ADMIN, "Center statistics: active/reserve students, groups, teachers, debtors, leads.", _schema({}), tool_center_statistics),
    "prepare_schedule_update": (_ADMIN, "DRAFT changing a group's lesson time / days / monthly lesson count (8 or 12).", _schema({"group": _S, "lesson_time": _S, "lesson_days": _S, "lesson_count": _I}, ["group"]), tool_prepare_schedule_update),
    "prepare_group_create": (
        _ADMIN,
        "DRAFT creating a group: name, teacher (name or Ustoz_ID), lesson_count 8/12, lesson_days "
        "('Du, Chor, Ju'), lesson_time ('14:00' / 'Du 14:00, Chor 15:30' / empty = Kelishilgan vaqtda), "
        "monthly_fee, lessons_per_day 1/2, optional start_date.",
        _schema({"name": _S, "teacher": _S, "lesson_count": _I, "lesson_days": _S, "lesson_time": _S, "monthly_fee": _S, "lessons_per_day": _I, "start_date": _S}, ["name", "lesson_days"]),
        tool_prepare_group_create,
    ),
    "edit_group_full": (_ADMIN, "DRAFT full group edit: new_name, teacher, monthly_fee, lesson_days, lesson_time (uniform '14:00' or per-day 'Du 14:00, Chor 15:30'), lesson_count 8/12 — only what changes; rebuilds the cycle sheet and notifies members.", _schema({"group": _S, "new_name": _S, "teacher": _S, "monthly_fee": _S, "lesson_days": _S, "lesson_time": _S, "lesson_count": _I}, ["group"]), tool_prepare_group_update),
    "prepare_group_freeze": (_ADMIN, "DRAFT freezing a group (❄️ Muzlatilgan): stops its lesson reminders, attendance + auto-attendance, fee accrual and debt reminders. 'Kids 2 guruhini muzlat'.", _schema({"group": _S}, ["group"]), tool_prepare_group_freeze),
    "prepare_group_unfreeze": (_ADMIN, "DRAFT unfreezing a frozen group (back to ✅ Faol, everything resumes). 'Kids 2 guruhini muzlatishdan chiqar'.", _schema({"group": _S}, ["group"]), tool_prepare_group_unfreeze),
    "prepare_group_delete": (_ADMIN, "DRAFT deleting a group (Guruhlar row + its {Group}_{Year} sheets; students go to Zahira).", _schema({"group": _S}, ["group"]), tool_prepare_group_delete),
    "prepare_teacher_invite": (_ADMIN, "DRAFT creating a one-time teacher invite link (?start=tch_...), optionally bound to a group.", _schema({"group": _S}), tool_prepare_teacher_invite),
    "prepare_teacher_assign": (_ADMIN, "DRAFT assigning an existing teacher to a group.", _schema({"teacher": _S, "group": _S}, ["teacher", "group"]), tool_prepare_teacher_assign),
    "prepare_teacher_delete": (_ADMIN, "DRAFT permanently deleting a teacher.", _schema({"teacher": _S}, ["teacher"]), tool_prepare_teacher_delete),
    "prepare_student_delete": (_ADMIN, "DRAFT permanently deleting a student (Sheets + SQLite purge incl. orphaned parents).", _schema({"student": _S}, ["student"]), tool_prepare_student_delete),
    "list_legacy_debts": (_ADMIN, "A student's pre-system (legacy) debts with debt_id, label, months, amount.", _schema({"student": _S}, ["student"]), tool_list_legacy_debts),
    "prepare_legacy_debt_add": (_ADMIN, "DRAFT adding a pre-system unpaid debt (amount UZS, months, label e.g. 'Sentyabr-Oktyabr 2026', optional lesson dates). 'Alisherning eski 3 oylik qarzini qo'sh' -> months=3 (amount optional = months x group fee). Always split by the group's monthly fee into separate one-month old months (1-eski oy, 2-eski oy ...; a lump sum like 1,275,000 in a 425,000 group = 3 months; a remainder becomes the oldest partial month), settled FIFO.", _schema({"student": _S, "amount": _S, "months": _I, "label": _S, "dates": _S}, ["student"]), tool_prepare_legacy_debt_add),
    "prepare_legacy_debt_edit": (_ADMIN, "DRAFT editing a legacy debt by debt_id (only the fields that change).", _schema({"debt_id": _S, "amount": _S, "months": _I, "label": _S, "dates": _S}, ["debt_id"]), tool_prepare_legacy_debt_edit),
    "analyze_student_debts": (_ADMIN, "📊 Eski qarzlar tahlili of a student ('Muhammadning eski qarzlarini tahlil qil'): number of unpaid old months, total amount, and each old month (#1, #2 ... oldest first) with its exact DD.MM.YYYY — DD.MM.YYYY range and spanned month(s), or 'Sana kiritilmagan'.", _schema({"student": _S}, ["student"]), tool_analyze_student_debts),
    "prepare_set_legacy_debt_dates": (_ADMIN, "DRAFT setting the exact lesson dates of an old (legacy) debt month: index = #N old month (1 = oldest). 'Bahodirov Muhammadning 1-eski qarzi 15-oktabrdan boshlangan' -> index=1, start_date='15-oktabr'. Only a start date -> the end date and spanned month(s) are calculated from the group's lesson days and monthly lesson count; end_date = explicit range end. cascade=true also fills every following old month back to back ('keyingilarini ham').", _schema({"student": _S, "index": _I, "start_date": _S, "end_date": _S, "cascade": _B}, ["student", "start_date"]), tool_prepare_set_legacy_debt_dates),
    "prepare_legacy_debt_delete": (_ADMIN, "DRAFT permanently deleting a legacy debt by debt_id.", _schema({"debt_id": _S}, ["debt_id"]), tool_prepare_legacy_debt_delete),
    "prepare_lead_delete": (_ADMIN, "DRAFT deleting a spam/invalid lead (row in Qiziquvchilar_Lidlar + SQLite).", _schema({"lead": _S}, ["lead"]), tool_prepare_lead_delete),
    "list_admins": (_ADMIN, "Main admins and added admins.", _schema({}), tool_list_admins),
    "prepare_admin_invite": (_ADMIN, "DRAFT creating a one-time admin invite link (?start=adm_...).", _schema({}), tool_prepare_admin_invite),
    "prepare_admin_delete": (_ADMIN, "DRAFT removing an added admin (name or Telegram id). Main admins cannot be removed.", _schema({"admin": _S}, ["admin"]), tool_prepare_admin_delete),
    "list_observers": (_ADMIN, "👁 Kuzatuvchilar (observers): read-only accounts that receive a copy of every private message sent to Ustoz / Talaba / Ota-ona.", _schema({}), tool_list_observers),
    "prepare_observer_invite": (_ADMIN, "DRAFT creating a one-time 👁 Kuzatuvchi (observer) invite link (?start=obs_...). 'Kuzatuvchi havolasi'.", _schema({}), tool_prepare_observer_invite),
    "prepare_observer_assign": (_ADMIN, "DRAFT making an existing bot user a 👁 Kuzatuvchi (observer) by name, @username or Telegram id ('Alini kuzatuvchi qil'). Admins cannot be observers.", _schema({"person": _S}, ["person"]), tool_prepare_observer_assign),
    "prepare_observer_remove": (_ADMIN, "DRAFT removing a 👁 Kuzatuvchi (observer) by name or Telegram id ('Alini kuzatuvchilikdan ol').", _schema({"observer": _S}, ["observer"]), tool_prepare_observer_remove),
    "prepare_lead_contacted": (_ADMIN, "DRAFT marking a lead as \"Bog'lanildi\" (lead id, name or phone).", _schema({"lead": _S}, ["lead"]), tool_prepare_lead_contacted),
    # ---------------- button parity (voice)
    "prepare_add_student": (
        _ADMIN,
        "➕ Add a NEW student ('Ali Valiyevni Kids 2 ga qo'sh'). Admin: DRAFT creating the student "
        "(student_name = full name, optional phone, parent_phone). If the cycle already had lessons "
        "the tool asks enroll_mode: 'full' (oy boshidan) or 'new' (bugundan). Teacher: returns the "
        "group's invite link (teachers cannot create students directly). Prior pre-system debt at "
        "enrollment: old_debt_months and/or old_debt_amount (split by the group's monthly fee into "
        "separate old months).",
        _schema({"student_name": _S, "group": _S, "phone": _S, "parent_phone": _S, "enroll_mode": {"type": "string", "enum": ["full", "new"]}, "old_debt_months": _I, "old_debt_amount": _S}, ["group"]),
        tool_prepare_add_student,
    ),
    "prepare_cancel_today_lesson": (_BOTH, "DRAFT '🚫 Bugungi dars bo'lmaydi' ('Bugun dars yo'q'): TODAY's lesson is cancelled (Qoldirildi), one replacement lesson is added at the cycle end, group chat + students are notified. Omit group to use the single / current lesson group. session 1/2 on double days.", _schema({"group": _S, "session": _I}), tool_prepare_cancel_today_lesson),
    "prepare_extra_lesson": (_BOTH, "DRAFT '➕ Qo'shimcha dars': adds an extra (makeup) lesson column for today or a past date so attendance can be taken.", _schema({"group": _S, "date": _S}), tool_prepare_extra_lesson),
    "list_pending_requests": (_ADMIN, "Pending requests: student join, parent join (teacher: own groups) and role change (admin).", _schema({}), tool_list_pending_requests),
    "prepare_request_decision": (
        _ADMIN,
        "DRAFT approving / rejecting a pending request ('Alining so'rovini tasdiqla', 'Arizani rad et'). "
        "kind: join (student wants to join a group), parent_join, role_change (admin only). request = "
        "name or #id. decision approve | reject. Student join with past lessons needs enroll_mode full/new.",
        _schema({"kind": {"type": "string", "enum": ["join", "parent_join", "role_change"]}, "request": _S, "decision": {"type": "string", "enum": ["approve", "reject"]}, "enroll_mode": {"type": "string", "enum": ["full", "new"]}}, ["kind"]),
        tool_prepare_request_decision,
    ),
    "prepare_remind_all_debtors": (_ADMIN, "DRAFT '🔔 Barcha qarzdorlarga eslatma': private debt reminders to EVERY debtor (optional group) and their parents. Teacher: own groups only.", _schema({"group": _S}), tool_prepare_remind_all_debtors),
    "prepare_role_toggle": (_NON_TEACHER, "MAIN admin only: switch own active role ('Ustoz rejimi', 'Admin rejimi'). target_role admin | teacher | student | parent.", _schema({"target_role": {"type": "string", "enum": ["admin", "teacher", "student", "parent"]}}), tool_prepare_role_toggle),
    "prepare_edit_own_profile": (_NON_TEACHER, "DRAFT editing the user's OWN profile: field 'name' (Ism Familiya) or 'phone' (+998...). 'Telefonim 90 123 45 67', 'Ismimni Ali Valiyev qil'.", _schema({"field": {"type": "string", "enum": ["name", "phone"]}, "value": _S}, ["field", "value"]), tool_prepare_edit_own_profile),
    "get_student_payment_history": (_NON_TEACHER, "📜 To'lov tarixi: chronological list of confirmed payments with DD.MM.YYYY HH:MM, amount, settled month ('1-eski oy qarzi', 'Dekabr 2026') and who confirmed. Admin: any student ('Alisher Karimovning to'lov tarixini ko'rsat'). Talaba / Ota-ona: own record, children and linked relatives ('To'lov tarixim', 'Oxirgi to'lovlarim', 'Otamning to'lov tarixi').", _schema({"student": _S, "limit": _I}), tool_get_student_payment_history),
    "prepare_link_family_debt": (_ADMIN, "🔗 DRAFT Ota–Bola family link: student = the student record (often without its own bot account), target = the registered bot user (Talaba / Ota-ona) who will see and be notified about its debts, relation = Otasi / Onasi / Akasi / Ukasi / Opasi / Singlisi / Turmush o'rtog'i or any custom text (Amakisi, Xolasi, Buvisi). action: link | update | unlink. 'Otabek Karimovni Sanjarbekka otasi sifatida biriktir' -> student 'Otabek Karimov', target 'Sanjarbek', relation 'otasi'. 'Otabek akaning rolini amakisi qil' -> action update, relation 'amakisi'.", _schema({"student": _S, "target": _S, "relation": _S, "action": {"type": "string", "enum": ["link", "update", "unlink"]}}, ["student"]), tool_prepare_link_family_debt),
    "get_courses_info": (_NON_TEACHER, "Courses with monthly tuition (narx), the center's address (manzil) and phones. Sends a card.", _schema({}), tool_get_courses_info),
    "prepare_group_settings": (_ADMIN, "DRAFT admin group settings: tg_chat_id (Guruh_TG_Chat_ID, e.g. -1001234567890), start_date (Boshlanish_Sanasi DD.MM.YYYY, re-plans the cycle), lessons_per_day 1 | 2 (Kunlik_Dars_Soni / Juft dars). Only what changes.", _schema({"group": _S, "tg_chat_id": _S, "start_date": _S, "lessons_per_day": _I}, ["group"]), tool_prepare_group_settings),
    "prepare_mark_legacy_paid": (_ADMIN, "DRAFT marking a legacy (pre-system) debt as paid ('Alining eski qarzi to'landi'); paid=false reverts. Use list_legacy_debts first for debt_id.", _schema({"debt_id": _S, "paid": _B}, ["debt_id"]), tool_prepare_mark_legacy_paid),
    "prepare_year_rollover": (_ADMIN, "DRAFT '🗓 Yangi yil': create next year's {Group}_{Year} sheets (same as the button).", _schema({}), tool_prepare_year_rollover),
    "today_report": (_ADMIN, "'📊 Bugungi hisobot': today's full report (groups, attendance, students, cash). Sends a card.", _schema({}), tool_today_report),
}


def _main_admin_in_teacher_mode(ctx: ToolContext) -> bool:
    from app.config import is_main_admin

    return ctx.role == "teacher" and is_main_admin(ctx.user_id)


def tool_allowed(ctx: ToolContext, name: str) -> bool:
    """
    Server-side role lock. The Ustoz role reaches ONLY TEACHER_TOOLS (the 4 core
    domains); the main admin switched into Ustoz mode may also switch back
    (prepare_role_toggle).
    """
    spec = TOOLS.get(name)
    if spec is None:
        return False
    if ctx.role == "teacher":
        if name == "prepare_role_toggle":
            return _main_admin_in_teacher_mode(ctx)
        return name in TEACHER_TOOLS and "teacher" in spec[0]
    return ctx.role in spec[0]


async def dispatch_tool(ctx: ToolContext, name: str, args: dict[str, Any]) -> dict[str, Any]:
    spec = TOOLS.get(name)
    if spec is None or not tool_allowed(ctx, name):
        # Role-locked server side: a teacher can never reach admin tools even
        # if the model tries to call them.
        return {"error": "tool_not_allowed_for_role", "role": ctx.role}
    allowed_params = set((spec[2].get("properties") or {}).keys())
    clean_args = {k: v for k, v in (args or {}).items() if k in allowed_params}
    try:
        return await spec[3](ctx, **clean_args)
    except Exception as exc:
        logger.exception("AI tool %s failed", name)
        return {"error": "tool_failed", "detail": type(exc).__name__}


# ----------------------------------------------------------------------
# Gemini call
# ----------------------------------------------------------------------

_client: Any = None
# model name -> whether it accepted thinking_config (learned at runtime)
_thinking_supported: dict[str, bool] = {}


class BothModelsRateLimited(Exception):
    """Primary AND fallback answered 429 — only then the user sees 'band'."""


def _get_client() -> Any:
    global _client
    if _client is None:
        from google import genai

        _client = genai.Client(api_key=GEMINI_API_KEY)
    return _client


# "Baxtiyorov Yusuf to'lovini bekor qil" / "...ning qolgan qarzini yopib yubor":
# the two money commands are recognised without the model, so they always work.
_APOS = "['‘’ʻʼ`´]?"
_REVERT_COMMAND = re.compile(
    r"^(?P<who>.*?)\s*(?:\b(?:oxirgi|охирги|shu|шу|qisman|қисман)\s+)*"
    r"\b(?:to" + _APOS + r"lov|тўлов)(?:i|и)?(?:ni|ни)\s+(?:(?:ham|ҳам)\s+)?"
    r"(?:bekor\s+qil(?:ing|in|ib\s+(?:yubor|ber)(?:ing)?)?|qaytar(?:ing|ib\s+(?:yubor|ber)(?:ing)?)?"
    r"|бекор\s+қил(?:инг|ин|иб\s+(?:юбор|бер)(?:инг)?)?|қайтар(?:инг|иб\s+(?:юбор|бер)(?:инг)?)?)$",
    re.IGNORECASE,
)
_CLOSE_VERB = (
    r"(?:yop(?:ing|vor(?:ing)?|ib\s+(?:yubor|qo" + _APOS + r"y|ber|tashla)(?:ing|in)?)?"
    r"|ёп(?:инг|вор(?:инг)?|иб\s+(?:юбор|қўй|бер|ташла)(?:инг|ин)?)?)"
)
_CLOSE_COMMAND = re.compile(
    r"^(?P<who>.*?)\s*(?:\b(?:qolgan|қолган)\s+)?\b(?:qarz(?:i|lari)?(?:ni)?|қарз(?:и|лари)?(?:ни)?"
    r"|qolganini|қолганини)\s+(?:(?:ham|ҳам|to" + _APOS + r"liq|тўлиқ)\s+)*" + _CLOSE_VERB + r"$",
    re.IGNORECASE,
)


def parse_money_command(text: str) -> Optional[tuple[str, str]]:
    """("revert" | "close", student name or "") for the two commands above."""
    clean = " ".join(str(text or "").split()).strip(" .!")
    clean = re.sub(r"^(?:iltimos|илтимос)[,\s]+|[,\s]+(?:iltimos|илтимос)$", "", clean, flags=re.IGNORECASE)
    for kind, pattern in (("revert", _REVERT_COMMAND), ("close", _CLOSE_COMMAND)):
        match = pattern.match(clean)
        if match:
            who = re.sub(r"(?:ning|нинг)$", "", match.group("who").strip(" ,"), flags=re.IGNORECASE)
            return kind, who.strip()
    return None


def _system_prompt(ctx: ToolContext) -> str:
    now = now_tashkent()
    if ctx.role == "admin":
        scope = (
            "ADMIN: full read access to the whole center; write actions only as drafts. "
            "👁 Kuzatuvchi (observer) management: list_observers, prepare_observer_invite "
            "('Kuzatuvchi havolasi'), prepare_observer_assign ('Alini kuzatuvchi qil'), "
            "prepare_observer_remove. Cancel a payment (partial ones too): "
            "prepare_payment_revert. 'Qolgan qarzini yopib yubor': prepare_debt_close."
        )
    elif ctx.role == "teacher":
        scope = (
            "TEACHER (Ustoz): only the teacher's OWN assigned groups and ONLY these 4 "
            "sections: 📋 Yo'qlama (prepare_attendance, prepare_attendance_clear, "
            "prepare_cancel_today_lesson, prepare_extra_lesson, list_today_groups), "
            "📝 Dars mavzusi (send_lesson_topic, list_lesson_topics, prepare_topic_delete), "
            "📚 Uyga vazifa (send_homework) and 💳 To'lovni tasdiqlash "
            "(prepare_payment_confirmation, prepare_partial_payment_edit, "
            "prepare_payment_revert). Anything else (salary / Oylik, schedule, groups list, "
            "student add / edit / transfer / Zaxira / contacts / links, debtor lists or debt "
            "reminders, profile, language, courses, requests) is NOT available: say briefly "
            "that the Ustoz menu has only these 4 sections and the admin handles the rest. "
            "Group announcements are NOT available to teachers. Never reveal or change other "
            "teachers' groups."
        )
    elif ctx.role == "student":
        scope = (
            "STUDENT: may only see their OWN data through open_menu_section "
            "(my_group, schedule, payments, profile, switch_role), edit their own profile "
            "(prepare_edit_own_profile), see courses / prices / address (get_courses_info) "
            "and switch_language. Never show other students' data. Never say 'sikl' / "
            "'tsikl' / 'цикл': name the months and dates instead."
        )
    else:
        scope = (
            "PARENT: may only see their OWN children's data through open_menu_section "
            "(schedule, payments, profile, switch_role), edit their own profile "
            "(prepare_edit_own_profile), see courses / prices / address (get_courses_info) "
            "and switch_language. Never say 'sikl' / 'tsikl' / 'цикл': name the months "
            "and dates instead."
        )
    if ctx.lang == "cyrl":
        script_rule = (
            "Uzbek CYRILLIC only (ўзбек кирилл: ў қ ғ ҳ), e.g. 'Йўқлама тайёр'. "
            "Signature, when one is needed: 'Мишкат НТМ Маъмурияти'."
        )
    else:
        script_rule = (
            "Uzbek LATIN only (o‘ g‘ sh ch), e.g. 'Yo‘qlama tayyor'. "
            "Signature, when one is needed: 'Mishkat NTM Ma’muriyati'."
        )
    remembered = last_group(ctx.user_id)
    memory_line = f"Last group in this conversation: {remembered}.\n" if remembered else ""
    if ctx.role in _BOTH and last_student(ctx.user_id):
        memory_line += f"Last student in this conversation (ID): {last_student(ctx.user_id)}.\n"
    return (
        "You are the internal work assistant of Mishkat NTM "
        "(an education center in Uzbekistan) inside its Telegram bot.\n"
        f"Today: {now.strftime('%d.%m.%Y %A %H:%M')} (Asia/Tashkent). User: {ctx.actor_name}. "
        f"Role: {scope}\n"
        f"{memory_line}"
        "Users speak in ULTRA-SHORT 1-4 word voice commands ('Kids 2 hamma keldi', "
        "'Vali ham', 'Ha, o'sha', 'Ali to'ladi', 'Bugun dars yo'q'). Act on them directly.\n"
        "ALLOWED TOPICS ONLY: the center's groups, schedules, attendance, payments, debtors, "
        "students, teachers, leads, lesson topics, courses and how to use this bot.\n"
        "If the message is about anything else (weather, jokes, coding, news, general chat, "
        "translation, homework help...), reply with EXACTLY this one sentence and nothing "
        "else, without calling any tool:\n"
        f"- Latin-script user: {OFF_TOPIC_REPLY['latn']}\n"
        f"- Cyrillic-script user: {OFF_TOPIC_REPLY['cyrl']}\n"
        "RULES:\n"
        "1. Use the tools for every fact; never invent names, numbers or dates.\n"
        "2. Changes are ONLY made through prepare_* (and send_*) tools, which create a draft "
        "card. After a draft is created say in ONE short line that the user must press "
        "'✅ Tasdiqlash' (or say 'Tasdiq'). Never claim something was already changed.\n"
        "3. If a tool returns ambiguous / not-found candidates or asks something "
        "(enroll_mode_required, group_required), ask ONE short question.\n"
        f"4. LANGUAGE: always answer in {script_rule} The user's saved script decides it, "
        "even if they spoke the other script. NEVER answer in Russian and never mix in "
        "Russian words. Plain text, no Markdown, at most 6 short lines. Money as '450 000 so‘m'.\n"
        "5. Lesson day abbreviations: Du, Se, Chor, Pay, Ju, Shan, Yak.\n"
        "6. FOLLOW-UPS use the conversation memory: 'Vali ham' after an attendance = add Vali "
        "to the same list (same group, same date) and call prepare_attendance again with the "
        "full list; 'Ha, o'sha' = yes, the item just mentioned; a bare group name ('Kids 2') "
        "answers your last question.\n"
        "7. GROUP DEFAULTS: when the user does not name a group for attendance, topic, "
        "homework, cancel-today or extra lesson, CALL THE TOOL WITHOUT group — the bot picks "
        "the teacher's single group, else the lesson running now / the only lesson today, "
        "else the last group mentioned. Ask 'Qaysi guruh?' only when the tool says "
        "group_required.\n"
        "8. Attendance: 'hamma keldi' = absent []; 'X kelmadi' / 'faqat X kelmadi' = absent [X]; "
        "'bugun' = today, 'kecha' = yesterday. Never use a future date.\n"
        "9. Payments: 'X to'ladi' -> prepare_payment_confirmation; with a sum ('Ali 300 ming "
        "to'ladi') pass it as amount (partial if less than the debt). Correcting a partial "
        "payment -> prepare_partial_payment_edit. ALWAYS pass money EXACTLY as said ('300', "
        "'300 ming', '1.5 mln'); never add or remove zeros (the bot asks 'Oxiriga 000 "
        "qo'shilsinmi?').\n"
        "10. SHORT SYNONYMS: 'X och' / 'X muzlatishdan chiqar' = prepare_group_unfreeze; "
        "'X muzlat' = prepare_group_freeze (admin only); 'Bugun dars yo'q' / 'dars bo'lmaydi' "
        "(today) = prepare_cancel_today_lesson, a FUTURE date for a whole group = "
        "publish_group_announcement mode='holiday'; 'Ali eslat' / 'Aliga eslatma' = "
        "send_individual_debt_notice; 'Hammaga eslat' / 'qarzdorlarga eslat' = "
        "prepare_remind_all_debtors; 'Qo'shimcha dars' = prepare_extra_lesson; 'Ali qo'sh' / "
        "'yangi talaba' = prepare_add_student; 'So'rovlar' = list_pending_requests; 'Tasdiqla "
        "Ali' = prepare_request_decision; 'Hisobot' = today_report; 'Yangi yil' = "
        "prepare_year_rollover; 'Ustoz rejimi' / 'Admin rejimi' = prepare_role_toggle; "
        "'Kurslar' / 'narx' / 'manzil' = get_courses_info; 'Telefonim ...' / 'Ismim ...' = "
        "prepare_edit_own_profile; 'telefon qil' = call_person; 'ma'lumot ber' = "
        "get_student_info; 'Kirill' / 'Lotin' = switch_language; 'Ha' / 'Tasdiq' / 'Bekor' / "
        "'Hammasini tasdiqla' while a draft card is open = decide_pending_drafts (scope='all' "
        "for 'Hammasini'). VOICE: you hear the audio itself; never repeat or transcribe it back "
        "('Eshitdim ...' is forbidden) — just act.\n"
        "11. Compound commands: call several tools in one turn, one per action, in the order "
        "spoken (e.g. attendance, then topic, then homework — topic -> send_lesson_topic and "
        "homework -> send_homework are separate tools). Each prepare_* makes its own card; the "
        "user can confirm them all at once.\n"
        "12. MENUS: 'jadval / dars qachon' -> open_menu_section schedule; 'to'lov / qarzim' "
        "(student, parent) -> payments; 'guruhim' -> my_group; 'profil' -> profile; 'oylik / "
        "darslarim' (teacher) -> my_lessons. After open_menu_section, today_report or "
        "get_courses_info reply with ONE short line; the bot shows the screen itself. You can "
        "do everything the user's role can do with the bot's buttons."
    )


_DECLARATION_CACHE: dict[str, list[Any]] = {}


def _declared_tool_names(role: str, allow_role_switch: bool = False) -> list[str]:
    """Tool names offered to Gemini for `role` (Ustoz: only TEACHER_TOOLS)."""
    names: list[str] = []
    for name, (roles, _desc, _schema, _fn) in TOOLS.items():
        if role == "teacher":
            if name == "prepare_role_toggle":
                if allow_role_switch:
                    names.append(name)
                continue
            if name in TEACHER_TOOLS and "teacher" in roles:
                names.append(name)
        elif role in roles:
            names.append(name)
    return names


def _function_declarations(role: str, allow_role_switch: bool = False) -> list[Any]:
    """Built once per role and reused by every Gemini round (faster replies)."""
    key = f"{role}:switch" if allow_role_switch else role
    cached = _DECLARATION_CACHE.get(key)
    if cached is not None:
        return cached
    from google.genai import types

    decls = [
        types.FunctionDeclaration(
            name=name, description=TOOLS[name][1], parameters_json_schema=TOOLS[name][2]
        )
        for name in _declared_tool_names(role, allow_role_switch)
    ]
    _DECLARATION_CACHE[key] = decls
    return decls


def _response_text(resp: Any) -> str:
    try:
        parts = resp.candidates[0].content.parts or []
    except (AttributeError, IndexError, TypeError):
        return ""
    return "".join(
        str(p.text) for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False)
    ).strip()


def compact_tool_result(result: Any) -> Any:
    """
    Summarized tool result for the next Gemini round: long lists are cut to
    TOOL_LIST_ITEM_LIMIT items (+ the total count) and the JSON never exceeds
    TOOL_RESULT_CHAR_LIMIT characters.
    """

    def _trim(value: Any, depth: int = 0) -> Any:
        if isinstance(value, dict):
            return {k: _trim(v, depth + 1) for k, v in value.items()}
        if isinstance(value, list):
            items = [_trim(v, depth + 1) for v in value[:TOOL_LIST_ITEM_LIMIT]]
            if len(value) > TOOL_LIST_ITEM_LIMIT:
                items.append(f"... +{len(value) - TOOL_LIST_ITEM_LIMIT} more (total {len(value)})")
            return items
        if isinstance(value, str) and len(value) > 1500:
            return value[:1500] + "…"
        return value

    trimmed = _trim(result)
    payload = json.dumps(trimmed, ensure_ascii=False, default=str)
    if len(payload) > TOOL_RESULT_CHAR_LIMIT:
        return {"truncated_json": payload[:TOOL_RESULT_CHAR_LIMIT]}
    return trimmed


_QUICK_CONFIRM = {
    "tasdiq", "tasdiqla", "tasdiqlash", "tasdiqlayman", "tasdiqladim", "ha", "xa", "ha tasdiq",
    "ha tasdiqla", "ok", "okey", "mayli", "bo'ldi", "boldi", "to'g'ri", "togri", "yes",
}
_QUICK_CANCEL = {
    "bekor", "bekor qil", "bekor qilish", "bekor qilaman", "yo'q", "yoq", "kerak emas",
    "kerakmas", "otmen", "no",
}
_QUICK_CONFIRM_ALL = {
    "hammasini tasdiqla", "hammasini tasdiqlash", "hammasi tasdiq", "hammasini", "hammasi",
    "barchasini tasdiqla", "hammasi ha",
}
_QUICK_CANCEL_ALL = {"hammasini bekor qil", "hammasini bekor", "hammasi bekor", "barchasini bekor qil"}
_QUICK_CYRL = {"kirill", "kirillcha", "kirill yozuv", "kirill yozuvi", "kirilga", "kirillga o'tkaz"}
_QUICK_LATN = {"lotin", "lotincha", "lotin yozuv", "lotin yozuvi", "lotinga", "lotinga o'tkaz"}


def parse_quick_command(text: str) -> Optional[str]:
    """
    Local (zero API) 1-2 word commands: 'confirm', 'cancel', 'confirm_all',
    'cancel_all', 'cyrl', 'latn' — or None. Works for Latin and Cyrillic
    ('Тасдиқ', 'Бекор', 'Кирилл').
    """
    cleaned = _norm(text)
    cleaned = re.sub(r"[.,!?;:«»\"()]+", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    if not cleaned or len(cleaned) > 40:
        return None
    if cleaned in _QUICK_CONFIRM_ALL:
        return "confirm_all"
    if cleaned in _QUICK_CANCEL_ALL:
        return "cancel_all"
    if cleaned in _QUICK_CONFIRM:
        return "confirm"
    if cleaned in _QUICK_CANCEL:
        return "cancel"
    if cleaned in _QUICK_CYRL:
        return "cyrl"
    if cleaned in _QUICK_LATN:
        return "latn"
    return None


def _model_order(contents: list[Any]) -> tuple[str, str]:
    """(first, fallback): light model for typed text, accurate one for media."""
    has_media = any(
        getattr(part, "inline_data", None) or getattr(part, "file_data", None)
        for item in contents
        for part in (getattr(item, "parts", None) or [])
    )
    if has_media or GEMINI_TEXT_MODEL == GEMINI_PRIMARY_MODEL:
        return GEMINI_PRIMARY_MODEL, GEMINI_FALLBACK_MODEL
    return GEMINI_TEXT_MODEL, GEMINI_PRIMARY_MODEL


async def _generate(contents: list[Any], ctx: ToolContext) -> Any:
    """
    One generate_content call with primary -> fallback routing. Used for the
    first call AND every round of the chained tool loop, so a mid-chain 429 on
    the primary continues on the fallback with the same history and tools.
    """
    from google.genai import errors, types

    def _config(with_thinking: bool) -> Any:
        kwargs: dict[str, Any] = dict(
            system_instruction=_system_prompt(ctx),
            temperature=TEMPERATURE,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            tools=[
                types.Tool(
                    function_declarations=_function_declarations(
                        ctx.role, allow_role_switch=_main_admin_in_teacher_mode(ctx)
                    )
                )
            ],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        if with_thinking:
            kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=types.ThinkingLevel.MINIMAL
            )
        return types.GenerateContentConfig(**kwargs)

    client = _get_client()

    async def _call(model: str) -> Any:
        use_thinking = _thinking_supported.get(model, True)
        try:
            return await client.aio.models.generate_content(
                model=model, contents=contents, config=_config(use_thinking)
            )
        except errors.ClientError as exc:
            if (
                use_thinking
                and int(getattr(exc, "code", 0) or 0) == 400
                and "think" in str(exc).lower()
            ):
                # This model does not accept a thinking level: retry without it.
                _thinking_supported[model] = False
                return await client.aio.models.generate_content(
                    model=model, contents=contents, config=_config(False)
                )
            raise

    first, second = _model_order(contents)
    async with _get_semaphore():
        try:
            return await _call(first)
        except errors.APIError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code not in FALLBACK_STATUS_CODES or first == second:
                raise
            logger.warning("Model %s unavailable (%s), switching to %s", first, code, second)
            try:
                return await _call(second)
            except errors.APIError as fb_exc:
                fb_code = int(getattr(fb_exc, "code", 0) or 0)
                if code == 429 and fb_code == 429:
                    raise BothModelsRateLimited() from fb_exc
                raise


class AiReply:
    def __init__(
        self,
        text: str = "",
        drafts: Optional[list[dict[str, Any]]] = None,
        lang: str = "latn",
        contacts: Optional[list[dict[str, str]]] = None,
        info_cards: Optional[list[str]] = None,
        menu_lang: Optional[str] = None,
        menu_sections: Optional[list[str]] = None,
        pending_decision: Optional[dict[str, bool]] = None,
        lookup: str = "",
        debtors_report: Optional[dict[str, Any]] = None,
    ) -> None:
        self.lookup = lookup
        self.debtors_report = debtors_report
        self.pending_decision = pending_decision
        self.menu_lang = menu_lang
        self.menu_sections = menu_sections or []
        self.text = text
        self.drafts = drafts or []
        self.lang = lang
        self.contacts = contacts or []
        self.info_cards = info_cards or []


async def ask(
    user_id: int,
    role: str,
    actor_name: str,
    lang_hint: str,
    text: str = "",
    audio: Optional[bytes] = None,
    bot: Any = None,
    progress: Optional[Callable[[str], Awaitable[Any]]] = None,
    audio_mime: str = "audio/ogg",
) -> AiReply:
    """
    Runs one assistant turn (text or voice) with the chained tool loop.
    `progress(text)` updates the live thinking bubble; it is also driven while
    a request waits in the silent burst-retry ladder (BURST_RETRY_DELAYS).
    The reply script is ANCHORED to the user's saved language (`lang_hint`),
    whatever script the message itself used.
    """
    from google.genai import errors, types

    lang = lang_hint if lang_hint in TEXTS else "latn"
    if not AI_ENABLED:
        return AiReply("", lang=lang)
    ctx = ToolContext(user_id, role, lang, actor_name, bot)

    contents: list[Any] = []
    for user_turn, model_turn in _history(user_id):
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_turn)]))
        contents.append(types.Content(role="model", parts=[types.Part.from_text(text=model_turn)]))
    user_parts: list[Any] = []
    if text:
        user_parts.append(types.Part.from_text(text=text[:2000]))
    if audio:
        user_parts.append(types.Part.from_bytes(data=audio, mime_type=audio_mime or "audio/ogg"))
        if not text:
            user_parts.insert(
                0,
                types.Part.from_text(
                    text="(Voice message from the user. Understand it and answer per the rules.)"
                ),
            )
    contents.append(types.Content(role="user", parts=user_parts))

    async def _show(stage_key: str) -> None:
        if progress is None:
            return
        try:
            await progress(tr(stage_key, lang))
        except Exception:
            logger.debug("thinking bubble update failed", exc_info=True)

    async def _generate_patiently() -> Any:
        """_generate + invisible retries when both models are momentarily busy."""
        for attempt in range(len(BURST_RETRY_DELAYS) + 1):
            try:
                return await _generate(contents, ctx)
            except BothModelsRateLimited:
                if attempt >= len(BURST_RETRY_DELAYS):
                    raise
                delay = BURST_RETRY_DELAYS[attempt]
                logger.info(
                    "[AI] burst on both models, user=%s retry %d in %ss",
                    user_id,
                    attempt + 1,
                    delay,
                )
                # Keep the bubble alive while waiting (rotate the three stages).
                steps = max(1, delay // 4)
                for i in range(steps):
                    await _show(THINKING_STAGES[(attempt + i) % len(THINKING_STAGES)])
                    await asyncio.sleep(delay / steps)
        raise BothModelsRateLimited()

    final_text = ""
    try:
        for _round in range(MAX_TOOL_ROUNDS + 1):
            resp = await _generate_patiently()
            calls = list(resp.function_calls or [])
            if not calls or _round == MAX_TOOL_ROUNDS:
                final_text = _response_text(resp)
                break
            contents.append(resp.candidates[0].content)
            await _show("think_2" if _round == 0 else "think_3")
            response_parts = []
            for call in calls:
                call_args = dict(call.args or {})
                ctx.turn_log.append((str(call.name or ""), call_args))
                result = await dispatch_tool(ctx, str(call.name or ""), call_args)
                result = compact_tool_result(result)
                response_parts.append(
                    types.Part.from_function_response(name=str(call.name or ""), response={"result": result})
                )
            contents.append(types.Content(role="user", parts=response_parts))
    except BothModelsRateLimited:
        logger.warning("Gemini: both %s and %s are rate-limited (429) for user %s",
                       GEMINI_PRIMARY_MODEL, GEMINI_FALLBACK_MODEL, user_id)
        return AiReply(tr("api_busy", lang), ctx.drafts, lang)
    except errors.APIError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        logger.warning("Gemini API error %s for user %s: %s", code, user_id, str(exc)[:300])
        return AiReply(tr("api_error", lang), ctx.drafts, lang)
    except Exception:
        logger.exception("Gemini call failed for user %s", user_id)
        return AiReply(tr("api_error", lang), ctx.drafts, lang)

    if (
        not final_text
        and not ctx.drafts
        and not ctx.menu_sections
        and not ctx.info_cards
        and not ctx.pending_decision
        and not ctx.menu_lang
        and not ctx.lookup
        and not ctx.debtors_report
    ):
        final_text = tr("empty_answer", lang)
    # Zero Russian, one script: the saved script wins (deterministic).
    final_text = enforce_script(final_text, ctx.lang)
    draft_note = summarize_drafts(ctx.drafts)
    # Text turns keep the real words; voice turns store a structured summary
    # (intent, group, student, draft ids) instead of a bare placeholder.
    user_memory = text if text else summarize_turn(ctx.turn_log, ctx.drafts, voice=True)
    _remember(
        user_id,
        user_memory,
        " ".join(x for x in (final_text, draft_note) if x) or "[javob kartada]",
    )
    return AiReply(
        final_text,
        ctx.drafts,
        ctx.lang,
        ctx.contacts,
        ctx.info_cards,
        ctx.menu_lang,
        ctx.menu_sections,
        ctx.pending_decision,
        ctx.lookup,
        debtors_report=ctx.debtors_report,
    )


# ----------------------------------------------------------------------
# Draft cards & execution on "✅ Tasdiqlash"
# ----------------------------------------------------------------------


_CARD_TITLES: dict[str, tuple[str, str]] = {
    # action: (latn, cyrl)
    "schedule": ("🗓 <b>Dars jadvalini o‘zgartirish</b>", "🗓 <b>Дарс жадвалини ўзгартириш</b>"),
    "payment": ("💳 <b>To‘lovni tasdiqlash</b>", "💳 <b>Тўловни тасдиқлаш</b>"),
    "payment_partial": ("🟡 <b>Qisman to‘lov</b>", "🟡 <b>Қисман тўлов</b>"),
    "payment_fifo": ("🔒 <b>Eski qarzni navbat bilan yopish</b>", "🔒 <b>Эски қарзни навбат билан ёпиш</b>"),
    "family_link": ("🔗 <b>Qarindoshiga biriktirish</b>", "🔗 <b>Қариндошига бириктириш</b>"),
    "payment_partial_edit": ("✏️ <b>Qisman to‘lovni o‘zgartirish</b>", "✏️ <b>Қисман тўловни ўзгартириш</b>"),
    "money_choice": ("💬 <b>Summani aniqlang</b>", "💬 <b>Суммани аниқланг</b>"),
    "payment_revert": ("↩️ <b>To‘lovni bekor qilish</b>", "↩️ <b>Тўловни бекор қилиш</b>"),
    "debt_close": ("✅ <b>Qarzni to‘liq yopish</b>", "✅ <b>Қарзни тўлиқ ёпиш</b>"),
    "to_zaxira": ("⏸ <b>Talabani Zaxiraga o‘tkazish</b>", "⏸ <b>Талабани Захирага ўтказиш</b>"),
    "restore": ("▶️ <b>Talabani darsga tiklash</b>", "▶️ <b>Талабани дарсга тиклаш</b>"),
    "lead": ("📞 <b>Lid bilan bog‘lanildi</b>", "📞 <b>Лид билан боғланилди</b>"),
    "topic": ("📝 <b>Dars mavzusini saqlash va e’lon qilish</b>", "📝 <b>Дарс мавзусини сақлаш ва эълон қилиш</b>"),
    "attendance": ("📋 <b>Yo‘qlama</b>", "📋 <b>Йўқлама</b>"),
    "student_edit": ("✏️ <b>Talaba ma’lumotini o‘zgartirish</b>", "✏️ <b>Талаба маълумотини ўзгартириш</b>"),
    "device_link": ("📱 <b>Qurilmaga ulash havolasi</b>", "📱 <b>Қурилмага улаш ҳаволаси</b>"),
    "student_transfer": ("🔄 <b>Talabani boshqa guruhga o‘tkazish</b>", "🔄 <b>Талабани бошқа гуруҳга ўтказиш</b>"),
    "student_delete": ("🗑 <b>Talabani butunlay o‘chirish</b>", "🗑 <b>Талабани бутунлай ўчириш</b>"),
    "group_create": ("➕ <b>Yangi guruh yaratish</b>", "➕ <b>Янги гуруҳ яратиш</b>"),
    "group_update": ("✏️ <b>Guruhni tahrirlash</b>", "✏️ <b>Гуруҳни таҳрирлаш</b>"),
    "group_delete": ("🗑 <b>Guruhni o‘chirish</b>", "🗑 <b>Гуруҳни ўчириш</b>"),
    "group_freeze": ("❄️ <b>Guruh holatini o‘zgartirish</b>", "❄️ <b>Гуруҳ ҳолатини ўзгартириш</b>"),
    "teacher_invite": ("🔗 <b>Ustoz taklif havolasi</b>", "🔗 <b>Устоз таклиф ҳаволаси</b>"),
    "teacher_assign": ("👨‍🏫 <b>Ustozni guruhga biriktirish</b>", "👨‍🏫 <b>Устозни гуруҳга бириктириш</b>"),
    "teacher_delete": ("🗑 <b>Ustozni o‘chirish</b>", "🗑 <b>Устозни ўчириш</b>"),
    "attendance_clear": ("🧹 <b>Yo‘qlamani tozalash</b>", "🧹 <b>Йўқламани тозалаш</b>"),
    "topic_delete": ("🗑 <b>Dars mavzusini o‘chirish</b>", "🗑 <b>Дарс мавзусини ўчириш</b>"),
    "legacy_add": ("📜 <b>Avvalgi qarz qo‘shish</b>", "📜 <b>Аввалги қарз қўшиш</b>"),
    "legacy_edit": ("📜 <b>Avvalgi qarzni tahrirlash</b>", "📜 <b>Аввалги қарзни таҳрирлаш</b>"),
    "legacy_delete": ("🗑 <b>Avvalgi qarzni o‘chirish</b>", "🗑 <b>Аввалги қарзни ўчириш</b>"),
    "legacy_dates": ("📅 <b>Eski qarz sanalari</b>", "📅 <b>Эски қарз саналари</b>"),
    "lead_delete": ("🗑 <b>Lidni o‘chirish</b>", "🗑 <b>Лидни ўчириш</b>"),
    "announcement": ("📢 <b>E'lon</b>", "📢 <b>Эълон</b>"),
    "homework": ("📚 <b>Uyga vazifa</b>", "📚 <b>Уйга вазифа</b>"),
    "debt_notice": ("🔔 <b>Shaxsiy qarz eslatmasi</b>", "🔔 <b>Шахсий қарз эслатмаси</b>"),
    "admin_invite": ("👑 <b>Admin taklif havolasi</b>", "👑 <b>Админ таклиф ҳаволаси</b>"),
    "admin_delete": ("🗑 <b>Adminni o‘chirish</b>", "🗑 <b>Админни ўчириш</b>"),
    "observer_invite": ("👁 <b>Kuzatuvchi taklif havolasi</b>", "👁 <b>Кузатувчи таклиф ҳаволаси</b>"),
    "observer_assign": ("👁 <b>Kuzatuvchi tayinlash</b>", "👁 <b>Кузатувчи тайинлаш</b>"),
    "observer_remove": ("🗑 <b>Kuzatuvchini olib tashlash</b>", "🗑 <b>Кузатувчини олиб ташлаш</b>"),
    "add_student": ("➕ <b>Yangi talaba qo‘shish</b>", "➕ <b>Янги талаба қўшиш</b>"),
    "cancel_today": ("🚫 <b>Bugungi dars bo‘lmaydi</b>", "🚫 <b>Бугунги дарс бўлмайди</b>"),
    "extra_lesson": ("➕ <b>Qo‘shimcha dars</b>", "➕ <b>Қўшимча дарс</b>"),
    "group_setting": ("⚙️ <b>Guruh sozlamasi</b>", "⚙️ <b>Гуруҳ созламаси</b>"),
    "legacy_paid": ("📜 <b>Avvalgi qarz to‘lovi</b>", "📜 <b>Аввалги қарз тўлови</b>"),
    "remind_all": ("🔔 <b>Barcha qarzdorlarga eslatma</b>", "🔔 <b>Барча қарздорларга эслатма</b>"),
    "request_decision": ("📨 <b>So‘rovni ko‘rib chiqish</b>", "📨 <b>Сўровни кўриб чиқиш</b>"),
    "role_toggle": ("🔄 <b>Rolni almashtirish</b>", "🔄 <b>Ролни алмаштириш</b>"),
    "year_rollover": ("🗓 <b>Yangi o‘quv yili varaqlari</b>", "🗓 <b>Янги ўқув йили варақлари</b>"),
    "profile_edit": ("👤 <b>Profilni tahrirlash</b>", "👤 <b>Профилни таҳрирлаш</b>"),
}


def _schedule_change_lines(old: dict[str, Any], new: dict[str, Any], lang: str) -> list[str]:
    """Only the schedule fields that really change (days / time / lesson count)."""
    from app.handlers.groups_info import _format_days_from_indices

    esc = html.escape
    lines: list[str] = []
    old_idx = parse_weekdays(old.get("days") or "")
    new_idx = list(new.get("days_idx") or [])
    if old_idx != new_idx:
        lines.append(
            f"{tr('lbl_days', lang)}: {esc(_format_days_from_indices(old_idx, lang) or '—')} ➡️ "
            f"<b>{esc(_format_days_from_indices(new_idx, lang))}</b>"
        )
    if str(old.get("time") or "").strip() != str(new.get("time") or "").strip():
        lines.append(
            f"{tr('lbl_time', lang)}: {esc(format_lesson_time_display(old.get('time'), lang) or '—')} ➡️ "
            f"<b>{esc(format_lesson_time_display(new.get('time'), lang) or '—')}</b>"
        )
    if str(old.get("count")) != str(new.get("count")):
        lines.append(
            f"{tr('lbl_count', lang)}: {esc(str(old.get('count')))} ➡️ <b>{esc(str(new.get('count')))}</b>"
        )
    return lines


def _schedule_plan_lines(plan: dict[str, Any], lang: str) -> list[str]:
    """Case A: dates kept note. Case B: completed (kept) vs. new remaining dates."""
    if not plan:
        return []
    cy = lang == "cyrl"
    if not plan.get("rebuild"):
        return ["", "ℹ️ Жорий сикл саналари ўзгаришсиз қолдирилди." if cy
                else "ℹ️ Joriy sikl sanalari o‘zgarishsiz qoldirildi."]
    preserved = list(plan.get("preserved") or [])
    upcoming = list(plan.get("upcoming") or [])
    kept = html.escape(format_uz_date_list(preserved, lang)) if preserved else "—"
    fresh = html.escape(format_uz_date_list(upcoming, lang)) if upcoming else "—"
    if cy:
        return ["", f"✅ Ўтилган дарслар ({len(preserved)} та) — ўзгармайди: <code>{kept}</code>",
                f"🗓 Қолган дарслар ({len(upcoming)} та) — янги саналар: <code>{fresh}</code>"]
    return ["", f"✅ O‘tilgan darslar ({len(preserved)} ta) — o‘zgarmaydi: <code>{kept}</code>",
            f"🗓 Qolgan darslar ({len(upcoming)} ta) — yangi sanalar: <code>{fresh}</code>"]


def render_draft_card(action: str, payload: dict[str, Any], lang: str) -> str:
    esc = html.escape
    cy = lang == "cyrl"
    title = _CARD_TITLES.get(action, ("📝 <b>Qoralama</b>", "📝 <b>Қоралама</b>"))[1 if cy else 0]
    lines: list[str] = [title + (" (қоралама)" if cy else " (qoralama)"), ""]
    group_line = f"{tr('lbl_group', lang)}: <b>{esc(str(payload.get('group') or '—'))}</b>"
    student_line = (
        f"{tr('lbl_student', lang)}: <b>{esc(str(payload.get('student_name') or ''))}</b> "
        f"({esc(str(payload.get('student_id') or ''))})"
    )
    if action == "schedule":
        lines += [group_line, *_schedule_change_lines(payload["old"], payload["new"], lang)]
        lines += _schedule_plan_lines(payload.get("plan") or {}, lang)
    elif action in {"payment_revert", "debt_close"}:
        from app.services import payment_ops
        from app.services.fin_texts import money as fin_money

        script = "cyrl" if cy else "latn"
        period = (payload.get("period") or {}).get(script) or payload.get("cycle_title") or "—"
        lines += [student_line, group_line, payment_ops.tx("line_period", lang, period=esc(str(period)))]
        if action == "debt_close":
            lines.append(payment_ops.tx("closed_amount", lang, amount=fin_money(payload.get("amount"), lang)))
        else:
            lines.append(payment_ops.tx("line_amount", lang, amount=fin_money(payload.get("amount"), lang)))
            lines.append(payment_ops.tx("line_date", lang, when=esc(str(payload.get("when") or "—"))))
            if payload.get("waive"):
                lines.append(payment_ops.tx("line_waive", lang))
            lines += payment_ops.linked_lines(payload.get("linked") or [], script)
    elif action == "payment":
        lines += [student_line, group_line, f"{tr('lbl_cycle', lang)}: <b>{esc(payload['cycle_title'])}</b>"]
        if int(payload.get("amount") or 0) > 0:
            lines.append(f"{tr('lbl_amount', lang)}: <b>{_fmt_money(payload['amount'])} so'm</b>")
    elif action == "payment_fifo":
        from app.services.fin_texts import ft as fin_ft
        from app.services.fin_texts import money as fin_money

        lines += [
            fin_ft("fifo_lock_notice", lang, n=int(payload.get("old_count") or 0),
                   summa=fin_money(payload.get("head_due"), lang)),
            "",
            student_line,
            group_line,
            f"{tr('lbl_amount', lang)}: <b>{fin_money(payload.get('amount'), lang)}</b>",
        ]
        for step in payload.get("plan") or []:
            label = (
                fin_ft("fifo_old_label", lang, n=step["old_index"])
                if step.get("old_index") else esc(str(step.get("label") or ""))
            )
            state = (
                fin_ft("fifo_state_closed", lang) if int(step.get("remaining") or 0) <= 0
                else fin_ft("fifo_state_partial", lang, remaining=fin_money(step.get("remaining"), lang))
            )
            lines.append(
                fin_ft("fifo_done_line", lang, label=label, source=esc(str(step.get("source") or "")),
                       applied=fin_money(step.get("applied"), lang), state=state)
            )
        if int(payload.get("leftover") or 0) > 0:
            lines.append(fin_ft("fifo_done_leftover", lang, summa=fin_money(payload["leftover"], lang)))
    elif action == "family_link":
        from app.services.fin_texts import ft as fin_ft
        from app.services.fin_texts import relation_label

        rel = relation_label(str(payload.get("relation_key") or ""), str(payload.get("relation_label") or ""), lang)
        lines += [
            student_line,
            group_line,
            f"🤝 <b>{esc(str(payload.get('target_name') or ''))}</b> ({esc(str(payload.get('target_id') or ''))})",
            f"👨‍👩‍👦 <b>{esc(rel)}</b>",
        ]
        if payload.get("mode") == "update":
            lines.append(fin_ft("fam_btn_change", lang))
        elif payload.get("mode") == "unlink":
            lines.append(fin_ft("fam_btn_unlink", lang))
    elif action == "payment_partial":
        cur = "сўм" if cy else "so'm"
        lines += [
            student_line,
            group_line,
            f"{tr('lbl_cycle', lang)}: <b>{esc(payload['cycle_title'])}</b>",
            (f"💵 Умумий ойлик тўлов: <b>{_fmt_money(payload['due_amount'])} {cur}</b>" if cy
             else f"💵 Umumiy oylik to‘lov: <b>{_fmt_money(payload['due_amount'])} {cur}</b>"),
            (f"➕ Ҳозир тўланди: <b>{_fmt_money(payload['amount'])} {cur}</b>" if cy
             else f"➕ Hozir to‘landi: <b>{_fmt_money(payload['amount'])} {cur}</b>"),
            (f"✅ Тўланган сумма: <b>{_fmt_money(payload['paid_after'])} {cur}</b>" if cy
             else f"✅ To‘langan summa: <b>{_fmt_money(payload['paid_after'])} {cur}</b>"),
            (f"❗️ Қолган қарз: <b>{_fmt_money(payload['remaining_after'])} {cur}</b>" if cy
             else f"❗️ Qolgan qarz: <b>{_fmt_money(payload['remaining_after'])} {cur}</b>"),
        ]
    elif action == "payment_partial_edit":
        cur = "сўм" if cy else "so'm"
        lines += [
            student_line,
            group_line,
            f"{tr('lbl_cycle', lang)}: <b>{esc(payload['cycle_title'])}</b>",
            (f"💵 Умумий ойлик тўлов: <b>{_fmt_money(payload['due_amount'])} {cur}</b>" if cy
             else f"💵 Umumiy oylik to‘lov: <b>{_fmt_money(payload['due_amount'])} {cur}</b>"),
            (f"🔁 Аввал: <b>{_fmt_money(payload['old_paid'])} {cur}</b> → Янги: <b>{_fmt_money(payload['amount'])} {cur}</b>" if cy
             else f"🔁 Avval: <b>{_fmt_money(payload['old_paid'])} {cur}</b> → Yangi: <b>{_fmt_money(payload['amount'])} {cur}</b>"),
            (f"✅ Тўланган сумма: <b>{_fmt_money(payload['amount'])} {cur}</b>" if cy
             else f"✅ To‘langan summa: <b>{_fmt_money(payload['amount'])} {cur}</b>"),
            (f"❗️ Қолган қарз: <b>{_fmt_money(payload['remaining_after'])} {cur}</b>" if cy
             else f"❗️ Qolgan qarz: <b>{_fmt_money(payload['remaining_after'])} {cur}</b>"),
        ]
    elif action == "money_choice":
        if payload.get("summary"):
            lines.append(esc(str(payload["summary"])))
        lines.append(money_input.prompt_text(int(payload["short"]), lang))
        # The two buttons below the card are the answer (no separate confirm).
        return "\n".join(lines)
    elif action in {"to_zaxira", "restore", "student_delete", "device_link"}:
        lines += [student_line, group_line]
        if action == "device_link" and payload.get("phone"):
            lines.append(f"📱 <b>{esc(payload['phone'])}</b>")
        lines += _start_mode_line(payload, lang)
    elif action == "student_edit":
        lines += [
            student_line,
            f"🔤 {esc(payload['field'])}: {esc(payload['old_value'] or '—')} ➡️ <b>{esc(payload['new_value'])}</b>",
        ]
    elif action == "student_transfer":
        keep = payload.get("keep_in_old_group")
        lines += [
            student_line,
            f"📚 {esc(payload.get('old_group') or '—')} ➡️ <b>{esc(payload['group'])}</b>",
            ("✅ Eski guruhda ham qoladi" if not cy else "✅ Эски гуруҳда ҳам қолади")
            if keep
            else ("🚪 Eski guruhdan chiqariladi" if not cy else "🚪 Эски гуруҳдан чиқарилади"),
        ]
        lines += _start_mode_line(payload, lang)
    elif action == "lead":
        lines += [
            f"{tr('lbl_lead', lang)}: <b>#{payload['lead_id']} {esc(str(payload.get('name') or ''))}</b>",
            f"📱 {esc(str(payload.get('phone') or '—'))} | 📚 {esc(str(payload.get('course') or '—'))}",
        ]
    elif action == "topic":
        lines += [
            group_line,
            f"{tr('lbl_date', lang)}: <b>{esc(payload['date_full'])}</b>",
            f"{tr('lbl_topic', lang)}: <b>{esc(payload['topic'])}</b>",
        ]
        if payload.get("plan"):
            lines.append(f"{tr('lbl_plan', lang)}: {esc(payload['plan'][:500])}")
    elif action == "attendance":
        session = payload.get("session")
        lines += [
            group_line,
            f"{tr('lbl_date', lang)}: <b>{esc(payload['date_dmy'])}</b>"
            + (f" — <b>{int(session)}-dars</b>" if session else ""),
        ]
        if payload.get("already_marked"):
            lines.append("♻️ Avval belgilangan — qayta yangilanadi" if not cy else "♻️ Аввал белгиланган — қайта янгиланади")
        date_status = str(payload.get("date_status") or "present")
        if date_status in {"after_end", "no_cycle"}:
            lines.append(
                "🔄 Joriy sikl tugagan — tasdiqlansa yangi sikl ochiladi"
                if not cy
                else "🔄 Жорий цикл тугаган — тасдиқланса янги цикл очилади"
            )
        elif date_status in {"inside", "before_start"}:
            lines.append(
                "➕ Jadvalda yo‘q sana — qo‘shimcha dars sifatida qo‘shiladi"
                if not cy
                else "➕ Жадвалда йўқ сана — қўшимча дарс сифатида қўшилади"
            )
        lines.append("")
        for sid, mark in payload["marks"].items():
            name = esc(str(payload["names"].get(sid) or sid))
            if mark == "✅":
                lines.append(f"🟢 {name} — {'Келган' if cy else 'Kelgan'}")
            else:
                lines.append(f"🔴 {name} — {'Келмаган' if cy else 'Kelmagan'}")
    elif action == "group_create":
        lines += [
            f"{tr('lbl_group', lang)}: <b>{esc(payload['group'])}</b>",
            f"👨‍🏫 {esc(payload.get('teacher_label') or '—')}",
            f"{tr('lbl_days', lang)}: <b>{esc(payload['days_text'])}</b>",
            f"{tr('lbl_time', lang)}: <b>{esc(format_lesson_time_display(payload['lesson_time'], lang))}</b>",
            f"{tr('lbl_count', lang)}: <b>{payload['lesson_count']}</b>"
            + (" | 🔁 2/kun" if int(payload.get("daily_lessons") or 1) >= 2 else ""),
        ]
        if int(payload.get("monthly_fee") or 0) > 0:
            lines.append(f"{tr('lbl_amount', lang)}: <b>{_fmt_money(payload['monthly_fee'])} so'm</b>")
        if payload.get("start_date"):
            lines.append(f"{tr('lbl_date', lang)}: <b>{esc(payload['start_date'])}</b>")
    elif action == "group_update":
        changes = payload["changes"]
        lines.append(group_line)
        if "name" in changes:
            lines.append(f"📝 {esc(changes['name']['old'])} ➡️ <b>{esc(changes['name']['new'])}</b>")
        if "teacher" in changes:
            lines.append(f"👨‍🏫 ➡️ <b>{esc(changes['teacher']['teacher_name'])}</b>")
        if "fee" in changes:
            lines.append(
                f"{tr('lbl_amount', lang)}: {esc(changes['fee']['old'] or '—')} ➡️ "
                f"<b>{_fmt_money(changes['fee']['new'])} so'm</b>"
            )
        if "schedule" in changes:
            lines += _schedule_change_lines(
                changes["schedule"]["old"], changes["schedule"]["new"], lang
            )
            lines += _schedule_plan_lines(changes["schedule"].get("plan") or {}, lang)
    elif action == "group_freeze":
        freeze = bool(payload.get("freeze", True))
        lines += [
            group_line,
            (
                ("❄️ Holat: ✅ Faol → ❄️ Muzlatilgan" if freeze else "✅ Holat: ❄️ Muzlatilgan → ✅ Faol")
                if not cy
                else ("❄️ Ҳолат: ✅ Фаол → ❄️ Музлатилган" if freeze else "✅ Ҳолат: ❄️ Музлатилган → ✅ Фаол")
            ),
            (
                (
                    "⚠️ Dars eslatmalari, yo‘qlama, avtomatik yo‘qlama, to‘lov hisoblash va qarz eslatmalari to‘xtatiladi."
                    if freeze
                    else "▶️ Dars eslatmalari, yo‘qlama va to‘lov eslatmalari qayta ishga tushadi."
                )
                if not cy
                else (
                    "⚠️ Дарс эслатмалари, йўқлама, автоматик йўқлама, тўлов ҳисоблаш ва қарз эслатмалари тўхтатилади."
                    if freeze
                    else "▶️ Дарс эслатмалари, йўқлама ва тўлов эслатмалари қайта ишга тушади."
                )
            ),
        ]
    elif action == "group_delete":
        lines += [
            group_line,
            (
                f"⚠️ Guruh varaqlari o‘chiriladi, {payload.get('active_students', 0)} ta talaba Zahira guruhiga o‘tadi."
                if not cy
                else f"⚠️ Гуруҳ варақлари ўчирилади, {payload.get('active_students', 0)} та талаба Захира гуруҳига ўтади."
            ),
        ]
    elif action == "teacher_invite":
        lines.append(group_line)
    elif action == "attendance_clear":
        session = payload.get("session")
        lines += [
            group_line,
            f"{tr('lbl_date', lang)}: <b>{esc(payload['date_dmy'])}</b>"
            + (f" — <b>{int(session)}-dars</b>" if session else ""),
            "⚠️ Barcha ✅/❌ belgilar o‘chadi, katakchalar oq rangga qaytadi."
            if not cy
            else "⚠️ Барча ✅/❌ белгилар ўчади, катакчалар оқ рангга қайтади.",
        ]
    elif action == "topic_delete":
        lines += [
            group_line,
            f"{tr('lbl_date', lang)}: <b>{esc(payload['date_full'])}</b>",
            f"{tr('lbl_topic', lang)}: <s>{esc(payload.get('topic') or '')}</s>",
        ]
    elif action == "legacy_add":
        lines += [
            student_line,
            f"🏷 <b>{esc(payload['label'])}</b>" + (f" ({esc(payload['dates'])})" if payload.get("dates") else ""),
            f"{tr('lbl_amount', lang)}: <b>{_fmt_money(payload['amount'])} so'm</b> | {int(payload['months'])} oy",
        ]
        fee = int(payload.get("monthly_fee") or 0)
        parts = list(payload.get("parts") or []) or (
            database.plan_debt_split(fee, int(payload["amount"])) if fee else [int(payload["amount"])]
        )
        if len(parts) > 1:
            if fee:
                lines.append(
                    ("🧾 Гуруҳ ойлик тўлови: " if cy else "🧾 Guruh oylik to‘lovi: ")
                    + f"<b>{_fmt_money(fee)} so'm</b>"
                )
            for i, part in enumerate(parts, start=1):
                lines.append(
                    f"  • {i}-" + ("эски ой қарзи" if cy else "eski oy qarzi")
                    + f": <b>{_fmt_money(part)} so'm</b>"
                )
            lines.append(
                "🗂 " + ("Ҳар ой алоҳида эски ой бўлиб навбатга қўшилади." if cy
                        else "Har oy alohida eski oy bo‘lib navbatga qo‘shiladi.")
            )
    elif action == "legacy_edit":
        old, ch = payload["old"], payload["changes"]
        lines.append(student_line + f" | #{payload['debt_id']}")
        for key, label in (("amount", "💰"), ("months", "🗓"), ("cycle_label", "🏷"), ("lesson_dates", "📅")):
            if key in ch:
                lines.append(f"{label} {esc(str(old.get(key) or '—'))} ➡️ <b>{esc(str(ch[key]))}</b>")
    elif action == "legacy_dates":
        lines.append(student_line)
        for item in payload.get("items") or []:
            lines.append(
                f"#{int(item.get('index') or 0)} — " + ("эски ой" if cy else "eski oy")
                + f": <b>{esc(item['range'])}</b> · <b>{esc(item['label_cyrl' if cy else 'label_latn'])}</b>"
            )
    elif action == "legacy_delete":
        lines += [
            student_line + f" | #{payload['debt_id']}",
            f"🏷 {esc(payload.get('label') or '')} — <s>{_fmt_money(payload.get('amount'))} so'm</s>",
        ]
    elif action == "announcement":
        lines.append(f"{tr('lbl_group', lang)}: <b>{esc(', '.join(payload['groups']))}</b>")
        if payload.get("mode") == "holiday":
            lines.append(
                f"🎉 {'Байрам / дарс қолдириш' if cy else 'Bayram / dars qoldirish'}: <b>{esc(payload['date_dmy'])}</b>"
            )
            lines.append(
                "➡️ Дарс цикл охирига кўчирилади, ҳисобланмайди, қарз ёзилмайди."
                if cy
                else "➡️ Dars sikl oxiriga ko‘chiriladi, hisoblanmaydi, qarz yozilmaydi."
            )
        lines += ["", esc(payload["text"][:1500])]
    elif action == "homework":
        lines += [
            group_line,
            f"{tr('lbl_date', lang)}: <b>{esc(payload['date_dmy'])}</b>",
            "",
            esc(payload["text"][:1500]),
        ]
    elif action == "debt_notice":
        lines.append(
            ("👥 Faqat shu talabalar va ularning ota-onalariga:" if not cy else "👥 Фақат шу талабалар ва уларнинг ота-оналарига:")
        )
        lines += [f"• {esc(n)}" for n in payload["student_names"][:40]]
    elif action == "admin_delete":
        lines.append(f"👑 <b>{esc(payload.get('name') or '')}</b> ({payload['telegram_id']})")
    elif action == "lead_delete":
        lines += [
            f"{tr('lbl_lead', lang)}: <b>#{payload['lead_id']} {esc(str(payload.get('name') or ''))}</b>",
            f"📱 {esc(str(payload.get('phone') or '—'))} | 📚 {esc(str(payload.get('course') or '—'))}",
        ]
    elif action in {"teacher_assign", "teacher_delete"}:
        lines.append(f"👨‍🏫 <b>{esc(str(payload.get('teacher_name') or ''))}</b> ({esc(str(payload.get('teacher_id') or ''))})")
        if action == "teacher_assign":
            lines.append(group_line)
    else:
        lines += _extra_card_lines(action, payload, lang, group_line)
    lines += ["", f"<i>{tr('draft_hint', lang)}</i>"]
    return "\n".join(lines)


def _extra_card_lines(action: str, payload: dict[str, Any], lang: str, group_line: str) -> list[str]:
    """Card body of the button-parity voice actions."""
    esc = html.escape
    cy = lang == "cyrl"

    def L(latn: str, cyrl: str) -> str:
        return cyrl if cy else latn

    if action == "add_student":
        out = [
            f"{tr('lbl_student', lang)}: <b>{esc(payload.get('student_name') or '')}</b>",
            group_line,
        ]
        if payload.get("phone"):
            out.append(f"📱 {esc(payload['phone'])}")
        if payload.get("parent_phone"):
            out.append(L("👨‍👩‍👧 Ota-ona: ", "👨‍👩‍👧 Ота-она: ") + esc(payload["parent_phone"]))
        if payload.get("enroll_mode") == "full":
            out.append(L("🗓 Oy boshidan (to‘liq oylik to‘lov)", "🗓 Ой бошидан (тўлиқ ойлик тўлов)"))
        elif payload.get("enroll_mode") == "new":
            out.append(L("🗓 Bugundan (qolgan darslar uchun)", "🗓 Бугундан (қолган дарслар учун)"))
        if int(payload.get("old_debt_amount") or 0) > 0:
            parts = list(payload.get("old_debt_parts") or [])
            out.append(
                L("📜 Eski qarz: ", "📜 Эски қарз: ")
                + f"<b>{_fmt_money(payload['old_debt_amount'])} so'm</b> — {len(parts)} "
                + L("oy", "ой")
            )
            for i, part in enumerate(parts, start=1):
                out.append(
                    f"  • {i}-" + L("eski oy qarzi", "эски ой қарзи") + f": <b>{_fmt_money(part)} so'm</b>"
                )
        return out
    if action == "cancel_today":
        sess = f" ({int(payload['session'])}-dars)" if payload.get("session") else ""
        return [
            group_line,
            f"{tr('lbl_date', lang)}: <b>{esc(payload.get('date_dmy') or '')}</b>{sess}",
            L(
                "➡️ Dars «Qoldirildi» bo‘ladi, sikl oxiriga 1 ta dars qo‘shiladi, guruh va talabalarga xabar boradi.",
                "➡️ Дарс «Қолдирилди» бўлади, цикл охирига 1 та дарс қўшилади, гуруҳ ва талабаларга хабар боради.",
            ),
        ]
    if action == "extra_lesson":
        return [group_line, f"{tr('lbl_date', lang)}: <b>{esc(payload.get('date_dmy') or '')}</b>"]
    if action == "group_setting":
        labels = {
            "tg_chat_id": L("💬 Telegram guruh ID", "💬 Telegram гуруҳ ID"),
            "start_date": L("📅 Boshlanish sanasi", "📅 Бошланиш санаси"),
            "lessons_per_day": L("🔢 Kunlik darslar", "🔢 Кунлик дарслар"),
        }
        new_val = payload.get("value_dmy") or payload.get("value")
        return [
            group_line,
            f"{labels.get(str(payload.get('field')), '⚙️')}: {esc(str(payload.get('old') or '—'))} ➡️ <b>{esc(str(new_val))}</b>",
        ]
    if action == "legacy_paid":
        state = L("✅ To‘landi", "✅ Тўланди") if payload.get("paid", True) else L("↩️ To‘lanmagan", "↩️ Тўланмаган")
        return [
            f"{tr('lbl_student', lang)}: <b>{esc(payload.get('student_name') or '')}</b> | #{payload.get('debt_id')}",
            f"🏷 {esc(payload.get('label') or '')} — {_fmt_money(payload.get('amount'))} {L('so‘m', 'сўм')}",
            state,
        ]
    if action == "remind_all":
        names = list(payload.get("student_names") or [])
        out = [L(f"👥 Qarzdorlar: <b>{len(names)}</b> ta (shaxsiy xabar, guruh chatiga emas)", f"👥 Қарздорлар: <b>{len(names)}</b> та (шахсий хабар, гуруҳ чатига эмас)")]
        out += [f"• {esc(n)}" for n in names[:30]]
        if len(names) > 30:
            out.append(f"… +{len(names) - 30}")
        return out
    if action == "request_decision":
        kinds = {
            "join": L("Talaba guruhga qo‘shilish", "Талаба гуруҳга қўшилиш"),
            "parent_join": L("Ota-ona ulanish", "Ота-она уланиш"),
            "role_change": L("Rol almashtirish", "Рол алмаштириш"),
        }
        verdict = L("✅ Tasdiqlash", "✅ Тасдиқлаш") if payload.get("decision") == "approve" else L("❌ Rad etish", "❌ Рад этиш")
        out = [
            f"📨 {kinds.get(str(payload.get('kind')), '')} #{payload.get('request_id')}",
            f"👤 <b>{esc(payload.get('name') or '')}</b>"
            + (f" — 📚 {esc(payload['request_group'])}" if payload.get("request_group") else "")
            + (f" ➡️ {esc(payload['requested_role'])}" if payload.get("requested_role") else ""),
            verdict,
        ]
        if payload.get("enroll_mode") == "full":
            out.append(L("🗓 Oy boshidan", "🗓 Ой бошидан"))
        elif payload.get("enroll_mode") == "new":
            out.append(L("🗓 Bugundan", "🗓 Бугундан"))
        return out
    if action == "role_toggle":
        names = {"admin": "Admin", "teacher": L("Ustoz", "Устоз"), "student": L("Talaba", "Талаба"), "parent": L("Ota-ona", "Ота-она")}
        return [f"{names.get(str(payload.get('from_role')), '—')} ➡️ <b>{names.get(str(payload.get('target_role')), '—')}</b>"]
    if action == "year_rollover":
        return [L(
            f"📄 {payload.get('year')}-yil uchun barcha guruh varaqlari ochiladi, {payload.get('old_year')}-yil varaqlari yashiriladi.",
            f"📄 {payload.get('year')}-йил учун барча гуруҳ варақлари очилади, {payload.get('old_year')}-йил варақлари яширилади.",
        )]
    if action == "profile_edit":
        label = L("Ism", "Исм") if payload.get("field") == "name" else L("Telefon", "Телефон")
        return [f"✏️ {label} ➡️ <b>{esc(str(payload.get('value') or ''))}</b>"]
    if action in {"observer_assign", "observer_remove"}:
        who = f"👤 <b>{esc(str(payload.get('name') or ''))}</b> — <code>{esc(str(payload.get('telegram_id') or ''))}</code>"
        note = (
            L(
                "➡️ Ustoz, talaba va ota-onalarga yuboriladigan shaxsiy xabarlar nusxasi unga keladi (faqat o‘qish).",
                "➡️ Устоз, талаба ва ота-оналарга юбориладиган шахсий хабарлар нусхаси унга келади (фақат ўқиш).",
            )
            if action == "observer_assign"
            else L("➡️ Xabarlar nusxasi endi unga yuborilmaydi.", "➡️ Хабарлар нусхаси энди унга юборилмайди.")
        )
        return [who, note]
    if action == "observer_invite":
        return [L(
            "➡️ Bir martalik havola yaratiladi: uni ochgan kishi 👁 Kuzatuvchi bo‘ladi.",
            "➡️ Бир марталик ҳавола яратилади: уни очган киши 👁 Кузатувчи бўлади.",
        )]
    return []


_ACTION_ROLES: dict[str, set[str]] = {
    "attendance": _BOTH,
    "payment": _BOTH,
    "payment_partial": _BOTH,
    "payment_fifo": _BOTH,
    "family_link": _ADMIN,
    "payment_partial_edit": _BOTH,
    "money_choice": _BOTH,
    "payment_revert": _BOTH,
    "debt_close": _ADMIN,
    "topic": _BOTH,
    "to_zaxira": _BOTH,
    "restore": _BOTH,
    "student_edit": _BOTH,
    "device_link": _BOTH,
    "student_transfer": _BOTH,
    "schedule": _ADMIN,
    "lead": _ADMIN,
    "student_delete": _ADMIN,
    "group_create": _ADMIN,
    "group_update": _ADMIN,
    "group_delete": _ADMIN,
    "group_freeze": _ADMIN,
    "teacher_invite": _ADMIN,
    "teacher_assign": _ADMIN,
    "teacher_delete": _ADMIN,
    "attendance_clear": _BOTH,
    "topic_delete": _BOTH,
    "legacy_add": _ADMIN,
    "legacy_edit": _ADMIN,
    "legacy_delete": _ADMIN,
    "legacy_dates": _ADMIN,
    "lead_delete": _ADMIN,
    "announcement": _ADMIN,
    "homework": _BOTH,
    "debt_notice": _BOTH,
    "admin_invite": _ADMIN,
    "admin_delete": _ADMIN,
    "observer_invite": _ADMIN,
    "observer_assign": _ADMIN,
    "observer_remove": _ADMIN,
    "add_student": _ADMIN,
    "cancel_today": _BOTH,
    "extra_lesson": _BOTH,
    "group_setting": _ADMIN,
    "legacy_paid": _ADMIN,
    "remind_all": _BOTH,
    "request_decision": _BOTH,
    "role_toggle": _ALL,
    "year_rollover": _ADMIN,
    "profile_edit": _ALL,
}

# Executors of the button-parity actions (app.services.ai_extra_actions).
_EXTRA_EXECUTORS: dict[str, str] = {
    "add_student": "exec_add_student",
    "cancel_today": "exec_cancel_today",
    "extra_lesson": "exec_extra_lesson",
    "group_setting": "exec_group_settings",
    "legacy_paid": "exec_legacy_paid",
    "request_decision": "exec_request_decision",
    "role_toggle": "exec_main_role_switch",
    "year_rollover": "exec_year_rollover",
    "profile_edit": "exec_profile_edit",
    "observer_invite": "exec_observer_invite",
    "observer_assign": "exec_observer_assign",
    "observer_remove": "exec_observer_remove",
}

_STUDENT_ACTIONS = {
    "payment_fifo", "family_link",
    "payment", "payment_partial", "payment_partial_edit", "payment_revert", "debt_close", "to_zaxira", "student_edit", "device_link",
    "student_transfer", "student_delete",
}


async def _actor_teacher_name(actor_id: int, role: str) -> str:
    """Teacher actors sign their notices as the group teacher; admins as the center."""
    if role != "teacher":
        return ""
    teacher = await asyncio.to_thread(get_sheets_manager().get_teacher_by_chat_id, actor_id)
    return str((teacher or {}).get("F.I.O.") or "").strip()


async def _run_schedule_change(
    bot: Any, actor_id: int, actor_name: str, group_name: str, old: dict[str, Any], new: dict[str, Any]
) -> int:
    """Existing "⏰/📆/🔢" schedule flow: rebuild cycle sheet + Audit_Log + broadcast."""
    from app.handlers.groups_info import _broadcast_group_update

    from app.handlers.groups_info import remaining_schedule_dates

    sheets = get_sheets_manager()
    old_group = await asyncio.to_thread(sheets.get_group, group_name) or {}
    completed = int(old_group.get("Otilgan_Dars_Hisoblagich") or 0)
    # Same rule as the buttons: only a lesson day / count change regenerates
    # the taqvim (and then only the remaining dates); a time-only change keeps
    # every existing date and updates Dars_Vaqti alone.
    final_dates, rebuilt = await asyncio.to_thread(
        sheets.apply_schedule_change,
        group_name,
        int(new["count"]),
        str(new["days"]),
        str(new["time"]),
    )
    await database.set_group_lesson_time(group_name, str(new["time"]))
    # Same as the buttons: drop Sheets caches and re-sync today's escalation.
    from app.scheduler import resync_escalations_after_schedule_change

    try:
        await resync_escalations_after_schedule_change(group_name, old_group)
    except Exception:
        logger.exception("Escalation resync failed for %s", group_name)
    change_items: list[tuple[str, str, str]] = []
    if rebuilt and str(new["count"]) != str(old["count"]):
        change_items.append(("Oylik_Dars_Soni", str(old["count"]), str(new["count"])))
    if rebuilt and parse_weekdays(old["days"]) != list(new["days_idx"]):
        change_items.append(("Dars_Kunlari", old["days"], new["days"]))
    if str(new["time"]).strip() != str(old["time"]).strip():
        change_items.append(("Dars_Vaqti", old["time"], new["time"]))
    await log_audit_event(
        actor_id=actor_id,
        action=AUDIT_GROUP_EDITED,
        target=group_name,
        details="AI: " + "; ".join(f"{k}: {a} → {b}" for k, a, b in change_items),
        actor_name=actor_name,
    )
    return await _broadcast_group_update(
        bot,
        sheets,
        group_name,
        change_items=change_items or [("Dars_Vaqti", old["time"], new["time"])],
        dates_list=remaining_schedule_dates(final_dates, completed) if rebuilt else None,
        triggered_by_user_id=actor_id,
    )


async def execute_draft(bot: Any, actor_id: int, actor_name: str, draft: dict[str, Any], lang: str) -> str:
    """
    Runs the confirmed draft through the existing helpers and then drops every
    in-memory Sheets read cache, so the next question sees the change at once.
    """
    try:
        return await _execute_draft_inner(bot, actor_id, actor_name, draft, lang)
    finally:
        try:
            get_sheets_manager().invalidate_all_caches()
        except Exception:
            logger.exception("Cache invalidation after AI draft failed")


async def execute_money_choice(
    bot: Any, actor_id: int, actor_name: str, draft: dict[str, Any], lang: str, add_zeros: bool
) -> str:
    """
    "Oxiriga 000 qo'shilsinmi?" answer of an AI command: re-runs the original
    tool with the chosen exact amount and executes the resulting draft at once.
    """
    payload = dict(draft.get("payload") or {})
    short = int(payload.get("short") or 0)
    amount = short * 1000 if add_zeros else short
    role = await resolve_ai_role(actor_id)
    if role not in STAFF_AI_ROLES:
        return tr("no_permission", lang)
    ctx = ToolContext(actor_id, role, lang, actor_name, bot)
    args = dict(payload.get("args") or {})
    args[str(payload.get("field") or "amount")] = amount
    result = await dispatch_tool(ctx, str(payload.get("tool") or ""), args)
    created = [d for d in ctx.drafts if d.get("action") != "money_choice"]
    if not result.get("draft_created") or not created:
        return tr("exec_failed", lang, reason=html.escape(str(result.get("error") or "failed")))
    new_draft = created[-1]
    status, stored = await database.claim_ai_draft(new_draft["draft_id"], actor_id, "confirmed")
    if status != "ok" or stored is None:
        return tr("exec_failed", lang, reason=status)
    card = render_draft_card(str(stored["action"]), dict(stored["payload"]), lang)
    outcome = await execute_draft(bot, actor_id, actor_name, stored, lang)
    return f"{card}\n\n{outcome}"


async def _execute_draft_inner(
    bot: Any, actor_id: int, actor_name: str, draft: dict[str, Any], lang: str
) -> str:
    """Runs the confirmed draft through the existing helpers. Returns HTML text."""
    action = str(draft.get("action") or "")
    payload = dict(draft.get("payload") or {})
    role = await resolve_ai_role(actor_id)
    if role is None or role not in _ACTION_ROLES.get(action, set()):
        return tr("no_permission", lang)
    ctx = ToolContext(actor_id, role, lang, actor_name, bot)
    # Re-check scope at execution time (a teacher may have lost the group).
    group_name = str(payload.get("group") or "")
    if action not in {"group_create", "teacher_invite"} and group_name:
        if group_name.strip().lower() not in await ctx.group_names_lower():
            return tr("no_permission", lang)
    if action == "announcement":
        allowed_groups = await ctx.group_names_lower()
        if any(str(g).strip().lower() not in allowed_groups for g in payload.get("groups") or []):
            return tr("no_permission", lang)
    if action in {"debt_notice", "remind_all"} and role != "admin":
        visible = {str(s.get("Talaba_ID") or "") for s in await ctx.students()}
        if any(sid not in visible for sid in payload.get("student_ids") or []):
            return tr("no_permission", lang)
    if action in _STUDENT_ACTIONS and role != "admin":
        visible = {str(s.get("Talaba_ID") or "") for s in await ctx.students()}
        if str(payload.get("student_id") or "") not in visible:
            return tr("no_permission", lang)
    if action == "request_decision" and payload.get("kind") == "role_change" and role != "admin":
        return tr("no_permission", lang)
    esc = html.escape
    sheets = get_sheets_manager()

    if action in _EXTRA_EXECUTORS:
        from app.services import ai_extra_actions

        fn = getattr(ai_extra_actions, _EXTRA_EXECUTORS[action])
        return await fn(bot, actor_id, actor_name, payload, lang)
    if action == "remind_all":
        from app.services import ai_extra_actions

        return await ai_extra_actions.exec_remind_all_debtors(
            bot, actor_id, actor_name, payload, lang, await _actor_teacher_name(actor_id, role)
        )

    if action == "schedule":
        sent = await _run_schedule_change(
            bot, actor_id, actor_name, group_name, payload["old"], payload["new"]
        )
        return tr("done_schedule", lang, group=esc(group_name), sent=sent)

    if action in {"payment_revert", "debt_close"}:
        from app.services import payment_ops

        sid = str(payload.get("student_id") or "")
        remember_student(actor_id, sid)
        if action == "debt_close":
            result = await payment_ops.close_debt(actor_id, actor_name, sid, payload.get("amount"))
            return payment_ops.close_text(result, lang)
        result = await payment_ops.revert_payment(
            bot, actor_id, actor_name, sid, str(payload.get("key") or ""), payload.get("amount")
        )
        return payment_ops.revert_text(result, lang)

    if action == "payment":
        from app.handlers.payments import execute_payment_confirmation

        result = await execute_payment_confirmation(
            bot,
            actor_id,
            actor_name,
            group_name,
            str(payload["student_id"]),
            str(payload["cycle_title"]),
        )
        if not result["ok"]:
            if result.get("notice"):
                return str(result["notice"])
            return tr("exec_failed", lang, reason=esc(result["reason"]))
        return tr(
            "done_payment",
            lang,
            student=esc(str(payload["student_name"])),
            group=esc(group_name),
            cycle=esc(str(payload["cycle_title"])),
        )

    if action == "money_choice":
        # Answered with the Ha / Yo'q buttons (execute_money_choice), never confirmed.
        return tr("exec_failed", lang, reason="choose_amount")

    if action == "payment_partial_edit":
        from app.handlers.payments import execute_partial_payment_edit

        result = await execute_partial_payment_edit(
            bot,
            actor_id,
            actor_name,
            group_name,
            str(payload["student_id"]),
            str(payload["cycle_title"]),
            int(payload.get("amount") or 0),
        )
        if not result["ok"]:
            return tr("exec_failed", lang, reason=esc(result["reason"]))
        if result["full"]:
            return tr(
                "done_payment",
                lang,
                student=esc(str(payload["student_name"])),
                group=esc(group_name),
                cycle=esc(str(payload["cycle_title"])),
            )
        return tr(
            "done_payment_partial_edit",
            lang,
            student=esc(str(payload["student_name"])),
            group=esc(group_name),
            cycle=esc(str(payload["cycle_title"])),
            paid=_fmt_money(result["paid_amount"]),
            remaining=_fmt_money(result["remaining_debt"]),
        )

    if action == "payment_fifo":
        from app.services import debt_queue

        result = await debt_queue.settle_fifo(
            bot,
            actor_id,
            actor_name,
            group_name,
            str(payload["student_id"]),
            int(payload.get("amount") or 0) or None,
        )
        return debt_queue.render_settlement(result, lang)

    if action == "family_link":
        from app.services.ai_extra_actions import exec_family_link

        return await exec_family_link(bot, actor_id, actor_name, payload, lang)

    if action == "payment_partial":
        from app.handlers.payments import execute_partial_payment

        result = await execute_partial_payment(
            bot,
            actor_id,
            actor_name,
            group_name,
            str(payload["student_id"]),
            str(payload["cycle_title"]),
            int(payload.get("amount") or 0),
        )
        if not result["ok"]:
            if result.get("notice"):
                return str(result["notice"])
            return tr("exec_failed", lang, reason=esc(result["reason"]))
        if result["full"]:
            return tr(
                "done_payment",
                lang,
                student=esc(str(payload["student_name"])),
                group=esc(group_name),
                cycle=esc(str(payload["cycle_title"])),
            )
        return tr(
            "done_payment_partial",
            lang,
            student=esc(str(payload["student_name"])),
            group=esc(group_name),
            cycle=esc(str(payload["cycle_title"])),
            paid=_fmt_money(result["paid_amount"]),
            remaining=_fmt_money(result["remaining_debt"]),
        )

    if action == "attendance":
        from app.handlers.attendance import submit_attendance

        lesson_day = date.fromisoformat(str(payload["date"]))
        if lesson_day > today_tashkent():
            return tr("exec_failed", lang, reason="future_date")
        from app.handlers.attendance import ensure_lesson_date_ready

        marks = {str(k): str(v) for k, v in payload["marks"].items()}
        if payload.get("date_status") in {"after_end", "inside", "before_start", "no_cycle"}:
            # The confirmed card said the date is opened (next cycle / extra lesson).
            ready = await ensure_lesson_date_ready(
                bot, actor_id, group_name, lesson_day, payload.get("session"), allow_extra=True
            )
            if ready["status"] not in {"ok", "rolled_over", "extra_added"}:
                return tr("exec_failed", lang, reason=ready["status"])
        result = await submit_attendance(
            bot,
            actor_id,
            actor_name,
            lang,
            group_name,
            lesson_day,
            marks,
            session=payload.get("session"),
        )
        if not result.get("ok", True):
            if result.get("reason") == "group_frozen" and result.get("text"):
                return str(result["text"])
            return tr("exec_failed", lang, reason=str(result.get("reason") or "failed"))
        return str(result.get("text") or "")

    if action == "to_zaxira":
        from app.handlers.students import _notify_reserve_move

        move_res = await sheets.a_move_student_to_reserve(str(payload["student_id"]))
        old_group = str(move_res.get("old_group") or group_name or "—")
        name = str(payload.get("student_name") or payload["student_id"])
        await log_audit_event(
            actor_id=actor_id,
            action=AUDIT_STUDENT_TO_RESERVE,
            target=f"{name} ({payload['student_id']}) | {old_group}",
            details=f"Talaba: {name}; Eski guruh: {old_group} (AI)",
            actor_name=actor_name,
        )
        student = move_res.get("student") or await sheets.a_get_student_by_id(str(payload["student_id"]))
        if student:
            await _notify_reserve_move(bot, student, old_group, actor_id)
        return tr("done_to_zaxira", lang, student=esc(name), group=esc(old_group))

    if action == "restore":
        from app.handlers.students import _notify_restore_from_reserve, execute_restore

        restored, note = await execute_restore(
            sheets, str(payload["student_id"]), group_name, payload.get("enroll_mode") or None, lang
        )
        name = str(restored.get("F.I.O.") or payload.get("student_name") or payload["student_id"])
        new_group = str(restored.get("Guruh") or group_name)
        await log_audit_event(
            actor_id=actor_id,
            action=AUDIT_STUDENT_RESTORED,
            target=f"{name} ({payload['student_id']}) | {new_group}",
            details=f"Talaba: {name}; Guruh: {new_group} (AI)",
            actor_name=actor_name,
        )
        await _notify_restore_from_reserve(bot, restored, new_group, actor_id)
        return tr("done_restore", lang, student=esc(name), group=esc(new_group)) + (f"\n\n{note}" if note else "")

    if action == "student_edit":
        from app.handlers.students import execute_student_field_update

        updated = await execute_student_field_update(
            str(payload["student_id"]), str(payload["field"]), str(payload["new_value"])
        )
        if not updated:
            return tr("exec_failed", lang, reason="student_not_found")
        return tr(
            "done_student_edit",
            lang,
            student=esc(str(updated.get("F.I.O.") or payload["student_name"])),
            field=esc(str(payload["field"])),
            value=esc(str(payload["new_value"])),
        )

    if action == "device_link":
        from app.handlers.students import _attach_student_device_safe, _can_manage_student_device

        student = await sheets.a_get_student_by_id(str(payload["student_id"]))
        if not student or not await _can_manage_student_device(actor_id, student):
            return tr("no_permission", lang)
        updated = await _attach_student_device_safe(
            str(payload["student_id"]), new_phone=str(payload.get("phone") or "") or None
        )
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start=stu_{payload['student_id']}"
        return tr(
            "done_device_link",
            lang,
            student=esc(str((updated or student).get("F.I.O.") or payload["student_name"])),
            link=esc(link),
        )

    if action == "student_transfer":
        from app.handlers.students import execute_student_transfer

        result = await execute_student_transfer(
            bot,
            actor_id,
            lang,
            str(payload["student_id"]),
            group_name,
            bool(payload.get("keep_in_old_group")),
            payload.get("enroll_mode") or None,
        )
        if not result.get("ok"):
            return tr("exec_failed", lang, reason="transfer_failed")
        return str(result["admin_notice"])

    if action == "student_delete":
        from app.handlers.students import execute_student_delete

        return await execute_student_delete(actor_id, actor_name, lang, str(payload["student_id"]))

    if action == "lead":
        lead_id = int(payload["lead_id"])
        lead = await get_lead(lead_id)
        changed = await mark_lead_contacted(
            lead_id, actor_id, tashkent_now_str("%d.%m.%Y %H:%M:%S")
        )
        if changed:
            try:
                await sheets.a_mark_lead_contacted(f"{lead_id}", (lead or {}).get("telegram_id"))
            except Exception:
                logger.exception("AI: could not colour lead #%s in Qiziquvchilar_Lidlar", lead_id)
        return tr("done_lead", lang, lead_id=lead_id, name=esc(str(payload.get("name") or "")))

    if action == "topic":
        from app.handlers.schedule import publish_group_topics

        await save_lesson_topic(
            group_name=group_name,
            lesson_date=str(payload["date"]),
            topic=str(payload["topic"]),
            plan=str(payload.get("plan") or ""),
            teacher_id=actor_id,
            teacher_name=actor_name,
            is_published=0,
        )
        topic_count, sent = await publish_group_topics(
            bot=bot,
            group_name=group_name,
            lesson_dates=[str(payload["date"])],
            actor_user_id=actor_id,
        )
        return tr(
            "done_topic_published",
            lang,
            group=esc(group_name),
            date=esc(str(payload["date_full"])),
            sent=sent,
        )

    if action == "group_create":
        from app.handlers.groups_info import create_group_from_data

        data = {
            "group_name": group_name,
            "teacher_chat_id": str(payload.get("teacher_chat_id") or ""),
            "teacher_label": str(payload.get("teacher_label") or ""),
            "lesson_count": int(payload["lesson_count"]),
            "selected_days": list(payload["selected_days"]),
            "lesson_time": str(payload["lesson_time"]),
            "monthly_fee": int(payload.get("monthly_fee") or 0),
            "daily_lessons": int(payload.get("daily_lessons") or 1),
        }
        if payload.get("start_date"):
            data["start_date"] = str(payload["start_date"])
        result = await create_group_from_data(bot, actor_id, lang, data)
        text = str(result.get("text") or "")
        if result.get("ok"):
            text += "\n\n" + tr("link_group_hint", lang, group=esc(group_name))
        return text

    if action == "group_update":
        from app.handlers.groups_info import (
            _broadcast_group_update,
            _rename_group_in_sqlite,
            _sync_rename_group_everywhere,
            _sync_update_group_fee,
            execute_teacher_assignment,
        )

        changes = payload["changes"]
        done: list[str] = []
        current = group_name
        if "schedule" in changes:
            await _run_schedule_change(
                bot, actor_id, actor_name, current, changes["schedule"]["old"], changes["schedule"]["new"]
            )
            done.append("🗓")
        if "fee" in changes:
            new_fee = int(changes["fee"]["new"])
            await asyncio.to_thread(_sync_update_group_fee, sheets, current, new_fee)
            await log_audit_event(
                actor_id=actor_id,
                action=AUDIT_GROUP_EDITED,
                target=current,
                details=f"AI: Oylik_Tolov_Summa: {changes['fee']['old'] or '—'} → {new_fee}",
                actor_name=actor_name,
            )
            await _broadcast_group_update(
                bot,
                sheets,
                current,
                change_items=[("Oylik_Tolov_Summa", str(changes["fee"]["old"]), str(new_fee))],
                triggered_by_user_id=actor_id,
            )
            done.append("💰")
        if "teacher" in changes:
            assign = await execute_teacher_assignment(
                bot, actor_id, actor_name, lang, str(changes["teacher"]["teacher_id"]), current
            )
            done.append("👨‍🏫" if assign["status"] != "error" else "⚠️👨‍🏫")
        if "name" in changes:
            new_name = str(changes["name"]["new"])
            await asyncio.to_thread(_sync_rename_group_everywhere, sheets, current, new_name)
            await _rename_group_in_sqlite(current, new_name)
            await database.rename_group_weekly_reminder(current, new_name)
            await log_audit_event(
                actor_id=actor_id,
                action=AUDIT_GROUP_EDITED,
                target=new_name,
                details=f"AI: Guruh_Nomi: {current} → {new_name}",
                actor_name=actor_name,
            )
            await _broadcast_group_update(
                bot,
                sheets,
                new_name,
                change_items=[("Guruh_Nomi", current, new_name)],
                triggered_by_user_id=actor_id,
            )
            current = new_name
            done.append("📝")
        return tr("done_group_update", lang, group=esc(current), parts=" ".join(done))

    if action == "group_freeze":
        from app.handlers.groups_info import freeze_result_text
        from app.services import group_freeze

        freeze = bool(payload.get("freeze", True))
        result = await group_freeze.set_group_frozen(bot, actor_id, actor_name, group_name, freeze)
        return freeze_result_text(result, freeze, lang, group_name)

    if action == "group_delete":
        from app.handlers.groups_info import execute_group_delete

        deleted, canonical = await execute_group_delete(actor_id, actor_name, group_name)
        if not deleted:
            return tr("exec_failed", lang, reason="group_not_found")
        return tr("done_group_delete", lang, group=esc(canonical))

    if action == "teacher_invite":
        from app.handlers.groups_info import create_teacher_invite_link

        link = await create_teacher_invite_link(bot, actor_id, group_name or None)
        return tr("done_teacher_invite", lang, group=esc(group_name or "—"), link=esc(link))

    if action == "teacher_assign":
        from app.handlers.groups_info import execute_teacher_assignment

        assign = await execute_teacher_assignment(
            bot, actor_id, actor_name, lang, str(payload["teacher_id"]), group_name
        )
        return str(assign["notice"])

    if action == "teacher_delete":
        from app.handlers.groups_info import execute_teacher_delete

        return await execute_teacher_delete(bot, actor_id, actor_name, lang, str(payload["teacher_id"]))

    if action in {"announcement", "homework"}:
        from app.announcements import execute_announcement
        from app.handlers.announcements import format_announcement_report

        teacher_name = await _actor_teacher_name(actor_id, role)
        target = payload.get("date")
        result = await execute_announcement(
            bot,
            actor_id,
            actor_name,
            teacher_name,
            list(payload.get("groups") or [group_name]),
            str(payload["text"]),
            mode="homework" if action == "homework" else str(payload.get("mode") or "general"),
            target_date=date.fromisoformat(str(target)) if target else None,
        )
        await delivery.report_actor(bot, actor_id, result.get("failed") or {})
        return format_announcement_report(result, lang)

    if action == "debt_notice":
        from app.announcements import send_targeted_debt_notices

        teacher_name = await _actor_teacher_name(actor_id, role)
        result = await send_targeted_debt_notices(
            bot, actor_id, actor_name, teacher_name, list(payload["student_ids"])
        )
        await delivery.report_actor(bot, actor_id, result.get("failed") or {})
        text = tr(
            "done_debt_notice",
            lang,
            students=result["students_notified"],
            parents=result["parents_notified"],
            total=result["students_notified"] + result["parents_notified"],
        )
        if result["skipped_no_debt"]:
            text += "\n" + tr("debt_notice_skipped", lang, names=esc(", ".join(result["skipped_no_debt"])))
        return text

    if action == "admin_invite":
        from app.handlers.groups_info import _create_admin_invite_record

        invite_code = secrets.token_hex(4).upper()
        await _create_admin_invite_record(invite_code, actor_id)
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start=adm_{invite_code}"
        return tr("done_admin_invite", lang, link=esc(link))

    if action == "admin_delete":
        from app.handlers.groups_info import _remove_dynamic_admin_record

        target_id = int(payload["telegram_id"])
        if target_id in ADMIN_IDS or target_id == actor_id:
            return tr("no_permission", lang)
        await _remove_dynamic_admin_record(target_id)
        try:
            from aiogram.types import ReplyKeyboardRemove
            from app.handlers.groups_info import _lt as _gi_lt

            t_lang = await database.get_user_lang(target_id)
            await bot.send_message(
                chat_id=target_id,
                text=_gi_lt("admins_removed_notify", t_lang),
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
        except Exception:
            logger.debug("removed-admin notice failed", exc_info=True)
        return tr("done_admin_delete", lang, name=esc(str(payload.get("name") or target_id)))

    if action == "attendance_clear":
        lesson_day = date.fromisoformat(str(payload["date"]))
        result = await asyncio.to_thread(
            sheets.clear_attendance_for_date, group_name, lesson_day, payload.get("session")
        )
        if not result.get("ok"):
            return tr("exec_failed", lang, reason=esc(str(result.get("reason") or "")))
        await database.upsert_group_counter(group_name, lesson_count=int(result["lesson_count"]))
        await log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_ATTENDANCE_CLEARED,
            target=f"{group_name} | {payload['date_dmy']}",
            details=f"Guruh: {group_name}; Sana: {payload['date_dmy']}; "
            f"Hisoblagich: {result['lesson_count']}",
            actor_name=actor_name,
        )
        return tr(
            "done_attendance_clear",
            lang,
            group=esc(group_name),
            date=esc(payload["date_dmy"]),
            count=int(result["lesson_count"]),
        )

    if action == "topic_delete":
        deleted = await database.delete_lesson_topic(group_name, str(payload["date"]))
        if not deleted:
            return tr("exec_failed", lang, reason="topic_not_found")
        await log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_TOPIC_DELETED,
            target=f"{group_name} | {payload['date_full']}",
            details=f"Mavzu: {payload.get('topic') or ''}",
            actor_name=actor_name,
        )
        return tr("done_topic_delete", lang, group=esc(group_name), date=esc(payload["date_full"]))

    if action == "legacy_add":
        # N months -> N chronological one-month rows (FIFO "1-eski oy" ...).
        rows = await database.add_legacy_debts_split(
            student_id=str(payload["student_id"]),
            cycle_label=str(payload["label"]),
            total_amount=int(payload["amount"]),
            months=int(payload["months"]),
            lesson_dates=str(payload.get("dates") or ""),
            student_name=str(payload.get("student_name") or ""),
            group_name=group_name,
            created_by=actor_id,
            monthly_fee=int(payload.get("monthly_fee") or 0) or None,
        )
        from app.services import debt_queue

        await debt_queue.sync_legacy_sheet(
            str(payload["student_id"]), str(payload.get("student_name") or ""), group_name
        )
        await database.sync_student_debt_everywhere(str(payload["student_id"]), reason="AI old debt added")
        await log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_LEGACY_DEBT,
            target=f"{payload['student_name']} ({payload['student_id']})",
            amount=int(payload["amount"]),
            details=(
                "Qo'shildi #" + ", #".join(str(r.get("id")) for r in rows or [])
                + f": {payload['label']}; {payload['months']} oy"
            ),
            actor_name=actor_name,
        )
        return tr(
            "done_legacy_add",
            lang,
            student=esc(str(payload["student_name"])),
            amount=_fmt_money(payload["amount"]),
        )

    if action == "legacy_edit":
        ok = await database.update_legacy_debt(int(payload["debt_id"]), **payload["changes"])
        if not ok:
            return tr("exec_failed", lang, reason="legacy_debt_not_found")
        await database.sync_student_debt_everywhere(str(payload["student_id"]), reason="AI old debt edited")
        await log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_LEGACY_DEBT,
            target=f"{payload['student_name']} ({payload['student_id']})",
            details=f"Tahrirlandi #{payload['debt_id']}: "
            + "; ".join(f"{k}: {payload['old'].get(k)} → {v}" for k, v in payload["changes"].items()),
            actor_name=actor_name,
        )
        return tr("done_legacy_edit", lang, debt_id=int(payload["debt_id"]))

    if action == "legacy_dates":
        from app.services.legacy_dates import apply_legacy_dates

        updated = await apply_legacy_dates(
            str(payload["student_id"]),
            int(payload["index"]),
            payload.get("start"),
            payload.get("end") or None,
            cascade=bool(payload.get("cascade")),
        )
        if not updated:
            return tr("exec_failed", lang, reason="legacy_debt_not_found")
        await log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_LEGACY_DEBT,
            target=f"{payload['student_name']} ({payload['student_id']})",
            details="Sanalar: " + "; ".join(
                f"#{r.get('id')} {r.get('period_start_date')} — {r.get('period_end_date')}" for r in updated
            ),
            actor_name=actor_name,
        )
        done = tr("done_legacy_dates", lang, student=esc(str(payload["student_name"])), count=len(updated))
        from app.services import debt_queue as _dq
        from app.services.fin_texts import ft as _fin_ft

        for _row in updated:
            if int(_row.get("history_synced") or 0) > 0:
                done += "\n" + _fin_ft(
                    "legacy_history_synced", lang, period=esc(_dq.legacy_dated_label(_row, lang))
                )
        return done

    if action == "legacy_delete":
        ok = await database.delete_legacy_debt(int(payload["debt_id"]))
        if not ok:
            return tr("exec_failed", lang, reason="legacy_debt_not_found")
        from app.services import debt_queue

        await debt_queue.sync_legacy_sheet(str(payload["student_id"]))
        await database.sync_student_debt_everywhere(str(payload["student_id"]), reason="AI old debt deleted")
        await log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_LEGACY_DEBT,
            target=f"{payload['student_name']} ({payload['student_id']})",
            amount=int(payload.get("amount") or 0),
            details=f"O'chirildi #{payload['debt_id']}: {payload.get('label') or ''}",
            actor_name=actor_name,
        )
        return tr("done_legacy_delete", lang, debt_id=int(payload["debt_id"]))

    if action == "lead_delete":
        lead_id = int(payload["lead_id"])
        try:
            await asyncio.to_thread(sheets.delete_lead_row, f"{lead_id}", payload.get("telegram_id"))
        except Exception:
            logger.exception("AI: could not delete lead #%s row from Qiziquvchilar_Lidlar", lead_id)
        await database.delete_lead(lead_id)
        await log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_LEAD_DELETED,
            target=f"#{lead_id} {payload.get('name') or ''}",
            details=f"Tel: {payload.get('phone') or ''}; Kurs: {payload.get('course') or ''}",
            actor_name=actor_name,
        )
        return tr("done_lead_delete", lang, lead_id=lead_id, name=esc(str(payload.get("name") or "")))

    return tr("draft_not_found", lang)
