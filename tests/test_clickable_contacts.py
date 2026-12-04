"""One-tap clickable contacts: tel: links and tg://user?id= profile links."""

import asyncio

import pytest

from app.utils import (
    format_clickable_person,
    format_clickable_phone,
    format_clickable_telegram,
    normalize_phone_number,
)


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize(
    "raw",
    ["90 123 45 67", "998901234567", "+998 (90) 123 45 67", "90-123-45-67", " +998901234567 ", "(90) 1234567"],
)
def test_phone_normalised_to_contiguous_link(raw):
    assert format_clickable_phone(raw) == '<a href="tel:+998901234567">+998901234567</a>'


def test_phone_international_and_fallbacks():
    assert normalize_phone_number("+7 (912) 345-67-89") == "+79123456789"
    for empty in ("", None, "Yo'q", "yo'q", "Kiritilmagan", "Ma'lumot kiritilmagan", "—", "-"):
        assert format_clickable_phone(empty) == "Kiritilmagan"
        assert format_clickable_phone(empty, "cyrl") == "Киритилмаган"
    assert format_clickable_phone("", fallback="—") == "—"
    # Not a phone number: shown escaped, never as a broken tel: link.
    assert format_clickable_phone("<b>ofis</b>") == "&lt;b&gt;ofis&lt;/b&gt;"
    assert "tel:" not in format_clickable_phone("123")


def test_person_links():
    assert format_clickable_person("Ali Valiyev", 123456) == '<a href="tg://user?id=123456">Ali Valiyev</a>'
    assert format_clickable_person("Ali", "123456.0", "@ali_v") == (
        '<a href="tg://user?id=123456">Ali</a> (@ali_v)'
    )
    assert format_clickable_person("A <b> & B", 5) == '<a href="tg://user?id=5">A &lt;b&gt; &amp; B</a>'
    assert format_clickable_person("Ali") == "Ali"  # no chat id -> plain, escaped
    assert format_clickable_person("Ali", None, "ali_v") == "Ali (@ali_v)"
    assert format_clickable_person("Ali", -100123) == "Ali"  # groups are not people
    assert format_clickable_person("", 7, "bob_x") == '<a href="tg://user?id=7">@bob_x</a>'


def test_telegram_links():
    assert format_clickable_telegram("@ali_v") == '<a href="https://t.me/ali_v">@ali_v</a>'
    assert format_clickable_telegram("https://t.me/ali_v") == '<a href="https://t.me/ali_v">@ali_v</a>'
    assert format_clickable_telegram("", 55) == '<a href="tg://user?id=55">Telegram</a>'
    assert format_clickable_telegram("@ali_v", 55) == '<a href="tg://user?id=55">@ali_v</a>'
    assert format_clickable_telegram("", None) == "—"


# ----------------------------------------------------------------------
# Qarzdorlar: student + father + mother, tappable names and phones
# ----------------------------------------------------------------------


def test_debtor_card_has_student_and_parent_links():
    from app.handlers.payments import format_debtor_card

    card = format_debtor_card(
        1,
        {
            "name": "Ali Valiyev", "chat_id": "501", "group": "Kids 2",
            "period": "12.11 - 10.12 (Sikl #3)", "amount": 300000,
            "phone": "90 123 45 67",
            "father_name": "Vali Valiyev", "father_phone": "998901112233", "father_chat_id": "601",
            "mother_name": "Dilnoza", "mother_phone": "91 222 33 44", "mother_chat_id": "",
        },
        "latn",
    )
    assert '<a href="tg://user?id=501">Ali Valiyev</a>' in card
    assert '📞 Tel: <a href="tel:+998901234567">+998901234567</a>' in card
    assert '👨 Otasi: <a href="tg://user?id=601">Vali Valiyev</a> — <a href="tel:+998901112233">+998901112233</a>' in card
    assert '👩 Onasi: Dilnoza — <a href="tel:+998912223344">+998912223344</a>' in card
    cyr = format_debtor_card(1, {"name": "Али", "group": "G", "period": "x", "amount": 1,
                                 "phone": "", "father_phone": "901112233"}, "cyrl")
    assert "Киритилмаган" in cyr and "Отаси" in cyr and 'tel:+998901112233' in cyr


