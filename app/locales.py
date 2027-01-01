import re
from typing import Any, Optional

MONTHS_UPPER_LATN: dict[int, str] = {
    1: "YANVAR",
    2: "FEVRAL",
    3: "MART",
    4: "APREL",
    5: "MAY",
    6: "IYUN",
    7: "IYUL",
    8: "AVGUST",
    9: "SENTABR",
    10: "OKTABR",
    11: "NOYABR",
    12: "DEKABR",
}

MONTHS_UZ: dict[str, dict[int, str]] = {
    "latn": {
        1: "Yanvar",
        2: "Fevral",
        3: "Mart",
        4: "Aprel",
        5: "May",
        6: "Iyun",
        7: "Iyul",
        8: "Avgust",
        9: "Sentabr",
        10: "Oktabr",
        11: "Noyabr",
        12: "Dekabr",
    },
    "cyrl": {
        1: "Январь",
        2: "Февраль",
        3: "Март",
        4: "Апрель",
        5: "Май",
        6: "Июнь",
        7: "Июль",
        8: "Август",
        9: "Сентябрь",
        10: "Октябрь",
        11: "Ноябрь",
        12: "Декабрь",
    },
}

WEEKDAYS_SHORT: dict[str, dict[int, str]] = {
    "latn": {
        0: "Dush",
        1: "Sesh",
        2: "Chor",
        3: "Pay",
        4: "Jum",
        5: "Shan",
        6: "Yak",
    },
    "cyrl": {
        0: "Душ",
        1: "Сеш",
        2: "Чор",
        3: "Пай",
        4: "Жум",
        5: "Шан",
        6: "Як",
    },
}

WEEKDAYS_FULL: dict[str, dict[int, str]] = {
    "latn": {
        0: "Dushanba",
        1: "Seshanba",
        2: "Chorshanba",
        3: "Payshanba",
        4: "Juma",
        5: "Shanba",
        6: "Yakshanba",
    },
    "cyrl": {
        0: "Душанба",
        1: "Сешанба",
        2: "Чоршанба",
        3: "Пайшанба",
        4: "Жума",
        5: "Шанба",
        6: "Якшанба",
    },
}

_WEEKDAY_TOKEN_TO_IDX: dict[str, int] = {
    "dush": 0,
    "du": 0,
    "dushanba": 0,
    "душ": 0,
    "ду": 0,
    "душанба": 0,
    "mon": 0,
    "monday": 0,
    "пн": 0,
    "понедельник": 0,
    "sesh": 1,
    "se": 1,
    "seshanba": 1,
    "сеш": 1,
    "се": 1,
    "сешанба": 1,
    "tue": 1,
    "tuesday": 1,
    "вт": 1,
    "вторник": 1,
    "chor": 2,
    "cho": 2,
    "ch": 2,
    "chorshanba": 2,
    "чор": 2,
    "чо": 2,
    "ч": 2,
    "чоршанба": 2,
    "wed": 2,
    "wednesday": 2,
    "ср": 2,
    "среда": 2,
    "pay": 3,
    "pa": 3,
    "payshanba": 3,
    "пай": 3,
    "па": 3,
    "пайшанба": 3,
    "thu": 3,
    "thursday": 3,
    "чт": 3,
    "четверг": 3,
    "jum": 4,
    "ju": 4,
    "juma": 4,
    "жум": 4,
    "жу": 4,
    "жума": 4,
    "fri": 4,
    "friday": 4,
    "пт": 4,
    "пятница": 4,
    "shan": 5,
    "sha": 5,
    "sh": 5,
    "shanba": 5,
    "шан": 5,
    "ша": 5,
    "ш": 5,
    "шанба": 5,
    "sat": 5,
    "saturday": 5,
    "сб": 5,
    "суббота": 5,
    "yak": 6,
    "ya": 6,
    "yakshanba": 6,
    "як": 6,
    "я": 6,
    "якшанба": 6,
    "sun": 6,
    "sunday": 6,
    "вс": 6,
    "воскресенье": 6,
}

