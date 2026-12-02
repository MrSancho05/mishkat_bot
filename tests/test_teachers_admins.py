"""Teachers / admins: teacher assignment, Rahbar view, simplified menus."""

from app.keyboards import (
    MAIN_ROLE_CHOICES,
    admin_menu_kb,
    admin_more_menu_kb,
    get_main_menu_kb,
    main_admin_role_switch_kb,
    rahbar_menu_kb,
    teacher_menu_kb,
    teacher_more_menu_kb,
)
from app.locales import button_texts, t
from tests.conftest import make_manager


def _labels(kb):
    return [btn.text for row in kb.keyboard for btn in row]


def test_set_group_teacher_skips_noop_and_fills_missing(kids_group):
    sm = make_manager([], {**kids_group, "Ustoz_ID": "U1", "Ustoz_Chat_ID": ""})
    sm.resolve_teacher_ids = lambda ref, hint="": ("U1", "555")
    res = sm.set_group_teacher("Кидс 2", "U1")
    assert res["changed"] is False
    assert sm._fake_state["group"]["Ustoz_Chat_ID"] == "555"

    sm.resolve_teacher_ids = lambda ref, hint="": ("U2", "777")
    res = sm.set_group_teacher("Кидс 2", "U2")
    assert res["changed"] is True
    assert sm._fake_state["group"]["Ustoz_ID"] == "U2"
    assert sm._fake_state["group"]["Ustoz_Chat_ID"] == "777"


def test_teacher_menu_is_four_buttons_plus_more():
    labels = _labels(teacher_menu_kb("latn"))
    assert labels == ["📋 Yo‘qlama qilish", "📚 Mening guruhlarim", "💰 Oylik / Darslarim", "🌐 Til", "➕ Boshqa"]
    more = _labels(teacher_more_menu_kb("latn"))
    for key in ("menu_teacher_topic", "menu_homework", "menu_announcement", "menu_teacher_payments",
                "menu_teacher_add_student", "menu_profile", "btn_home"):
        assert t(key, "latn") in more


def test_admin_menu_sections():
    labels = _labels(admin_menu_kb("latn"))
    for text in ("📋 Yo‘qlama", "👥 Talabalar & Zaxira", "📚 Guruhlar", "💳 To‘lovlar & Qarzdorlar",
                 "👨‍🏫 Ustozlar", "📊 Hisobotlar", "➕ Boshqa"):
        assert text in labels
    more = _labels(admin_more_menu_kb("latn"))
    assert t("menu_admin_manage_admins", "latn") in more and "🏠 Asosiy menyu" in more


def test_rahbar_menu_and_switcher():
    assert _labels(rahbar_menu_kb("latn"))[:4] == [
        "📊 Bugungi holat", "💰 Kassa & Qarzdorlar", "📋 Yo‘qlama nazorati", "🛠 Boshqaruv"
    ]
    assert "rahbar" in MAIN_ROLE_CHOICES
    switch = [b.callback_data for row in main_admin_role_switch_kb("admin", "latn").inline_keyboard for b in row]
    assert "main_role:rahbar" in switch
    assert _labels(get_main_menu_kb("rahbar", "cyrl"))[0] == "📊 Бугунги ҳолат"


def test_old_keyboards_still_work_via_legacy_labels():
    assert "👥 Guruhlarim" in button_texts("menu_teacher_groups")
    assert "👥 Talabalar" in button_texts("menu_admin_students")
    assert "📋 Yo‘qlama qilish" in button_texts("menu_admin_attendance")
    assert "🌐 Tilni o'zgartirish" in button_texts("btn_change_lang")


def test_teacher_lessons_and_reports_text():
    from datetime import date

    from app.handlers.menus import build_attendance_control, build_teacher_lessons, build_today_report

    groups = [
        {"Guruh_Nomi": "Kids 1", "Dars_Kunlari": "Chor", "Otilgan_Dars_Hisoblagich": "5",
         "Oylik_Dars_Soni": "12", "Ustoz_ID": "U1"},
        {"Guruh_Nomi": "Kids 2", "Dars_Kunlari": "Chor", "Otilgan_Dars_Hisoblagich": "2",
         "Oylik_Dars_Soni": "8", "Ustoz_ID": "U2"},
    ]
    text = build_teacher_lessons("latn", groups)
    assert "<b>5</b> / 12" in text and "<b>7</b> ta dars" in text
    day = date(2026, 12, 2)
    report = build_today_report(
        "latn", day, groups, {"Kids 1": True},
        [{"Status": "O'qiyapti"}, {"Status": "O'qiyapti"}, {"Status": "O'qimayapti"}],
        {"today_count": 1, "today_amount": 400000, "month_count": 3, "month_amount": 1200000},
    )
    assert "02.12.2026" in report and "Kids 2" in report and "1 200 000" in report
    control = build_attendance_control("latn", day, groups, {"Kids 1": True}, {"U1": "Ustoz A"})
    assert control.index("⏳ Kids 2") < control.index("✅ Kids 1 — Ustoz A")