def test_debtors_screen_renders_clickable_phones_for_students_and_parents(monkeypatch):
    from app.handlers import payments

    debtors = [{
        "Talaba_ID": "Q1", "F.I.O.": "Ali Valiyev", "Guruh": "Kids 2", "Talaba_Tel": "90 123 45 67",
        "Talaba_Chat_ID": "501", "Otasi_FIO": "Vali", "Otasi_Tel": "90 111 22 33", "Otasi_Chat_ID": "601",
        "Onasi_FIO": "Dilnoza", "Onasi_Tel": "91 222 33 44", "Onasi_Chat_ID": "",
        "Qarzdor_Oylar": "12.11 - 10.12 (Sikl #3)",
    }]

    async def fetch(_uid):
        return True, debtors, {"kids 2": 300000}

    async def children(_s, rows, *_a, **_k):
        return [{"student_id": "Q1", "total_months": 1, "total_sum": 300000, "legacy": [], "legacy_sum": 0}]

    async def stats(*_a):
        return {"cycle_title": "", "total_held_lessons": 0, "attended_lessons": 0, "missed_lessons": 0}

    monkeypatch.setattr(payments, "_fetch_authorized_debtors_and_fees", fetch)
    monkeypatch.setattr(payments, "compute_children_debts", children)
    monkeypatch.setattr(payments, "_resolve_debtor_stats", stats)
    monkeypatch.setattr(payments, "_sync_collect_unpaid_cycles", lambda *_a: {})
    monkeypatch.setattr(payments, "format_admin_extra_lines", lambda *_a: "")
    monkeypatch.setattr(payments, "get_sheets_manager", lambda: None)
    views = run(payments._build_debtor_views(1, "latn"))
    for mode in ("compact", "detailed"):
        page = views[mode][0]
        assert '<a href="tel:+998901234567">+998901234567</a>' in page  # student
        assert '<a href="tel:+998901112233">+998901112233</a>' in page  # father
        assert '<a href="tel:+998912223344">+998912223344</a>' in page  # mother
        assert '<a href="tg://user?id=501">Ali Valiyev</a>' in page
        assert "Vali" in page and "Dilnoza" in page


# ----------------------------------------------------------------------
# Student / group / teacher / lead views
# ----------------------------------------------------------------------


def test_student_and_group_contact_blocks_are_clickable():
    from app.handlers.groups_info import _format_student_contact_block
    from app.handlers.students import _format_student_card

    stu = {"Talaba_ID": "S1", "F.I.O.": "Ali", "Guruh": "Kids 2", "Status": "O'qiyapti",
           "Talaba_Tel": "901234567", "Talaba_Chat_ID": "501", "Otasi_FIO": "Vali",
           "Otasi_Tel": "90 111 22 33", "Otasi_Chat_ID": "601", "Onasi_FIO": "Dilnoza",
           "Onasi_Tel": "912223344", "Onasi_Chat_ID": ""}
    for text in (_format_student_contact_block(1, stu, "latn"), _format_student_card(stu, "latn")):
        assert 'tel:+998901234567' in text and 'tel:+998901112233' in text and 'tel:+998912223344' in text
        assert 'tg://user?id=501' in text and 'tg://user?id=601' in text


def test_teacher_card_clickable():
    from app.handlers.groups_info import _build_teacher_card_text

    card = _build_teacher_card_text(
        {"Ustoz_ID": "T1", "F.I.O.": "Aziza Opa", "Telefon": "90 000 11 22",
         "TG_Username": "@aziza", "Chat_ID": "900"}, "latn")
    assert 'tel:+998900001122' in card and 'tg://user?id=900' in card


def test_lead_notification_clickable():
    from app.handlers.guest import _render_lead_notify

    text = _render_lead_notify(
        {"id": 3, "full_name": "Sardor <x>", "phone": "90 123 45 67", "telegram_id": 777,
         "username": "sardor", "course_name": "IELTS", "lang": "latn", "created_at": "2026-12-04T10:00:00"},
        "latn")
    assert 'tel:+998901234567' in text
    assert '<a href="tg://user?id=777">Sardor &lt;x&gt;</a>' in text
    assert 'https://t.me/sardor' in text


def test_attendance_admin_report_phones_are_links():
    from app.handlers.attendance import _format_clickable_phone, _format_clickable_tg

    assert _format_clickable_phone("90 123 45 67") == '<a href="tel:+998901234567">+998901234567</a>'
    assert _format_clickable_tg("@ali_v") == '<a href="https://t.me/ali_v">@ali_v</a>'


def test_scheduler_teacher_alert_contact_clickable():
    from app import scheduler

    class S:
        def get_teacher_by_id(self, _i):
            return {"F.I.O.": "Aziza", "Telefon": "90 000 11 22", "TG_Username": ""}

        def get_teacher_by_chat_id(self, _c):
            return None

    name, contact = run(scheduler._resolve_group_teacher(
        S(), {"Ustoz_ID": "T1", "Ustoz_Chat_ID": "900"}))
    assert name == '<a href="tg://user?id=900">Aziza</a>'
    assert 'tel:+998900001122' in contact and 'tg://user?id=900' in contact