FIELD_LABELS: dict[str, dict[str, str]] = {
    "latn": {
        "Guruh_Nomi": "Guruh nomi",
        "Oylik_Dars_Soni": "Oylik darslar soni",
        "Dars_Kunlari": "Dars kunlari",
        "Dars_Vaqti": "Dars vaqti",
        "Tolov_Summasi": "Oylik to'lov summasi",
        "Oylik_Tolov_Summa": "Oylik to'lov summasi",
        "Guruh_TG_Chat_ID": "Guruh Telegram kanali/guruhi",
        "Boshlanish_Sanasi": "Boshlanish sanasi",
        "Kunlik_Dars_Soni": "Kunlik darslar soni",
        "Ustoz_ID": "Ustoz",
        "Ustoz": "Ustoz",
    },
    "cyrl": {
        "Guruh_Nomi": "Гуруҳ номи",
        "Oylik_Dars_Soni": "Ойлик дарслар сони",
        "Dars_Kunlari": "Дарс кунлари",
        "Dars_Vaqti": "Дарс вақти",
        "Tolov_Summasi": "Ойлик тўлов суммаси",
        "Oylik_Tolov_Summa": "Ойлик тўлов суммаси",
        "Guruh_TG_Chat_ID": "Гуруҳ Telegram канали/гуруҳи",
        "Boshlanish_Sanasi": "Бошланиш санаси",
        "Kunlik_Dars_Soni": "Кунлик дарслар сони",
        "Ustoz_ID": "Устоз",
        "Ustoz": "Устоз",
    },
}

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        # Language selection
        "choose_language": (
            "O‘zingizga qulay bo‘lgan tilni tanlang / "
            "Ўзингизга қулай бўлган тилни танланг:"
        ),
        "btn_lang_latn": "🇺🇿 O'zbekcha",
        "btn_lang_cyrl": "🇺🇿 Ўзбекча",
        "lang_saved": "✅ Til muvaffaqiyatli tanlandi: O'zbekcha (Lotin).",
        "btn_change_lang": "🌐 Til",
        "self_marker": "(siz)",

        # FSM Lock Middleware
        "fsm_cancelled": "❌ Joriy jarayon bekor qilindi.",

        # Roles & welcome
        "role_admin": "Admin",
        "role_teacher": "Ustoz",
        "role_student": "Talaba",
        "role_parent": "Ota-ona",
        "role_observer": "👁 Kuzatuvchi",
        "menu_observer_status": "📊 Kuzatuv holati",
        "btn_admin_observers": "👁 Kuzatuvchilar",
        "observer_mirror_header": "👁 Kuzatuvchi nusxasi | {role}: {name} ({chat_id})",
        "observer_digest_header": "👁 Kuzatuvchi nusxasi | Guruh: {group} ({count} ta talabaga yuborildi)",
        "kb_refreshed_notice": "🔄 Bot yangilandi — pastki tugmalar yangi holatga moslashtirildi.",
        "observer_mirror_edited": "✏️ Tahrirlangan xabar",
        "observer_mirror_media": "📎 Media xabar",
        "observer_readonly": (
            "👁 Siz <b>Kuzatuvchi</b> rejimidasiz: bu rol faqat o‘qish uchun.\n"
            "Ustoz, talaba va ota-onalarga yuborilgan xabarlar nusxasi sizga avtomatik keladi.\n"
            "Mavjud bo‘limlar: «📊 Bugun» va «📈 Hisobotlar»."
        ),
        "observer_welcome": (
            "Assalomu alaykum, <b>{name}</b>!\n"
            "Siz tizimga <b>👁 Kuzatuvchi</b> sifatida kirdingiz.\n\n"
            "Ustoz, talaba va ota-onalarga yuboriladigan barcha shaxsiy xabarlarning "
            "nusxasi sizga avtomatik yuboriladi. Bu rol faqat o‘qish uchun."
        ),
        "observer_status": (
            "📊 <b>Kuzatuv holati</b>\n\n"
            "👤 Rol: <b>👁 Kuzatuvchi</b>\n"
            "✅ Holat: <b>faol</b>\n"
            "📅 Qo‘shilgan sana: <b>{since}</b>\n"
            "👁 Faol kuzatuvchilar: <b>{count}</b>\n"
            "📨 Bugun olingan nusxalar: <b>{today}</b>\n"
            "🗂 Jami olingan nusxalar: <b>{total}</b>\n\n"
            "🔎 Kuzatiladigan rollar: Ustoz, Talaba, Ota-ona\n"
            "🚫 Kuzatilmaydi: Admin xabarlari va guruh chatlari"
        ),
        "observer_link_invalid": "❌ Kuzatuvchi havolasi yaroqsiz yoki allaqachon ishlatilgan.",
        "observer_admin_cannot": "⚠️ Admin hisobini kuzatuvchi qilib bo‘lmaydi.",
        "observer_admin_joined": (
            "👁 <b>Yangi kuzatuvchi qo‘shildi</b>\n\n"
            "👤 {name}\n🆔 <code>{tg_id}</code>"
        ),
        "observer_removed_notice": (
            "ℹ️ Sizning <b>👁 Kuzatuvchi</b> rolingiz bekor qilindi. "
            "Endi xabarlar nusxasi sizga yuborilmaydi."
        ),
        "observer_assigned_notice": (
            "👁 Siz admin tomonidan <b>Kuzatuvchi</b> etib tayinlandingiz.\n"
            "Menyuni ochish uchun /start bosing."
        ),
        "observers_panel_title": "👁 <b>Kuzatuvchilar</b>",
        "observers_panel_empty": "Hozircha faol kuzatuvchi yo‘q.",
        "observers_panel_hint": (
            "Kuzatuvchilar Ustoz, Talaba va Ota-onalarga yuborilgan shaxsiy xabarlarning "
            "nusxasini oladi (Admin xabarlari va guruhlar bundan mustasno)."
        ),
        "btn_observer_invite": "🔗 Taklif havolasi",
        "btn_observer_assign": "➕ ID orqali tayinlash",
        "btn_observer_remove": "🗑 {name}",
        "observer_invite_link": (
            "🔗 <b>Kuzatuvchi taklif havolasi</b> (bir martalik):\n\n"
            "<code>{link}</code>\n\n"
            "Havolani kuzatuvchiga yuboring. U havolani ochgach, avtomatik ravishda "
            "👁 Kuzatuvchi sifatida ro‘yxatdan o‘tadi."
        ),
        "observer_assign_prompt": (
            "🆔 Kuzatuvchi qilinadigan foydalanuvchining Telegram ID raqamini yuboring.\n"
            "Foydalanuvchi avval botga /start bosgan bo‘lishi kerak."
        ),
        "observer_assign_bad_id": "⚠️ Telegram ID faqat raqamlardan iborat bo‘lishi kerak.",
        "observer_assigned_ok": "✅ <b>{name}</b> (<code>{tg_id}</code>) kuzatuvchi etib tayinlandi.",
        "observer_removed_ok": "✅ <b>{name}</b> kuzatuvchilar ro‘yxatidan olib tashlandi.",
        "observer_not_found": "⚠️ Bunday faol kuzatuvchi topilmadi.",
        "observer_no_permission": "⛔️ Bu bo‘lim faqat adminlar uchun.",
        "welcome_menu": (
            "Assalomu alaykum, <b>{name}</b>!\n"
            "Siz tizimga <b>{role}</b> sifatida kirdingiz.\n"
            "Kerakli bo‘limni tanlang:"
        ),
        "welcome_menu_parent": (
            "Assalomu alaykum, <b>{name}</b>!\n"
            "👨‍👩‍👧 Siz Ota-ona sifatida tizimga kirdingiz!\n"
            "Kerakli bo‘limni tanlang:"
        ),
        "profile_role_pick": (
            "🔄 <b>Otasi / Onasi rolini almashtirish</b>\n\n"
            "Hozirgi rolingiz: <b>{current_role}</b>\n"
            "Yangi rolni tanlang:"
        ),
        "profile_role_same": "ℹ️ Siz allaqachon <b>{role}</b> sifatida ro‘yxatdan o‘tgansiz.",
        "profile_role_switched": (
            "✅ Rolingiz <b>{role}</b> ga o‘zgartirildi.\n"
            "Barcha farzandlaringiz bo‘yicha ma'lumotlar yangilandi."
        ),
        "unregistered_user": (
            "Assalomu alaykum!\n"
            "Sizning hisobingiz hali tizimga bog‘lanmagan.\n"
            "Iltimos, ustozingiz yoki o‘quv markazi administratori yuborgan "
            "maxsus taklif havolasi orqali kiring."
        ),

        # Strict Role Lock & Admin Role-Change Request
        "role_lock_warning": (
            "⚠️ Siz tizimda «{current_role}» sifatida ro'yxatdan o'tgansiz. "
            "Boshqa rolga o'tish uchun avval eski rolingiz bekor qilinishi kerak."
        ),
        "btn_request_role_change": "📨 So'rov yuborish",
        "role_change_request_sent": (
            "✅ Rolni o'zgartirish bo'yicha so'rovingiz adminga yuborildi. "
            "Tasdiqlanishini kuting."
        ),
        "role_change_admin_card": (
            "🔄 <b>Rolni o'zgartirish so'rovi</b>\n\n"
            "👤 Foydalanuvchi: <b>{full_name}</b> (<code>{user_id}</code>)\n"
            "📌 Joriy roli: <b>{current_role}</b>\n"
            "🎯 So'ralayotgan rol: <b>{requested_role}</b>"
        ),
        "btn_role_change_approve": "✅ Almashtirish",
        "btn_role_change_reject": "❌ Rad etish",
        "role_change_approved_user": (
            "✅ Admin so'rovingizni tasdiqladi! Endi yangi rol uchun berilgan "
            "taklif havolasi ustiga qayta bosing."
        ),
        "role_change_rejected_user": (
            "❌ Kechirasiz, rolni o'zgartirish bo'yicha so'rovingiz admin tomonidan rad etildi."
        ),
        "role_change_approved_admin": (
            "✅ Foydalanuvchi (<code>{user_id}</code>) ning eski roli o'chirildi. "
            "Endi u yangi taklif havolasi orqali qayta ro'yxatdan o'tishi mumkin."
        ),
        "role_change_rejected_admin": "❌ Rolni o'zgartirish so'rovi rad etildi.",

        # Dual-Role Admin Prompt & Role Switcher
        "dual_role_admin_prompt": (
            "Foydalanuvchi {full_name} tizimda avvaldan {old_role} sifatida mavjud. "
            "Hozir esa {new_role} bo'lib ham qo'shilmoqchi. Qanday tasdiqlaymiz?"
        ),
        "btn_dual_role_keep_both": "➕ Ikkalasi qolsin",
        "btn_dual_role_replace": "🔄 Faqat yangisi",
        "btn_dual_role_reject": "❌ Rad etish",
        "btn_switch_to_parent": "👨‍👩‍👧 Ota-ona rejimi",
        "btn_switch_to_student": "🎓 Talaba rejimi",
        "notif_role_header_student": "🎓 <b>Shaxsiy darsingiz bo'yicha:</b>",
        "notif_role_header_parent": "👨‍👩‍👧 <b>Farzandingiz {talaba_ismi} bo'yicha:</b>",

        # Mandatory Name + Phone Sharing (Shared)
        "btn_share_phone": "📱 Telefon raqamni ulashish",
        "use_contact_button_only": (
            "⚠️ Iltimos, telefon raqamingizni qo‘lda yozmang — pastdagi "
            "«📱 Telefon raqamni ulashish» tugmasini bosing."
        ),
        "own_contact_only": (
            "⚠️ Iltimos, faqat o‘zingizning telefon raqamingizni ulashing."
        ),

        # Teacher invite & self-registration
        "teacher_invite_btn": "👨‍🏫 Ustoz qo‘shish",
        "teacher_add_enter_name": (
            "👨‍🏫 <b>Yangi ustoz taklif havolasi</b>\n\n"
            "Ustozning haqiqiy <b>Familiya va Ismini</b> kiriting "
            "(masalan: <i>Karimov Sardor</i>):"
        ),
        "teacher_add_invalid_name": (
            "❌ Iltimos, ustozning Familiya va Ismini to‘liq kiriting "
            "(kamida 2 ta so‘z, masalan: <i>Karimov Sardor</i>):"
        ),
        "teacher_add_created": (
            "✅ <b>Ustoz taklif havolasi yaratildi!</b>\n\n"
            "👨‍🏫 Ustoz: <b>{full_name}</b>\n"
            "🔗 Bir martalik havola:\n<code>{invite_link}</code>\n\n"
            "Ushbu havolani ustozga yuboring. Ustoz botga kirib, ismi va telefon raqamini "
            "tasdiqlagach avtomatik ravishda tizimga qo‘shiladi."
        ),
        "teacher_add_cancelled": "❌ Ustoz taklif havolasini yaratish bekor qilindi.",
        "teacher_link_invalid": (
            "❌ Kechirasiz, ushbu ustoz taklif havolasi yaroqsiz yoki allaqachon ishlatilgan."
        ),
        "teacher_self_reg_enter_name": (
            "👨‍🏫 <b>Ustoz sifatida ro‘yxatdan o‘tish</b>\n\n"
            "✍️ Iltimos, haqiqiy <b>Familiya va Ismingizni</b> to‘liq kiriting "
            "(masalan: <i>Karimov Sardor</i>):"
        ),
        "teacher_self_reg_invalid_name": (
            "❌ Iltimos, Familiya va Ismingizni to‘liq yozing (kamida 2 ta so‘z, "
            "masalan: <i>Karimov Sardor</i>):"
        ),
        "teacher_self_reg_share_phone": (
            "📱 Rahmat, <b>{full_name}</b>!\n"
            "Ro‘yxatdan o‘tishni yakunlash uchun pastdagi "
            "«📱 Telefon raqamni ulashish» tugmasini bosing:"
        ),
        "teacher_link_success": (
            "✅ Assalomu alaykum, <b>{teacher_name}</b>!\n"
            "Siz tizimga <b>Ustoz</b> sifatida muvaffaqiyatli qo‘shildingiz."
        ),

        # Admin Teacher Management (👨‍🏫 Ustozlar boshqaruvi)
        "menu_admin_manage_teachers": "👨‍🏫 Ustozlar",
        "teacher_manage_title": (
            "👨‍🏫 <b>Ustozlar boshqaruvi</b>\n\n"
            "Ro‘yxatdan o‘tgan ustozlardan birini tanlang yoki yangi ustoz taklif havolasini yarating:"
        ),
        "teacher_manage_list_header": (
            "👨‍🏫 <b>Ustozlar ro‘yxati:</b>\n"
            "Batafsil ma'lumot va boshqarish uchun ustozni tanlang:"
        ),
        "teacher_manage_empty": "ℹ️ Hozircha ro‘yxatdan o‘tgan ustozlar mavjud emas.",
        "teacher_manage_card": (
            "👨‍🏫 <b>Ustoz ma'lumotlari</b>\n\n"
            "🆔 Ustoz ID: <code>{teacher_id}</code>\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📞 Telefon: {phone}\n"
            "💬 Telegram: {tg}\n"
            "📚 Biriktirilgan guruhlar: <b>{groups}</b>"
        ),
        "teacher_manage_no_groups": "Hali biriktirilmagan",
        "teacher_manage_btn_assign": "🔗 Guruh biriktirish",
        "teacher_manage_btn_delete": "🗑 Ustozni o‘chirish",
        "teacher_manage_assign_select_group": (
            "📚 <b>{full_name}</b> ustozni biriktirmoqchi bo‘lgan guruhni tanlang:"
        ),
        "teacher_manage_assign_no_groups": "ℹ️ Hozircha tizimda guruhlar mavjud emas.",
        "teacher_manage_assign_success_admin": (
            "✅ Ustoz <b>{full_name}</b> muvaffaqiyatli ravishda "
            "<b>{group}</b> guruhiga biriktirildi!"
        ),
        "teacher_manage_assign_notify_teacher": (
            "👨‍🏫 Siz <b>{group}</b> guruhiga ustoz sifatida biriktirildingiz!"
        ),
        "teacher_manage_delete_confirm": (
            "🗑 <b>Ustozni o‘chirishni tasdiqlaysizmi?</b>\n\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "🆔 Ustoz ID: <code>{teacher_id}</code>\n"
            "📚 Biriktirilgan guruhlar: <b>{groups}</b>\n\n"
            "<i>Diqqat: Ustoz o‘chirilsa, unga biriktirilgan barcha guruhlardan ustoz ma'lumoti tozalanadi.</i>"
        ),
        "teacher_manage_delete_success": (
            "✅ Ustoz <b>{full_name}</b> tizimdan muvaffaqiyatli o‘chirildi."
        ),
        "teacher_manage_delete_purged": (
            "\n🧹 Ustozning bot hisobi va guruh biriktirmalari to‘liq tozalandi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "teacher_manage_delete_notify_teacher": (
            "ℹ️ Sizning ustozlik hisobingiz administrator tomonidan tizimdan o‘chirildi."
        ),
        "teacher_manage_cancelled": "❌ Ustozlar boshqaruvi yopildi.",

        # Student Group Transfer / Dual Enrollment
        "stu_transfer_keep_question": (
            "Talaba <b>{student_name}</b> avvalgi «<b>{old_group}</b>» guruhida ham qoldirilsinmi?\n\n"
            "➡️ Yangi tanlangan guruh: <b>{new_group}</b>"
        ),
        "btn_stu_transfer_keep": "✅ Ikkalasida qolsin",
        "btn_stu_transfer_move": "🔀 Faqat yangisida",
        "stu_transfer_success_dual_admin": (
            "✅ <b>Talaba qo‘shimcha guruhga qo‘shildi!</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Avvalgi guruh: <b>{old_group}</b> (saqlab qolindi)\n"
            "➕ Yangi guruh: <b>{new_group}</b> (🆔 <code>{new_student_id}</code>)"
        ),
        "stu_transfer_success_move_admin": (
            "✅ <b>Talaba yangi guruhga o‘tkazildi!</b>\n\n"
            "👤 Talaba: <b>{student_name}</b> (<code>{student_id}</code>)\n"
            "📤 Avvalgi guruh: <b>{old_group}</b>\n"
            "📥 Yangi guruh: <b>{new_group}</b>"
        ),
        "stu_transfer_notify_dual_student": (
            "🎉 <b>Yangi guruhga qo‘shildingiz!</b>\n\n"
            "Assalomu alaykum, <b>{student_name}</b>!\n"
            "Siz avvalgi «<b>{old_group}</b>» guruhingizda qolgan holda qo‘shimcha ravishda "
            "«<b>{new_group}</b>» guruhiga ham qabul qilindingiz.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "stu_transfer_notify_move_student": (
            "🔄 <b>Guruhingiz o‘zgartirildi!</b>\n\n"
            "Assalomu alaykum, <b>{student_name}</b>!\n"
            "Siz «<b>{old_group}</b>» guruhidan «<b>{new_group}</b>» guruhiga o‘tkazildingiz.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "stu_transfer_notify_dual_father": (
            "📚 <b>Qo‘shimcha guruh xabarnomasi</b>\n\n"
            "Assalomu alaykum, hurmatli <b>{parent_name}</b>!\n"
            "Farzandingiz <b>{student_name}</b> avvalgi «<b>{old_group}</b>» guruhida o‘qishini "
            "davom ettirgan holda qo‘shimcha ravishda «<b>{new_group}</b>» guruhiga ham qo‘shildi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "stu_transfer_notify_dual_mother": (
            "📚 <b>Qo‘shimcha guruh xabarnomasi</b>\n\n"
            "Assalomu alaykum, hurmatli <b>{parent_name}</b>!\n"
            "Farzandingiz <b>{student_name}</b> avvalgi «<b>{old_group}</b>» guruhida o‘qishini "
            "davom ettirgan holda qo‘shimcha ravishda «<b>{new_group}</b>» guruhiga ham qo‘shildi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "stu_transfer_notify_move_father": (
            "🔄 <b>Guruh o‘zgarishi xabarnomasi</b>\n\n"
            "Assalomu alaykum, hurmatli <b>{parent_name}</b>!\n"
            "Farzandingiz <b>{student_name}</b> «<b>{old_group}</b>» guruhidan "
            "«<b>{new_group}</b>» guruhiga o‘tkazildi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "stu_transfer_notify_move_mother": (
            "🔄 <b>Guruh o‘zgarishi xabarnomasi</b>\n\n"
            "Assalomu alaykum, hurmatli <b>{parent_name}</b>!\n"
            "Farzandingiz <b>{student_name}</b> «<b>{old_group}</b>» guruhidan "
            "«<b>{new_group}</b>» guruhiga o‘tkazildi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "stu_transfer_notify_new_teacher": (
            "👨‍🏫 <b>Guruhingizga talaba qo‘shildi!</b>\n\n"
            "📚 Guruh: <b>{new_group}</b>\n"
            "👤 Talaba: <b>{student_name}</b> (<code>{student_id}</code>)\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "stu_transfer_notify_old_teacher_moved": (
            "ℹ️ <b>Talaba boshqa guruhga o‘tkazildi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📤 Avvalgi guruh: <b>{old_group}</b>\n"
            "📥 Yangi guruh: <b>{new_group}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),

        # Admin Management & Invite (?start=adm_<CODE>)
        "menu_admin_manage_admins": "👑 Adminlar",
        "admin_manage_title": (
            "👑 <b>Adminlar boshqaruvi</b>\n\n"
            "Yangi admin taklif qilish, mavjud adminlar ro‘yxatini ko‘rish yoki "
            "adminni tizimdan o‘chirish uchun kerakli amalni tanlang:"
        ),
        "btn_admin_create_invite": "🔗 Yangi havola",
        "btn_admin_list": "📋 Adminlar ro‘yxati",
        "btn_admin_remove": "🗑 Adminni o‘chirish",
        "admin_invite_created": (
            "✅ <b>Yangi admin taklif havolasi yaratildi!</b>\n\n"
            "🔗 Bir martalik havola:\n<code>{invite_link}</code>\n\n"
            "Ushbu havolani bo‘lajak adminga yuboring. Havola orqali kirib, ism va "
            "telefon raqamini tasdiqlagach avtomatik ravishda <b>Admin</b> bo‘ladi."
        ),
        "admin_invite_invalid": (
            "❌ Kechirasiz, ushbu admin taklif havolasi yaroqsiz yoki allaqachon ishlatilgan."
        ),
        "admin_reg_enter_name": (
            "👑 <b>Admin sifatida ro‘yxatdan o‘tish</b>\n\n"
            "✍️ Iltimos, haqiqiy <b>Familiya va Ismingizni</b> to‘liq kiriting "
            "(masalan: <i>Karimov Sardor</i>):"
        ),
        "admin_reg_invalid_name": (
            "❌ Iltimos, Familiya va Ismingizni to‘liq yozing (kamida 2 ta so‘z, "
            "masalan: <i>Karimov Sardor</i>):"
        ),
        "admin_reg_share_phone": (
            "📱 Rahmat, <b>{full_name}</b>!\n"
            "Admin sifatida ro‘yxatdan o‘tishni yakunlash uchun pastdagi "
            "«📱 Telefon raqamni ulashish» tugmasini bosing:"
        ),
        "admin_reg_success": (
            "✅ Assalomu alaykum, <b>{full_name}</b>!\n"
            "Siz tizimga <b>Admin</b> sifatida muvaffaqiyatli qo‘shildingiz."
        ),
        "admin_reg_notify_inviter": (
            "👑 <b>Yangi admin qo‘shildi!</b>\n\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📞 Telefon: <b>{phone}</b>\n"
            "🆔 Telegram ID: <code>{telegram_id}</code>"
        ),
        "admin_list_header": "👑 <b>Tizim adminlari ro‘yxati:</b>\n",
        "admin_list_super_item": "• 🛡 <b>Bosh Admin</b> (<code>{telegram_id}</code>)",
        "admin_list_dynamic_item": (
            "• 👤 <b>{full_name}</b> (<code>{telegram_id}</code>) | 📞 {phone}"
        ),
        "admin_list_empty": "ℹ️ Hozircha qo‘shimcha adminlar mavjud emas.",
        "admin_remove_select": "🗑 Tizimdan o‘chirmoqchi bo‘lgan adminni tanlang:",
        "admin_remove_confirm": (
            "🗑 <b>Adminni o‘chirishni tasdiqlaysizmi?</b>\n\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "🆔 Telegram ID: <code>{telegram_id}</code>"
        ),
        "admin_removed_success": (
            "✅ Admin <b>{full_name}</b> tizimdan muvaffaqiyatli o‘chirildi."
        ),
        "admin_cannot_remove_self": (
            "⚠️ O‘zingizni adminlikdan o‘chira olmaysiz."
        ),
        "admin_manage_cancelled": "❌ Adminlar boshqaruvi yopildi.",

        # Student & Parent deep-link registration
        "link_student_not_found": (
            "❌ Kechirasiz, <code>{student_id}</code> ID raqamli talaba bazadan topilmadi. "
            "Admin yoki ustoz bilan bog‘laning."
        ),
        "student_reg_enter_name": (
            "🎓 <b>Talaba sifatida ro‘yxatdan o‘tish</b>\n"
            "📚 Guruh: <b>{group}</b>\n\n"
            "✍️ Iltimos, haqiqiy <b>Familiya va Ismingizni</b> to‘liq kiriting "
            "(masalan: <i>Aliyev Vali</i>):"
        ),
        "student_reg_invalid_name": (
            "❌ Iltimos, Familiya va Ismingizni to‘liq yozing (kamida 2 ta so‘z, "
            "masalan: <i>Aliyev Vali</i>):"
        ),
        "student_reg_share_phone": (
            "📱 Rahmat, <b>{full_name}</b>!\n"
            "Endi pastdagi «📱 Telefon raqamni ulashish» tugmasi orqali "
            "o‘zingizning telefon raqamingizni yuboring:"
        ),
        "link_success_student": (
            "✅ Assalomu alaykum, <b>{student_name}</b>!\n"
            "Sizning Telegram hisobingiz <b>{group}</b> guruhiga talaba sifatida muvaffaqiyatli bog‘landi."
        ),
        "parent_reg_choose_type": (
            "👨‍👩‍👧 <b>Ota-ona sifatida ro‘yxatdan o‘tish</b>\n\n"
            "👤 Talaba: <b>{student_name}</b> ({group})\n"
            "Iltimos, kim ekanligingizni tanlang:"
        ),
        "btn_parent_father": "🧔 Otasi",
        "btn_parent_mother": "🧕 Onasi",
        "parent_label_father": "Otasi",
        "parent_label_mother": "Onasi",
        "parent_reg_enter_name": (
            "✍️ Iltimos, haqiqiy <b>Familiya va Ismingizni</b> to‘liq kiriting "
            "(masalan: <i>Aliyev Olim</i>):"
        ),
        "parent_reg_invalid_name": (
            "❌ Iltimos, Familiya va Ismingizni to‘liq yozing (kamida 2 ta so‘z):"
        ),
        "parent_reg_share_phone": (
            "📱 Rahmat, <b>{full_name}</b>!\n"
            "Endi farzandingiz darslari va to‘lovlari haqida xabarnoma olish uchun "
            "pastdagi «📱 Telefon raqamni ulashish» tugmasini bosing:"
        ),
        "link_success_parent": (
            "✅ Assalomu alaykum, <b>{parent_name}</b>!\n"
            "Sizning Telegram hisobingiz <b>{student_name}</b> ({group} guruhi) "
            "uchun <b>{parent_role}</b> sifatida muvaffaqiyatli bog‘landi."
        ),
        "btn_student_no_phone": "📵 Telefon yo‘q",
        "btn_add_children_via_parent": "👨‍👩‍👧‍👦 Ota-ona orqali",

        # Personal Profile Editing
        "menu_profile": "⚙️ Ma'lumotlarim",
        "profile_view_admin": (
            "👤 <b>Shaxsiy ma'lumotlarim (Admin)</b>\n\n"
            "🆔 Telegram ID: <code>{user_id}</code>\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📞 Telefon: <b>{phone}</b>\n"
            "✈️ Telegram: <b>{tg}</b>"
        ),
        "menu_guest_courses": "📚 Kurslarimiz",
        "menu_guest_enroll": "✍️ Kursga yozilish",
        "menu_guest_contact": "📍 Manzil va aloqa",
        "menu_admin_courses": "📚 Kurslar",
        "guest_welcome": (
            "Assalomu alaykum, <b>{name}</b>! 🌟\n\n"
            "<b>Mishkat NTM</b>ning rasmiy botiga xush kelibsiz!\n\n"
            "Bu yerda siz:\n"
            "📚 kurslarimiz va narxlari bilan tanishishingiz,\n"
            "✍️ o‘zingizga ma'qul kursga ariza qoldirishingiz,\n"
            "📍 manzil va aloqa ma'lumotlarini olishingiz mumkin.\n\n"
            "Agar siz allaqachon o‘quvchimiz (yoki ota-ona) bo‘lsangiz, ustozingiz yoki "
            "administrator yuborgan maxsus taklif havolasi orqali kiring.\n\n"
            "Kerakli bo‘limni tanlang 👇"
        ),
        "profile_view_teacher": (
            "👤 <b>Shaxsiy ma'lumotlarim (Ustoz)</b>\n\n"
            "🆔 Ustoz ID: <code>{teacher_id}</code>\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📞 Telefon: <b>{phone}</b>\n"
            "✈️ Telegram: <b>{tg}</b>"
        ),
        "profile_view_student": (
            "👤 <b>Shaxsiy ma'lumotlarim (Talaba)</b>\n\n"
            "🆔 Talaba ID: <code>{student_id}</code>\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📞 Telefon: <b>{phone}</b>\n"
            "✈️ Telegram: <b>{tg}</b>"
        ),
        "profile_view_parent": (
            "👤 <b>Shaxsiy ma'lumotlarim ({parent_role})</b>\n\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📞 Telefon: <b>{phone}</b>\n"
            "🎓 Farzandingiz: <b>{student_name}</b> ({group})"
        ),
        "profile_enter_new_name": "✍️ Yangi <b>Familiya va Ismingizni</b> kiriting:",
        "profile_share_new_phone": (
            "📱 Yangi telefon raqamingizni yuborish uchun pastdagi "
            "«📱 Telefon raqamni ulashish» tugmasini bosing:"
        ),
        "profile_updated": "✅ Shaxsiy ma'lumotlaringiz muvaffaqiyatli yangilandi!",

        # Group linking
        "link_group_private_error": (
            "ℹ️ Ushbu buyruq faqat Telegram guruh chatining ichida ishlaydi:\n"
            "<code>/link_group Guruh_Nomi</code>"
        ),
        "link_group_usage": (
            "ℹ️ Guruh nomini kiriting. Masalan:\n"
            "<code>/link_group Frontend</code>"
        ),
        "link_group_no_permission": (
            "❌ Sizda bu guruhni ulash uchun ruxsat yo‘q. "
            "Faqat Admin yoki ushbu guruhning ustozi ulashi mumkin."
        ),
        "link_group_not_found": (
            "❌ <b>{group}</b> nomli guruh Google Sheets'dagi «Guruhlar» jadvalida topilmadi."
        ),
        "link_group_success": (
            "✅ Ushbu Telegram guruhi <b>{group}</b> guruhi bilan muvaffaqiyatli bog‘landi!"
        ),
        "link_group_already_linked": (
            "ℹ️ Ushbu guruh allaqachon o‘quv markazi tizimiga ulangan va eslatmalar faol!\n\n"
            "Bu buyruq faqat markaz ma’muriyati (admin) tomonidan guruhni birinchi marta "
            "ulash uchun ishlatiladi — sizdan hech qanday qo‘shimcha harakat talab etilmaydi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "link_group_admin_only": (
            "⚠️ Bu buyruq faqat o‘quv markazi admini uchun mo‘ljallangan. "
            "Guruhni tizimga ulashni adminning o‘zi amalga oshiradi."
        ),

        # Student Group Self-Join (?start=join_<Group>)
        "join_group_not_found": (
            "❌ Kechirasiz, bunday guruh topilmadi. Havolani tekshirib qayta urinib ko‘ring."
        ),
        "join_already_in_group": (
            "ℹ️ <b>{student_name}</b>, siz allaqachon <b>{group}</b> guruhiga a'zosiz!"
        ),
        "join_enter_full_name": (
            "📚 <b>{group}</b> guruhiga ro‘yxatdan o‘tish.\n\n"
            "✍️ Iltimos, haqiqiy <b>Familiya va Ismingizni</b> to‘liq kiriting "
            "(masalan: <i>Aliyev Vali</i>):"
        ),
        "join_invalid_full_name": (
            "❌ Iltimos, Familiya va Ismingizni to‘liq yozing (kamida 2 ta so‘z, "
            "masalan: <i>Aliyev Vali</i>):"
        ),
        "join_share_phone": (
            "📱 Rahmat, <b>{full_name}</b>!\n"
            "Endi quyidagi «📱 Telefon raqamni ulashish» tugmasi orqali "
            "telefon raqamingizni yuboring:"
        ),
        "join_btn_share_phone": "📱 Telefon raqamni ulashish",
        "join_use_contact_button": (
            "⚠️ Iltimos, raqamni qo‘lda yozmang — pastdagi "
            "«📱 Telefon raqamni ulashish» tugmasini bosing."
        ),
        "join_own_contact_only": (
            "⚠️ Iltimos, faqat o‘zingizning telefon raqamingizni ulashing."
        ),
        "join_request_sent": (
            "⏳ <b>So‘rovingiz yuborildi!</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📞 Telefon: <b>{phone}</b>\n\n"
            "Ustoz yoki administrator tasdiqlashini kuting."
        ),
        "join_cancelled": "❌ Guruhga ro‘yxatdan o‘tish bekor qilindi.",
        "join_approval_card": (
            "🆕 <b>Guruhga qo‘shilish so‘rovi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "👤 F.I.O.: <b>{full_name}</b>\n"
            "📞 Telefon: <b>{phone}</b>\n"
            "💬 Telegram: {tg}\n\n"
            "Talabani guruhga qabul qilasizmi?"
        ),
        "join_btn_approve": "✅ Tasdiqlash",
        "join_btn_reject": "❌ Rad etish",
        "join_already_processed": "ℹ️ Ushbu so‘rov allaqachon ko‘rib chiqilgan.",
        "join_no_permission": "❌ Sizda ushbu so‘rovni tasdiqlash huquqi yo‘q.",
        "join_approved_card": (
            "✅ <b>So‘rov tasdiqlandi!</b>\n"
            "👤 Talaba: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📚 Guruh: <b>{group}</b>"
        ),
        "join_rejected_card": (
            "❌ <b>So‘rov rad etildi.</b>\n"
            "👤 Talaba: <b>{full_name}</b>\n"
            "📚 Guruh: <b>{group}</b>"
        ),
        "join_approved_student": (
            "🎉 <b>Tabriklaymiz, {full_name}!</b>\n"
            "Sizning <b>{group}</b> guruhiga qo‘shilish so‘rovingiz tasdiqlandi.\n"
            "🆔 Talaba ID: <code>{student_id}</code>"
        ),
        "join_rejected_student": (
            "❌ Kechirasiz, sizning <b>{group}</b> guruhiga qo‘shilish so‘rovingiz rad etildi."
        ),

        # Group Management, Full Update Wizard & Group Price Setup
        "group_menu_title": "📚 <b>Guruhlar bo‘limi</b>\nKerakli amalni tanlang:",
        "group_edit_select": "✏️ Tahrirlash uchun guruhni tanlang:",
        "group_edit_info": (
            "📚 <b>Guruh: {group}</b>\n\n"
            "👨‍🏫 Ustoz: <b>{teacher_name}</b>\n"
            "🔢 Oylik darslar: <b>{count} ta</b>\n"
            "📆 Kunlar: <b>{days}</b>\n"
            "⏰ Vaqt: <b>{time}</b>\n\n"
            "Qaysi ma'lumotni o‘zgartirmoqchisiz?"
        ),
        "group_edit_info_with_price": (
            "📚 <b>Guruh: {group}</b>\n\n"
            "👨‍🏫 Ustoz: <b>{teacher_name}</b>\n"
            "🔢 Oylik darslar: <b>{count} ta</b>\n"
            "📆 Kunlar: <b>{days}</b>\n"
            "⏰ Vaqt: <b>{time}</b>\n"
            "💰 Oylik to‘lov: <b>{price}</b>\n\n"
            "Qaysi ma'lumotni o‘zgartirmoqchisiz?"
        ),
        "grp_pending_prompt": (
            "✅ Saqlandi! Hozircha <b>{count} ta</b> o‘zgarish yig‘ildi.\n{changes}\n\n"
            "Yana boshqa ma’lumotni yangilaysizmi?"
        ),
        "btn_grp_pending_more": "✏️ Yana tahrirlash",
        "btn_grp_pending_send": "📢 Guruhga yuborish ({count})",
        "btn_grp_pending_quiet": "🔕 Xabarsiz yakunlash",
        "grp_pending_sent": (
            "📢 <b>{group}</b>: {count} ta o‘zgarish bitta xabarda yuborildi.\n"
            "📨 Yetkazildi: <b>{sent} ta</b>"
        ),
        "grp_pending_quiet_done": "🔕 <b>{group}</b>: o‘zgarishlar saqlandi, xabar yuborilmadi.",
        "group_edit_saved": "✅ <b>{group}</b> guruhi ma'lumotlari yangilandi!",
        "btn_group_price": "💰 To‘lov summasi",
        "btn_group_full_update": "🔄 To‘liq yangilash",
        "btn_archive_group": "🗄 Zaxira guruhi",
        "btn_delete_group": "🗑 Guruhni o'chirish",
        "btn_keep_current": "⏭ Eskisi qolsin",
        # Admin "✏️ Guruhni tahrirlash" panel: one button per group attribute
        "btn_grp_edit_name": "📝 Guruh nomini o‘zgartirish",
        "btn_grp_edit_teacher": "👨‍🏫 Ustozni o‘zgartirish",
        "btn_grp_edit_days": "📆 Dars kunlarini o‘zgartirish",
        "btn_grp_edit_time": "⏰ Dars vaqtini o‘zgartirish",
        "btn_grp_edit_price": "💰 Oylik to‘lovni o‘zgartirish",
        "btn_grp_edit_count": "🔢 Oylik darslar sonini o‘zgartirish",
        "btn_grp_edit_chat": "💬 Guruh chat ID ni o‘zgartirish",
        "btn_grp_edit_start": "📅 Boshlanish sanasini o‘zgartirish",
        "menu_announcement": "📢 E'lon berish",
        "menu_receipt_announce": "📢 Chek haqida e'lon",
        "menu_blocked_users": "🚫 Bloklaganlar",
        "menu_homework": "📚 Uyga vazifa",
        "btn_grp_edit_daily": "🔁 Kunlik darslar sonini o‘zgartirish",
        "teacher_unchanged": "ℹ️ Ustoz o‘zgarmadi (avvalgi ustoz saqlab qolindi).",
        # Lessons per day / agreed time
        "btn_daily_lessons_1": "1️⃣ Kuniga 1 ta dars",
        "btn_daily_lessons_2": "2️⃣ Kuniga 2 ta dars (Juft dars)",
        "daily_lessons_line_single": "🔁 Kunlik darslar: <b>1 ta dars</b>",
        "daily_lessons_line_double": "🔁 Kunlik darslar: <b>2 ta dars (Juft dars)</b>",
        "btn_lesson_time_agreed": "⏭ Vaqtni o‘tkazib yuborish (Kelishilgan vaqtda)",
        "lesson_time_agreed_saved": "⏭ Dars vaqti: Kelishilgan vaqtda",
        "agreed_time_label": "Kelishilgan vaqtda",
        "lesson_time_enter_double": (
            "⏰ <b>Juft dars</b>: har bir dars kuni uchun ikkita vaqt kiriting.\n"
            "Masalan: <code>10:00 / 11:30</code>"
        ),
        "lesson_time_day_double_hint": (
            "🔁 Juft dars: ikkita vaqtni kiriting, masalan <code>10:00 / 11:30</code>"
        ),
        "lesson_time_invalid_double": (
            "❌ Noto‘g‘ri format. Ikkita vaqtni <code>10:00 / 11:30</code> ko‘rinishida "
            "kiriting (ikkinchi dars birinchisidan keyin bo‘lishi kerak):"
        ),
        "agreed_time_teacher_reminder": (
            "👨‍🏫 Ertaga <b>{guruh_nomi}</b> individual guruhi bilan dars kuningiz "
            "({hafta_kuni}). Vaqt kelishilgan tartibda belgilangan — talaba bilan "
            "dars vaqtini kelishib olishingizni eslatamiz.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        # Attendance: double lessons + "🚫 Bugungi dars bo‘lmaydi"
        "attendance_select_session": (
            "📋 <b>{group}</b> — {date}\n\n"
            "Bu kunda 2 ta dars bor. Qaysi dars uchun yo‘qlama qilasiz?"
        ),
        "attendance_session_btn": "{n}-dars {icon}",
        "attendance_session_suffix": " — <b>{n}-dars</b>",
        "attendance_session_cancelled": "🚫 Bu dars bekor qilingan.",
        "btn_lesson_not_today": "🚫 Bugungi dars bo‘lmaydi",
        "btn_lesson_not_today_confirm": "✅ Ha, dars bo‘lmaydi",
        "lesson_not_today_only_today": "ℹ️ Bu tugma faqat bugungi dars uchun ishlaydi.",
        "lesson_not_today_confirm": (
            "🚫 <b>Bugungi dars bo‘lmaydimi?</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>{session_line}\n\n"
            "Darslar hisoblagichi oshirilmaydi, ushbu dars o‘quv oyining oxiriga "
            "qo‘shimcha dars sifatida ko‘chiriladi."
        ),
        "lesson_not_today_done": (
            "✅ <b>Bugungi dars bekor qilindi.</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>{session_line}\n"
            "➡️ O‘rniga qo‘shimcha dars: <b>{new_date}</b>\n"
            "🔢 O‘tilgan darslar: <b>{counter}/{total}</b> (o‘zgarmadi)"
        ),
        "lesson_not_today_already": "ℹ️ <b>{group}</b> guruhining bugungi darsi allaqachon bekor qilingan.",
        "lesson_not_today_group_notice": (
            "🚫 <b>Bugungi dars bo‘lmaydi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>{session_line}\n"
            "➡️ Dars o‘quv oyi oxiriga ko‘chirildi: <b>{new_date}</b>\n\n"
            "👨‍🏫 Ustoz: {teacher_name}\n"
            "Mishkat NTM Ma'muriyati"
        ),
        # Teacher attendance escalation (counted from the lesson END)
        "attendance_alert_session_line": "\n🔁 Dars: <b>{n}-dars</b>",
        "btn_attendance_now": "📋 Yo‘qlamani o‘tkazish",
        "attendance_no_teacher": "ustoz biriktirilmagan",
        "att_escalation_stage1": (
            "⚠️ <b>Bugungi yo‘qlama topshirilmadi</b>\n\n"
            "Hurmatli ustoz, <b>{guruh_nomi}</b> guruhining bugungi darsi uchun "
            "yo‘qlama hali kiritilmagan.\n\n"
            "📅 Sana: <b>{sana}</b>\n"
            "⏰ Dars vaqti: <b>{dars_vaqti}</b>{session_line}\n\n"
            "Iltimos, quyidagi tugma orqali yo‘qlamani o‘tkazing."
        ),
        "att_escalation_stage2": (
            "⏰ <b>Yo‘qlama hali ham kiritilmadi</b>\n\n"
            "📚 Guruh: <b>{guruh_nomi}</b>\n"
            "📅 Sana: <b>{sana}</b>\n"
            "⏰ Dars vaqti: <b>{dars_vaqti}</b>{session_line}\n\n"
            "❗️ Diqqat! Agar yana 30 daqiqa ichida yo‘qlama qilmasangiz, tizim "
            "avtomatik ravishda barcha talabalarni «Keldi» deb belgilaydi."
        ),
        "att_escalation_auto_marked": (
            "🤖 <b>Yo‘qlama avtomatik belgilandi</b>\n\n"
            "📚 Guruh: <b>{guruh_nomi}</b>\n"
            "📅 Sana: <b>{sana}</b>{session_line}\n\n"
            "30 daqiqalik muhlat tugadi: yo‘qlama kiritilmagani uchun barcha "
            "talabalar (<b>{count}</b> ta) tizim tomonidan «Keldi» deb belgilandi. "
            "Xato bo‘lsa, yo‘qlamani qayta o‘tkazib to‘g‘rilashingiz mumkin."
        ),
        "att_auto_admin_notice": (
            "🤖 <b>Avtomatik yo‘qlama bajarildi</b>\n\n"
            "📚 Guruh: <b>{guruh_nomi}</b>\n"
            "👨‍🏫 Ustoz: <b>{ustoz}</b>\n"
            "📅 Sana: <b>{sana}</b>{session_line}\n"
            "✅ «Keldi» deb belgilandi: <b>{count}</b> ta talaba\n\n"
            "Ustoz dars tugaganidan keyin 2,5 soat ichida yo‘qlama kiritmadi."
        ),
        # Group freeze (admin only)
        "group_frozen_notice": (
            "❄️ <b>Ushbu guruh hozirda muzlatilgan.</b>\n"
            "{guruh_nomi}\n\nYo‘qlama, eslatmalar va to‘lov hisoblash to‘xtatilgan. "
            "Admin muzlatishdan chiqargach, hammasi qayta ishlaydi."
        ),
        "btn_group_freeze": "❄️ Guruhni muzlatish",
        "btn_group_unfreeze": "❄️ Muzlatishdan chiqarish",
        "group_status_line": "\n📌 Holat: <b>{status}</b>",
        "group_freeze_confirm": (
            "❄️ <b>{guruh_nomi}</b> guruhini muzlatasizmi?\n\n"
            "Muzlatilgan guruh uchun dars eslatmalari, yo‘qlama (avtomatik yo‘qlama "
            "ham), oylik to‘lov hisoblash va qarz eslatmalari to‘xtatiladi. "
            "Guruh ma'lumotlari saqlanib qoladi."
        ),
        "group_unfreeze_confirm": (
            "✅ <b>{guruh_nomi}</b> guruhini muzlatishdan chiqarasizmi?\n\n"
            "Dars eslatmalari, yo‘qlama va to‘lov eslatmalari darhol qayta ishga tushadi."
        ),
        "btn_confirm_yes": "✅ Ha, tasdiqlayman",
        "group_freeze_done": "❄️ <b>{guruh_nomi}</b> guruhi muzlatildi ({sana}).",
        "group_unfreeze_done": "✅ <b>{guruh_nomi}</b> guruhi muzlatishdan chiqarildi. Holat: <b>✅ Faol</b>.",
        "group_freeze_already": "ℹ️ <b>{guruh_nomi}</b> guruhi allaqachon muzlatilgan.",
        "group_unfreeze_already": "ℹ️ <b>{guruh_nomi}</b> guruhi allaqachon faol.",
        "group_freeze_admin_only": "⛔️ Guruhni faqat Admin muzlatishi yoki muzlatishdan chiqarishi mumkin.",
        "group_frozen_teacher_notice": (
            "❄️ <b>{guruh_nomi}</b> guruhi admin tomonidan muzlatildi.\n"
            "Muzlatish davrida yo‘qlama va eslatmalar to‘xtatiladi."
        ),
        "group_unfrozen_teacher_notice": (
            "✅ <b>{guruh_nomi}</b> guruhi muzlatishdan chiqarildi.\n"
            "Darslar, yo‘qlama va eslatmalar odatdagidek davom etadi."
        ),
        # Main admin role switcher
        "btn_role_switch": "🔄 Rolni almashtirish",
        # Bottom tab bar (reply keyboard) of every role
        "tab_admin_today": "📋 Bugun",
        "tab_admin_pay": "💳 To'lovlar",
        "tab_admin_study": "📚 O'quv",
        "tab_admin_manage": "⚙️ Boshqaruv",
        "tab_family_pay": "💳 To'lov & Chek",
        "tab_family_study": "📊 Davomat & Dars",
        "tab_profile": "👤 Profil",
        "tab_teacher_attendance": "📋 Yo'qlama",
        "tab_teacher_tasks": "📚 Vazifa",
        "tab_teacher_groups": "👥 Guruhlarim",
        "tab_observer_today": "📊 Bugun",
        "tab_observer_reports": "📈 Hisobotlar",
        "menu_more": "➕ Boshqa",
        "menu_admin_users_status": "👥 Foydalanuvchilar",
        "menu_general_settings": "⚙️ Umumiy sozlamalar",
        "general_settings_title": "⚙️ <b>Umumiy sozlamalar</b>\n\nKerakli bo‘limni tanlang:",
        "btn_settings_profile": "👤 Ma'lumotlarim / o'zgartirish",
        "btn_settings_lang": "🌐 Til",
        "btn_home": "🏠 Asosiy menyu",
        "menu_teacher_salary": "💰 Oylik / Darslarim",
        "menu_admin_money": "💳 To‘lovlar & Qarz",
        "btn_attach_receipt": "📎 Chek biriktirish",
        "menu_admin_reports": "📊 Hisobotlar",
        "home_menu_title": "🏠 Asosiy menyu",
        "teacher_scope_blocked": (
            "🔒 Bu bo‘lim Ustoz menyusida mavjud emas.\n"
            "Ustoz uchun ochiq bo‘limlar: 📋 Yo‘qlama, 📝 Dars mavzusi, "
            "📚 Uyga vazifa, 💳 To‘lovni tasdiqlash.\n"
            "Boshqa masalalar bo‘yicha administratorga murojaat qiling."
        ),
        "teacher_scope_blocked_short": "🔒 Bu bo‘lim Ustoz uchun yopiq.",
        "menu_year_rollover": "🔄 Yil almashuvi",
        "year_rollover_confirm": "🔁 <b>Yil almashuvi: {old} → {new}</b>\n\nNima bo‘ladi:\n• Har bir guruh uchun <b>_{new}</b> jadvali ochiladi\n• Davom etayotgan oy davomat va to‘lov belgilari bilan ko‘chiriladi\n• Oy tugagan bo‘lsa, yangi oy jadvali ochiladi (1-yanvardan oldin guruh jadvallari o‘zgarmaydi)\n• <b>_{old}</b> jadvallari yashiriladi (o‘chirilmaydi)\n\nBoshlaymizmi?",
        "year_rollover_yes": "✅ Ha, boshlash",
        "year_rollover_no": "❌ Bekor qilish",
        "year_rollover_running": "⏳ Yil almashuvi bajarilmoqda... Bu bir necha daqiqa olishi mumkin.",
        "year_rollover_cancelled": "❌ Yil almashuvi bekor qilindi.",
        "report_loading": "⏳ Hisobot tayyorlanmoqda...",
        "report_today_title": "📊 <b>Bugungi holat — {date}</b>",
        "report_groups_line": "📚 Guruhlar: <b>{total}</b> | bugun darsi bor: <b>{today}</b>",
        "report_att_line": "📋 Yo‘qlama: ✅ <b>{done}</b> ta qilingan, ⏳ <b>{pending}</b> ta kutilmoqda",
        "report_pending_groups": "⏳ Kutilayotgan guruhlar: {groups}",
        "report_students_line": "👥 Faol talabalar: <b>{active}</b> | ⏸ Zaxirada: <b>{reserve}</b>",
        "report_cash_today": "💵 Bugun tasdiqlangan to‘lovlar: <b>{count}</b> ta — <b>{amount}</b> so'm",
        "report_cash_month": "💰 {month} oyi kassasi: <b>{count}</b> ta to‘lov — <b>{amount}</b> so'm",
        "teacher_lessons_title": "💰 <b>Oylik / Darslarim</b>",
        "teacher_lessons_row": "📚 <b>{group}</b> — Joriy siklda: <b>{done}/{total}</b> dars o'tildi",
        "teacher_lessons_total": "🧮 Jami joriy sikllarda: <b>{done}</b> ta dars",
        "teacher_lessons_note": "ℹ️ Oylik summasi administrator tomonidan hisoblanadi; bu yerda o‘tilgan darslaringiz soni ko‘rsatiladi.",
        "teacher_lessons_empty": "ℹ️ Sizga biriktirilgan guruh topilmadi.",
        "role_switch_prompt": "🔄 <b>Rolni almashtirish</b>\n\nQaysi rol menyusiga o‘tasiz?",
        "role_switch_admin": "👑 Admin",
        "role_switch_teacher": "👨‍🏫 Ustoz",
        "role_switch_student": "🎓 Talaba",
        "role_switch_parent": "👨‍👩‍👧 Ota-ona",
        "role_switch_observer": "👁 Kuzatuvchi",
        "role_switch_done": "✅ Rol almashtirildi: <b>{role}</b>",
        "role_switch_cancelled": "❌ Rolni almashtirish bekor qilindi.",
        "role_switch_forbidden": "⛔️ Rolni almashtirish faqat adminlar va bir nechta rolga ega foydalanuvchilar uchun.",
        "group_edit_extra_info": (
            "📅 Boshlanish sanasi: <b>{start}</b>\n"
            "💬 Guruh chat ID: <code>{chat}</code>"
        ),
        "grp_edit_enter_chat_id": (
            "💬 <b>{group}</b> — guruh Telegram chat ID sini o‘zgartirish\n\n"
            "Joriy chat ID: <code>{current}</code>\n\n"
            "Yangi chat ID ni kiriting (masalan: <code>-1001234567890</code>):"
        ),
        "grp_edit_invalid_chat_id": (
            "❌ Chat ID noto‘g‘ri. Faqat raqamlardan iborat bo‘lishi kerak "
            "(masalan: <code>-1001234567890</code>). Qaytadan kiriting:"
        ),
        "grp_edit_chat_saved": (
            "✅ <b>{group}</b> guruhining chat ID si yangilandi: <code>{chat}</code>"
        ),
        "grp_edit_start_calendar_title": (
            "📅 <b>{group}</b> — boshlanish sanasini o‘zgartirish\n\n"
            "Joriy boshlanish sanasi: <b>{current}</b>\n"
            "Dars kunlari: <b>{days}</b> | Oylik darslar: <b>{count} ta</b>\n\n"
            "Kalendardan yangi boshlanish sanasini tanlang. Joriy siklning "
            "barcha dars sanalari shu kundan boshlab qayta tuziladi:"
        ),
        "grp_edit_start_saved": (
            "✅ <b>{group}</b> guruhining boshlanish sanasi yangilandi!\n\n"
            "📅 Boshlanish: <b>{start}</b>\n"
            "🏁 Tugash: <b>{end}</b>\n"
            "🔢 O‘tilgan darslar: <b>{elapsed}/{total}</b>\n\n"
            "🗓 <b>Yangi dars jadvali:</b>\n{schedule}"
        ),
        "grp_edit_start_all_past": (
            "⚠️ Bu sanadan boshlangan siklning barcha darslari allaqachon o‘tib ketgan. "
            "Iltimos, yaqinroq sanani tanlang."
        ),
        "grp_edit_start_year_mismatch": (
            "⚠️ Joriy sikl {year}-yil jadvalida joylashgan. Iltimos, {year}-yil "
            "ichidagi sanani tanlang."
        ),
        "grp_edit_start_no_days": (
            "⚠️ Avval guruhning dars kunlarini belgilang."
        ),
        "grp_edit_start_nearest": "📅 {date} — eng yaqin dars kuni",
        "callback_token_expired": (
            "⌛️ Bu tugma eskirgan. Iltimos, menyudan qaytadan tanlang."
        ),
        "group_full_edit_name": (
            "1/6 📝 <b>Guruh nomi</b>\n"
            "Hozirgi qiymat: <b>{current}</b>\n"
            "Yangi guruh nomini kiriting yoki «⏭ Eski holatida qoldirish» tugmasini bosing:"
        ),
        "group_full_edit_count": (
            "2/6 🔢 <b>Oylik darslar soni</b>\n"
            "Hozirgi qiymat: <b>{current} ta</b>\n"
            "Yangi dars sonini tanlang yoki eski holatida qoldiring:"
        ),
        "group_full_edit_days": (
            "3/6 📆 <b>Dars kunlari</b>\n"
            "Hozirgi qiymat: <b>{current}</b>\n"
            "Hafta kunlarini belgilang yoki eski holatida qoldiring:"
        ),
        "group_full_edit_time": (
            "4/6 ⏰ <b>Dars vaqti</b>\n"
            "Hozirgi qiymat: <b>{current}</b>\n"
            "Dars vaqtini qanday belgilashni tanlang yoki eski holatida qoldiring:"
        ),
        "group_full_edit_price": (
            "5/6 💰 <b>Oylik to'lov summasi</b>\n"
            "Hozirgi qiymat: <b>{current}</b>\n"
            "Yangi summani kiriting (ming so'mda, masalan <code>500</code>) yoki eski holatida qoldiring:"
        ),
        "group_full_edit_tg_chat": (
            "6/6 💬 <b>Guruh Telegram Chat ID</b>\n"
            "Hozirgi qiymat: <b>{current}</b>\n"
            "Yangi Telegram Chat ID kiriting (masalan <code>-1001234567890</code>) yoki eski holatida qoldiring:"
        ),
        "group_change_broadcast": (
            "📢 <b>Guruh ma'lumotlari yangilandi!</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "👨‍🏫 Ustoz: <b>{teacher_name}</b>\n"
            "📆 Kunlar: <b>{days}</b> | ⏰ Vaqt: <b>{time}</b>\n"
            "🔢 Oylik darslar: <b>{count} ta</b>\n"
            "💰 Oylik to'lov: <b>{price}</b>\n\n"
            "<i>O'zgarishlar: {changes}</i>"
        ),
        "group_price_select_group": "💰 Oylik to‘lov summasini belgilash uchun guruhni tanlang:",
        "group_price_enter": (
            "💰 <b>{group} — Guruh to‘lov summasi</b>\n\n"
            "Oylik to‘lov summasini ming so'mda kiriting.\n"
            "💡 <i>Masalan:</i> <code>500</code> yozsangiz — avtomatik ravishda "
            "<b>500 000 so'm</b> deb saqlanadi (yoki to‘liq <code>500000</code> kiriting):"
        ),
        "group_price_invalid": (
            "❌ Noto‘g‘ri summa kiritildi. Iltimos, faqat musbat son kiriting "
            "(masalan: <code>500</code> → 500 000 so'm)."
        ),
        "group_price_saved": (
            "✅ <b>{group}</b> guruhi uchun oylik to‘lov summasi saqlandi: <b>{price}</b>."
        ),
        "group_price_not_set": "Belgilanmagan",
        "student_add_choose_method": (
            "➕ <b>Yangi talaba qo‘shish</b>\n\n"
            "Talabani qanday usulda qo‘shmoqchisiz?"
        ),
        "student_invite_link_created": (
            "🔗 <b>Talaba taklif havolasi yaratildi!</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "👉 Havola:\n<code>{invite_link}</code>\n\n"
            "Talaba ushbu havola orqali kirib, o‘z ismi va telefon raqamini yuborgach, "
            "sizga tasdiqlash uchun so‘rov keladi."
        ),

        # Common buttons
        "btn_back": "⬅️ Orqaga",
        "btn_cancel": "❌ Bekor qilish",
        "btn_confirm": "✅ Tasdiqlash",
        "btn_edit": "✏️ O‘zgartirish",
        "btn_details": "📄 Batafsil",
        "btn_detailed": "📄 Batafsil",
        "btn_compact": "🔼 Qisqacha",
        "btn_short": "📋 Qisqacha",
        "btn_present": "🟢 Qatnashdi",
        "btn_absent": "🔴 Kelmadi",
        "btn_finish": "✅ Yakunlash",

        # Admin menu buttons
        "menu_admin_groups": "📚 Guruhlar",
        "menu_admin_students": "👥 Talabalar & Zaxira",
        "menu_admin_schedule": "📅 Dars jadvali",
        "menu_admin_cancel_lesson": "🚫 Darsni bekor qilish",
        "menu_admin_attendance": "📋 Yo‘qlama",
        "menu_admin_payments": "💳 To‘lovlar",
        "menu_admin_debtors": "⚠️ Qarzdorlar",

        # Teacher menu buttons
        "menu_teacher_topic": "📝 Dars mavzusi",
        "menu_teacher_groups": "📚 Mening guruhlarim",
        "menu_teacher_attendance": "📋 Yo‘qlama qilish",
        "menu_teacher_add_student": "➕ Talaba qo‘shish",
        "menu_teacher_schedule": "📅 Dars jadvali",
        "menu_teacher_cancel_lesson": "🚫 Darsni bekor qilish",
        "menu_teacher_payments": "💳 To‘lovni tasdiqlash",
        "menu_teacher_debtors": "⚠️ Qarzdorlar",

        # Teacher detailed group roster view
        "teacher_roster_header": (
            "📚 <b>Guruh: {group}</b>\n"
            "👨‍🏫 Ustoz: <b>{teacher_name}</b>\n"
            "📆 Dars kunlari: <b>{days}</b> | ⏰ Vaqt: <b>{time}</b>\n"
            "🔢 Sikl: <b>{count} ta dars</b> | 👥 Jami faol talabalar: <b>{total} ta</b>\n\n"
            "🔗 Talabalar o‘zi qo‘shilish havolasi:\n<code>{join_link}</code>\n\n"
            "<b>Talabalar va ota-onalar ro‘yxati:</b>"
        ),
        "roster_student_line": (
            "{idx}. <b>{full_name}</b>\n"
            "   📞 Talaba: {phone} | 💬 {tg}"
        ),
        "roster_father_line": "   🧔‍♂️ Otasi: <b>{father_name}</b> | 📞 {father_phone}",
        "roster_mother_line": "   🧕 Onasi: <b>{mother_name}</b> | 📞 {mother_phone}",
        "roster_bot_status_line": "   🤖 Bot: Talaba ({stu_status}), Ota-ona ({par_status})",

        # Lesson Topic & Plan builder + Polite 1-Day Reminder
        "menu_lesson_topic": "📝 Dars mavzusi",
        "btn_enter_topic_plan": "📝 Mavzu/reja kiritish",
        "btn_past_topics_history": "📚 Mavzular tarixi",
        "topic_history_header": "📚 <b>{group} — Oldingi kiritilgan mavzular:</b>\n",
        "topic_history_empty": "ℹ️ Ushbu guruh uchun hali mavzu va reja kiritilmagan.",
        "reminder_teacher_1day_before": (
            "Assalomu alaykum, hurmatli <b>{teacher_name}</b> ustoz!\n"
            "Ertaga «<b>{group_name}</b>» guruhida darsingiz bor.\n"
            "Talabalar va ota-onalar oldindan tayyorlanishlari uchun ertangi dars "
            "mavzusi va rejasini kiritib qo'yishingizni iltimos qilamiz."
        ),
        "topic_select_group": "📝 Dars mavzusi va rejasini kiritish uchun guruhni tanlang:",
        "topic_select_date": (
            "📅 <b>{group}</b> — qaysi dars sanasi uchun mavzu va reja kiritasiz?"
        ),
        "topic_existing_view": (
            "📝 <b>Saqlangan dars mavzusi va rejasi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>\n"
            "📖 Mavzu: <b>{topic_title}</b>\n"
            "📋 Mazmuni / Uyga vazifa:\n<i>{lesson_details}</i>"
        ),
        "topic_enter_title": (
            "📖 <b>{group} ({date})</b> darsi uchun <b>Mavzu</b> nomini kiriting:"
        ),
        "topic_invalid_title": (
            "❌ Mavzu nomi bo‘sh bo‘lishi mumkin emas. Iltimos, mavzuni kiriting:"
        ),
        "topic_enter_details": (
            "📋 Rahmat! Endi ushbu darsda <b>nimalar o‘tilishi / dars mazmuni va uyga vazifa</b> "
            "haqida yozing:"
        ),
        "topic_invalid_details": (
            "❌ Iltimos, dars mazmunini kiriting (kamida bir nechta so‘z):"
        ),
        "topic_confirm_preview": (
            "📝 <b>Dars mavzusi va rejasi tayyor!</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>\n"
            "📖 Mavzu: <b>{topic_title}</b>\n"
            "📋 Nimalar o‘tiladi / Vazifa:\n<i>{lesson_details}</i>\n\n"
            "Ma'lumotni saqlab, guruh chatiga yuboramizmi?"
        ),
        "btn_topic_broadcast": "📢 Guruhga yuborish",
        "btn_send_to_group": "📢 Guruhga yuborish",
        "btn_topic_save_only": "💾 Faqat saqlash",
        "btn_topic_edit": "✏️ Tahrirlash",
        "topic_status_added": "➕ Mavzularga qo'shimcha kiritildi",
        "topic_status_updated": "✏️ Dars mavzusi o'zgartirildi",
        "topic_teacher_footer": "Guruh ustozi: {teacher_name}",
        "topic_saved": (
            "✅ <b>{group} ({date})</b> uchun dars mavzusi va rejasi saqlandi!"
        ),
        "topic_broadcasted": (
            "✅ Dars mavzusi va rejasi saqlandi hamda <b>{group}</b> Telegram guruhiga yuborildi!"
        ),
        "topic_no_group_chat": (
            "⚠️ Mavzu saqlandi, lekin <b>{group}</b> guruhiga Telegram chat bog‘lanmagan.\n"
            "Guruhga yuborish uchun Telegram guruh ichida <code>/link_group {group}</code> buyrug‘ini yozing."
        ),
        "topic_group_broadcast_msg": (
            "📢 <b>Dars mavzusi va rejasi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>\n"
            "📖 Mavzu: <b>{topic_title}</b>\n\n"
            "📝 <b>Darsda o‘tiladigan mavzular / vazifa:</b>\n{lesson_details}\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "topic_cancelled": "❌ Dars mavzusi va rejasini kiritish bekor qilindi.",

        # Student menu buttons
        "menu_student_group": "👥 Mening guruhim",
        "menu_student_schedule": "📅 Dars jadvali",
        "menu_student_payments": "💳 To‘lov va qarzlar",

        # Parent menu buttons
        "menu_parent_schedule": "📅 Farzandim jadvali",
        "menu_parent_payments": "💳 To‘lov va qarzlar",

        # Human-friendly cycle & lesson labels
        "human_cycle_label": "{num}-o‘quv oyi ({count} ta dars)",
        "human_cycle_label_prorated": "{num}-o‘quv oyi (qolgan {remaining} ta dars)",
        "lesson_status_present": "✅ Qatnashdi",
        "lesson_status_absent": "❌ Kelmadi",
        "lesson_status_pending": "⏳ Kutilmoqda",
        "lesson_line_template": "{lesson_num}-dars | {date} ({weekday}) — {status}",
        "next_payment_template": "{lesson_num}-dars yakunida ({date})",
        "payment_card_block": (
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>"
        ),

        # Schedule setup & cancel lesson
        "schedule_select_group": "📅 Dars jadvalini sozlash uchun guruhni tanlang:",
        "schedule_select_count": "Bir o‘quv oyidagi darslar sonini tanlang:",
        "schedule_select_days": (
            "Hafta dars kunlarini belgilang va «✅ Tasdiqlash» tugmasini bosing:"
        ),
        "schedule_enter_time": "Dars boshlanish vaqtini kiriting (format: <code>HH:MM</code>, masalan: <code>14:00</code>):",
        "schedule_invalid_time": "❌ Noto‘g‘ri vaqt formati. Iltimos <code>HH:MM</code> ko‘rinishida yozing (masalan: <code>09:00</code>).",
        "lesson_time_mode_prompt": "🕒 <b>Dars vaqtini qanday belgilaymiz?</b>\n\nTanlangan kunlar: <b>{days}</b>",
        "btn_lesson_time_uniform": "🕒 Hamma kunlarga bir xil vaqt",
        "btn_lesson_time_per_day": "⚙️ Har bir kun uchun alohida vaqt",
        "lesson_time_day_prompt": "{n}/{total} — <b>{day}</b> kuni dars soati nechada? (Masalan: <code>14:00</code>)",
        "lesson_time_missing_days_alert": "⚠️ Yangi kunlar uchun dars vaqti belgilanmagan. Iltimos, vaqtni qayta belgilang.",
        "schedule_confirm_summary": (
            "📅 <b>Dars jadvali tasdiqlansinmi?</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🔢 Oylik darslar soni: <b>{count} ta</b>\n"
            "📆 Kunlar: <b>{days}</b>\n"
            "⏰ Vaqt: <b>{time}</b>\n"
            "🗓 Birinchi o‘quv oyi: <b>{cycle_title}</b> ({start_date} — {end_date})"
        ),
        "schedule_saved": "✅ <b>{group}</b> guruhi uchun dars jadvali saqlandi va yangi o‘quv oyi jadvali yaratildi.",
        "schedule_notify_user": (
            "📅 <b>Dars jadvali yangilandi!</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📆 Kunlar: <b>{days}</b>\n"
            "⏰ Vaqt: <b>{time}</b>\n"
            "🔢 Har bir o‘quv oyi: <b>{count} ta dars</b>"
        ),
        "schedule_view_student": (
            "📅 <b>Dars jadvalingiz</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📆 Dars kunlari: <b>{days}</b>\n"
            "⏰ Dars vaqti: <b>{time}</b>\n"
            "📊 Oylik reja: <b>{count} ta dars</b>"
        ),
        "schedule_view_parent": (
            "📅 <b>Farzandingizning dars jadvali</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📆 Dars kunlari: <b>{days}</b>\n"
            "⏰ Dars vaqti: <b>{time}</b>\n"
            "📊 Oylik reja: <b>{count} ta dars</b>"
        ),
        "cancel_lesson_select_group": "🚫 Bugungi darsini bekor qilmoqchi bo‘lgan guruhni tanlang:",
        "cancel_lesson_no_today": "ℹ️ Bugun darsi belgilangan guruhlar topilmadi.",
        "cancel_lesson_enter_reason": "📝 <b>{group}</b> guruhi darsini bekor qilish sababini yozing:",
        "cancel_lesson_confirm": (
            "🚫 <b>Darsni bekor qilishni tasdiqlaysizmi?</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>\n"
            "📝 Sabab: <i>{reason}</i>"
        ),
        "cancel_lesson_notify_private": (
            "🚫 <b>Dars bekor qilindi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Bugungi ({date}) dars bekor qilindi.\n"
            "📝 Sabab: <i>{reason}</i>\n"
            "➡️ O‘quv oyi oxiriga qo‘shimcha dars sanasi qo‘shildi: <b>{new_end_date}</b>"
        ),
        "cancel_lesson_notify_group": (
            "🚫 <b>Diqqat! Bugungi dars bekor qilindi.</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>\n"
            "📝 Sabab: <i>{reason}</i>\n"
            "➡️ Ushbu dars o‘quv oyi oxiriga ({new_end_date}) ko‘chirildi."
        ),

        # Attendance
        "attendance_select_group": "📋 Yo‘qlama qilish uchun guruhni tanlang:",
        "attendance_no_groups_today": "ℹ️ Yo‘qlama uchun guruhlar topilmadi.",
        "attendance_btn_today": "📅 Bugun, {today_date}",
        "attendance_btn_other_day": "🗓 Boshqa kun",
        "attendance_past_date_notice": "⚠️ O'tib ketgan ({sana}) gi dars yo'qlamasi qilindi\n\n",
        "attendance_topic_line": "📖 Mavzu: \"{mavzu}\"\n",
        "attendance_signature": "Mishkat NTM Ma'muriyati",
        "attendance_student_present": (
            "🟢 Hurmatli <b>{talaba_ismi}</b>,\n\n"
            "Siz <b>{guruh_nomi}</b> guruhida <b>{sana_uz} ({hafta_kuni})</b> kungi o'tkazilgan <b>{dars_raqami}-dars</b>ga qatnashdingiz.\n"
            "{mavzu_qatori}Biz sizning bilim olishdagi qat'iyatingiz va ishtiyoqingizni yuqori baholaymiz."
            "{talaba_qarz_eslatmasi}\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "attendance_student_absent": (
            "🔴 Hurmatli <b>{talaba_ismi}</b>,\n\n"
            "Siz <b>{guruh_nomi}</b> guruhida <b>{sana_uz} ({hafta_kuni})</b> kungi o'tkazilgan <b>{dars_raqami}-dars</b>da qatnashmadingiz.\n"
            "{mavzu_qatori}Yangi mavzularni o'tkazib yubormaslik uchun dars materiallari va uyga vazifalarni ko'rib chiqishingizni tavsiya qilamiz. Keyingi darsda sizni albatta kutamiz!"
            "{talaba_qarz_eslatmasi}\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "attendance_student_debt_note": (
            "\n\n💳 Eslatma: Joriy o'quv oyi uchun <b>{qarz_summasi} so'm</b> to'lov hali amalga oshirilmagan. To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n"
        ),
        "attendance_parent_present": (
            "🟢 Assalomu alaykum, hurmatli {ota_ona_ismi}!\n\n"
            "Farzandingiz <b>{talaba_ismi}</b> <b>{guruh_nomi}</b> guruhida <b>{sana_uz} ({hafta_kuni})</b> kungi o'tkazilgan <b>{dars_raqami}-dars</b>ga qatnashdi.\n"
            "{mavzu_qatori}Biz farzandingizning bilim olishdagi qat'iyati va intilishini yuqori baholaymiz!"
            "{ota_ona_qarz_eslatmasi}\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "attendance_parent_absent": (
            "🔴 Assalomu alaykum, hurmatli {ota_ona_ismi}!\n\n"
            "Farzandingiz <b>{talaba_ismi}</b> <b>{guruh_nomi}</b> guruhida <b>{sana_uz} ({hafta_kuni})</b> kungi o'tkazilgan <b>{dars_raqami}-dars</b>da qatnashmadi.\n"
            "{mavzu_qatori}Yangi mavzularni o'tkazib yubormaslik uchun dars materiallari va uyga vazifalarni ko'rib chiqishini tavsiya qilamiz. Keyingi darsda albatta kutib qolamiz!"
            "{ota_ona_qarz_eslatmasi}\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "attendance_parent_debt_note": (
            "\n\n💳 Eslatma: Farzandingizning joriy o'quv oyi uchun <b>{qarz_summasi} so'm</b> to'lovi hali amalga oshirilmagan. To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n"
        ),
        "attendance_student_debt_note_prorated": (
            "\n\n💳 Eslatma: Joriy o‘quv oyining qolgan {remaining_lessons} ta darsi uchun <b>{qarz_summasi} so'm</b> to‘lov hali amalga oshirilmagan. To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n"
        ),
        "attendance_parent_debt_note_prorated": (
            "\n\n💳 Eslatma: Farzandingizning joriy o‘quv oyining qolgan {remaining_lessons} ta darsi uchun <b>{qarz_summasi} so'm</b> to‘lovi hali amalga oshirilmagan. To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n"
        ),
        "group_lesson_progress": (
            "📋 <b>Dars yakunlandi</b>\n\n"
            "📚 Guruh: <b>{group_name}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n"
            "✅ O‘tilgan dars: <b>{lesson_num}-dars</b> (jami <b>{total_lessons} ta</b> darsdan) — <b>{date_str}</b>\n"
            "{optional_topic_line}\n"
            "Guruh ustozi: {teacher_name}"
        ),
        "group_lesson_progress_topic_line": "📖 Mavzu: <b>{topic}</b>\n",
        # Stage 3 auto-attendance: neutral cycle progress only (no Keldi/Kelmadi).
        "auto_lesson_progress": (
            "📘 <b>Dars yakunlandi</b> | <b>{group_name}</b>\n"
            "📅 Sana: <b>{date_str}</b>\n"
            "📊 Oy holati: {lesson_num} / {total_lessons}-dars o'tildi\n"
            "👨‍🏫 Guruh ustozi: {teacher_name}\n"
            "— Mishkat NTM Ma'muriyati"
        ),
        # New month's fee: sent once, when the cycle's 1st lesson is marked.
        "cycle_fee_notice_student": (
            "🆕 <b>Yangi o‘quv oyi boshlandi</b>\n\n"
            "Hurmatli <b>{talaba_ismi}</b>,\n"
            "<b>{guruh_nomi}</b> guruhida yangi o‘quv oyining 1-darsi <b>{sana}</b> kuni o‘tkazildi.\n\n"
            "🗓 O‘quv oyi: <b>{oquv_oyi}</b>\n"
            "💰 Oylik to‘lov: <b>{summa} so'm</b>\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "cycle_fee_notice_parent": (
            "🆕 <b>Yangi o‘quv oyi boshlandi</b>\n\n"
            "Assalomu alaykum, hurmatli <b>{ota_ona_ismi}</b>!\n"
            "Farzandingiz <b>{talaba_ismi}</b> o‘qiyotgan <b>{guruh_nomi}</b> guruhida yangi o‘quv oyining "
            "1-darsi <b>{sana}</b> kuni o‘tkazildi.\n\n"
            "🗓 O‘quv oyi: <b>{oquv_oyi}</b>\n"
            "💰 Oylik to‘lov: <b>{summa} so'm</b>\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "btn_change_start_date": "📅 Boshlanish sanasini o‘zgartirish",
        "add_group_start_date_lines": (
            "📅 Boshlanish sanasi: <b>{start_date}</b>\n"
            "🏁 Sikl tugash sanasi: <b>{end_date}</b>"
        ),
        "add_group_calendar_title": (
            "📅 <b>Sikl boshlanish sanasini tanlang</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "Hozirgi tanlov: <b>{selected}</b>\n\n"
            "<i>O‘tgan yoki kelgusi sanani bosing.</i>"
        ),
        "btn_enroll_full": "📅 Oy boshidan beri o'qiyapti",
        "btn_enroll_new": "🆕 Bugundan (yangi qo'shilgan)",
        "enroll_choice_prompt": (
            "🗓 <b>{group}</b> guruhining joriy o‘quv oyida (<b>{cycle_title}</b>) "
            "<b>{past_count} ta</b> dars allaqachon o‘tib bo‘lgan.\n\n"
            "👤 Talaba: <b>{student_name}</b>\n\n"
            "Talaba qaysi holatda qo‘shiladi?"
        ),
        "btn_start_change": "📅 Boshlanish sanasini o‘zgartirish",
        "btn_start_from_cycle": "🔄 Sikl boshidan hisoblash",
        "start_pick": (
            "📅 <b>{name}</b> · {group}\n\n"
            "Hozir: <b>{start}</b> dan · {amount}\n\n"
            "Qaysi darsdan boshlab hisoblaymiz? Tugmani bosing yoki sanani yozing (masalan 20.12.2026)."
        ),
        "start_done": (
            "✅ <b>{name}</b> · {group}\n\n"
            "📅 Boshlanish: {old_date} → <b>{new_date}</b>\n"
            "💰 Shu sikl uchun: {old_amount} → <b>{new_amount}</b>\n"
            "💳 Jami qarzi: {old_debt} → <b>{new_debt}</b>"
        ),
        "start_cleared": "🧹 Davomat olib tashlandi: {dates}",
        "start_err_no_cycle": "⚠️ Talaba guruhning joriy siklida topilmadi. Hech narsa o‘zgarmadi.",
        "start_err_after_end": "⚠️ Bu sana joriy sikldan keyin. Hech narsa o‘zgarmadi.",
        "start_err_paid": (
            "⚠️ Bu sikl uchun to‘lov tasdiqlangan, shuning uchun summa o‘zgarmadi. "
            "Avval to‘lovni qaytaring (↩️), keyin sanani o‘zgartiring."
        ),
        "start_err_overpaid": "⚠️ Talaba bu sikl uchun yangi summadan ko‘p to‘lagan. Hech narsa o‘zgarmadi.",
        "start_err_date": "⚠️ Sanani shunday yozing: 20.12.2026",
        "start_marked_dates": "📅 Davomat ✅ belgilandi: <b>{dates}</b>",
        "start_mark_failed": "⚠️ Talaba guruhga o‘tkazildi, lekin davomatni avtomatik belgilab bo‘lmadi. Uni qo‘lda belgilang.",
        "start_marked_none": "📅 O‘tgan darslar belgilanmadi, davomat bugundan hisoblanadi.",
        "enroll_result_full": (
            "📚 O‘tgan <b>{marked} ta</b> dars jimgina ✅ deb belgilandi (xabarnomasiz).\n"
            "💰 To‘liq oylik to‘lov: <b>{amount} so'm</b>"
        ),
        "enroll_result_new": (
            "🆕 Joriy o‘quv oyining qolgan <b>{remaining} ta</b> darsi uchun to‘lov: "
            "<b>{amount} so'm</b>.\n"
            "Keyingi o‘quv oyidan boshlab to‘liq oylik to‘lov qo‘llanadi."
        ),
        "attendance_multi_header": (
            "📋 Assalomu alaykum, hurmatli {ota_ona_ismi}!\n\n"
            "Farzandlaringizning <b>{sana_uz} ({hafta_kuni})</b> kungi o'tkazilgan darslar bo'yicha davomat ma'lumoti:\n\n"
        ),
        "attendance_multi_child": (
            "{status_emoji} {tartib}. <b>{talaba_ismi}</b>\n"
            "📚 Dars/Guruh: <b>{guruh_nomi}</b> • <b>{dars_raqami}-dars</b>\n"
            "🗓 Dars kuni: {hafta_kuni} | Holati: {holat_matni}\n"
            "👨‍🏫 Ustoz: {oqituvchi_ismi}\n"
            "{mavzu_qatori}\n"
            "──────────────────"
        ),
        "attendance_multi_status_present": "Darsga qatnashdi",
        "attendance_multi_status_absent": "Darsga qatnashmadi",
        "attendance_multi_debt_title": "💳 To'lov eslatmasi:",
        "attendance_multi_debt_item": (
            "• <b>{talaba_ismi}</b> — <b>{qarz_summasi} so'm</b> qarzdorlik mavjud. "
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi."
        ),
        "parent_pay_header": "💳 Farzandlaringizning to'lov va qarzdorlik holati:\n\n",
        "parent_pay_child": (
            "👶 {tartib}. {talaba_ismi}\n"
            "📚 Dars/Guruh: {guruh_nomi}\n"
            "💵 Oylik to'lov: {oylik_tolov} so'm\n"
            "📊 Holati: {tolov_holati}\n"
            "❗️ Qarzdorlik: {qarz_summasi} so'm"
        ),
        "parent_pay_separator": "\n\n──────────────────\n\n",
        "parent_pay_total": "\n\n💰 Umumiy qarzdorlik: {umumiy_qarz} so'm",
        "parent_pay_status_paid": "✅ To'langan",
        "parent_pay_status_unpaid": "❌ To'lanmagan",
        "parent_sched_btn_back": "🔙 Ortga",
        "attendance_select_date": (
            "📅 <b>{group} — Yo‘qlama sanasini tanlang</b>\n\n"
            "Bugungi darsni belgilashingiz, qolib ketgan o‘tgan darsni to‘ldirishingiz "
            "yoki avval belgilangan yo‘qlamani tahrirlashingiz mumkin:"
        ),
        "attendance_date_btn_marked": "{date} ({weekday}) — ✅ Belgilangan",
        "attendance_date_btn_unmarked": "{date} ({weekday}) — ⏳ Belgilanmagan",
        "attendance_date_btn_cancelled": "{date} ({weekday}) — 🚫 Bekor qilingan",
        "attendance_no_cycle_dates": (
            "ℹ️ <b>{group}</b> guruhi uchun faol o‘quv oyi jadvali topilmadi. "
            "Avval «📅 Dars jadvali» bo‘limidan jadval yarating."
        ),
        "attendance_mark_title": (
            "📋 <b>Yo‘qlama: {group}</b> ({date})\n"
            "🟢 Kelgan / 🔴 Kelmagan — ismga bir bosish holatni almashtiradi.\n"
            "Tayyor bo‘lgach «✅ Yakunlash»ni bosing:"
        ),
        "attendance_pending_5min": (
            "⏳ <b>{group}</b> guruhi yo‘qlamasi navbatga qo‘yildi.\n"
            "5 daqiqadan so‘ng saqlanadi hamda talaba va ota-onalarga yuboriladi.\n\n"
            "🟢 Qatnashdi: <b>{present_count}</b> | 🔴 Kelmadi: <b>{absent_count}</b>"
        ),
        "attendance_saved_instant": (
            "✅ <b>Yo‘qlama saqlandi!</b>\n"
            "📚 Guruh: <b>{group}</b> | 📅 Sana: <b>{date}</b>\n"
            "🟢 Kelgan: <b>{present_count}</b> | 🔴 Kelmagan: <b>{absent_count}</b>\n"
            "📨 Talaba va ota-onalarga xabar yuborildi (takroriy xabar yuborilmaydi)."
        ),
        "att_date_not_in_cycle": (
            "📅 <b>{date}</b> — «{group}» guruhining joriy siklida bunday dars sanasi yo‘q.\n\n"
            "Bu qo‘shimcha (o‘rniga o‘tilgan) dars bo‘lsa, pastdagi tugma bilan "
            "bir bosishda qo‘shing — keyin yo‘qlama ochiladi."
        ),
        "att_btn_add_extra": "➕ {date} qo‘shimcha dars sifatida qo‘shish",
        "att_btn_extra_today": "➕ Bugun ({date}) qo‘shimcha dars",
        "att_extra_added": "✅ <b>{date}</b> «{group}» guruhiga qo‘shimcha dars sifatida qo‘shildi.",
        "att_cycle_rolled": "🔄 «{group}»: oldingi sikl yakunlandi, yangi sikl ochildi — <b>{cycle}</b>.",
        "att_save_failed": (
            "⚠️ Yo‘qlama hozir saqlanmadi (Google Sheets bilan aloqa uzildi). "
            "Belgilar saqlab qolindi — «✅ Yakunlash»ni qayta bosing."
        ),
        "att_date_unavailable": (
            "⚠️ «{group}» guruhi uchun {date} sanasini ochib bo‘lmadi. "
            "Guruh jadvalini tekshiring yoki administratorga murojaat qiling."
        ),
        "error_friendly": "⚠️ Kechirasiz, amal bajarilmadi. Birozdan so‘ng qayta urinib ko‘ring.",
        "attendance_updated_instant": (
            "🔄 <b>{group}</b> guruhi ({date}) yo‘qlamasi qayta tekshirilib yangilandi!\n\n"
            "🟢 Qatnashdi: <b>{present_count}</b> | 🔴 Kelmadi: <b>{absent_count}</b>"
        ),
        "attendance_cancelled": "❌ Yo‘qlama bekor qilindi. Ma'lumotlar saqlanmadi.",
        "attendance_committed": (
            "✅ <b>{group}</b> guruhi ({date}) yo‘qlamasi saqlandi "
            "va xabarnomalar yuborildi."
        ),
        "attendance_notify_present": (
            "🟢 <b>Davomat xabarnomasi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>\n"
            "Holat: <b>Qatnashdi ✅</b>"
        ),
        "attendance_notify_absent": (
            "🔴 <b>Davomat xabarnomasi</b>\n\n"
            "Assalomu alaykum, <b>{student_name}</b>!\n"
            "Siz <b>{date}</b> kungi <b>{group}</b> guruhi darsida qatnasha olmadingiz (Kelmadi ❌).\n"
            "Iltimos, keyingi darsgacha o‘tilgan mavzuni ko‘rib chiqib, tayyorlanib keling.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "attendance_notify_absent_parent": (
            "🔴 <b>Davomat xabarnomasi</b>\n\n"
            "Assalomu alaykum!\n"
            "Sizga shuni ma'lum qilamizki, farzandingiz <b>{student_name}</b> "
            "<b>{date}</b> kungi <b>{group}</b> guruhi darsida qatnashmadi (Kelmadi ❌).\n"
            "Iltimos, darslarga muntazam qatnashishini nazorat qilib borishingizni so‘raymiz.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "attendance_notify_updated_present": (
            "🔄 <b>Davomat holati yangilandi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 Sana: <b>{date}</b>\n"
            "Yangi holat: <b>Qatnashdi ✅</b>"
        ),
        "attendance_notify_updated_absent": (
            "🔄 <b>Davomat holati yangilandi</b>\n\n"
            "Assalomu alaykum, <b>{student_name}</b>!\n"
            "<b>{date}</b> kungi <b>{group}</b> guruhi darsidagi holatingiz "
            "<b>Kelmadi ❌</b> deb yangilandi.\n"
            "Iltimos, o‘tilgan mavzuni mustaqil o‘zlashtirib, keyingi darsga tayyorlanib keling.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "attendance_notify_updated_absent_parent": (
            "🔄 <b>Davomat holati yangilandi</b>\n\n"
            "Assalomu alaykum!\n"
            "Sizga ma'lum qilamizki, farzandingiz <b>{student_name}</b>ning "
            "<b>{date}</b> kungi <b>{group}</b> guruhi darsidagi davomati "
            "<b>Kelmadi ❌</b> deb yangilandi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "attendance_topic_addon": (
            "\n\n📚 Mavzu: <b>{topic_title}</b>\n"
            "📝 O'tilgan dars mazmuni: <i>{lesson_details}</i>"
        ),
        "attendance_topic_title_only_addon": (
            "\n\n📚 Mavzu: <b>{topic_title}</b>"
        ),
        "admin_attendance_report_compact": (
            "📋 <b>Davomat hisoboti{updated_badge}</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "👨‍🏫 Ustoz: <b>{teacher_name}</b>\n"
            "📅 Sana: <b>{date}</b> | ⏰ <b>{lesson_time}</b>\n"
            "🟢 Qatnashdi: <b>{present_count}</b> ta | 🔴 Kelmadi: <b>{absent_count}</b> ta"
        ),
        "admin_attendance_report_detailed": (
            "📋 <b>Davomat hisoboti (Batafsil){updated_badge}</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "👨‍🏫 Ustoz: <b>{teacher_name}</b>\n"
            "📅 Sana: <b>{date}</b> | ⏰ <b>{lesson_time}</b>\n"
            "🟢 Qatnashdi: <b>{present_count}</b> ta | 🔴 Kelmadi: <b>{absent_count}</b> ta\n\n"
            "🟢 <b>Qatnashganlar:</b>\n{present_lines}\n\n"
            "🔴 <b>Kelmaganlar (Aloqa uchun):</b>\n{absent_lines}\n\n"
            "⚠️ <b>Qarzdorlar:</b>\n{debtor_lines}"
        ),
        "admin_report_updated_tag": " (Yangilandi 🔄)",

        # Cycle completion & Payments (Confirm + Revert)
        "cycle_completed_remind_student": (
            "🔔 <b>O‘quv oyi yakunlandi!</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 Davr: <b>{cycle_title}</b>\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "cycle_completed_remind_parent": (
            "🔔 <b>O‘quv oyi yakunlandi!</b>\n\n"
            "👤 Farzandingiz: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 Davr: <b>{cycle_title}</b>\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "cycle_completed_report_teacher": (
            "📊 <b>O‘quv oyi yakunlandi: {group}</b>\n"
            "🗓 Yakunlangan davr: <b>{cycle_title}</b>\n"
            "🆕 Yangi o‘quv oyi avtomatik ochildi: <b>{next_cycle_title}</b>"
        ),
        "btn_payment_confirm": "✅ Tasdiqlash",
        "btn_payment_full": "✅ To'liq to'lov",
        "payment_partial_card_lines": (
            "🟡 Qisman to‘lov ({due} so'm dan)\n"
            "✅ To‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{remaining} so'm</b>"
        ),
        "btn_payment_partial": "💳 Qisman to'lov",
        "btn_payment_partial_edit": "✏️ Qisman to'lovni o'zgartirish",
        "payment_partial_edit_ask": (
            "✏️ <b>Qisman to‘lovni o‘zgartirish</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n\n"
            "💵 Umumiy oylik to‘lov: <b>{due} so'm</b>\n"
            "✅ Hozirgi to‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{remaining} so'm</b>\n\n"
            "✍️ To‘g‘ri (yangi) to‘langan summani yozing "
            "(masalan: <code>350000</code> yoki <code>350 ming</code>):"
        ),
        "payment_partial_edited": (
            "✏️ <b>Qisman to‘lov o‘zgartirildi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n\n"
            "💵 Umumiy oylik to‘lov: <b>{due} so'm</b>\n"
            "🔁 Avval: <b>{old_paid} so'm</b> → Yangi: <b>{paid} so'm</b>\n"
            "✅ To‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{remaining} so'm</b>"
        ),
        "payment_partial_edit_none": "ℹ️ Bu oy uchun qisman to‘lov yo‘q.",
        "payment_partial_ask": (
            "🟡 <b>Qisman to‘lov</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n\n"
            "💵 Umumiy oylik to‘lov: <b>{due} so'm</b>\n"
            "✅ To‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{remaining} so'm</b>\n\n"
            "✍️ To‘langan summani yozing (masalan: <code>300000</code> yoki <code>300 ming</code>):"
        ),
        "payment_partial_invalid": "⚠️ Summani tushunmadim. Masalan: <code>300000</code>, <code>300 ming</code> yoki <code>1,2 mln</code>.",
        "payment_partial_saved": (
            "🟡 <b>Qisman to‘lov saqlandi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n\n"
            "💵 Umumiy oylik to‘lov: <b>{due} so'm</b>\n"
            "✅ To‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{remaining} so'm</b>"
        ),
        "payment_partial_closed": "✅ <b>{student_name}</b> — {cycle_title}: to‘lov to‘liq yopildi ({paid} so'm).",
        "payment_partial_notice": (
            "🔔 <b>To‘lov qabul qilindi (qisman)</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n\n"
            "💵 Umumiy oylik to‘lov: <b>{due} so'm</b>\n"
            "✅ To‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{remaining} so'm</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "btn_payment_revert": "↩️ Qaytarish",
        "payment_select_group": "💰 To‘lovni tasdiqlash uchun guruhni tanlang:",
        "payment_select_student": "👤 Talabani tanlang (<b>{group}</b>):",
        "payment_select_cycle": "🗓 To‘lov qilinayotgan o‘quv oyini tanlang:",
        "payment_summary_compact": (
            "💰 <b>To‘lov ma'lumoti</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n"
            "📆 Keyingi to‘lov: <b>{next_payment_info}</b>\n"
            "💳 Holat: <b>{payment_status}</b>\n\n"
            "💳 Karta: <code>{card_number}</code> ({card_owner})"
        ),
        "payment_summary_detailed": (
            "💰 <b>To‘lov ma'lumoti (Batafsil)</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n"
            "📅 Davr: <b>{start_date} — {end_date}</b>\n"
            "📆 Keyingi to‘lov: <b>{next_payment_info}</b>\n"
            "🟢 Qatnashdi: <b>{present_count}</b> | 🔴 Kelmadi: <b>{absent_count}</b>\n"
            "💳 Holat: <b>{payment_status}</b>\n\n"
            "📋 <b>Darslar kunma-kun:</b>\n{dates_lines}\n\n"
            "💳 Karta: <code>{card_number}</code> ({card_owner})"
        ),
        "payment_pending_5min": (
            "⏳ <b>To‘lov navbatga qo‘yildi!</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n"
            "5 daqiqadan so‘ng jadvalda yashil rang bilan tasdiqlanadi va xabar yuboriladi."
        ),
        "payment_confirmed_student": (
            "✅ <b>To‘lovingiz tasdiqlandi!</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n"
            "Rahmat! O‘qishlaringizda omad tilaymiz."
        ),
        "payment_confirmed_parent": (
            "✅ <b>To‘lov tasdiqlandi!</b>\n\n"
            "👤 Farzandingiz: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>\n"
            "O‘z vaqtida to‘lov qilganingiz uchun rahmat!"
        ),
        "payment_confirmed_teacher": (
            "✅ <b>To‘lov yakuniy tasdiqlandi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b> ({group})\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>"
        ),
        "payment_confirmed_group": (
            "✅ <b>To‘lov tasdiqlandi!</b>\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O‘quv oyi: <b>{cycle_title}</b>"
        ),
        "payment_reverted_admin": (
            "↩️ <b>To'lov bekor qilindi (rad etildi)!</b>\n\n"
            "👤 Talaba: <b>{student_name}</b> ({group})\n"
            "🗓 O'quv oyi: <b>{cycle_title}</b>\n"
            "Qarzdorlik qayta tiklandi."
        ),
        "payment_reverted_student": (
            "↩️ <b>To'lov holati qaytarildi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O'quv oyi: <b>{cycle_title}</b>\n"
            "Ushbu oy uchun to'lov holati «To'lanmagan ❌» ga o'zgartirildi. "
            "Savolingiz bo'lsa, ustoz yoki admin bilan bog'laning."
        ),
        "payment_reverted_parent": (
            "↩️ <b>To'lov holati qaytarildi</b>\n\n"
            "👤 Farzandingiz: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O'quv oyi: <b>{cycle_title}</b>\n"
            "Ushbu oy uchun to'lov holati «To'lanmagan ❌» ga o'zgartirildi."
        ),
        "payment_reverted_teacher": (
            "↩️ <b>To'lov bekor qilindi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b> ({group})\n"
            "🗓 O'quv oyi: <b>{cycle_title}</b>"
        ),
        "payment_reverted_group": (
            "↩️ <b>To'lov holati o'zgartirildi</b>\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 O'quv oyi: <b>{cycle_title}</b> — To'lanmagan ❌"
        ),
        "student_payments_header": (
            "💳 <b>To‘lovlar va Darslar hisoboti</b>\n"
            "👤 Talaba: <b>{student_name}</b> ({group})\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>"
        ),
        "student_payment_cycle_compact": (
            "🗓 <b>{cycle_title}</b>\n"
            "📆 Keyingi to‘lov: <b>{next_payment_info}</b>\n"
            "Holat: <b>{status_label}</b>"
        ),
        "student_payment_cycle_detailed": (
            "🗓 <b>{cycle_title}</b>\n"
            "📅 Davr: <b>{start_date} — {end_date}</b>\n"
            "📆 Keyingi to‘lov: <b>{next_payment_info}</b>\n"
            "🟢 Qatnashdi: <b>{present_count}</b> | 🔴 Kelmadi: <b>{absent_count}</b>\n"
            "Holat: <b>{status_label}</b>\n\n"
            "📋 <b>Darslar kunma-kun:</b>\n{dates_lines}"
        ),
        "status_paid": "To‘langan ✅",
        "status_unpaid": "To‘lanmagan ❌",
        "status_active_cycle": "Joriy o‘quv oyi ⏳",
        "no_debts_msg": "✅ Sizda qarzdorlik mavjud emas.",

        # Debtors & Contacts
        "debtors_list_header": "⚠️ <b>Qarzdor talabalar ro‘yxati:</b>\n",
        "debtors_empty": "✅ Hozirda qarzdor talabalar yo‘q!",
        "debtor_item": "• <b>{student_name}</b> ({group}) — <i>{debts}</i> | Tel: {phone}",
        "contacts_header": "👥 <b>{group} guruhi kontaktlari:</b>\n",
        "contact_student_item": "• <b>{student_name}</b>\n  📞 {phone} | {tg}",
        "contacts_empty": "ℹ️ Ushbu guruhda faol talabalar topilmadi.",

        # Smart reminders
        "reminder_evening_before": (
            "🌙 <b>Ertangi dars eslatmasi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "⏰ Ertaga soat <b>{time}</b> da darsingiz bor. Vaqtida kelishni unutmang!"
        ),
        "reminder_morning_today": (
            "☀️ <b>Bugungi dars eslatmasi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "⏰ Bugun soat <b>{time}</b> da darsingiz bor."
        ),
        "reminder_1h_before": (
            "⏰ <b>Darsga 1 soat qoldi!</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🕒 Boshlanish vaqti: <b>{time}</b>. Yo‘lga chiqish vaqti keldi!"
        ),
        "reminder_weekly_debt_student": (
            "⚠️ <b>Qarzdorlik eslatmasi</b>\n\n"
            "👤 Talaba: <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "🗓 To‘lanmagan o‘quv oylari: <b>{debts}</b>\n\n"
            "💳 Karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>"
        ),
        "reminder_weekly_debt_parent": (
            "⚠️ <b>Qarzdorlik eslatmasi</b>\n\n"
            "👤 Farzandingiz: <b>{student_name}</b> ({group})\n"
            "🗓 To‘lanmagan o‘quv oylari: <b>{debts}</b>\n\n"
            "💳 Karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>"
        ),
        "weekly_debt_student_dm": (
            "⚠️ <b>Haftalik to‘lov eslatmasi</b>\n\n"
            "Hurmatli <b>{student_name}</b>,\n\n"
            "Sizning <b>{group_name}</b> guruhi bo‘yicha quyidagi o‘quv oyi uchun to‘lovingiz hali to‘liq amalga oshirilmagan:\n"
            "🗓 To‘lanmagan davr: <b>{debts}</b>\n\n"
            "💵 Umumiy oylik to‘lov: <b>{total_fee} so'm</b>\n"
            "✅ To‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{amount} so'm</b>\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "weekly_debt_parent_single_dm": (
            "⚠️ <b>Haftalik to‘lov eslatmasi</b>\n\n"
            "Assalomu alaykum, hurmatli <b>{parent_name}</b>!\n\n"
            "Farzandingiz <b>{student_name}</b>ning <b>{group_name}</b> guruhi bo‘yicha quyidagi o‘quv oyi uchun to‘lovi hali to‘liq amalga oshirilmagan:\n"
            "🗓 To‘lanmagan davr: <b>{debts}</b>\n\n"
            "💵 Umumiy oylik to‘lov: <b>{total_fee} so'm</b>\n"
            "✅ To‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{amount} so'm</b>\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "weekly_debt_parent_multi_dm": (
            "⚠️ <b>Haftalik to‘lov eslatmasi</b>\n\n"
            "Assalomu alaykum, hurmatli <b>{parent_name}</b>!\n\n"
            "Farzandlaringizning to‘lanmagan o‘quv oylari bo‘yicha ma’lumot:\n\n"
            "{children_blocks}\n\n"
            "━━━━━━━━━━━━━━\n"
            "💵 Umumiy oylik to‘lov: <b>{grand_fee} so'm</b>\n"
            "✅ To‘langan summa: <b>{grand_paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{grand_total} so'm</b>\n\n"
            "💳 To‘lov uchun karta: <code>{card_number}</code>\n"
            "👤 Karta egasi: <b>{card_owner}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "group_initial_fee_line": "💵 Oylik to‘lov: <b>{fee} so'm</b>",
        "group_fee_missing_admin": (
            "⚠️ «{group}» guruhiga oylik to‘lov summasi belgilanmagan. "
            "Guruh sozlamalaridan summani kiriting."
        ),
        "group_initial_notice": (
            "💳 <b>Oylik to‘lov eslatmasi</b>\n\n"
            "📚 Guruh: <b>{canonical_group}</b>\n\n"
            "Yangi o‘quv oyi boshlandi.{fee_line}\n\n"
            "💳 To‘lov uchun karta: <code>{card_esc}</code>\n"
            "👤 Karta egasi: <b>{owner_esc}</b>\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "group_weekly_reminder": (
            "Hurmatli talabalar! {month} oyi uchun to‘lovni hali amalga oshirmagan talabalar soni: <b>{unpaid_count} nafar</b>.\n\n"
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "weekly_debt_child_block": (
            "👶 <b>{student_name}</b>\n"
            "📚 Guruh: <b>{group_name}</b>\n"
            "🗓 To‘lanmagan davr: <b>{debts}</b>\n"
            "💵 Umumiy oylik to‘lov: <b>{total_fee} so'm</b>\n"
            "✅ To‘langan summa: <b>{paid} so'm</b>\n"
            "❗️ Qolgan qarz: <b>{amount} so'm</b>"
        ),
        "error_generic": "❌ Xatolik yuz berdi. Keyinroq qayta urinib ko‘ring.",
    },
    "cyrl": {
        # Language selection
        "choose_language": (
            "O‘zingizga qulay bo‘lgan tilni tanlang / "
            "Ўзингизга қулай бўлган тилни танланг:"
        ),
        "btn_lang_latn": "🇺🇿 O'zbekcha",
        "btn_lang_cyrl": "🇺🇿 Ўзбекча",
        "lang_saved": "✅ Тил муваффақиятли танланди: Ўзбекча (Кирилл).",
        "btn_change_lang": "🌐 Тил",
        "self_marker": "(сиз)",

        # FSM Lock Middleware
        "fsm_cancelled": "❌ Жорий жараён бекор қилинди.",

        # Roles & welcome
        "role_admin": "Админ",
        "role_teacher": "Устоз",
        "role_student": "Талаба",
        "role_parent": "Ота-она",
        "role_observer": "👁 Кузатувчи",
        "menu_observer_status": "📊 Кузатув ҳолати",
        "btn_admin_observers": "👁 Кузатувчилар",
        "observer_mirror_header": "👁 Кузатувчи нусхаси | {role}: {name} ({chat_id})",
        "observer_digest_header": "👁 Кузатувчи нусхаси | Гуруҳ: {group} ({count} та талабага юборилди)",
        "kb_refreshed_notice": "🔄 Бот янгиланди — пастки тугмалар янги ҳолатга мослаштирилди.",
        "observer_mirror_edited": "✏️ Таҳрирланган хабар",
        "observer_mirror_media": "📎 Медиа хабар",
        "observer_readonly": (
            "👁 Сиз <b>Кузатувчи</b> режимидасиз: бу рол фақат ўқиш учун.\n"
            "Устоз, талаба ва ота-оналарга юборилган хабарлар нусхаси сизга автоматик келади.\n"
            "Мавжуд бўлимлар: «📊 Бугун» ва «📈 Ҳисоботлар»."
        ),
        "observer_welcome": (
            "Ассалому алайкум, <b>{name}</b>!\n"
            "Сиз тизимга <b>👁 Кузатувчи</b> сифатида кирдингиз.\n\n"
            "Устоз, талаба ва ота-оналарга юбориладиган барча шахсий хабарларнинг "
            "нусхаси сизга автоматик юборилади. Бу рол фақат ўқиш учун."
        ),
        "observer_status": (
            "📊 <b>Кузатув ҳолати</b>\n\n"
            "👤 Рол: <b>👁 Кузатувчи</b>\n"
            "✅ Ҳолат: <b>фаол</b>\n"
            "📅 Қўшилган сана: <b>{since}</b>\n"
            "👁 Фаол кузатувчилар: <b>{count}</b>\n"
            "📨 Бугун олинган нусхалар: <b>{today}</b>\n"
            "🗂 Жами олинган нусхалар: <b>{total}</b>\n\n"
            "🔎 Кузатиладиган роллар: Устоз, Талаба, Ота-она\n"
            "🚫 Кузатилмайди: Админ хабарлари ва гуруҳ чатлари"
        ),
        "observer_link_invalid": "❌ Кузатувчи ҳаволаси яроқсиз ёки аллақачон ишлатилган.",
        "observer_admin_cannot": "⚠️ Админ ҳисобини кузатувчи қилиб бўлмайди.",
        "observer_admin_joined": (
            "👁 <b>Янги кузатувчи қўшилди</b>\n\n"
            "👤 {name}\n🆔 <code>{tg_id}</code>"
        ),
        "observer_removed_notice": (
            "ℹ️ Сизнинг <b>👁 Кузатувчи</b> ролингиз бекор қилинди. "
            "Энди хабарлар нусхаси сизга юборилмайди."
        ),
        "observer_assigned_notice": (
            "👁 Сиз админ томонидан <b>Кузатувчи</b> этиб тайинландингиз.\n"
            "Менюни очиш учун /start босинг."
        ),
        "observers_panel_title": "👁 <b>Кузатувчилар</b>",
        "observers_panel_empty": "Ҳозирча фаол кузатувчи йўқ.",
        "observers_panel_hint": (
            "Кузатувчилар Устоз, Талаба ва Ота-оналарга юборилган шахсий хабарларнинг "
            "нусхасини олади (Админ хабарлари ва гуруҳлар бундан мустасно)."
        ),
        "btn_observer_invite": "🔗 Таклиф ҳаволаси",
        "btn_observer_assign": "➕ ID орқали тайинлаш",
        "btn_observer_remove": "🗑 {name}",
        "observer_invite_link": (
            "🔗 <b>Кузатувчи таклиф ҳаволаси</b> (бир марталик):\n\n"
            "<code>{link}</code>\n\n"
            "Ҳаволани кузатувчига юборинг. У ҳаволани очгач, автоматик равишда "
            "👁 Кузатувчи сифатида рўйхатдан ўтади."
        ),
        "observer_assign_prompt": (
            "🆔 Кузатувчи қилинадиган фойдаланувчининг Telegram ID рақамини юборинг.\n"
            "Фойдаланувчи аввал ботга /start босган бўлиши керак."
        ),
        "observer_assign_bad_id": "⚠️ Telegram ID фақат рақамлардан иборат бўлиши керак.",
        "observer_assigned_ok": "✅ <b>{name}</b> (<code>{tg_id}</code>) кузатувчи этиб тайинланди.",
        "observer_removed_ok": "✅ <b>{name}</b> кузатувчилар рўйхатидан олиб ташланди.",
        "observer_not_found": "⚠️ Бундай фаол кузатувчи топилмади.",
        "observer_no_permission": "⛔️ Бу бўлим фақат админлар учун.",
        "welcome_menu": (
            "Ассалому алайкум, <b>{name}</b>!\n"
            "Сиз тизимга <b>{role}</b> сифатида кирдингиз.\n"
            "Керакли бўлимни танланг:"
        ),
        "welcome_menu_parent": (
            "Ассалому алайкум, <b>{name}</b>!\n"
            "👨‍👩‍👧 Сиз Ота-она сифатида тизимга кирдингиз!\n"
            "Керакли бўлимни танланг:"
        ),
        "profile_role_pick": (
            "🔄 <b>Отаси / Онаси ролини алмаштириш</b>\n\n"
            "Ҳозирги ролингиз: <b>{current_role}</b>\n"
            "Янги ролни танланг:"
        ),
        "profile_role_same": "ℹ️ Сиз аллақачон <b>{role}</b> сифатида рўйхатдан ўтгансиз.",
        "profile_role_switched": (
            "✅ Ролингиз <b>{role}</b> га ўзгартирилди.\n"
            "Барча фарзандларингиз бўйича маълумотлар янгиланди."
        ),
        "unregistered_user": (
            "Ассалому алайкум!\n"
            "Сизнинг ҳисобингиз ҳали тизимга боғланмаган.\n"
            "Илтимос, устозингиз ёки ўқув маркази администратори юборган "
            "махсус таклиф ҳаволаси орқали киринг."
        ),

        # Strict Role Lock & Admin Role-Change Request
        "role_lock_warning": (
            "⚠️ Сиз тизимда «{current_role}» сифатида рўйхатдан ўтгансиз. "
            "Бошқа ролга ўтиш учун аввал эски ролингиз бекор қилиниши керак."
        ),
        "btn_request_role_change": "📨 Сўров юбориш",
        "role_change_request_sent": (
            "✅ Ролни ўзгартириш бўйича сўровингиз админга юборилди. "
            "Тасдиқланишини кутинг."
        ),
        "role_change_admin_card": (
            "🔄 <b>Ролни ўзгартириш сўрови</b>\n\n"
            "👤 Фойдаланувчи: <b>{full_name}</b> (<code>{user_id}</code>)\n"
            "📌 Жорий роли: <b>{current_role}</b>\n"
            "🎯 Сўралаётган рол: <b>{requested_role}</b>"
        ),
        "btn_role_change_approve": "✅ Алмаштириш",
        "btn_role_change_reject": "❌ Рад этиш",
        "role_change_approved_user": (
            "✅ Админ сўровингизни тасдиқлади! Энди янги рол учун берилган "
            "таклиф ҳаволаси устига қайта босинг."
        ),
        "role_change_rejected_user": (
            "❌ Кечирасиз, ролни ўзгартириш бўйича сўровингиз админ томонидан рад этилди."
        ),
        "role_change_approved_admin": (
            "✅ Фойдаланувчи (<code>{user_id}</code>) нинг эски роли ўчирилди. "
            "Энди у янги таклиф ҳаволаси орқали қайта рўйхатдан ўтиши мумкин."
        ),
        "role_change_rejected_admin": "❌ Ролни ўзгартириш сўрови рад этилди.",

        # Dual-Role Admin Prompt & Role Switcher
        "dual_role_admin_prompt": (
            "Фойдаланувчи {full_name} тизимда аввалдан {old_role} сифатида мавжуд. "
            "Ҳозир эса {new_role} бўлиб ҳам қўшилмоқчи. Қандай тасдиқлаймиз?"
        ),
        "btn_dual_role_keep_both": "➕ Иккаласи қолсин",
        "btn_dual_role_replace": "🔄 Фақат янгиси",
        "btn_dual_role_reject": "❌ Рад этиш",
        "btn_switch_to_parent": "👨‍👩‍👧 Ота-она режими",
        "btn_switch_to_student": "🎓 Талаба режими",
        "notif_role_header_student": "🎓 <b>Шахсий дарсингиз бўйича:</b>",
        "notif_role_header_parent": "👨‍👩‍👧 <b>Фарзандингиз {talaba_ismi} бўйича:</b>",

        # Mandatory Name + Phone Sharing (Shared)
        "btn_share_phone": "📱 Телефон рақамни улашиш",
        "use_contact_button_only": (
            "⚠️ Илтимос, телефон рақамингизни қўлда ёзманг — пастдаги "
            "«📱 Телефон рақамни улашиш» тугмасини босинг."
        ),
        "own_contact_only": (
            "⚠️ Илтимос, фақат ўзингизнинг телефон рақамингизни улашинг."
        ),

        # Teacher invite & self-registration
        "teacher_invite_btn": "👨‍🏫 Устоз қўшиш",
        "teacher_add_enter_name": (
            "👨‍🏫 <b>Янги устоз таклиф ҳаволаси</b>\n\n"
            "Устознинг ҳақиқий <b>Фамилия ва Исмини</b> киритинг "
            "(масалан: <i>Каримов Сардор</i>):"
        ),
        "teacher_add_invalid_name": (
            "❌ Илтимос, устознинг Фамилия ва Исмини тўлиқ киритинг "
            "(камида 2 та сўз, масалан: <i>Каримов Сардор</i>):"
        ),
        "teacher_add_created": (
            "✅ <b>Устоз таклиф ҳаволаси яратилди!</b>\n\n"
            "👨‍🏫 Устоз: <b>{full_name}</b>\n"
            "🔗 Бир марталик ҳавола:\n<code>{invite_link}</code>\n\n"
            "Ушбу ҳаволани устозга юборинг. Устоз ботга кириб, исми ва телефон рақамини "
            "тасдиқлагач автоматик равишда тизимга қўшилади."
        ),
        "teacher_add_cancelled": "❌ Устоз таклиф ҳаволасини яратиш бекор қилинди.",
        "teacher_link_invalid": (
            "❌ Кечирасиз, ушбу устоз таклиф ҳаволаси яроқсиз ёки аллақачон ишлатилган."
        ),
        "teacher_self_reg_enter_name": (
            "👨‍🏫 <b>Устоз сифатида рўйхатдан ўтиш</b>\n\n"
            "✍️ Илтимос, ҳақиқий <b>Фамилия ва Исмингизни</b> тўлиқ киритинг "
            "(масалан: <i>Каримов Сардор</i>):"
        ),
        "teacher_self_reg_invalid_name": (
            "❌ Илтимос, Фамилия ва Исмингизни тўлиқ ёзинг (камида 2 та сўз, "
            "масалан: <i>Каримов Сардор</i>):"
        ),
        "teacher_self_reg_share_phone": (
            "📱 Раҳмат, <b>{full_name}</b>!\n"
            "Рўйхатдан ўтишни якунлаш учун пастдаги "
            "«📱 Телефон рақамни улашиш» тугмасини босинг:"
        ),
        "teacher_link_success": (
            "✅ Ассалому алайкум, <b>{teacher_name}</b>!\n"
            "Сиз тизимга <b>Устоз</b> сифатида муваффақиятли қўшилдингиз."
        ),

        # Admin Teacher Management (👨‍🏫 Устозлар бошқаруви)
        "menu_admin_manage_teachers": "👨‍🏫 Устозлар",
        "teacher_manage_title": (
            "👨‍🏫 <b>Устозлар бошқаруви</b>\n\n"
            "Рўйхатдан ўтган устозлардан бирини танланг ёки янги устоз таклиф ҳаволасини яратинг:"
        ),
        "teacher_manage_list_header": (
            "👨‍🏫 <b>Устозлар рўйхати:</b>\n"
            "Батафсил маълумот ва бошқариш учун устозни танланг:"
        ),
        "teacher_manage_empty": "ℹ️ Ҳозирча рўйхатдан ўтган устозлар мавжуд эмас.",
        "teacher_manage_card": (
            "👨‍🏫 <b>Устоз маълумотлари</b>\n\n"
            "🆔 Устоз ID: <code>{teacher_id}</code>\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📞 Телефон: {phone}\n"
            "💬 Telegram: {tg}\n"
            "📚 Бириктирилган гуруҳлар: <b>{groups}</b>"
        ),
        "teacher_manage_no_groups": "Ҳали бириктирилмаган",
        "teacher_manage_btn_assign": "🔗 Гуруҳ бириктириш",
        "teacher_manage_btn_delete": "🗑 Устозни ўчириш",
        "teacher_manage_assign_select_group": (
            "📚 <b>{full_name}</b> устозни бириктирмоқчи бўлган гуруҳни танланг:"
        ),
        "teacher_manage_assign_no_groups": "ℹ️ Ҳозирча тизимда гуруҳлар мавжуд эмас.",
        "teacher_manage_assign_success_admin": (
            "✅ Устоз <b>{full_name}</b> муваффақиятли равишда "
            "<b>{group}</b> гуруҳига бириктирилди!"
        ),
        "teacher_manage_assign_notify_teacher": (
            "👨‍🏫 Сиз <b>{group}</b> гуруҳига устоз сифада бириктирилдингиз!"
        ),
        "teacher_manage_delete_confirm": (
            "🗑 <b>Устозни ўчиришни тасдиқлайсизми?</b>\n\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "🆔 Устоз ID: <code>{teacher_id}</code>\n"
            "📚 Бириктирилган гуруҳлар: <b>{groups}</b>\n\n"
            "<i>Диққат: Устоз ўчирилса, унга бириктирилган барча гуруҳлардан устоз маълумоти тозаланади.</i>"
        ),
        "teacher_manage_delete_success": (
            "✅ Устоз <b>{full_name}</b> тизимдан муваффақиятли ўчирилди."
        ),
        "teacher_manage_delete_purged": (
            "\n🧹 Устознинг бот ҳисоби ва гуруҳ бириктирмалари тўлиқ тозаланди.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "teacher_manage_delete_notify_teacher": (
            "ℹ️ Сизнинг устозлик ҳисобингиз администратор томонидан тизимдан ўчирилди."
        ),
        "teacher_manage_cancelled": "❌ Устозлар бошқаруви ёпилди.",

        # Student Group Transfer / Dual Enrollment
        "stu_transfer_keep_question": (
            "Талаба <b>{student_name}</b> аввалги «<b>{old_group}</b>» гуруҳида ҳам қолдирилсинми?\n\n"
            "➡️ Янги танланган гуруҳ: <b>{new_group}</b>"
        ),
        "btn_stu_transfer_keep": "✅ Иккаласида қолсин",
        "btn_stu_transfer_move": "🔀 Фақат янгисида",
        "stu_transfer_success_dual_admin": (
            "✅ <b>Талаба қўшимча гуруҳга қўшилди!</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Аввалги гуруҳ: <b>{old_group}</b> (сақлаб қолинди)\n"
            "➕ Янги гуруҳ: <b>{new_group}</b> (🆔 <code>{new_student_id}</code>)"
        ),
        "stu_transfer_success_move_admin": (
            "✅ <b>Талаба янги гуруҳга ўтказилди!</b>\n\n"
            "👤 Талаба: <b>{student_name}</b> (<code>{student_id}</code>)\n"
            "📤 Аввалги гуруҳ: <b>{old_group}</b>\n"
            "📥 Янги гуруҳ: <b>{new_group}</b>"
        ),
        "stu_transfer_notify_dual_student": (
            "🎉 <b>Янги гуруҳга қўшилдингиз!</b>\n\n"
            "Ассалому алайкум, <b>{student_name}</b>!\n"
            "Сиз аввалги «<b>{old_group}</b>» гуруҳингизда қолган ҳолда қўшимча равишда "
            "«<b>{new_group}</b>» гуруҳига ҳам қабул қилиндингиз.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "stu_transfer_notify_move_student": (
            "🔄 <b>Гуруҳингиз ўзгартирилди!</b>\n\n"
            "Ассалому алайкум, <b>{student_name}</b>!\n"
            "Сиз «<b>{old_group}</b>» гуруҳидан «<b>{new_group}</b>» гуруҳига ўтказилдингиз.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "stu_transfer_notify_dual_father": (
            "📚 <b>Қўшимча гуруҳ хабарномаси</b>\n\n"
            "Ассалому алайкум, ҳурматли <b>{parent_name}</b>!\n"
            "Фарзандингиз <b>{student_name}</b> аввалги «<b>{old_group}</b>» гуруҳида ўқишини "
            "давом эттирган ҳолда қўшимча равишда «<b>{new_group}</b>» гуруҳига ҳам қўшилди.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "stu_transfer_notify_dual_mother": (
            "📚 <b>Қўшимча гуруҳ хабарномаси</b>\n\n"
            "Ассалому алайкум, ҳурматли <b>{parent_name}</b>!\n"
            "Фарзандингиз <b>{student_name}</b> аввалги «<b>{old_group}</b>» гуруҳида ўқишини "
            "давом эттирган ҳолда қўшимча равишда «<b>{new_group}</b>» гуруҳига ҳам қўшилди.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "stu_transfer_notify_move_father": (
            "🔄 <b>Гуруҳ ўзгариши хабарномаси</b>\n\n"
            "Ассалому алайкум, ҳурматли <b>{parent_name}</b>!\n"
            "Фарзандингиз <b>{student_name}</b> «<b>{old_group}</b>» гуруҳидан "
            "«<b>{new_group}</b>» гуруҳига ўтказилди.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "stu_transfer_notify_move_mother": (
            "🔄 <b>Гуруҳ ўзгариши хабарномаси</b>\n\n"
            "Ассалому алайкум, ҳурматли <b>{parent_name}</b>!\n"
            "Фарзандингиз <b>{student_name}</b> «<b>{old_group}</b>» гуруҳидан "
            "«<b>{new_group}</b>» гуруҳига ўтказилди.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "stu_transfer_notify_new_teacher": (
            "👨‍🏫 <b>Гуруҳингизга талаба қўшилди!</b>\n\n"
            "📚 Гуруҳ: <b>{new_group}</b>\n"
            "👤 Талаба: <b>{student_name}</b> (<code>{student_id}</code>)\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "stu_transfer_notify_old_teacher_moved": (
            "ℹ️ <b>Талаба бошқа гуруҳга ўтказилди</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📤 Аввалги гуруҳ: <b>{old_group}</b>\n"
            "📥 Янги гуруҳ: <b>{new_group}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),

        # Admin Management & Invite (?start=adm_<CODE>)
        "menu_admin_manage_admins": "👑 Админлар",
        "admin_manage_title": (
            "👑 <b>Админлар бошқаруви</b>\n\n"
            "Янги админ таклиф қилиш, мавжуд админлар рўйхатини кўриш ёки "
            "админни тизимдан ўчириш учун керакли амални танланг:"
        ),
        "btn_admin_create_invite": "🔗 Янги ҳавола",
        "btn_admin_list": "📋 Админлар рўйхати",
        "btn_admin_remove": "🗑 Админни ўчириш",
        "admin_invite_created": (
            "✅ <b>Янги админ таклиф ҳаволаси яратилди!</b>\n\n"
            "🔗 Бир марталик ҳавола:\n<code>{invite_link}</code>\n\n"
            "Ушбу ҳаволани бўлажак админга юборинг. Ҳавола орқали кириб, исм ва "
            "телефон рақамини тасдиқлагач автоматик равишда <b>Админ</b> бўлади."
        ),
        "admin_invite_invalid": (
            "❌ Кечирасиз, ушбу админ таклиф ҳаволаси яроқсиз ёки аллақачон ишлатилган."
        ),
        "admin_reg_enter_name": (
            "👑 <b>Админ сифатида рўйхатдан ўтиш</b>\n\n"
            "✍️ Илтимос, ҳақиқий <b>Фамилия ва Исмингизни</b> тўлиқ киритинг "
            "(масалан: <i>Каримов Сардор</i>):"
        ),
        "admin_reg_invalid_name": (
            "❌ Илтимос, Фамилия ва Исмингизни тўлиқ ёзинг (камида 2 та сўз, "
            "масалан: <i>Каримов Сардор</i>):"
        ),
        "admin_reg_share_phone": (
            "📱 Раҳмат, <b>{full_name}</b>!\n"
            "Админ сифатида рўйхатдан ўтишни якунлаш учун пастдаги "
            "«📱 Телефон рақамни улашиш» тугмасини босинг:"
        ),
        "admin_reg_success": (
            "✅ Ассалому алайкум, <b>{full_name}</b>!\n"
            "Сиз тизимга <b>Админ</b> сифатида муваффақиятли қўшилдингиз."
        ),
        "admin_reg_notify_inviter": (
            "👑 <b>Янги админ қўшилди!</b>\n\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📞 Телефон: <b>{phone}</b>\n"
            "🆔 Telegram ID: <code>{telegram_id}</code>"
        ),
        "admin_list_header": "👑 <b>Тизим админлари рўйхати:</b>\n",
        "admin_list_super_item": "• 🛡 <b>Бош Админ</b> (<code>{telegram_id}</code>)",
        "admin_list_dynamic_item": (
            "• 👤 <b>{full_name}</b> (<code>{telegram_id}</code>) | 📞 {phone}"
        ),
        "admin_list_empty": "ℹ️ Ҳозирча қўшимча админлар мавжуд эмас.",
        "admin_remove_select": "🗑 Тизимдан ўчирмоқчи бўлган админни танланг:",
        "admin_remove_confirm": (
            "🗑 <b>Админни ўчиришни тасдиқлайсизми?</b>\n\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "🆔 Telegram ID: <code>{telegram_id}</code>"
        ),
        "admin_removed_success": (
            "✅ Админ <b>{full_name}</b> тизимдан муваффақиятли ўчирилди."
        ),
        "admin_cannot_remove_self": (
            "⚠️ Ўзингизни админликдан ўчира олмайсиз."
        ),
        "admin_manage_cancelled": "❌ Админлар бошқаруви ёпилди.",

        # Student & Parent deep-link registration
        "link_student_not_found": (
            "❌ Кечирасиз, <code>{student_id}</code> ID рақамли талаба базадан топилмади. "
            "Админ ёки устоз билан боғланинг."
        ),
        "student_reg_enter_name": (
            "🎓 <b>Талаба сифатида рўйхатдан ўтиш</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n\n"
            "✍️ Илтимос, ҳақиқий <b>Фамилия ва Исмингизни</b> тўлиқ киритинг "
            "(масалан: <i>Алиев Вали</i>):"
        ),
        "student_reg_invalid_name": (
            "❌ Илтимос, Фамилия ва Исмингизни тўлиқ ёзинг (камида 2 та сўз, "
            "масалан: <i>Алиев Вали</i>):"
        ),
        "student_reg_share_phone": (
            "📱 Раҳмат, <b>{full_name}</b>!\n"
            "Энди пастдаги «📱 Телефон рақамни улашиш» тугмаси орқали "
            "ўзингизнинг телефон рақамингизни юборинг:"
        ),
        "link_success_student": (
            "✅ Ассалому алайкум, <b>{student_name}</b>!\n"
            "Сизнинг Telegram ҳисобингиз <b>{group}</b> гуруҳига талаба сифатида муваффақиятли боғланди."
        ),
        "parent_reg_choose_type": (
            "👨‍👩‍👧 <b>Ота-она сифатида рўйхатдан ўтиш</b>\n\n"
            "👤 Талаба: <b>{student_name}</b> ({group})\n"
            "Илтимос, ким эканлигингизни танланг:"
        ),
        "btn_parent_father": "🧔 Отаси",
        "btn_parent_mother": "🧕 Онаси",
        "parent_label_father": "Отаси",
        "parent_label_mother": "Онаси",
        "parent_reg_enter_name": (
            "✍️ Илтимос, ҳақиқий <b>Фамилия ва Исмингизни</b> тўлиқ киритинг "
            "(масалан: <i>Алиев Олим</i>):"
        ),
        "parent_reg_invalid_name": (
            "❌ Илтимос, Фамилия ва Исмингизни тўлиқ ёзинг (камида 2 та сўз):"
        ),
        "parent_reg_share_phone": (
            "📱 Раҳмат, <b>{full_name}</b>!\n"
            "Энди фарзандингиз дарслари ва тўловлари ҳақида хабарнома олиш учун "
            "пастдаги «📱 Телефон рақамни улашиш» тугмасини босинг:"
        ),
        "link_success_parent": (
            "✅ Ассалому алайкум, <b>{parent_name}</b>!\n"
            "Сизнинг Telegram ҳисобингиз <b>{student_name}</b> ({group} гуруҳи) "
            "учун <b>{parent_role}</b> сифатида муваффақиятли боғланди."
        ),
        "btn_student_no_phone": "📵 Телефон йўқ",
        "btn_add_children_via_parent": "👨‍👩‍👧‍👦 Ота-она орқали",

        # Personal Profile Editing
        "menu_profile": "⚙️ Маълумотларим",
        "profile_view_admin": (
            "👤 <b>Шахсий маълумотларим (Админ)</b>\n\n"
            "🆔 Telegram ID: <code>{user_id}</code>\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📞 Телефон: <b>{phone}</b>\n"
            "✈️ Telegram: <b>{tg}</b>"
        ),
        "menu_guest_courses": "📚 Курсларимиз",
        "menu_guest_enroll": "✍️ Курсга ёзилиш",
        "menu_guest_contact": "📍 Манзил ва алоқа",
        "menu_admin_courses": "📚 Курслар",
        "guest_welcome": (
            "Ассалому алайкум, <b>{name}</b>! 🌟\n\n"
            "<b>Мишкат НТМ</b>нинг расмий ботига хуш келибсиз!\n\n"
            "Бу ерда сиз:\n"
            "📚 курсларимиз ва нархлари билан танишишингиз,\n"
            "✍️ ўзингизга маъқул курсга ариза қолдиришингиз,\n"
            "📍 манзил ва алоқа маълумотларини олишингиз мумкин.\n\n"
            "Агар сиз аллақачон ўқувчимиз (ёки ота-она) бўлсангиз, устозингиз ёки "
            "администратор юборган махсус таклиф ҳаволаси орқали киринг.\n\n"
            "Керакли бўлимни танланг 👇"
        ),
        "profile_view_teacher": (
            "👤 <b>Шахсий маълумотларим (Устоз)</b>\n\n"
            "🆔 Устоз ID: <code>{teacher_id}</code>\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📞 Телефон: <b>{phone}</b>\n"
            "✈️ Telegram: <b>{tg}</b>"
        ),
        "profile_view_student": (
            "👤 <b>Шахсий маълумотларим (Талаба)</b>\n\n"
            "🆔 Талаба ID: <code>{student_id}</code>\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📞 Телефон: <b>{phone}</b>\n"
            "✈️ Telegram: <b>{tg}</b>"
        ),
        "profile_view_parent": (
            "👤 <b>Шахсий маълумотларим ({parent_role})</b>\n\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📞 Телефон: <b>{phone}</b>\n"
            "🎓 Фарзандингиз: <b>{student_name}</b> ({group})"
        ),
        "profile_enter_new_name": "✍️ Янги <b>Фамилия ва Исмингизни</b> киритинг:",
        "profile_share_new_phone": (
            "📱 Янги телефон рақамингизни юбориш учун пастдаги "
            "«📱 Телефон рақамни улашиш» тугмасини босинг:"
        ),
        "profile_updated": "✅ Шахсий маълумотларингиз муваффақиятли янгиланди!",

        # Group linking
        "link_group_private_error": (
            "ℹ️ Ушбу буйруқ фақат Telegram гуруҳ чатининг ичида ишлайди:\n"
            "<code>/link_group Гуруҳ_Номи</code>"
        ),
        "link_group_usage": (
            "ℹ️ Гуруҳ номини киритинг. Масалан:\n"
            "<code>/link_group Frontend</code>"
        ),
        "link_group_no_permission": (
            "❌ Сизда бу гуруҳни улаш учун рухсат йўқ. "
            "Фақат Админ ёки ушбу гуруҳнинг устози улаши мумкин."
        ),
        "link_group_not_found": (
            "❌ <b>{group}</b> номли гуруҳ Google Sheets'даги «Guruhlar» жадвалида топилмади."
        ),
        "link_group_success": (
            "✅ Ушбу Telegram гуруҳи <b>{group}</b> гуруҳи билан муваффақиятли боғланди!"
        ),
        "link_group_already_linked": (
            "ℹ️ Ушбу гуруҳ аллақачон ўқув маркази тизимига уланган ва эслатмалар фаол!\n\n"
            "Бу буйруқ фақат марказ маъмурияти (админ) томонидан гуруҳни биринчи марта "
            "улаш учун ишлатилади — сиздан ҳеч қандай қўшимча ҳаракат талаб этилмайди.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "link_group_admin_only": (
            "⚠️ Бу буйруқ фақат ўқув маркази админи учун мўлжалланган. "
            "Гуруҳни тизимга улашни админнинг ўзи амалга оширади."
        ),

        # Student Group Self-Join (?start=join_<Group>)
        "join_group_not_found": (
            "❌ Кечирасиз, бундай гуруҳ топилмади. Ҳаволани текшириб қайта уриниб кўринг."
        ),
        "join_already_in_group": (
            "ℹ️ <b>{student_name}</b>, сиз аллақачон <b>{group}</b> гуруҳига аъзосиз!"
        ),
        "join_enter_full_name": (
            "📚 <b>{group}</b> гуруҳига рўйхатдан ўтиш.\n\n"
            "✍️ Илтимос, ҳақиқий <b>Фамилия ва Исмингизни</b> тўлиқ киритинг "
            "(масалан: <i>Алиев Вали</i>):"
        ),
        "join_invalid_full_name": (
            "❌ Илтимос, Фамилия ва Исмингизни тўлиқ ёзинг (камида 2 та сўз, "
            "масалан: <i>Алиев Вали</i>):"
        ),
        "join_share_phone": (
            "📱 Раҳмат, <b>{full_name}</b>!\n"
            "Энди қуйидаги «📱 Телефон рақамни улашиш» тугмаси орқали "
            "телефон рақамингизни юборинг:"
        ),
        "join_btn_share_phone": "📱 Телефон рақамни улашиш",
        "join_use_contact_button": (
            "⚠️ Илтимос, рақамни қўлда ёзманг — пастдаги "
            "«📱 Телефон рақамни улашиш» тугмасини босинг."
        ),
        "join_own_contact_only": (
            "⚠️ Илтимос, фақат ўзингизнинг телефон рақамингизни улашинг."
        ),
        "join_request_sent": (
            "⏳ <b>Сўровингиз юборилди!</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📞 Телефон: <b>{phone}</b>\n\n"
            "Устоз ёки администратор тасдиқлашини кутинг."
        ),
        "join_cancelled": "❌ Гуруҳга рўйхатдан ўтиш бекор қилинди.",
        "join_approval_card": (
            "🆕 <b>Гуруҳга қўшилиш сўрови</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "👤 Ф.И.О.: <b>{full_name}</b>\n"
            "📞 Телефон: <b>{phone}</b>\n"
            "💬 Telegram: {tg}\n\n"
            "Талабани гуруҳга қабул қиласизми?"
        ),
        "join_btn_approve": "✅ Тасдиқлаш",
        "join_btn_reject": "❌ Рад этиш",
        "join_already_processed": "ℹ️ Ушбу сўров аллақачон кўриб чиқилган.",
        "join_no_permission": "❌ Сизда ушбу сўровни тасдиқлаш ҳуқуқи йўқ.",
        "join_approved_card": (
            "✅ <b>Сўров тасдиқланди!</b>\n"
            "👤 Талаба: <b>{full_name}</b> (<code>{student_id}</code>)\n"
            "📚 Гуруҳ: <b>{group}</b>"
        ),
        "join_rejected_card": (
            "❌ <b>Сўров рад этилди.</b>\n"
            "👤 Талаба: <b>{full_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>"
        ),
        "join_approved_student": (
            "🎉 <b>Табриклаймиз, {full_name}!</b>\n"
            "Сизнинг <b>{group}</b> гуруҳига қўшилиш сўровингиз тасдиқланди.\n"
            "🆔 Талаба ID: <code>{student_id}</code>"
        ),
        "join_rejected_student": (
            "❌ Кечирасиз, сизнинг <b>{group}</b> гуруҳига қўшилиш сўровингиз рад этилди."
        ),

        # Group Management, Full Update Wizard & Group Price Setup
        "group_menu_title": "📚 <b>Гуруҳлар бўлими</b>\nКеракли амални танланг:",
        "group_edit_select": "✏️ Таҳрирлаш учун гуруҳни танланг:",
        "group_edit_info": (
            "📚 <b>Гуруҳ: {group}</b>\n\n"
            "👨‍🏫 Устоз: <b>{teacher_name}</b>\n"
            "🔢 Ойлик дарслар: <b>{count} та</b>\n"
            "📆 Кунлар: <b>{days}</b>\n"
            "⏰ Вақт: <b>{time}</b>\n\n"
            "Қайси маълумотни ўзгартирмоқчисиз?"
        ),
        "group_edit_info_with_price": (
            "📚 <b>Гуруҳ: {group}</b>\n\n"
            "👨‍🏫 Устоз: <b>{teacher_name}</b>\n"
            "🔢 Ойлик дарслар: <b>{count} та</b>\n"
            "📆 Кунлар: <b>{days}</b>\n"
            "⏰ Вақт: <b>{time}</b>\n"
            "💰 Ойлик тўлов: <b>{price}</b>\n\n"
            "Қайси маълумотни ўзгартирмоқчисиз?"
        ),
        "grp_pending_prompt": (
            "✅ Сақланди! Ҳозирча <b>{count} та</b> ўзгариш йиғилди.\n{changes}\n\n"
            "Яна бошқа маълумотни янгилайсизми?"
        ),
        "btn_grp_pending_more": "✏️ Яна таҳрирлаш",
        "btn_grp_pending_send": "📢 Гуруҳга юбориш ({count})",
        "btn_grp_pending_quiet": "🔕 Хабарсиз якунлаш",
        "grp_pending_sent": (
            "📢 <b>{group}</b>: {count} та ўзгариш битта хабарда юборилди.\n"
            "📨 Етказилди: <b>{sent} та</b>"
        ),
        "grp_pending_quiet_done": "🔕 <b>{group}</b>: ўзгаришлар сақланди, хабар юборилмади.",
        "group_edit_saved": "✅ <b>{group}</b> гуруҳи маълумотлари янгиланди!",
        "btn_group_price": "💰 Тўлов суммаси",
        "btn_group_full_update": "🔄 Тўлиқ янгилаш",
        "btn_archive_group": "🗄 Захира гуруҳи",
        "btn_delete_group": "🗑 Гуруҳни ўчириш",
        "btn_keep_current": "⏭ Эскиси қолсин",
        # Admin "✏️ Гуруҳни таҳрирлаш" panel: one button per group attribute
        "btn_grp_edit_name": "📝 Гуруҳ номини ўзгартириш",
        "btn_grp_edit_teacher": "👨‍🏫 Устозни ўзгартириш",
        "btn_grp_edit_days": "📆 Дарс кунларини ўзгартириш",
        "btn_grp_edit_time": "⏰ Дарс вақтини ўзгартириш",
        "btn_grp_edit_price": "💰 Ойлик тўловни ўзгартириш",
        "btn_grp_edit_count": "🔢 Ойлик дарслар сонини ўзгартириш",
        "btn_grp_edit_chat": "💬 Гуруҳ чат ID ни ўзгартириш",
        "btn_grp_edit_start": "📅 Бошланиш санасини ўзгартириш",
        "menu_announcement": "📢 Эълон бериш",
        "menu_receipt_announce": "📢 Чек ҳақида эълон",
        "menu_blocked_users": "🚫 Блоклаганлар",
        "menu_homework": "📚 Уйга вазифа",
        "btn_grp_edit_daily": "🔁 Кунлик дарслар сонини ўзгартириш",
        "teacher_unchanged": "ℹ️ Устоз ўзгармади (аввалги устоз сақлаб қолинди).",
        # Lessons per day / agreed time
        "btn_daily_lessons_1": "1️⃣ Кунига 1 та дарс",
        "btn_daily_lessons_2": "2️⃣ Кунига 2 та дарс (Жуфт дарс)",
        "daily_lessons_line_single": "🔁 Кунлик дарслар: <b>1 та дарс</b>",
        "daily_lessons_line_double": "🔁 Кунлик дарслар: <b>2 та дарс (Жуфт дарс)</b>",
        "btn_lesson_time_agreed": "⏭ Вақтни ўтказиб юбориш (Келишилган вақтда)",
        "lesson_time_agreed_saved": "⏭ Дарс вақти: Келишилган вақтда",
        "agreed_time_label": "Келишилган вақтда",
        "lesson_time_enter_double": (
            "⏰ <b>Жуфт дарс</b>: ҳар бир дарс куни учун иккита вақт киритинг.\n"
            "Масалан: <code>10:00 / 11:30</code>"
        ),
        "lesson_time_day_double_hint": (
            "🔁 Жуфт дарс: иккита вақтни киритинг, масалан <code>10:00 / 11:30</code>"
        ),
        "lesson_time_invalid_double": (
            "❌ Нотўғри формат. Иккита вақтни <code>10:00 / 11:30</code> кўринишида "
            "киритинг (иккинчи дарс биринчисидан кейин бўлиши керак):"
        ),
        "agreed_time_teacher_reminder": (
            "👨‍🏫 Эртага <b>{guruh_nomi}</b> индивидуал гуруҳи билан дарс кунингиз "
            "({hafta_kuni}). Вақт келишилган тартибда белгиланган — талаба билан "
            "дарс вақтини келишиб олишингизни эслатамиз.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        # Attendance: double lessons + "🚫 Бугунги дарс бўлмайди"
        "attendance_select_session": (
            "📋 <b>{group}</b> — {date}\n\n"
            "Бу кунда 2 та дарс бор. Қайси дарс учун йўқлама қиласиз?"
        ),
        "attendance_session_btn": "{n}-дарс {icon}",
        "attendance_session_suffix": " — <b>{n}-дарс</b>",
        "attendance_session_cancelled": "🚫 Бу дарс бекор қилинган.",
        "btn_lesson_not_today": "🚫 Бугунги дарс бўлмайди",
        "btn_lesson_not_today_confirm": "✅ Ҳа, дарс бўлмайди",
        "lesson_not_today_only_today": "ℹ️ Бу тугма фақат бугунги дарс учун ишлайди.",
        "lesson_not_today_confirm": (
            "🚫 <b>Бугунги дарс бўлмайдими?</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>{session_line}\n\n"
            "Дарслар ҳисоблагичи оширилмайди, ушбу дарс ўқув ойининг охирига "
            "қўшимча дарс сифатида кўчирилади."
        ),
        "lesson_not_today_done": (
            "✅ <b>Бугунги дарс бекор қилинди.</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>{session_line}\n"
            "➡️ Ўрнига қўшимча дарс: <b>{new_date}</b>\n"
            "🔢 Ўтилган дарслар: <b>{counter}/{total}</b> (ўзгармади)"
        ),
        "lesson_not_today_already": "ℹ️ <b>{group}</b> гуруҳининг бугунги дарси аллақачон бекор қилинган.",
        "lesson_not_today_group_notice": (
            "🚫 <b>Бугунги дарс бўлмайди</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>{session_line}\n"
            "➡️ Дарс ўқув ойи охирига кўчирилди: <b>{new_date}</b>\n\n"
            "👨‍🏫 Устоз: {teacher_name}\n"
            "Мишкат НТМ Маъмурияти"
        ),
        # Teacher attendance escalation (counted from the lesson END)
        "attendance_alert_session_line": "\n🔁 Дарс: <b>{n}-дарс</b>",
        "btn_attendance_now": "📋 Йўқламани ўтказиш",
        "attendance_no_teacher": "устоз бириктирилмаган",
        "att_escalation_stage1": (
            "⚠️ <b>Бугунги йўқлама топширилмади</b>\n\n"
            "Ҳурматли устоз, <b>{guruh_nomi}</b> гуруҳининг бугунги дарси учун "
            "йўқлама ҳали киритилмаган.\n\n"
            "📅 Сана: <b>{sana}</b>\n"
            "⏰ Дарс вақти: <b>{dars_vaqti}</b>{session_line}\n\n"
            "Илтимос, қуйидаги тугма орқали йўқламани ўтказинг."
        ),
        "att_escalation_stage2": (
            "⏰ <b>Йўқлама ҳали ҳам киритилмади</b>\n\n"
            "📚 Гуруҳ: <b>{guruh_nomi}</b>\n"
            "📅 Сана: <b>{sana}</b>\n"
            "⏰ Дарс вақти: <b>{dars_vaqti}</b>{session_line}\n\n"
            "❗️ Диққат! Агар яна 30 дақиқа ичида йўқлама қилмасангиз, тизим "
            "автоматик равишда барча талабаларни «Келди» деб белгилайди."
        ),
        "att_escalation_auto_marked": (
            "🤖 <b>Йўқлама автоматик белгиланди</b>\n\n"
            "📚 Гуруҳ: <b>{guruh_nomi}</b>\n"
            "📅 Сана: <b>{sana}</b>{session_line}\n\n"
            "30 дақиқалик муҳлат тугади: йўқлама киритилмагани учун барча "
            "талабалар (<b>{count}</b> та) тизим томонидан «Келди» деб белгиланди. "
            "Хато бўлса, йўқламани қайта ўтказиб тўғрилашингиз мумкин."
        ),
        "att_auto_admin_notice": (
            "🤖 <b>Автоматик йўқлама бажарилди</b>\n\n"
            "📚 Гуруҳ: <b>{guruh_nomi}</b>\n"
            "👨‍🏫 Устоз: <b>{ustoz}</b>\n"
            "📅 Сана: <b>{sana}</b>{session_line}\n"
            "✅ «Келди» деб белгиланди: <b>{count}</b> та талаба\n\n"
            "Устоз дарс тугаганидан кейин 2,5 соат ичида йўқлама киритмади."
        ),
        # Group freeze (admin only)
        "group_frozen_notice": (
            "❄️ <b>Ушбу гуруҳ ҳозирда музлатилган.</b>\n"
            "{guruh_nomi}\n\nЙўқлама, эслатмалар ва тўлов ҳисоблаш тўхтатилган. "
            "Админ музлатишдан чиқаргач, ҳаммаси қайта ишлайди."
        ),
        "btn_group_freeze": "❄️ Гуруҳни музлатиш",
        "btn_group_unfreeze": "❄️ Музлатишдан чиқариш",
        "group_status_line": "\n📌 Ҳолат: <b>{status}</b>",
        "group_freeze_confirm": (
            "❄️ <b>{guruh_nomi}</b> гуруҳини музлатасизми?\n\n"
            "Музлатилган гуруҳ учун дарс эслатмалари, йўқлама (автоматик йўқлама "
            "ҳам), ойлик тўлов ҳисоблаш ва қарз эслатмалари тўхтатилади. "
            "Гуруҳ маълумотлари сақланиб қолади."
        ),
        "group_unfreeze_confirm": (
            "✅ <b>{guruh_nomi}</b> гуруҳини музлатишдан чиқарасизми?\n\n"
            "Дарс эслатмалари, йўқлама ва тўлов эслатмалари дарҳол қайта ишга тушади."
        ),
        "btn_confirm_yes": "✅ Ҳа, тасдиқлайман",
        "group_freeze_done": "❄️ <b>{guruh_nomi}</b> гуруҳи музлатилди ({sana}).",
        "group_unfreeze_done": "✅ <b>{guruh_nomi}</b> гуруҳи музлатишдан чиқарилди. Ҳолат: <b>✅ Фаол</b>.",
        "group_freeze_already": "ℹ️ <b>{guruh_nomi}</b> гуруҳи аллақачон музлатилган.",
        "group_unfreeze_already": "ℹ️ <b>{guruh_nomi}</b> гуруҳи аллақачон фаол.",
        "group_freeze_admin_only": "⛔️ Гуруҳни фақат Админ музлатиши ёки музлатишдан чиқариши мумкин.",
        "group_frozen_teacher_notice": (
            "❄️ <b>{guruh_nomi}</b> гуруҳи админ томонидан музлатилди.\n"
            "Музлатиш даврида йўқлама ва эслатмалар тўхтатилади."
        ),
        "group_unfrozen_teacher_notice": (
            "✅ <b>{guruh_nomi}</b> гуруҳи музлатишдан чиқарилди.\n"
            "Дарслар, йўқлама ва эслатмалар одатдагидек давом этади."
        ),
        # Main admin role switcher
        "btn_role_switch": "🔄 Ролни алмаштириш",
        # Bottom tab bar (reply keyboard) of every role
        "tab_admin_today": "📋 Бугун",
        "tab_admin_pay": "💳 Тўловлар",
        "tab_admin_study": "📚 Ўқув",
        "tab_admin_manage": "⚙️ Бошқарув",
        "tab_family_pay": "💳 Тўлов & Чек",
        "tab_family_study": "📊 Давомат & Дарс",
        "tab_profile": "👤 Профил",
        "tab_teacher_attendance": "📋 Йўқлама",
        "tab_teacher_tasks": "📚 Вазифа",
        "tab_teacher_groups": "👥 Гуруҳларим",
        "tab_observer_today": "📊 Бугун",
        "tab_observer_reports": "📈 Ҳисоботлар",
        "menu_more": "➕ Бошқа",
        "menu_admin_users_status": "👥 Фойдаланувчилар",
        "menu_general_settings": "⚙️ Умумий созламалар",
        "general_settings_title": "⚙️ <b>Умумий созламалар</b>\n\nКеракли бўлимни танланг:",
        "btn_settings_profile": "👤 Маълумотларим / ўзгартириш",
        "btn_settings_lang": "🌐 Тил",
        "btn_home": "🏠 Асосий меню",
        "menu_teacher_salary": "💰 Ойлик / Дарсларим",
        "menu_admin_money": "💳 Тўловлар & Қарз",
        "btn_attach_receipt": "📎 Чек бириктириш",
        "menu_admin_reports": "📊 Ҳисоботлар",
        "home_menu_title": "🏠 Асосий меню",
        "teacher_scope_blocked": (
            "🔒 Бу бўлим Устоз менюсида мавжуд эмас.\n"
            "Устоз учун очиқ бўлимлар: 📋 Йўқлама, 📝 Дарс мавзуси, "
            "📚 Уйга вазифа, 💳 Тўловни тасдиқлаш.\n"
            "Бошқа масалалар бўйича администраторга мурожаат қилинг."
        ),
        "teacher_scope_blocked_short": "🔒 Бу бўлим Устоз учун ёпиқ.",
        "menu_year_rollover": "🔄 Йил алмашуви",
        "year_rollover_confirm": "🔁 <b>Йил алмашуви: {old} → {new}</b>\n\nНима бўлади:\n• Ҳар бир гуруҳ учун <b>_{new}</b> жадвали очилади\n• Давом этаётган ой давомат ва тўлов белгилари билан кўчирилади\n• Ой тугаган бўлса, янги ой жадвали очилади (1-январдан олдин гуруҳ жадваллари ўзгармайди)\n• <b>_{old}</b> жадваллари яширилади (ўчирилмайди)\n\nБошлаймизми?",
        "year_rollover_yes": "✅ Ҳа, бошлаш",
        "year_rollover_no": "❌ Бекор қилиш",
        "year_rollover_running": "⏳ Йил алмашуви бажарилмоқда... Бу бир неча дақиқа олиши мумкин.",
        "year_rollover_cancelled": "❌ Йил алмашуви бекор қилинди.",
        "report_loading": "⏳ Ҳисобот тайёрланмоқда...",
        "report_today_title": "📊 <b>Бугунги ҳолат — {date}</b>",
        "report_groups_line": "📚 Гуруҳлар: <b>{total}</b> | бугун дарси бор: <b>{today}</b>",
        "report_att_line": "📋 Йўқлама: ✅ <b>{done}</b> та қилинган, ⏳ <b>{pending}</b> та кутилмоқда",
        "report_pending_groups": "⏳ Кутилаётган гуруҳлар: {groups}",
        "report_students_line": "👥 Фаол талабалар: <b>{active}</b> | ⏸ Захирада: <b>{reserve}</b>",
        "report_cash_today": "💵 Бугун тасдиқланган тўловлар: <b>{count}</b> та — <b>{amount}</b> сўм",
        "report_cash_month": "💰 {month} ойи кассаси: <b>{count}</b> та тўлов — <b>{amount}</b> сўм",
        "teacher_lessons_title": "💰 <b>Ойлик / Дарсларим</b>",
        "teacher_lessons_row": "📚 <b>{group}</b> — Жорий циклда: <b>{done}/{total}</b> дарс ўтилди",
        "teacher_lessons_total": "🧮 Жами жорий циклларда: <b>{done}</b> та дарс",
        "teacher_lessons_note": "ℹ️ Ойлик суммаси администратор томонидан ҳисобланади; бу ерда ўтилган дарсларингиз сони кўрсатилади.",
        "teacher_lessons_empty": "ℹ️ Сизга бириктирилган гуруҳ топилмади.",
        "role_switch_prompt": "🔄 <b>Ролни алмаштириш</b>\n\nҚайси рол менюсига ўтасиз?",
        "role_switch_admin": "👑 Админ",
        "role_switch_teacher": "👨‍🏫 Устоз",
        "role_switch_student": "🎓 Талаба",
        "role_switch_parent": "👨‍👩‍👧 Ота-она",
        "role_switch_observer": "👁 Кузатувчи",
        "role_switch_done": "✅ Рол алмаштирилди: <b>{role}</b>",
        "role_switch_cancelled": "❌ Ролни алмаштириш бекор қилинди.",
        "role_switch_forbidden": "⛔️ Ролни алмаштириш фақат админлар ва бир нечта ролга эга фойдаланувчилар учун.",
        "group_edit_extra_info": (
            "📅 Бошланиш санаси: <b>{start}</b>\n"
            "💬 Гуруҳ чат ID: <code>{chat}</code>"
        ),
        "grp_edit_enter_chat_id": (
            "💬 <b>{group}</b> — гуруҳ Telegram чат ID сини ўзгартириш\n\n"
            "Жорий чат ID: <code>{current}</code>\n\n"
            "Янги чат ID ни киритинг (масалан: <code>-1001234567890</code>):"
        ),
        "grp_edit_invalid_chat_id": (
            "❌ Чат ID нотўғри. Фақат рақамлардан иборат бўлиши керак "
            "(масалан: <code>-1001234567890</code>). Қайтадан киритинг:"
        ),
        "grp_edit_chat_saved": (
            "✅ <b>{group}</b> гуруҳининг чат ID си янгиланди: <code>{chat}</code>"
        ),
        "grp_edit_start_calendar_title": (
            "📅 <b>{group}</b> — бошланиш санасини ўзгартириш\n\n"
            "Жорий бошланиш санаси: <b>{current}</b>\n"
            "Дарс кунлари: <b>{days}</b> | Ойлик дарслар: <b>{count} та</b>\n\n"
            "Календардан янги бошланиш санасини танланг. Жорий циклнинг "
            "барча дарс саналари шу кундан бошлаб қайта тузилади:"
        ),
        "grp_edit_start_saved": (
            "✅ <b>{group}</b> гуруҳининг бошланиш санаси янгиланди!\n\n"
            "📅 Бошланиш: <b>{start}</b>\n"
            "🏁 Тугаш: <b>{end}</b>\n"
            "🔢 Ўтилган дарслар: <b>{elapsed}/{total}</b>\n\n"
            "🗓 <b>Янги дарс жадвали:</b>\n{schedule}"
        ),
        "grp_edit_start_all_past": (
            "⚠️ Бу санадан бошланган циклнинг барча дарслари аллақачон ўтиб кетган. "
            "Илтимос, яқинроқ санани танланг."
        ),
        "grp_edit_start_year_mismatch": (
            "⚠️ Жорий цикл {year}-йил жадвалида жойлашган. Илтимос, {year}-йил "
            "ичидаги санани танланг."
        ),
        "grp_edit_start_no_days": (
            "⚠️ Аввал гуруҳнинг дарс кунларини белгиланг."
        ),
        "grp_edit_start_nearest": "📅 {date} — энг яқин дарс куни",
        "callback_token_expired": (
            "⌛️ Бу тугма эскирган. Илтимос, менюдан қайтадан танланг."
        ),
        "group_full_edit_name": (
            "1/6 📝 <b>Гуруҳ номи</b>\n"
            "Ҳозирги қиймат: <b>{current}</b>\n"
            "Янги гуруҳ номини киритинг ёки «⏭ Эски ҳолатида қолдириш» тугмасини босинг:"
        ),
        "group_full_edit_count": (
            "2/6 🔢 <b>Ойлик дарслар сони</b>\n"
            "Ҳозирги қиймат: <b>{current} та</b>\n"
            "Янги дарс сонини танланг ёки эски ҳолатида қолдиринг:"
        ),
        "group_full_edit_days": (
            "3/6 📆 <b>Дарс кунлари</b>\n"
            "Ҳозирги қиймат: <b>{current}</b>\n"
            "Ҳафта кунларини белгиланг ёки эски ҳолатида қолдиринг:"
        ),
        "group_full_edit_time": (
            "4/6 ⏰ <b>Дарс вақти</b>\n"
            "Ҳозирги қиймат: <b>{current}</b>\n"
            "Дарс вақтини қандай белгилашни танланг ёки эски ҳолатида қолдиринг:"
        ),
        "group_full_edit_price": (
            "5/6 💰 <b>Ойлик тўлов суммаси</b>\n"
            "Ҳозирги қиймат: <b>{current}</b>\n"
            "Янги суммани киритинг (минг сўмда, масалан <code>500</code>) ёки эски ҳолатида қолдиринг:"
        ),
        "group_full_edit_tg_chat": (
            "6/6 💬 <b>Гуруҳ Telegram Chat ID</b>\n"
            "Ҳозирги қиймат: <b>{current}</b>\n"
            "Янги Telegram Chat ID киритинг (масалан <code>-1001234567890</code>) ёки эски ҳолатида қолдиринг:"
        ),
        "group_change_broadcast": (
            "📢 <b>Гуруҳ маълумотлари янгиланди!</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "👨‍🏫 Устоз: <b>{teacher_name}</b>\n"
            "📆 Кунлар: <b>{days}</b> | ⏰ Вақт: <b>{time}</b>\n"
            "🔢 Ойлик дарслар: <b>{count} та</b>\n"
            "💰 Ойлик тўлов: <b>{price}</b>\n\n"
            "<i>Ўзгаришлар: {changes}</i>"
        ),
        "group_price_select_group": "💰 Ойлик тўлов суммасини белгилаш учун гуруҳни танланг:",
        "group_price_enter": (
            "💰 <b>{group} — Гуруҳ тўлов суммаси</b>\n\n"
            "Ойлик тўлов суммасини минг сўмда киритинг.\n"
            "💡 <i>Масалан:</i> <code>500</code> ёзсангиз — автоматик равишда "
            "<b>500 000 сўм</b> деб сақланади (ёки тўлиқ <code>500000</code> киритинг):"
        ),
        "group_price_invalid": (
            "❌ Нотўғри сумма киритилди. Илтимос, фақат мусбат сон киритинг "
            "(масалан: <code>500</code> → 500 000 сўм)."
        ),
        "group_price_saved": (
            "✅ <b>{group}</b> гуруҳи учун ойлик тўлов суммаси сақланди: <b>{price}</b>."
        ),
        "group_price_not_set": "Белгиланмаган",
        "student_add_choose_method": (
            "➕ <b>Янги талаба қўшиш</b>\n\n"
            "Талабани қандай усулда қўшмоқчисиз?"
        ),
        "student_invite_link_created": (
            "🔗 <b>Талаба таклиф ҳаволаси яратилди!</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "👉 Ҳавола:\n<code>{invite_link}</code>\n\n"
            "Талаба ушбу ҳавола орқали кириб, ўз исми ва телефон рақамини юборгач, "
            "сизга тасдиқлаш учун сўров келади."
        ),

        # Common buttons
        "btn_back": "⬅️ Орқага",
        "btn_cancel": "❌ Бекор қилиш",
        "btn_confirm": "✅ Тасдиқлаш",
        "btn_edit": "✏️ Ўзгартириш",
        "btn_details": "📄 Батафсил",
        "btn_detailed": "📄 Батафсил",
        "btn_compact": "🔼 Қисқача",
        "btn_short": "📋 Қисқача",
        "btn_present": "🟢 Қатнашди",
        "btn_absent": "🔴 Келмади",
        "btn_finish": "✅ Якунлаш",

        # Admin menu buttons
        "menu_admin_groups": "📚 Гуруҳлар",
        "menu_admin_students": "👥 Талабалар & Захира",
        "menu_admin_schedule": "📅 Дарс жадвали",
        "menu_admin_cancel_lesson": "🚫 Дарсни бекор қилиш",
        "menu_admin_attendance": "📋 Йўқлама",
        "menu_admin_payments": "💳 Тўловлар",
        "menu_admin_debtors": "⚠️ Қарздорлар",

        # Teacher menu buttons
        "menu_teacher_topic": "📝 Дарс мавзуси",
        "menu_teacher_groups": "📚 Менинг гуруҳларим",
        "menu_teacher_attendance": "📋 Йўқлама қилиш",
        "menu_teacher_add_student": "➕ Талаба қўшиш",
        "menu_teacher_schedule": "📅 Дарс жадвали",
        "menu_teacher_cancel_lesson": "🚫 Дарсни бекор қилиш",
        "menu_teacher_payments": "💳 Тўловни тасдиқлаш",
        "menu_teacher_debtors": "⚠️ Қарздорлар",

        # Teacher detailed group roster view
        "teacher_roster_header": (
            "📚 <b>Гуруҳ: {group}</b>\n"
            "👨‍🏫 Устоз: <b>{teacher_name}</b>\n"
            "📆 Дарс кунлари: <b>{days}</b> | ⏰ Вақт: <b>{time}</b>\n"
            "🔢 Сикл: <b>{count} та дарс</b> | 👥 Жами фаол талабалар: <b>{total} та</b>\n\n"
            "🔗 Талабалар ўзи қўшилиш ҳаволаси:\n<code>{join_link}</code>\n\n"
            "<b>Талабалар ва ота-оналар рўйхати:</b>"
        ),
        "roster_student_line": (
            "{idx}. <b>{full_name}</b>\n"
            "   📞 Талаба: {phone} | 💬 {tg}"
        ),
        "roster_father_line": "   🧔‍♂️ Отаси: <b>{father_name}</b> | 📞 {father_phone}",
        "roster_mother_line": "   🧕 Онаси: <b>{mother_name}</b> | 📞 {mother_phone}",
        "roster_bot_status_line": "   🤖 Бот: Талаба ({stu_status}), Ота-она ({par_status})",

        # Lesson Topic & Plan builder + Polite 1-Day Reminder
        "menu_lesson_topic": "📝 Дарс мавзуси",
        "btn_enter_topic_plan": "📝 Мавзу/режа киритиш",
        "btn_past_topics_history": "📚 Мавзулар тарихи",
        "topic_history_header": "📚 <b>{group} — Олдинги киритилган мавзулар:</b>\n",
        "topic_history_empty": "ℹ️ Ушбу гуруҳ учун ҳали мавзу ва режа киритилмаган.",
        "reminder_teacher_1day_before": (
            "Ассалому алайкум, ҳурматли <b>{teacher_name}</b> устоз!\n"
            "Эртага «<b>{group_name}</b>» гуруҳида дарсингиз бор.\n"
            "Талабалар ва ота-оналар олдиндан тайёрланишлари учун эртанги дарс "
            "мавзуси ва режасини киритиб қўйишингизни илтимос қиламиз."
        ),
        "topic_select_group": "📝 Дарс мавзуси ва режасини киритиш учун гуруҳни танланг:",
        "topic_select_date": (
            "📅 <b>{group}</b> — қайси дарс санаси учун мавзу ва режа киритасиз?"
        ),
        "topic_existing_view": (
            "📝 <b>Сақланган дарс мавзуси ва режаси</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>\n"
            "📖 Мавзу: <b>{topic_title}</b>\n"
            "📋 Мазмуни / Уйга вазифа:\n<i>{lesson_details}</i>"
        ),
        "topic_enter_title": (
            "📖 <b>{group} ({date})</b> дарси учун <b>Мавзу</b> номини киритинг:"
        ),
        "topic_invalid_title": (
            "❌ Мавзу номи бўш бўлиши мумкин эмас. Илтимос, мавзуни киритинг:"
        ),
        "topic_enter_details": (
            "📋 Раҳмат! Энди ушбу дарсда <b>нималар ўтилиши / дарс мазмуни ва уйга вазифа</b> "
            "ҳақида ёзинг:"
        ),
        "topic_invalid_details": (
            "❌ Илтимос, дарс мазмунини киритинг (камида бир нечта сўз):"
        ),
        "topic_confirm_preview": (
            "📝 <b>Дарс мавзуси ва режаси тайёр!</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>\n"
            "📖 Мавзу: <b>{topic_title}</b>\n"
            "📋 Нималар ўтилади / Вазифа:\n<i>{lesson_details}</i>\n\n"
            "Маълумотни сақлаб, гуруҳ чатига юборамизми?"
        ),
        "btn_topic_broadcast": "📢 Гуруҳга юбориш",
        "btn_send_to_group": "📢 Гуруҳга юбориш",
        "btn_topic_save_only": "💾 Фақат сақлаш",
        "btn_topic_edit": "✏️ Таҳрирлаш",
        "topic_status_added": "➕ Мавзуларга қўшимча киритилди",
        "topic_status_updated": "✏️ Дарс мавзуси ўзгартирилди",
        "topic_teacher_footer": "Гуруҳ устози: {teacher_name}",
        "topic_saved": (
            "✅ <b>{group} ({date})</b> учун дарс мавзуси ва режаси сақланди!"
        ),
        "topic_broadcasted": (
            "✅ Дарс мавзуси ва режаси сақланди ҳамда <b>{group}</b> Telegram гуруҳига юборилди!"
        ),
        "topic_no_group_chat": (
            "⚠️ Мавзу сақланди, лекин <b>{group}</b> гуруҳига Telegram чат боғланмаган.\n"
            "Гуруҳга юбориш учун Telegram гуруҳ ичида <code>/link_group {group}</code> буйруғини ёзинг."
        ),
        "topic_group_broadcast_msg": (
            "📢 <b>Дарс мавзуси ва режаси</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>\n"
            "📖 Мавзу: <b>{topic_title}</b>\n\n"
            "📝 <b>Дарсда ўтиладиган мавзулар / вазифа:</b>\n{lesson_details}\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "topic_cancelled": "❌ Дарс мавзуси ва режасини киритиш бекор қилинди.",

        # Student menu buttons
        "menu_student_group": "👥 Менинг гуруҳим",
        "menu_student_schedule": "📅 Дарс жадвали",
        "menu_student_payments": "💳 Тўлов ва қарзлар",

        # Parent menu buttons
        "menu_parent_schedule": "📅 Фарзандим жадвали",
        "menu_parent_payments": "💳 Тўлов ва қарзлар",

        # Human-friendly cycle & lesson labels
        "human_cycle_label": "{num}-ўқув ойи ({count} та дарс)",
        "human_cycle_label_prorated": "{num}-ўқув ойи (қолган {remaining} та дарс)",
        "lesson_status_present": "✅ Қатнашди",
        "lesson_status_absent": "❌ Келмади",
        "lesson_status_pending": "⏳ Кутилмоқда",
        "lesson_line_template": "{lesson_num}-дарс | {date} ({weekday}) — {status}",
        "next_payment_template": "{lesson_num}-дарс якунида ({date})",
        "payment_card_block": (
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>"
        ),

        # Schedule setup & cancel lesson
        "schedule_select_group": "📅 Дарс жадвалини созлаш учун гуруҳни танланг:",
        "schedule_select_count": "Бир ўқув ойидаги дарслар сонини танланг:",
        "schedule_select_days": (
            "Ҳафта дарс кунларини белгиланг ва «✅ Тасдиқлаш» тугмасини босинг:"
        ),
        "schedule_enter_time": "Дарс бошланиш вақтини киритинг (формат: <code>HH:MM</code>, масалан: <code>14:00</code>):",
        "schedule_invalid_time": "❌ Нотўғри вақт формати. Илтимос <code>HH:MM</code> кўринишида ёзинг (масалан: <code>09:00</code>).",
        "lesson_time_mode_prompt": "🕒 <b>Дарс вақтини қандай белгилаймиз?</b>\n\nТанланган кунлар: <b>{days}</b>",
        "btn_lesson_time_uniform": "🕒 Ҳамма кунларга бир хил вақт",
        "btn_lesson_time_per_day": "⚙️ Ҳар бир кун учун алоҳида вақт",
        "lesson_time_day_prompt": "{n}/{total} — <b>{day}</b> куни дарс соати нечада? (Масалан: <code>14:00</code>)",
        "lesson_time_missing_days_alert": "⚠️ Янги кунлар учун дарс вақти белгиланмаган. Илтимос, вақтни қайта белгиланг.",
        "schedule_confirm_summary": (
            "📅 <b>Дарс жадвали тасдиқлансинми?</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🔢 Ойлик дарслар сони: <b>{count} та</b>\n"
            "📆 Кунлар: <b>{days}</b>\n"
            "⏰ Вақт: <b>{time}</b>\n"
            "🗓 Биринчи ўқув ойи: <b>{cycle_title}</b> ({start_date} — {end_date})"
        ),
        "schedule_saved": "✅ <b>{group}</b> гуруҳи учун дарс жадвали сақланди ва янги ўқув ойи жадвали яратилди.",
        "schedule_notify_user": (
            "📅 <b>Дарс жадвали янгиланди!</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📆 Кунлар: <b>{days}</b>\n"
            "⏰ Вақт: <b>{time}</b>\n"
            "🔢 Ҳар бир ўқув ойи: <b>{count} та дарс</b>"
        ),
        "schedule_view_student": (
            "📅 <b>Дарс жадвалингиз</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📆 Дарс кунлари: <b>{days}</b>\n"
            "⏰ Дарс вақти: <b>{time}</b>\n"
            "📊 Ойлик режа: <b>{count} та дарс</b>"
        ),
        "schedule_view_parent": (
            "📅 <b>Фарзандингизнинг дарс жадвали</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📆 Дарс кунлари: <b>{days}</b>\n"
            "⏰ Дарс вақти: <b>{time}</b>\n"
            "📊 Ойлик режа: <b>{count} та дарс</b>"
        ),
        "cancel_lesson_select_group": "🚫 Бугунги дарсини бекор қилмоқчи бўлган гуруҳни танланг:",
        "cancel_lesson_no_today": "ℹ️ Бугун дарси белгиланган гуруҳлар топилмади.",
        "cancel_lesson_enter_reason": "📝 <b>{group}</b> гуруҳи дарсини бекор қилиш сабабини ёзинг:",
        "cancel_lesson_confirm": (
            "🚫 <b>Дарсни бекор қилишни тасдиқлайсизми?</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>\n"
            "📝 Сабаб: <i>{reason}</i>"
        ),
        "cancel_lesson_notify_private": (
            "🚫 <b>Дарс бекор қилинди</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Бугунги ({date}) дарс бекор қилинди.\n"
            "📝 Сабаб: <i>{reason}</i>\n"
            "➡️ Ўқув ойи охирига қўшимча дарс санаси қўшилди: <b>{new_end_date}</b>"
        ),
        "cancel_lesson_notify_group": (
            "🚫 <b>Диққат! Бугунги дарс бекор қилинди.</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>\n"
            "📝 Сабаб: <i>{reason}</i>\n"
            "➡️ Ушбу дарс ўқув ойи охирига ({new_end_date}) кўчирилди."
        ),

        # Attendance
        "attendance_select_group": "📋 Йўқлама қилиш учун гуруҳни танланг:",
        "attendance_no_groups_today": "ℹ️ Йўқлама учун гуруҳлар топилмади.",
        "attendance_btn_today": "📅 Бугун, {today_date}",
        "attendance_btn_other_day": "🗓 Бошқа кун",
        "attendance_past_date_notice": "⚠️ Ўтиб кетган ({sana}) ги дарс йўқламаси қилинди\n\n",
        "attendance_topic_line": "📖 Мавзу: \"{mavzu}\"\n",
        "attendance_signature": "Мишкат НТМ Маъмурияти",
        "attendance_student_present": (
            "🟢 Ҳурматли <b>{talaba_ismi}</b>,\n\n"
            "Сиз <b>{guruh_nomi}</b> гуруҳида <b>{sana_uz} ({hafta_kuni})</b> кунги ўтказилган <b>{dars_raqami}-дарс</b>га қатнашдингиз.\n"
            "{mavzu_qatori}Биз сизнинг билим олишдаги қатъиятингиз ва иштиёқингизни юқори баҳолаймиз."
            "{talaba_qarz_eslatmasi}\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "attendance_student_absent": (
            "🔴 Ҳурматли <b>{talaba_ismi}</b>,\n\n"
            "Сиз <b>{guruh_nomi}</b> гуруҳида <b>{sana_uz} ({hafta_kuni})</b> кунги ўтказилган <b>{dars_raqami}-дарс</b>да қатнашмадингиз.\n"
            "{mavzu_qatori}Янги мавзуларни ўтказиб юбормаслик учун дарс материаллари ва уйга вазифаларни кўриб чиқишингизни тавсия қиламиз. Кейинги дарсда сизни албатта кутамиз!"
            "{talaba_qarz_eslatmasi}\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "attendance_student_debt_note": (
            "\n\n💳 Эслатма: Жорий ўқув ойи учун <b>{qarz_summasi} сўм</b> тўлов ҳали амалга оширилмаган. Тўловларни ўз вақтида амалга оширишингиз сўралади.\n"
        ),
        "attendance_parent_present": (
            "🟢 Ассалому алайкум, ҳурматли {ota_ona_ismi}!\n\n"
            "Фарзандингиз <b>{talaba_ismi}</b> <b>{guruh_nomi}</b> гуруҳида <b>{sana_uz} ({hafta_kuni})</b> кунги ўтказилган <b>{dars_raqami}-дарс</b>га қатнашди.\n"
            "{mavzu_qatori}Биз фарзандингизнинг билим олишдаги қатъияти ва интилишини юқори баҳолаймиз!"
            "{ota_ona_qarz_eslatmasi}\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "attendance_parent_absent": (
            "🔴 Ассалому алайкум, ҳурматли {ota_ona_ismi}!\n\n"
            "Фарзандингиз <b>{talaba_ismi}</b> <b>{guruh_nomi}</b> гуруҳида <b>{sana_uz} ({hafta_kuni})</b> кунги ўтказилган <b>{dars_raqami}-дарс</b>да қатнашмади.\n"
            "{mavzu_qatori}Янги мавзуларни ўтказиб юбормаслик учун дарс материаллари ва уйга вазифаларни кўриб чиқишини тавсия қиламиз. Кейинги дарсда албатта кутиб қоламиз!"
            "{ota_ona_qarz_eslatmasi}\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "attendance_parent_debt_note": (
            "\n\n💳 Эслатма: Фарзандингизнинг жорий ўқув ойи учун <b>{qarz_summasi} сўм</b> тўлови ҳали амалга оширилмаган. Тўловларни ўз вақтида амалга оширишингиз сўралади.\n"
        ),
        "attendance_student_debt_note_prorated": (
            "\n\n💳 Эслатма: Жорий ўқув ойининг қолган {remaining_lessons} та дарси учун <b>{qarz_summasi} сўм</b> тўлов ҳали амалга оширилмаган. Тўловларни ўз вақтида амалга оширишингиз сўралади.\n"
        ),
        "attendance_parent_debt_note_prorated": (
            "\n\n💳 Эслатма: Фарзандингизнинг жорий ўқув ойининг қолган {remaining_lessons} та дарси учун <b>{qarz_summasi} сўм</b> тўлови ҳали амалга оширилмаган. Тўловларни ўз вақтида амалга оширишингиз сўралади.\n"
        ),
        "group_lesson_progress": (
            "📋 <b>Дарс якунланди</b>\n\n"
            "📚 Гуруҳ: <b>{group_name}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "✅ Ўтилган дарс: <b>{lesson_num}-дарс</b> (жами <b>{total_lessons} та</b> дарсдан) — <b>{date_str}</b>\n"
            "{optional_topic_line}\n"
            "Гуруҳ устози: {teacher_name}"
        ),
        "group_lesson_progress_topic_line": "📖 Мавзу: <b>{topic}</b>\n",
        "auto_lesson_progress": (
            "📘 <b>Дарс якунланди</b> | <b>{group_name}</b>\n"
            "📅 Сана: <b>{date_str}</b>\n"
            "📊 Ой ҳолати: {lesson_num} / {total_lessons}-дарс ўтилди\n"
            "👨‍🏫 Гуруҳ устози: {teacher_name}\n"
            "— Мишкат НТМ Маъмурияти"
        ),
        "cycle_fee_notice_student": (
            "🆕 <b>Янги ўқув ойи бошланди</b>\n\n"
            "Ҳурматли <b>{talaba_ismi}</b>,\n"
            "<b>{guruh_nomi}</b> гуруҳида янги ўқув ойининг 1-дарси <b>{sana}</b> куни ўтказилди.\n\n"
            "🗓 Ўқув ойи: <b>{oquv_oyi}</b>\n"
            "💰 Ойлик тўлов: <b>{summa} сўм</b>\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "cycle_fee_notice_parent": (
            "🆕 <b>Янги ўқув ойи бошланди</b>\n\n"
            "Ассалому алайкум, ҳурматли <b>{ota_ona_ismi}</b>!\n"
            "Фарзандингиз <b>{talaba_ismi}</b> ўқиётган <b>{guruh_nomi}</b> гуруҳида янги ўқув ойининг "
            "1-дарси <b>{sana}</b> куни ўтказилди.\n\n"
            "🗓 Ўқув ойи: <b>{oquv_oyi}</b>\n"
            "💰 Ойлик тўлов: <b>{summa} сўм</b>\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "btn_change_start_date": "📅 Бошланиш санасини ўзгартириш",
        "add_group_start_date_lines": (
            "📅 Бошланиш санаси: <b>{start_date}</b>\n"
            "🏁 Сикл тугаш санаси: <b>{end_date}</b>"
        ),
        "add_group_calendar_title": (
            "📅 <b>Сикл бошланиш санасини танланг</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "Ҳозирги танлов: <b>{selected}</b>\n\n"
            "<i>Ўтган ёки келгуси санани босинг.</i>"
        ),
        "btn_enroll_full": "📅 Ой бошидан бери ўқияпти",
        "btn_enroll_new": "🆕 Бугундан (янги қўшилган)",
        "enroll_choice_prompt": (
            "🗓 <b>{group}</b> гуруҳининг жорий ўқув ойида (<b>{cycle_title}</b>) "
            "<b>{past_count} та</b> дарс аллақачон ўтиб бўлган.\n\n"
            "👤 Талаба: <b>{student_name}</b>\n\n"
            "Талаба қайси ҳолатда қўшилади?"
        ),
        "btn_start_change": "📅 Бошланиш санасини ўзгартириш",
        "btn_start_from_cycle": "🔄 Сикл бошидан ҳисоблаш",
        "start_pick": (
            "📅 <b>{name}</b> · {group}\n\n"
            "Ҳозир: <b>{start}</b> дан · {amount}\n\n"
            "Қайси дарсдан бошлаб ҳисоблаймиз? Тугмани босинг ёки санани ёзинг (масалан 20.12.2026)."
        ),
        "start_done": (
            "✅ <b>{name}</b> · {group}\n\n"
            "📅 Бошланиш: {old_date} → <b>{new_date}</b>\n"
            "💰 Шу сикл учун: {old_amount} → <b>{new_amount}</b>\n"
            "💳 Жами қарзи: {old_debt} → <b>{new_debt}</b>"
        ),
        "start_cleared": "🧹 Давомат олиб ташланди: {dates}",
        "start_err_no_cycle": "⚠️ Талаба гуруҳнинг жорий сиклида топилмади. Ҳеч нарса ўзгармади.",
        "start_err_after_end": "⚠️ Бу сана жорий сиклдан кейин. Ҳеч нарса ўзгармади.",
        "start_err_paid": (
            "⚠️ Бу сикл учун тўлов тасдиқланган, шунинг учун сумма ўзгармади. "
            "Аввал тўловни қайтаринг (↩️), кейин санани ўзгартиринг."
        ),
        "start_err_overpaid": "⚠️ Талаба бу сикл учун янги суммадан кўп тўлаган. Ҳеч нарса ўзгармади.",
        "start_err_date": "⚠️ Санани шундай ёзинг: 20.12.2026",
        "start_marked_dates": "📅 Давомат ✅ белгиланди: <b>{dates}</b>",
        "start_mark_failed": "⚠️ Талаба гуруҳга ўтказилди, лекин давоматни автоматик белгилаб бўлмади. Уни қўлда белгиланг.",
        "start_marked_none": "📅 Ўтган дарслар белгиланмади, давомат бугундан ҳисобланади.",
        "enroll_result_full": (
            "📚 Ўтган <b>{marked} та</b> дарс жимгина ✅ деб белгиланди (хабарномасиз).\n"
            "💰 Тўлиқ ойлик тўлов: <b>{amount} сўм</b>"
        ),
        "enroll_result_new": (
            "🆕 Жорий ўқув ойининг қолган <b>{remaining} та</b> дарси учун тўлов: "
            "<b>{amount} сўм</b>.\n"
            "Кейинги ўқув ойидан бошлаб тўлиқ ойлик тўлов қўлланади."
        ),
        "attendance_multi_header": (
            "📋 Ассалому алайкум, ҳурматли {ota_ona_ismi}!\n\n"
            "Фарзандларингизнинг <b>{sana_uz} ({hafta_kuni})</b> кунги ўтказилган дарслар бўйича давомат маълумоти:\n\n"
        ),
        "attendance_multi_child": (
            "{status_emoji} {tartib}. <b>{talaba_ismi}</b>\n"
            "📚 Дарс/Гуруҳ: <b>{guruh_nomi}</b> • <b>{dars_raqami}-дарс</b>\n"
            "🗓 Дарс куни: {hafta_kuni} | Ҳолати: {holat_matni}\n"
            "👨‍🏫 Устоз: {oqituvchi_ismi}\n"
            "{mavzu_qatori}\n"
            "──────────────────"
        ),
        "attendance_multi_status_present": "Дарсга қатнашди",
        "attendance_multi_status_absent": "Дарсга қатнашмади",
        "attendance_multi_debt_title": "💳 Тўлов эслатмаси:",
        "attendance_multi_debt_item": (
            "• <b>{talaba_ismi}</b> — <b>{qarz_summasi} сўм</b> қарздорлик мавжуд. "
            "Тўловларни ўз вақтида амалга оширишингиз сўралади."
        ),
        "parent_pay_header": "💳 Фарзандларингизнинг тўлов ва қарздорлик ҳолати:\n\n",
        "parent_pay_child": (
            "👶 {tartib}. {talaba_ismi}\n"
            "📚 Дарс/Гуруҳ: {guruh_nomi}\n"
            "💵 Ойлик тўлов: {oylik_tolov} сўм\n"
            "📊 Ҳолати: {tolov_holati}\n"
            "❗️ Қарздорлик: {qarz_summasi} сўм"
        ),
        "parent_pay_separator": "\n\n──────────────────\n\n",
        "parent_pay_total": "\n\n💰 Умумий қарздорлик: {umumiy_qarz} сўм",
        "parent_pay_status_paid": "✅ Тўланган",
        "parent_pay_status_unpaid": "❌ Тўланмаган",
        "parent_sched_btn_back": "🔙 Ортга",
        "attendance_select_date": (
            "📅 <b>{group} — Йўқлама санасини танланг</b>\n\n"
            "Бугунги дарсни белгилашингиз, қолиб кетган ўтган дарсни тўлдиришинги "
            "ёки аввал белгиланган йўқламани таҳрирлашингиз мумкин:"
        ),
        "attendance_date_btn_marked": "{date} ({weekday}) — ✅ Белгиланган",
        "attendance_date_btn_unmarked": "{date} ({weekday}) — ⏳ Белгиланмаган",
        "attendance_date_btn_cancelled": "{date} ({weekday}) — 🚫 Бекор қилинган",
        "attendance_no_cycle_dates": (
            "ℹ️ <b>{group}</b> гуруҳи учун фаол ўқув ойи жадвали топилмади. "
            "Аввал «📅 Дарс жадвали» бўлимидан жадвал яратинг."
        ),
        "attendance_mark_title": (
            "📋 <b>Йўқлама: {group}</b> ({date})\n"
            "🟢 Келган / 🔴 Келмаган — исмга бир босиш ҳолатни алмаштиради.\n"
            "Тайёр бўлгач «✅ Якунлаш»ни босинг:"
        ),
        "attendance_pending_5min": (
            "⏳ <b>{group}</b> гуруҳи йўқламаси навбатга қўйилди.\n"
            "5 дақиқадан сўнг сақланади ҳамда талаба ва ота-оналарга юборилади.\n\n"
            "🟢 Қатнашди: <b>{present_count}</b> | 🔴 Келмади: <b>{absent_count}</b>"
        ),
        "attendance_saved_instant": (
            "✅ <b>Йўқлама сақланди!</b>\n"
            "📚 Гуруҳ: <b>{group}</b> | 📅 Сана: <b>{date}</b>\n"
            "🟢 Келган: <b>{present_count}</b> | 🔴 Келмаган: <b>{absent_count}</b>\n"
            "📨 Талаба ва ота-оналарга хабар юборилди (такрорий хабар юборилмайди)."
        ),
        "att_date_not_in_cycle": (
            "📅 <b>{date}</b> — «{group}» гуруҳининг жорий циклида бундай дарс санаси йўқ.\n\n"
            "Бу қўшимча (ўрнига ўтилган) дарс бўлса, пастдаги тугма билан "
            "бир босишда қўшинг — кейин йўқлама очилади."
        ),
        "att_btn_add_extra": "➕ {date} қўшимча дарс сифатида қўшиш",
        "att_btn_extra_today": "➕ Бугун ({date}) қўшимча дарс",
        "att_extra_added": "✅ <b>{date}</b> «{group}» гуруҳига қўшимча дарс сифатида қўшилди.",
        "att_cycle_rolled": "🔄 «{group}»: олдинги цикл якунланди, янги цикл очилди — <b>{cycle}</b>.",
        "att_save_failed": (
            "⚠️ Йўқлама ҳозир сақланмади (Google Sheets билан алоқа узилди). "
            "Белгилар сақлаб қолинди — «✅ Якунлаш»ни қайта босинг."
        ),
        "att_date_unavailable": (
            "⚠️ «{group}» гуруҳи учун {date} санасини очиб бўлмади. "
            "Гуруҳ жадвалини текширинг ёки администраторга мурожаат қилинг."
        ),
        "error_friendly": "⚠️ Кечирасиз, амал бажарилмади. Бироздан сўнг қайта уриниб кўринг.",
        "attendance_updated_instant": (
            "🔄 <b>{group}</b> гуруҳи ({date}) йўқламаси қайта текширилиб янгиланди!\n\n"
            "🟢 Қатнашди: <b>{present_count}</b> | 🔴 Келмади: <b>{absent_count}</b>"
        ),
        "attendance_cancelled": "❌ Йўқлама бекор қилинди. Маълумотлар сақланмади.",
        "attendance_committed": (
            "✅ <b>{group}</b> гуруҳи ({date}) йўқламаси сақланди "
            "ва хабарномалар юборилди."
        ),
        "attendance_notify_present": (
            "🟢 <b>Давомат хабарномаси</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>\n"
            "Ҳолат: <b>Қатнашди ✅</b>"
        ),
        "attendance_notify_absent": (
            "🔴 <b>Давомат хабарномаси</b>\n\n"
            "Ассалому алайкум, <b>{student_name}</b>!\n"
            "Сиз <b>{date}</b> кунги <b>{group}</b> гуруҳи дарсида қатнаша олмадингиз (Келмади ❌).\n"
            "Илтимос, кейинги дарсгача ўтилган мавзуни кўриб чиқиб, тайёрланиб келинг.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "attendance_notify_absent_parent": (
            "🔴 <b>Давомат хабарномаси</b>\n\n"
            "Ассалому алайкум!\n"
            "Сизга шуни маълум қиламизки, фарзандингиз <b>{student_name}</b> "
            "<b>{date}</b> кунги <b>{group}</b> гуруҳи дарсида қатнашмади (Келмади ❌).\n"
            "Илтимос, дарсларга мунтазам қатнашишини назорат қилиб боришингизни сўраймиз.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "attendance_notify_updated_present": (
            "🔄 <b>Давомат ҳолати янгиланди</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Сана: <b>{date}</b>\n"
            "Янги ҳолат: <b>Қатнашди ✅</b>"
        ),
        "attendance_notify_updated_absent": (
            "🔄 <b>Давомат ҳолати янгиланди</b>\n\n"
            "Ассалому алайкум, <b>{student_name}</b>!\n"
            "<b>{date}</b> кунги <b>{group}</b> гуруҳи дарсидаги ҳолатингиз "
            "<b>Келмади ❌</b> деб янгиланди.\n"
            "Илтимос, ўтилган мавзуни мустақил ўзлаштириб, кейинги дарсга тайёрланиб келинг.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "attendance_notify_updated_absent_parent": (
            "🔄 <b>Давомат ҳолати янгиланди</b>\n\n"
            "Ассалому алайкум!\n"
            "Сизга маълум қиламизки, фарзандингиз <b>{student_name}</b>нинг "
            "<b>{date}</b> кунги <b>{group}</b> гуруҳи дарсидаги давомати "
            "<b>Келмади ❌</b> деб янгиланди.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "attendance_topic_addon": (
            "\n\n📚 Мавзу: <b>{topic_title}</b>\n"
            "📝 Ўтилган дарс мазмуни: <i>{lesson_details}</i>"
        ),
        "attendance_topic_title_only_addon": (
            "\n\n📚 Мавзу: <b>{topic_title}</b>"
        ),
        "admin_attendance_report_compact": (
            "📋 <b>Давомат ҳисоботи{updated_badge}</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "👨‍🏫 Устоз: <b>{teacher_name}</b>\n"
            "📅 Сана: <b>{date}</b> | ⏰ <b>{lesson_time}</b>\n"
            "🟢 Қатнашди: <b>{present_count}</b> та | 🔴 Келмади: <b>{absent_count}</b> та"
        ),
        "admin_attendance_report_detailed": (
            "📋 <b>Давомат ҳисоботи (Батафсил){updated_badge}</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "👨‍🏫 Устоз: <b>{teacher_name}</b>\n"
            "📅 Сана: <b>{date}</b> | ⏰ <b>{lesson_time}</b>\n"
            "🟢 Қатнашди: <b>{present_count}</b> та | 🔴 Келмади: <b>{absent_count}</b> та\n\n"
            "🟢 <b>Қатнашганлар:</b>\n{present_lines}\n\n"
            "🔴 <b>Келмаганлар (Алоқа учун):</b>\n{absent_lines}\n\n"
            "⚠️ <b>Қарздорлар:</b>\n{debtor_lines}"
        ),
        "admin_report_updated_tag": " (Янгиланди 🔄)",

        # Cycle completion & Payments (Confirm + Revert)
        "cycle_completed_remind_student": (
            "🔔 <b>Ўқув ойи якунланди!</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Давр: <b>{cycle_title}</b>\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "cycle_completed_remind_parent": (
            "🔔 <b>Ўқув ойи якунланди!</b>\n\n"
            "👤 Фарзандингиз: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Давр: <b>{cycle_title}</b>\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "cycle_completed_report_teacher": (
            "📊 <b>Ўқув ойи якунланди: {group}</b>\n"
            "🗓 Якунланган давр: <b>{cycle_title}</b>\n"
            "🆕 Янги ўқув ойи автоматик очилди: <b>{next_cycle_title}</b>"
        ),
        "btn_payment_confirm": "✅ Тасдиқлаш",
        "btn_payment_full": "✅ Тўлиқ тўлов",
        "payment_partial_card_lines": (
            "🟡 Қисман тўлов ({due} сўм дан)\n"
            "✅ Тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{remaining} сўм</b>"
        ),
        "btn_payment_partial": "💳 Қисман тўлов",
        "btn_payment_partial_edit": "✏️ Қисман тўловни ўзгартириш",
        "payment_partial_edit_ask": (
            "✏️ <b>Қисман тўловни ўзгартириш</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n\n"
            "💵 Умумий ойлик тўлов: <b>{due} сўм</b>\n"
            "✅ Ҳозирги тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{remaining} сўм</b>\n\n"
            "✍️ Тўғри (янги) тўланган суммани ёзинг "
            "(масалан: <code>350000</code> ёки <code>350 минг</code>):"
        ),
        "payment_partial_edited": (
            "✏️ <b>Қисман тўлов ўзгартирилди</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n\n"
            "💵 Умумий ойлик тўлов: <b>{due} сўм</b>\n"
            "🔁 Аввал: <b>{old_paid} сўм</b> → Янги: <b>{paid} сўм</b>\n"
            "✅ Тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{remaining} сўм</b>"
        ),
        "payment_partial_edit_none": "ℹ️ Бу ой учун қисман тўлов йўқ.",
        "payment_partial_ask": (
            "🟡 <b>Қисман тўлов</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n\n"
            "💵 Умумий ойлик тўлов: <b>{due} сўм</b>\n"
            "✅ Тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{remaining} сўм</b>\n\n"
            "✍️ Тўланган суммани ёзинг (масалан: <code>300000</code> ёки <code>300 минг</code>):"
        ),
        "payment_partial_invalid": "⚠️ Суммани тушунмадим. Масалан: <code>300000</code>, <code>300 минг</code> ёки <code>1,2 млн</code>.",
        "payment_partial_saved": (
            "🟡 <b>Қисман тўлов сақланди</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n\n"
            "💵 Умумий ойлик тўлов: <b>{due} сўм</b>\n"
            "✅ Тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{remaining} сўм</b>"
        ),
        "payment_partial_closed": "✅ <b>{student_name}</b> — {cycle_title}: тўлов тўлиқ ёпилди ({paid} сўм).",
        "payment_partial_notice": (
            "🔔 <b>Тўлов қабул қилинди (қисман)</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n\n"
            "💵 Умумий ойлик тўлов: <b>{due} сўм</b>\n"
            "✅ Тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{remaining} сўм</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "btn_payment_revert": "↩️ Қайтариш",
        "payment_select_group": "💰 Тўловни тасдиқлаш учун гуруҳни танланг:",
        "payment_select_student": "👤 Талабани танланг (<b>{group}</b>):",
        "payment_select_cycle": "🗓 Тўлов қилинаётган ўқув ойини танланг:",
        "payment_summary_compact": (
            "💰 <b>Тўлов маълумоти</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "📆 Кейинги тўлов: <b>{next_payment_info}</b>\n"
            "💳 Ҳолат: <b>{payment_status}</b>\n\n"
            "💳 Карта: <code>{card_number}</code> ({card_owner})"
        ),
        "payment_summary_detailed": (
            "💰 <b>Тўлов маълумоти (Батафсил)</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "📅 Давр: <b>{start_date} — {end_date}</b>\n"
            "📆 Кейинги тўлов: <b>{next_payment_info}</b>\n"
            "🟢 Қатнашди: <b>{present_count}</b> | 🔴 Келмади: <b>{absent_count}</b>\n"
            "💳 Ҳолат: <b>{payment_status}</b>\n\n"
            "📋 <b>Дарслар кунма-кун:</b>\n{dates_lines}\n\n"
            "💳 Карта: <code>{card_number}</code> ({card_owner})"
        ),
        "payment_pending_5min": (
            "⏳ <b>Тўлов навбатга қўйилди!</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "5 дақиқадан сўнг жадвалда яшил ранг билан тасдиқланади ва хабар юборилади."
        ),
        "payment_confirmed_student": (
            "✅ <b>Тўловингиз тасдиқланди!</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "Раҳмат! Ўқишларингизда омад тилаймиз."
        ),
        "payment_confirmed_parent": (
            "✅ <b>Тўлов тасдиқланди!</b>\n\n"
            "👤 Фарзандингиз: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "Ўз вақтида тўлов қилганингиз учун раҳмат!"
        ),
        "payment_confirmed_teacher": (
            "✅ <b>Тўлов якуний тасдиқланди</b>\n\n"
            "👤 Талаба: <b>{student_name}</b> ({group})\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>"
        ),
        "payment_confirmed_group": (
            "✅ <b>Тўлов тасдиқланди!</b>\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>"
        ),
        "payment_reverted_admin": (
            "↩️ <b>Тўлов бекор қилинди (рад этилди)!</b>\n\n"
            "👤 Талаба: <b>{student_name}</b> ({group})\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "Қарздорлик қайта тикланди."
        ),
        "payment_reverted_student": (
            "↩️ <b>Тўлов ҳолати қайтарилди</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "Ушбу ой учун тўлов ҳолати «Тўланмаган ❌» га ўзгартирилди. "
            "Саволингиз бўлса, устоз ёки админ билан боғланинг."
        ),
        "payment_reverted_parent": (
            "↩️ <b>Тўлов ҳолати қайтарилди</b>\n\n"
            "👤 Фарзандингиз: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>\n"
            "Ушбу ой учун тўлов ҳолати «Тўланмаган ❌» га ўзгартирилди."
        ),
        "payment_reverted_teacher": (
            "↩️ <b>Тўлов бекор қилинди</b>\n\n"
            "👤 Талаба: <b>{student_name}</b> ({group})\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b>"
        ),
        "payment_reverted_group": (
            "↩️ <b>Тўлов ҳолати ўзгартирилди</b>\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Ўқув ойи: <b>{cycle_title}</b> — Тўланмаган ❌"
        ),
        "student_payments_header": (
            "💳 <b>Тўловлар ва Дарслар ҳисоботи</b>\n"
            "👤 Талаба: <b>{student_name}</b> ({group})\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>"
        ),
        "student_payment_cycle_compact": (
            "🗓 <b>{cycle_title}</b>\n"
            "📆 Кейинги тўлов: <b>{next_payment_info}</b>\n"
            "Ҳолат: <b>{status_label}</b>"
        ),
        "student_payment_cycle_detailed": (
            "🗓 <b>{cycle_title}</b>\n"
            "📅 Давр: <b>{start_date} — {end_date}</b>\n"
            "📆 Кейинги тўлов: <b>{next_payment_info}</b>\n"
            "🟢 Қатнашди: <b>{present_count}</b> | 🔴 Келмади: <b>{absent_count}</b>\n"
            "Ҳолат: <b>{status_label}</b>\n\n"
            "📋 <b>Дарслар кунма-кун:</b>\n{dates_lines}"
        ),
        "status_paid": "Тўланган ✅",
        "status_unpaid": "Тўланмаган ❌",
        "status_active_cycle": "Жорий ўқув ойи ⏳",
        "no_debts_msg": "✅ Сизда қарздорлик мавжуд эмас.",

        # Debtors & Contacts
        "debtors_list_header": "⚠️ <b>Қарздор талабалар рўйхати:</b>\n",
        "debtors_empty": "✅ Ҳозирда қарздор талабалар йўқ!",
        "debtor_item": "• <b>{student_name}</b> ({group}) — <i>{debts}</i> | Тел: {phone}",
        "contacts_header": "👥 <b>{group} гуруҳи контактлари:</b>\n",
        "contact_student_item": "• <b>{student_name}</b>\n  📞 {phone} | {tg}",
        "contacts_empty": "ℹ️ Ушбу гуруҳда фаол талабалар топилмади.",

        # Smart reminders
        "reminder_evening_before": (
            "🌙 <b>Эртанги дарс эслатмаси</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "⏰ Эртага соat <b>{time}</b> да дарсингиз бор. Вақтида келишни унутманг!"
        ),
        "reminder_morning_today": (
            "☀️ <b>Бугунги дарс эслатмаси</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "⏰ Бугун соат <b>{time}</b> да дарсингиз бор."
        ),
        "reminder_1h_before": (
            "⏰ <b>Дарсга 1 соат қолди!</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🕒 Бошланиш вақти: <b>{time}</b>. Йўлга чиқиш вақти келди!"
        ),
        "reminder_weekly_debt_student": (
            "⚠️ <b>Қарздорлик эслатмаси</b>\n\n"
            "👤 Талаба: <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "🗓 Тўланмаган ўқув ойлари: <b>{debts}</b>\n\n"
            "💳 Карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>"
        ),
        "reminder_weekly_debt_parent": (
            "⚠️ <b>Қарздорлик эслатмаси</b>\n\n"
            "👤 Фарзандингиз: <b>{student_name}</b> ({group})\n"
            "🗓 Тўланмаган ўқув ойлари: <b>{debts}</b>\n\n"
            "💳 Карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>"
        ),
        "weekly_debt_student_dm": (
            "⚠️ <b>Ҳафталик тўлов эслатмаси</b>\n\n"
            "Ҳурматли <b>{student_name}</b>,\n\n"
            "Сизнинг <b>{group_name}</b> гуруҳи бўйича қуйидаги ўқув ойи учун тўловингиз ҳали тўлиқ амалга оширилмаган:\n"
            "🗓 Тўланмаган давр: <b>{debts}</b>\n\n"
            "💵 Умумий ойлик тўлов: <b>{total_fee} сўм</b>\n"
            "✅ Тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{amount} сўм</b>\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "weekly_debt_parent_single_dm": (
            "⚠️ <b>Ҳафталик тўлов эслатмаси</b>\n\n"
            "Ассалому алайкум, ҳурматли <b>{parent_name}</b>!\n\n"
            "Фарзандингиз <b>{student_name}</b>нинг <b>{group_name}</b> гуруҳи бўйича қуйидаги ўқув ойи учун тўлови ҳали тўлиқ амалга оширилмаган:\n"
            "🗓 Тўланмаган давр: <b>{debts}</b>\n\n"
            "💵 Умумий ойлик тўлов: <b>{total_fee} сўм</b>\n"
            "✅ Тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{amount} сўм</b>\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "weekly_debt_parent_multi_dm": (
            "⚠️ <b>Ҳафталик тўлов эслатмаси</b>\n\n"
            "Ассалому алайкум, ҳурматли <b>{parent_name}</b>!\n\n"
            "Фарзандларингизнинг тўланмаган ўқув ойлари бўйича маълумот:\n\n"
            "{children_blocks}\n\n"
            "━━━━━━━━━━━━━━\n"
            "💵 Умумий ойлик тўлов: <b>{grand_fee} сўм</b>\n"
            "✅ Тўланган сумма: <b>{grand_paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{grand_total} сўм</b>\n\n"
            "💳 Тўлов учун карта: <code>{card_number}</code>\n"
            "👤 Карта эгаси: <b>{card_owner}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "group_initial_fee_line": "💵 Ойлик тўлов: <b>{fee} сўм</b>",
        "group_fee_missing_admin": (
            "⚠️ «{group}» гуруҳига ойлик тўлов суммаси белгиланмаган. "
            "Гуруҳ созламаларидан суммани киритинг."
        ),
        "group_initial_notice": (
            "💳 <b>Ойлик тўлов эслатмаси</b>\n\n"
            "📚 Гуруҳ: <b>{canonical_group}</b>\n\n"
            "Янги ўқув ойи бошланди.{fee_line}\n\n"
            "💳 Тўлов учун карта: <code>{card_esc}</code>\n"
            "👤 Карта эгаси: <b>{owner_esc}</b>\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "group_weekly_reminder": (
            "Ҳурматли талабалар! {month} ойи учун тўловни ҳали амалга оширмаган талабалар сони: <b>{unpaid_count} нафар</b>.\n\n"
            "Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "weekly_debt_child_block": (
            "👶 <b>{student_name}</b>\n"
            "📚 Гуруҳ: <b>{group_name}</b>\n"
            "🗓 Тўланмаган давр: <b>{debts}</b>\n"
            "💵 Умумий ойлик тўлов: <b>{total_fee} сўм</b>\n"
            "✅ Тўланган сумма: <b>{paid} сўм</b>\n"
            "❗️ Қолган қарз: <b>{amount} сўм</b>"
        ),
        "error_generic": "❌ Хатолик юз берди. Кейинроқ қайта уриниб кўринг.",
    },
}

# Previous ReplyKeyboard labels. Users may still have an older menu on screen;
# handlers match these through button_texts() so old buttons keep working.
LEGACY_BUTTON_TEXTS: dict[str, tuple[str, ...]] = {
    "btn_change_lang": (
        "🌐 Tilni o‘zgartirish",
        "🌐 Tilni o'zgartirish",
        "🌐 Тилни ўзгартириш",
    ),
    "menu_admin_money": (
        "💳 To‘lovlar & Qarzdorlar",
        "💳 Тўловлар & Қарздорлар",
    ),
    "menu_admin_users_status": (
        "👥 Foydalanuvchilar holati",
        "👥 Фойдаланувчилар ҳолати",
    ),
    "menu_admin_courses": (
        "📚 Kurslarni boshqarish",
        "📚 Курсларни бошқариш",
    ),
    "menu_year_rollover": (
        "🔁 Yil almashuvi",
        "🔁 Йил алмашуви",
    ),
    "menu_admin_students": (
        "👥 Talabalar",
        "👥 Талабалар",
    ),
    "btn_switch_to_parent": (
        "👨‍👩‍👧 Ota-ona rejimiga o'tish",
        "👨‍👩‍👧 Ота-она режимига ўтиш",
    ),
    "btn_switch_to_student": (
        "🎓 Talaba rejimiga o'tish",
        "🎓 Талаба режимига ўтиш",
    ),
    "menu_admin_attendance": (
        "📋 Yo'qlama qilish",
        "📋 Yo‘qlama qilish",
        "📋 Йўқлама қилиш",
    ),
    "menu_admin_manage_admins": (
        "👑 Adminlar boshqaruvi",
        "👑 Админлар бошқаруви",
    ),
    "menu_admin_manage_teachers": (
        "👨‍🏫 Ustozlar boshqaruvi",
        "👨‍🏫 Устозлар бошқаруви",
    ),
    "menu_admin_payments": (
        "💰 To'lovni tasdiqlash",
        "💰 To‘lovni tasdiqlash",
        "💰 Тўловни тасдиқлаш",
    ),
    "menu_lesson_topic": (
        "📝 Dars mavzusi va rejasi",
        "📝 Дарс мавзуси ва режаси",
    ),
    "menu_parent_payments": (
        "💳 To‘lovlar va Qarzlar",
        "💳 Тўловлар ва Қарзлар",
    ),
    "menu_parent_schedule": (
        "📅 Farzandim dars jadvali",
        "📅 Farzandimning dars jadvali",
        "📅 Фарзандим дарс жадвали",
        "📅 Фарзандимнинг дарс жадвали",
    ),
    "menu_profile": (
        "⚙️ Shaxsiy ma'lumotlar",
        "⚙️ Шахсий маълумотлар",
        "👤 Shaxsiy ma'lumotlarim",
        "👤 Шахсий маълумотларим",
    ),
    "menu_student_payments": (
        "💳 To‘lovlar va Qarzlar",
        "💳 Тўловлар ва Қарзлар",
    ),
    "menu_teacher_add_student": (
        "➕ Yangi talaba qo'shish",
        "➕ Янги талаба қўшиш",
    ),
    "menu_teacher_attendance": (
        "📋 Yo'qlama qilish",
    ),
    "menu_teacher_groups": (
        "👥 Mening guruhlarim",
        "👥 Менинг гуруҳларим",
        "👥 Guruhlarim",
        "👥 Гуруҳларим",
    ),
    "menu_teacher_payments": (
        "💳 To'lovlarni tasdiqlash",
        "💳 Тўловларни тасдиқлаш",
        "💳 To'lovni tasdiqlash",
        "💳 To‘lovlar",
        "💳 Тўловлар",
    ),
    "menu_teacher_topic": (
        "📝 Dars mavzusini kiritish",
        "📝 Дарс мавзусини киритиш",
    ),
}


def button_texts(*keys: str) -> set[str]:
    """Every label (current latn/cyrl and legacy) a ReplyKeyboard button may send."""
    result: set[str] = set()
    for key in keys:
        for lang in ("latn", "cyrl"):
            value = TEXTS[lang].get(key)
            if value:
                result.add(value)
        result.update(LEGACY_BUTTON_TEXTS.get(key, ()))
    return result


class _SafeFormatDict(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


# Only real payment-card lines ("💳 To‘lov uchun karta: —", "👤 Karta egasi: <b></b>")
# whose value is empty. Prompts such as "👤 Talabani tanlang (<b>Kids 2</b>):"
# must never match: erasing them produced empty messages ("message text is
# empty") and the "Kechirasiz, amal bajarilmadi" error on payment group picks.
_EMPTY_CARD_LINE_RE = re.compile(
    r"^[ \t]*(?:💳|👤)[^\n:]*(?:[Kk]arta|[Кк]арта)[^\n:]*:"
    r"[ \t]*(?:<code>|<b>)?[ \t]*(?:—|-)?[ \t]*(?:</code>|</b>)?[ \t]*$\n?",
    re.MULTILINE,
)


def strip_empty_card_lines(text: str) -> str:
    """
    Drops "💳 To‘lov uchun karta: <code>—</code>" / "👤 Karta egasi: <b></b>"
    lines when no payment card is configured (no blank colons in messages).
    """
    if "💳" not in text and "👤" not in text:
        return text
    cleaned = _EMPTY_CARD_LINE_RE.sub("", text)
    if cleaned == text or not cleaned.strip():
        return text
    return re.sub(r"\n{3,}", "\n\n", cleaned)


# Every DEBT reminder (group / student / parent, weekly & daily) ends with this
# request line and signature: no "Iltimos", no "Hurmat bilan".
DEBT_REQUEST_LINE: dict[str, str] = {
    "latn": "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.",
    "cyrl": "Тўловларни ўз вақтида амалга оширишингиз сўралади.",
}
DEBT_SIGNATURE: dict[str, str] = {
    "latn": "Mishkat NTM Ma'muriyati",
    "cyrl": "Мишкат НТМ Маъмурияти",
}


def debt_request_line(lang: str = "latn") -> str:
    return DEBT_REQUEST_LINE.get(lang, DEBT_REQUEST_LINE["latn"])


def debt_signature(lang: str = "latn") -> str:
    return DEBT_SIGNATURE.get(lang, DEBT_SIGNATURE["latn"])


def debt_closing(lang: str = "latn") -> str:
    """'To‘lovlarni o‘z vaqtida ... so‘raladi.\n\nMishkat NTM Ma'muriyati'."""
    return f"{debt_request_line(lang)}\n\n{debt_signature(lang)}"


def t(key: str, lang: str = "latn", **kwargs: Any) -> str:
    safe_lang = lang if lang in TEXTS else "latn"
    template = TEXTS[safe_lang].get(key) or TEXTS["latn"].get(key, key)
    if kwargs:
        try:
            rendered = template.format(**kwargs)
        except KeyError:
            rendered = template.format_map(_SafeFormatDict(kwargs))
        return strip_empty_card_lines(rendered)
    return template


def format_field_label(field_key: str, lang: str = "latn") -> str:
    safe_lang = lang if lang in FIELD_LABELS else "latn"
    return (
        FIELD_LABELS[safe_lang].get(field_key)
        or FIELD_LABELS["latn"].get(field_key)
        or field_key
    )


def format_full_weekdays(days_str: str, lang: str = "latn") -> str:
    cleaned = str(days_str or "").strip()
    if not cleaned:
        return ""
    safe_lang = lang if lang in WEEKDAYS_FULL else "latn"
    full_map = WEEKDAYS_FULL[safe_lang]
    raw_tokens = [tok.strip() for tok in cleaned.split(",") if tok.strip()]
    if len(raw_tokens) <= 1 and " " in cleaned and "," not in cleaned:
        raw_tokens = [tok.strip() for tok in cleaned.split() if tok.strip()]
    result: list[str] = []
    for tok in raw_tokens:
        norm = tok.lower().strip(".- ")
        idx = _WEEKDAY_TOKEN_TO_IDX.get(norm)
        if idx is not None:
            result.append(full_map[idx])
        else:
            result.append(tok)
    return ", ".join(result)


def format_human_cycle_title(
    cycle_num: int, lesson_count: int, lang: str = "latn"
) -> str:
    return t("human_cycle_label", lang, num=cycle_num, count=lesson_count)


def format_lesson_line(
    lesson_num: int,
    date_str: str,
    weekday_idx: Optional[int],
    mark: str,
    lang: str = "latn",
) -> str:
    safe_lang = lang if lang in WEEKDAYS_SHORT else "latn"
    weekday_str = (
        WEEKDAYS_SHORT[safe_lang].get(weekday_idx, "")
        if weekday_idx is not None
        else "-"
    )
    if mark == "✅":
        status_text = t("lesson_status_present", safe_lang)
    elif mark == "❌":
        status_text = t("lesson_status_absent", safe_lang)
    else:
        status_text = t("lesson_status_pending", safe_lang)
    return t(
        "lesson_line_template",
        safe_lang,
        lesson_num=lesson_num,
        date=date_str,
        weekday=weekday_str,
        status=status_text,
    )


def format_next_payment_info(
    lesson_num: int, date_str: str, lang: str = "latn"
) -> str:
    return t(
        "next_payment_template",
        lang,
        lesson_num=lesson_num,
        date=date_str or "-",
    )


def format_uzs(amount: int | str, lang: str = "latn") -> str:
    digits = "".join(ch for ch in str(amount) if ch.isdigit())
    if not digits:
        return t("group_price_not_set", lang)
    from app.services.money_input import format_uzs as _money_format_uzs

    return _money_format_uzs(int(digits), lang)


def format_uz_date(date_str: str, lang: str = "latn") -> str:
    cleaned = str(date_str or "").strip()
    if not cleaned:
        return ""
    # Double-lesson headers: "05.11 (2)" -> "5-noyabr (2)"
    session_match = re.match(r"^(\d{1,2}\.\d{1,2}(?:\.\d{4})?)\s*\((\d)\)$", cleaned)
    if session_match:
        return f"{format_uz_date(session_match.group(1), lang)} ({session_match.group(2)})"
    safe_lang = lang if lang in MONTHS_UZ else "latn"
    parts = cleaned.split(".")
    if len(parts) not in (2, 3):
        return cleaned
    try:
        day = int(parts[0])
        month = int(parts[1])
    except ValueError:
        return cleaned
    month_name = MONTHS_UZ[safe_lang].get(month)
    if not month_name:
        return cleaned
    return f"{day}-{month_name.lower()}"


def format_uz_date_long(d_val: Any, lang: str = "latn") -> str:
    """date -> '2026-yil 22-Noyabr' (Cyrillic: '2026-йил 22-Ноябрь')."""
    safe_lang = lang if lang in MONTHS_UZ else "latn"
    year_word = "йил" if safe_lang == "cyrl" else "yil"
    month_name = MONTHS_UZ[safe_lang].get(d_val.month, "")
    return f"{d_val.year}-{year_word} {d_val.day}-{month_name}"


def format_weekday_full(d_val: Any, lang: str = "latn") -> str:
    """date -> full Uzbek weekday name (e.g. 'Yakshanba')."""
    safe_lang = lang if lang in WEEKDAYS_FULL else "latn"
    return WEEKDAYS_FULL[safe_lang][d_val.weekday()]


def format_uz_date_list(dates: list[str], lang: str = "latn") -> str:
    return ", ".join(format_uz_date(d, lang) for d in dates if str(d).strip())
