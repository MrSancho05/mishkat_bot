"""
Texts of the FIFO old-debt settlement, 📜 To'lov tarixi and 🔗 Ota–Bola
family-link features. Pure Uzbek Latin / Cyrillic only; every customer-facing
notice ends with the official center signature.
"""

from __future__ import annotations

from typing import Any

from app.services.money_input import format_uzs

SIGNATURE = {
    "latn": "Mishkat NTM Ma'muriyati",
    "cyrl": "Мишкат НТМ Маъмурияти",
}

FT: dict[str, dict[str, str]] = {
    "latn": {
        # ---------------- FIFO lock / settlement ----------------
        "fifo_lock_notice": (
            "⚠️ Talabada {n} oylik eski qarz mavjud. "
            "Avval 1-eski oy qarzi ({summa}) yopiladi."
        ),
        "fifo_old_label": "{n}-eski oy qarzi",
        # ---------------- Old-debt dates guard / clarification ----------------
        "legacy_prefix": "Avvalgi qarz",
        "legacy_dates_missing": (
            "⚠️ Bu avvalgi qarzning sanalari (qaysi oy ekanligi) hali kiritilmagan.\n"
            "Talabaga va tarixga aniq oy/sana bilan borishi uchun avval sanalarni kiriting."
        ),
        "legacy_dates_missing_who": "👤 {student_name} — <b>{label}</b> ({amount})",
        "btn_legacy_enter_dates": "📅 Sanalarni kiritish",
        "btn_legacy_guard_cancel": "❌ Bekor qilish",
        "legacy_guard_cancelled": "❌ Bekor qilindi. To‘lov tasdiqlanmadi.",
        "legacy_dates_ready": (
            "✅ Sanalar saqlandi: <b>{period}</b>\n\n"
            "Endi to‘lovni tasdiqlang — talabaga aniq oy va sana bilan boradi."
        ),
        "btn_legacy_confirm_now": "✅ To‘lovni tasdiqlash",
        "legacy_history_synced": "🔄 To‘lov tarixi yangilandi: <b>{period}</b>",
        "btn_legacy_send_clarified": "📨 Talabaga aniqlashtirilgan tasdiq yuborish",
        "legacy_clarified_sent": "📨 Aniqlashtirilgan tasdiq yuborildi ({count} ta).",
        "legacy_clarified_none": "ℹ️ Yuborish uchun bog‘langan chat topilmadi.",
        "fifo_head_card": (
            "{notice}\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗂 Navbatdagi qarz: <b>{label}</b>\n"
            "🗓 Davr: <b>{source}</b>\n"
            "💵 Yopiladigan summa: <b>{due}</b>\n\n"
            "📋 Eski qarzlar navbati:\n{queue}"
        ),
        "fifo_queue_line": "{n}. {label} — {source}: <b>{due}</b>",
        "fifo_btn_full": "✅ {label}ni yopish ({due})",
        "fifo_btn_amount": "💵 Boshqa summa kiritish",
        "fifo_ask_amount": (
            "💵 <b>{student_name}</b> uchun to‘lov summasini kiriting.\n"
            "Summa eng eski qarzdan boshlab navbat bilan yopiladi.\n"
            "Jami eski qarz: <b>{old_sum}</b>"
        ),
        "fifo_done_title": "✅ <b>To‘lov navbat bilan qabul qilindi</b>",
        "fifo_done_line": "• {label} ({source}): <b>{applied}</b> — {state}",
        "fifo_state_closed": "yopildi",
        "fifo_closed_line": "✅ <b>Eski qarz yopildi</b>\n",
        "fifo_period_lines": "🗓 Oy(lar): <b>{months}</b>\n📅 <b>{phrase}</b>",
        "fifo_period_none": "📅 Sana kiritilmagan",
        "fifo_revert_notice": (
            "↩️ <b>Eski qarz to‘lovi bekor qilindi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗂 Qarz: <b>{label}</b>\n"
            "{period_lines}"
            "💵 Summa: <b>{applied}</b>\n"
            "🕒 Sana va vaqt: <b>{when}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "fifo_state_partial": "qisman, qoldi {remaining}",
        "fifo_done_rest": "📋 Qolgan eski qarz: <b>{count} oy</b>, <b>{summa}</b>",
        "fifo_done_rest_zero": "🔓 Eski qarzlar to‘liq yopildi. Joriy oy to‘lovi endi ochiq.",
        "fifo_done_leftover": "💰 Ortiqcha summa (qarzdan ko‘p): <b>{summa}</b>",
        "fifo_failed": "❌ To‘lovni yozib bo‘lmadi. Keyinroq qayta urinib ko‘ring.",
        "fifo_no_debt": "✅ Talabada yopilmagan qarz yo‘q.",
        "fifo_receipt": (
            "🧾 <b>Eski qarz bo‘yicha to‘lov qabul qilindi</b>\n"
            "{closed_line}\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗂 Yopilgan qarz: <b>{label}</b> ({source})\n"
            "{period_lines}"
            "💵 Ushlab qolingan summa: <b>{applied}</b>\n"
            "📌 Holat: <b>{state}</b>\n"
            "🕒 Sana va vaqt: <b>{when}</b>\n\n"
            "📋 Qolgan eski qarz: <b>{count} oy</b>, <b>{summa}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        # ---------------- Payment history ----------------
        "hist_btn_admin": "📜 To‘lov tarixi",
        "hist_btn_mine": "📜 To‘lov tarixim",
        "hist_btn_child": "📜 {name}: to‘lov tarixi",
        "hist_title": "📜 <b>To‘lov tarixi — {student_name}</b>",
        "hist_group": "📚 Guruh: <b>{group}</b>",
        "hist_empty": "Hozircha tasdiqlangan to‘lovlar yo‘q.",
        "hist_line": "{n}. 🕒 <b>{when}</b> — <b>{amount}</b>\n    🗂 {period}\n    ✍️ {by} ({role})",
        "hist_total": "💰 Jami to‘langan: <b>{total}</b>",
        "hist_page": "📄 Sahifa {page}/{pages}",
        "hist_prev": "⬅️ Oldingi",
        "hist_next": "Keyingi ➡️",
        "hist_back": "⬅️ Talaba kartasiga",
        "hist_denied": "⛔️ Bu tarixni ko‘rishga ruxsat yo‘q.",
        "hist_revert_label": "↩️ Bekor qilindi: {period}",
        "hist_span_line": "    {icon} {amount} | {span} | Tasdiqlandi: {when}",
        "role_admin": "Admin",
        "role_teacher": "Ustoz",
        "role_system": "Tizim",
        # ---------------- Family links ----------------
        "fam_btn_link": "🔗 Qarindoshiga biriktirish",
        "fam_btn_later": "✅ Tayyor (Keyinroq)",
        "fam_btn_manage": "✏️ Qarindoshlik rolini o‘zgartirish / Uzish",
        "fam_btn_change": "✏️ Rolni o‘zgartirish",
        "fam_btn_unlink": "🗑 Uzish",
        "fam_btn_cancel": "❌ Bekor qilish",
        "fam_btn_back": "⬅️ Orqaga",
        "fam_btn_custom": "✍️ Boshqa",
        "fam_after_add": (
            "🔗 Yangi talabani bot foydalanuvchisi bo‘lgan qarindoshiga biriktirasizmi?\n"
            "Shunda qarindoshi uning qarzlari va to‘lovlarini o‘z menyusida ko‘radi."
        ),
        "fam_pick_student": "👤 Qaysi talabani biriktiramiz?",
        "fam_search_prompt": (
            "🔎 <b>{student_name}</b> kimga biriktirilsin?\n"
            "Botdagi Talaba yoki Ota-onaning ismi, telefoni yoki ID raqamini yozing."
        ),
        "fam_search_results": "👥 Topilgan bot foydalanuvchilari — birini tanlang:",
        "fam_search_none": "🔎 Hech kim topilmadi. Boshqa ism, telefon yoki ID yozing.",
        "fam_pick_relation": (
            "👨‍👩‍👦 <b>{student_name}</b> — <b>{target_name}</b> uchun kim bo‘ladi?"
        ),
        "fam_custom_prompt": "✍️ Qarindoshlik rolini yozing (masalan: Amakisi, Xolasi, Buvisi):",
        "fam_custom_invalid": "❌ Rol 2–30 belgidan iborat bo‘lishi kerak. Qayta yozing:",
        "fam_linked": (
            "✅ <b>{student_name}</b> — <b>{target_name}</b>ning <b>{relation}</b> "
            "sifatida biriktirildi."
        ),
        "fam_updated": "✅ Qarindoshlik roli yangilandi: <b>{student_name}</b> — <b>{relation}</b>.",
        "fam_unlinked": "🗑 Bog‘lanish uzildi: <b>{student_name}</b> ↔ <b>{target_name}</b>.",
        "fam_links_title": "🔗 <b>{student_name}</b> — biriktirilgan qarindoshlar:",
        "fam_links_line": "• {target_name} — <b>{relation}</b>",
        "fam_links_none": "Hali hech kimga biriktirilmagan.",
        "fam_later_done": "✅ Tayyor. Talabani keyinroq kartasidan biriktirishingiz mumkin.",
        "fam_target_notice": (
            "🔗 <b>Qarindoshingiz biriktirildi</b>\n\n"
            "{title} endi sizning menyuyingizda ko‘rinadi: qarzlari, to‘lovlari va "
            "eslatmalari sizga alohida yuboriladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "fam_view_own": "👤 Sizning qarzingiz ({name}): <b>{summa}</b>",
        "fam_view_rel": "{icon} {title}: <b>{summa}</b>",
        "fam_view_total": "💰 Jami oilaviy qarzdorlik: <b>{summa}</b>",
        "fam_view_header": "👨‍👩‍👦 <b>Oilaviy qarzlar</b>",
        "fam_view_detail": "    🗂 {lines}",
        "fam_notice_fee": (
            "🔔 <b>{title}: yangi oy to‘lovi hisoblandi</b>\n\n"
            "👤 {name}\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 Davr: <b>{period}</b>\n"
            "{details}"
            "💵 Summa: <b>{summa}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "fam_notice_reminder": (
            "🔔 <b>{title}: qarzdorlik eslatmasi</b>\n\n"
            "👤 {name}\n"
            "📚 Guruh: <b>{group}</b>\n"
            "❗️ Qarz: <b>{summa}</b>\n"
            "{details}\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "fam_notice_old_closed": (
            "✅ <b>{title}: eski qarz yopildi</b>\n\n"
            "👤 {name}\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗂 Davr: <b>{period}</b>\n"
            "💵 To‘langan summa: <b>{summa}</b>\n"
            "🕒 Tasdiqlangan vaqt: <b>{when}</b>\n"
            "{details}\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "fam_notice_revert": (
            "↩️ <b>{title}: to‘lov bekor qilindi</b>\n\n"
            "👤 {name}\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗂 Davr: <b>{period}</b>\n"
            "💵 Summa: <b>{summa}</b>\n"
            "🕒 Sana va vaqt: <b>{when}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "fam_notice_cycle_start": (
            "📢 <b>{title}: yangi o‘quv oyi boshlandi</b>\n\n"
            "👤 {name}\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 Davr: <b>{period}</b>\n"
            "{details}\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "fam_notice_payment": (
            "✅ <b>{title}: to‘lov tasdiqlandi</b>\n\n"
            "👤 {name}\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗂 Davr: <b>{period}</b>\n"
            "💵 Summa: <b>{summa}</b>\n"
            "🕒 Sana va vaqt: <b>{when}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "fam_denied": "⛔️ Bu amal faqat Admin uchun.",
        "fam_not_found": "❌ Talaba yoki foydalanuvchi topilmadi.",
    },
    "cyrl": {
        "fifo_lock_notice": (
            "⚠️ Талабада {n} ойлик эски қарз мавжуд. "
            "Аввал 1-эски ой қарзи ({summa}) ёпилади."
        ),
        "fifo_old_label": "{n}-эски ой қарзи",
        "legacy_prefix": "Аввалги қарз",
        "legacy_dates_missing": (
            "⚠️ Бу аввалги қарзнинг саналари (қайси ой эканлиги) ҳали киритилмаган.\n"
            "Талабага ва тарихга аниқ ой/сана билан бориши учун аввал саналарни киритинг."
        ),
        "legacy_dates_missing_who": "👤 {student_name} — <b>{label}</b> ({amount})",
        "btn_legacy_enter_dates": "📅 Саналарни киритиш",
        "btn_legacy_guard_cancel": "❌ Бекор қилиш",
        "legacy_guard_cancelled": "❌ Бекор қилинди. Тўлов тасдиқланмади.",
        "legacy_dates_ready": (
            "✅ Саналар сақланди: <b>{period}</b>\n\n"
            "Энди тўловни тасдиқланг — талабага аниқ ой ва сана билан боради."
        ),
        "btn_legacy_confirm_now": "✅ Тўловни тасдиқлаш",
        "legacy_history_synced": "🔄 Тўлов тарихи янгиланди: <b>{period}</b>",
        "btn_legacy_send_clarified": "📨 Талабага аниқлаштирилган тасдиқ юбориш",
        "legacy_clarified_sent": "📨 Аниқлаштирилган тасдиқ юборилди ({count} та).",
        "legacy_clarified_none": "ℹ️ Юбориш учун боғланган чат топилмади.",
        "fifo_head_card": (
            "{notice}\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗂 Навбатдаги қарз: <b>{label}</b>\n"
            "🗓 Давр: <b>{source}</b>\n"
            "💵 Ёпиладиган сумма: <b>{due}</b>\n\n"
            "📋 Эски қарзлар навбати:\n{queue}"
        ),
        "fifo_queue_line": "{n}. {label} — {source}: <b>{due}</b>",
        "fifo_btn_full": "✅ {label}ни ёпиш ({due})",
        "fifo_btn_amount": "💵 Бошқа сумма киритиш",
        "fifo_ask_amount": (
            "💵 <b>{student_name}</b> учун тўлов суммасини киритинг.\n"
            "Сумма энг эски қарздан бошлаб навбат билан ёпилади.\n"
            "Жами эски қарз: <b>{old_sum}</b>"
        ),
        "fifo_done_title": "✅ <b>Тўлов навбат билан қабул қилинди</b>",
        "fifo_done_line": "• {label} ({source}): <b>{applied}</b> — {state}",
        "fifo_state_closed": "ёпилди",
        "fifo_closed_line": "✅ <b>Эски қарз ёпилди</b>\n",
        "fifo_period_lines": "🗓 Ой(лар): <b>{months}</b>\n📅 <b>{phrase}</b>",
        "fifo_period_none": "📅 Сана киритилмаган",
        "fifo_revert_notice": (
            "↩️ <b>Эски қарз тўлови бекор қилинди</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗂 Қарз: <b>{label}</b>\n"
            "{period_lines}"
            "💵 Сумма: <b>{applied}</b>\n"
            "🕒 Сана ва вақт: <b>{when}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "fifo_state_partial": "қисман, қолди {remaining}",
        "fifo_done_rest": "📋 Қолган эски қарз: <b>{count} ой</b>, <b>{summa}</b>",
        "fifo_done_rest_zero": "🔓 Эски қарзлар тўлиқ ёпилди. Жорий ой тўлови энди очиқ.",
        "fifo_done_leftover": "💰 Ортиқча сумма (қарздан кўп): <b>{summa}</b>",
        "fifo_failed": "❌ Тўловни ёзиб бўлмади. Кейинроқ қайта уриниб кўринг.",
        "fifo_no_debt": "✅ Талабада ёпилмаган қарз йўқ.",
        "fifo_receipt": (
            "🧾 <b>Эски қарз бўйича тўлов қабул қилинди</b>\n"
            "{closed_line}\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗂 Ёпилган қарз: <b>{label}</b> ({source})\n"
            "{period_lines}"
            "💵 Ушлаб қолинган сумма: <b>{applied}</b>\n"
            "📌 Ҳолат: <b>{state}</b>\n"
            "🕒 Сана ва вақт: <b>{when}</b>\n\n"
            "📋 Қолган эски қарз: <b>{count} ой</b>, <b>{summa}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "hist_btn_admin": "📜 Тўлов тарихи",
        "hist_btn_mine": "📜 Тўлов тарихим",
        "hist_btn_child": "📜 {name}: тўлов тарихи",
        "hist_title": "📜 <b>Тўлов тарихи — {student_name}</b>",
        "hist_group": "📚 Гуруҳ: <b>{group}</b>",
        "hist_empty": "Ҳозирча тасдиқланган тўловлар йўқ.",
        "hist_line": "{n}. 🕒 <b>{when}</b> — <b>{amount}</b>\n    🗂 {period}\n    ✍️ {by} ({role})",
        "hist_total": "💰 Жами тўланган: <b>{total}</b>",
        "hist_page": "📄 Саҳифа {page}/{pages}",
        "hist_prev": "⬅️ Олдинги",
        "hist_next": "Кейинги ➡️",
        "hist_back": "⬅️ Талаба картасига",
        "hist_denied": "⛔️ Бу тарихни кўришга рухсат йўқ.",
        "hist_revert_label": "↩️ Бекор қилинди: {period}",
        "hist_span_line": "    {icon} {amount} | {span} | Тасдиқланди: {when}",
        "role_admin": "Админ",
        "role_teacher": "Устоз",
        "role_system": "Тизим",
        "fam_btn_link": "🔗 Қариндошига бириктириш",
        "fam_btn_later": "✅ Тайёр (Кейинроқ)",
        "fam_btn_manage": "✏️ Қариндошлик ролини ўзгартириш / Узиш",
        "fam_btn_change": "✏️ Ролни ўзгартириш",
        "fam_btn_unlink": "🗑 Узиш",
        "fam_btn_cancel": "❌ Бекор қилиш",
        "fam_btn_back": "⬅️ Орқага",
        "fam_btn_custom": "✍️ Бошқа",
        "fam_after_add": (
            "🔗 Янги талабани бот фойдаланувчиси бўлган қариндошига бириктирасизми?\n"
            "Шунда қариндоши унинг қарзлари ва тўловларини ўз менюсида кўради."
        ),
        "fam_pick_student": "👤 Қайси талабани бириктирамиз?",
        "fam_search_prompt": (
            "🔎 <b>{student_name}</b> кимга бириктирилсин?\n"
            "Ботдаги Талаба ёки Ота-онанинг исми, телефони ёки ИД рақамини ёзинг."
        ),
        "fam_search_results": "👥 Топилган бот фойдаланувчилари — бирини танланг:",
        "fam_search_none": "🔎 Ҳеч ким топилмади. Бошқа исм, телефон ёки ИД ёзинг.",
        "fam_pick_relation": (
            "👨‍👩‍👦 <b>{student_name}</b> — <b>{target_name}</b> учун ким бўлади?"
        ),
        "fam_custom_prompt": "✍️ Қариндошлик ролини ёзинг (масалан: Амакиси, Холаси, Бувиси):",
        "fam_custom_invalid": "❌ Рол 2–30 белгидан иборат бўлиши керак. Қайта ёзинг:",
        "fam_linked": (
            "✅ <b>{student_name}</b> — <b>{target_name}</b>нинг <b>{relation}</b> "
            "сифатида бириктирилди."
        ),
        "fam_updated": "✅ Қариндошлик роли янгиланди: <b>{student_name}</b> — <b>{relation}</b>.",
        "fam_unlinked": "🗑 Боғланиш узилди: <b>{student_name}</b> ↔ <b>{target_name}</b>.",
        "fam_links_title": "🔗 <b>{student_name}</b> — бириктирилган қариндошлар:",
        "fam_links_line": "• {target_name} — <b>{relation}</b>",
        "fam_links_none": "Ҳали ҳеч кимга бириктирилмаган.",
        "fam_later_done": "✅ Тайёр. Талабани кейинроқ картасидан бириктиришингиз мумкин.",
        "fam_target_notice": (
            "🔗 <b>Қариндошингиз бириктирилди</b>\n\n"
            "{title} энди сизнинг менюингизда кўринади: қарзлари, тўловлари ва "
            "эслатмалари сизга алоҳида юборилади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "fam_view_own": "👤 Сизнинг қарзингиз ({name}): <b>{summa}</b>",
        "fam_view_rel": "{icon} {title}: <b>{summa}</b>",
        "fam_view_total": "💰 Жами оилавий қарздорлик: <b>{summa}</b>",
        "fam_view_header": "👨‍👩‍👦 <b>Оилавий қарзлар</b>",
        "fam_view_detail": "    🗂 {lines}",
        "fam_notice_fee": (
            "🔔 <b>{title}: янги ой тўлови ҳисобланди</b>\n\n"
            "👤 {name}\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Давр: <b>{period}</b>\n"
            "{details}"
            "💵 Сумма: <b>{summa}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "fam_notice_reminder": (
            "🔔 <b>{title}: қарздорлик эслатмаси</b>\n\n"
            "👤 {name}\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "❗️ Қарз: <b>{summa}</b>\n"
            "{details}\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "fam_notice_old_closed": (
            "✅ <b>{title}: эски қарз ёпилди</b>\n\n"
            "👤 {name}\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗂 Давр: <b>{period}</b>\n"
            "💵 Тўланган сумма: <b>{summa}</b>\n"
            "🕒 Тасдиқланган вақт: <b>{when}</b>\n"
            "{details}\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "fam_notice_revert": (
            "↩️ <b>{title}: тўлов бекор қилинди</b>\n\n"
            "👤 {name}\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗂 Давр: <b>{period}</b>\n"
            "💵 Сумма: <b>{summa}</b>\n"
            "🕒 Сана ва вақт: <b>{when}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "fam_notice_cycle_start": (
            "📢 <b>{title}: янги ўқув ойи бошланди</b>\n\n"
            "👤 {name}\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Давр: <b>{period}</b>\n"
            "{details}\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "fam_notice_payment": (
            "✅ <b>{title}: тўлов тасдиқланди</b>\n\n"
            "👤 {name}\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗂 Давр: <b>{period}</b>\n"
            "💵 Сумма: <b>{summa}</b>\n"
            "🕒 Сана ва вақт: <b>{when}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "fam_denied": "⛔️ Бу амал фақат Админ учун.",
        "fam_not_found": "❌ Талаба ёки фойдаланувчи топилмади.",
    },
}


class _Safe(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def ft(key: str, lang: str = "latn", **kwargs: Any) -> str:
    table = FT.get(lang) or FT["latn"]
    template = table.get(key) or FT["latn"].get(key, key)
    return template.format_map(_Safe(kwargs)) if kwargs else template


def money(amount: Any, lang: str = "latn") -> str:
    return format_uzs(int(amount or 0), lang)


# ----------------------------------------------------------------------
# Relationship labels (Ota–Bola family links)
# ----------------------------------------------------------------------

# key -> (latn label, cyrl label, latn possessive, cyrl possessive, icon)
RELATIONS: dict[str, tuple[str, str, str, str, str]] = {
    "otasi": ("Otasi", "Отаси", "Otangiz", "Отангиз", "👨‍👦"),
    "onasi": ("Onasi", "Онаси", "Onangiz", "Онангиз", "👩‍👦"),
    "akasi": ("Akasi", "Акаси", "Akangiz", "Акангиз", "🧑‍🤝‍🧑"),
    "ukasi": ("Ukasi", "Укаси", "Ukangiz", "Укангиз", "🧑‍🤝‍🧑"),
    "opasi": ("Opasi", "Опаси", "Opangiz", "Опангиз", "👭"),
    "singlisi": ("Singlisi", "Синглиси", "Singlingiz", "Синглингиз", "👭"),
    "turmush": (
        "Turmush o'rtog'i", "Турмуш ўртоғи",
        "Turmush o'rtog'ingiz", "Турмуш ўртоғингиз", "💍",
    ),
}
RELATION_ORDER = ("otasi", "onasi", "akasi", "ukasi", "opasi", "singlisi", "turmush")

# Free text ("otasi sifatida", "amakisi qil") -> preset key.
RELATION_ALIASES: dict[str, str] = {
    "ota": "otasi", "otasi": "otasi", "dada": "otasi", "dadasi": "otasi",
    "ona": "onasi", "onasi": "onasi", "oyi": "onasi", "oyisi": "onasi", "ayasi": "onasi",
    "aka": "akasi", "akasi": "akasi",
    "uka": "ukasi", "ukasi": "ukasi",
    "opa": "opasi", "opasi": "opasi",
    "singil": "singlisi", "singlisi": "singlisi",
    "turmush": "turmush", "turmush o'rtog'i": "turmush", "turmush ortogi": "turmush",
    "eri": "turmush", "xotini": "turmush", "rafiqasi": "turmush",
}


def resolve_relation(text: str) -> tuple[str, str]:
    """'Otasi' / 'отаси' / 'amakisi' -> (key, custom label or '')."""
    from app.services.uz_script import cyrillic_to_latin

    raw = str(text or "").strip()
    norm = cyrillic_to_latin(raw).lower().replace("‘", "'").replace("’", "'").replace("`", "'")
    norm = norm.replace(" sifatida", "").replace(" qilib", "").strip(" .!")
    if norm in RELATIONS:
        return norm, ""
    if norm in RELATION_ALIASES:
        return RELATION_ALIASES[norm], ""
    for alias, key in RELATION_ALIASES.items():
        if norm.startswith(alias + " ") or norm == alias:
            return key, ""
    label = raw[:30].strip()
    if label:
        label = label[0].upper() + label[1:]
    return "other", label


def relation_label(key: str, custom: str, lang: str = "latn") -> str:
    """'Otasi' / 'Отаси' or the custom label in the reader's script."""
    preset = RELATIONS.get(key)
    if preset:
        return preset[1] if lang == "cyrl" else preset[0]
    from app.services.uz_script import cyrillic_to_latin, latin_to_cyrillic

    text = str(custom or "").strip() or ("Қариндоши" if lang == "cyrl" else "Qarindoshi")
    return latin_to_cyrillic(text) if lang == "cyrl" else cyrillic_to_latin(text)


def relation_title(key: str, custom: str, name: str, lang: str = "latn") -> str:
    """'Otangizning qarzi (Otabek)' style title: possessive for presets,
    '{Custom_Role} ({Name})' for custom roles."""
    preset = RELATIONS.get(key)
    if preset:
        poss = preset[3] if lang == "cyrl" else preset[2]
        return f"{poss} ({name})"
    return f"{relation_label(key, custom, lang)} ({name})"


def relation_debt_title(key: str, custom: str, name: str, lang: str = "latn") -> str:
    """'👨‍👦 Otangizning qarzi (Otabek)' header used in the payments view."""
    preset = RELATIONS.get(key)
    if preset:
        poss = preset[3] if lang == "cyrl" else preset[2]
        suffix = "нинг қарзи" if lang == "cyrl" else "ning qarzi"
        return f"{poss}{suffix} ({name})"
    return f"{relation_label(key, custom, lang)} ({name})"


def relation_icon(key: str) -> str:
    preset = RELATIONS.get(key)
    return preset[4] if preset else "👤"


def role_name(role: str, lang: str = "latn") -> str:
    key = {
        "admin": "role_admin", "админ": "role_admin",
        "teacher": "role_teacher", "ustoz": "role_teacher", "устоз": "role_teacher",
    }.get(str(role or "").strip().lower())
    if key:
        return ft(key, lang)
    return str(role or "") or ft("role_system", lang)
