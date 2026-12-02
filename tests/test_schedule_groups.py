"""Groups / students: schedule parsing, double lessons, Zaxira handling in reports."""

from datetime import date

from app.sheets import (
    RESERVE_GROUP_NAME,
    first_lesson_date_on_or_after,
    generate_cycle_slots,
    make_safe_sheet_title,
    next_slot_after,
    parse_weekdays,
    slot_headers,
)


def test_parse_weekdays_uzbek_short_names():
    assert parse_weekdays("Du, Chor, Ju") == [0, 2, 4]
    assert parse_weekdays("Se/Pay; Shan") == [1, 3, 5]
    assert parse_weekdays("chor chor") == [2]
    assert parse_weekdays("") == []


def test_first_lesson_on_or_after():
    # 01.12.2026 is a Tuesday -> next Wednesday is 02.12.2026.
    assert first_lesson_date_on_or_after(date(2026, 12, 1), [2, 5]) == date(2026, 12, 2)
    assert first_lesson_date_on_or_after(date(2026, 12, 2), [2, 5]) == date(2026, 12, 2)


def test_single_lesson_cycle_slots():
    slots = generate_cycle_slots(date(2026, 12, 2), [2, 5], 8, 1)
    assert len(slots) == 8
    assert slots[0] == (date(2026, 12, 2), 1)
    assert slot_headers(slots, 1)[:3] == ["02.12", "05.12", "09.12"]


def test_double_lesson_slots_and_headers():
    slots = generate_cycle_slots(date(2026, 12, 2), [2], 4, 2)
    assert slots == [
        (date(2026, 12, 2), 1),
        (date(2026, 12, 2), 2),
        (date(2026, 12, 9), 1),
        (date(2026, 12, 9), 2),
    ]
    assert slot_headers(slots, 2) == ["02.12 (1)", "02.12 (2)", "09.12 (1)", "09.12 (2)"]
    assert next_slot_after(date(2026, 12, 9), 2, [2], 2) == (date(2026, 12, 16), 1)


def test_unrestricted_group_names_get_safe_tabs():
    title = make_safe_sheet_title("Кидс 2: [A/B]?", "2026")
    assert title.endswith("_2026")
    assert not any(ch in title for ch in "[]:*?/\\")
    assert len(title) <= 100


def test_today_lesson_groups_skip_reserve_and_future_starts():
    from app.handlers.menus import lesson_groups_for_day

    wed = date(2026, 12, 2)
    groups = [
        {"Guruh_Nomi": "Kids 1", "Dars_Kunlari": "Chor, Shan"},
        {"Guruh_Nomi": "Kids 2", "Dars_Kunlari": "Du, Pay"},
        {"Guruh_Nomi": RESERVE_GROUP_NAME, "Dars_Kunlari": "Chor"},
        {"Guruh_Nomi": "New", "Dars_Kunlari": "Chor", "Boshlanish_Sanasi": "'09.12.2026"},
    ]
    assert [g["Guruh_Nomi"] for g in lesson_groups_for_day(groups, wed)] == ["Kids 1"]
