"""Attendance: header normalization, self-heal, year-exact lookup, extra lessons."""

from datetime import date

import pytest

from app.sheets import (
    LessonDateNotFound,
    literal_header,
    make_safe_sheet_title,
    normalize_date_header,
    split_date_header,
)
from tests.conftest import FakeWS, cycle_rows, make_manager

TITLE = "NOYABR 2026 (Sikl #1)"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("02.12", ("02.12", None, None)),
        ("2.12", ("02.12", None, None)),
        (" 02.12 ", ("02.12", None, None)),
        ("'02.12", ("02.12", None, None)),
        ("02.12.2026", ("02.12", None, 2026)),
        ("2.12.26", ("02.12", None, 2026)),
        ("2026-12-02", ("02.12", None, 2026)),
        ("10.1", ("10.10", None, None)),  # Sheets dropped the trailing zero
        ("02.12 (2)", ("02.12", 2, None)),
        ("2.12(1)", ("02.12", 1, None)),
        ("31.02", (None, None, None)),
        ("To'lov", (None, None, None)),
        ("", (None, None, None)),
    ],
)
def test_normalize_date_header_variants(raw, expected):
    assert normalize_date_header(raw) == expected


def test_split_and_literal_header():
    assert split_date_header("2.12 (2)") == ("02.12", 2)
    assert split_date_header("F.I.O.") == ("F.I.O.", None)
    assert literal_header("02.12") == "'02.12"
    assert literal_header("'02.12") == "'02.12"
    assert literal_header("To'lov") == "To'lov"
    assert literal_header("") == ""


def _sheet(headers, marks_s1=None, marks_s2=None):
    title = make_safe_sheet_title("Кидс 2", "2026")
    return FakeWS(
        title,
        cycle_rows(
            TITLE,
            headers,
            [("S1", "Ali", marks_s1 or ["✅", "✅"]), ("S2", "Vali", marks_s2 or ["✅", "❌"])],
        ),
    )


def test_save_into_numeric_header_heals_and_counts(kids_group):
    ws = _sheet(["25.11", "28.11", "2.12", "5.12"])
    sm = make_manager([ws], kids_group)
    res = sm.save_attendance_for_date(
        "Кидс 2", "02.12", {"S1": "✅", "S2": "❌"}, lesson_date=date(2026, 12, 2)
    )
    assert res["lesson_number"] == 3
    assert res["was_unmarked"] is True
    assert res["lesson_count"] == 3
    # Headers are rewritten as literal text so Sheets can never number them again.
    assert ws.rows[1][4] == "'02.12" and ws.rows[1][5] == "'05.12"
    assert ws.rows[2][4] == "✅" and ws.rows[3][4] == "❌"


def test_missing_date_raises_typed_error(kids_group):
    ws = _sheet(["25.11", "28.11", "02.12", "05.12"])
    sm = make_manager([ws], kids_group)
    with pytest.raises(LessonDateNotFound) as info:
        sm.save_attendance_for_date("Кидс 2", "09.12", {"S1": "✅"})
    assert isinstance(info.value, ValueError)
    assert info.value.date_str == "09.12"


def test_full_date_never_matches_another_year(kids_group):
    ws = _sheet(["25.11", "28.11", "02.12", "05.12"])
    sm = make_manager([ws], kids_group)
    assert sm._find_cycle_for_date_str("Кидс 2", "02.12", full_date=date(2026, 12, 2))
    # Same DD.MM one year later is NOT this cycle's column.
    assert sm._find_cycle_for_date_str("Кидс 2", "02.12", year=2026, full_date=date(2027, 12, 2)) is None


def test_classify_lesson_date_statuses(kids_group, monkeypatch):
    from app import sheets as sheets_mod

    ws = _sheet(["25.11", "28.11", "02.12", "05.12"])
    sm = make_manager([ws], kids_group)

    class _Now:
        year = 2026

    monkeypatch.setattr(sheets_mod, "now_tashkent", lambda: _Now)
    assert sm.classify_lesson_date("Кидс 2", date(2026, 12, 2))["status"] == "present"
    assert sm.classify_lesson_date("Кидс 2", date(2026, 12, 9))["status"] == "after_end"
    assert sm.classify_lesson_date("Кидс 2", date(2026, 11, 30))["status"] == "inside"
    assert sm.classify_lesson_date("Кидс 2", date(2026, 11, 20))["status"] == "before_start"


def test_extra_lesson_column_inserted_chronologically(kids_group, monkeypatch):
    from app import sheets as sheets_mod

    class _Now:
        year = 2026

    monkeypatch.setattr(sheets_mod, "now_tashkent", lambda: _Now)
    title = make_safe_sheet_title("Кидс 2", "2026")
    old_block = cycle_rows("OKTYABR 2026 (Sikl #0)", ["01.10", "04.10"], [("S1", "Ali", ["✅", "✅"])])
    old_block[2][-1] = "✅ To'langan"
    active = cycle_rows(
        TITLE, ["25.11", "28.11", "02.12", "05.12"], [("S1", "Ali", ["✅", "✅"]), ("S2", "Vali", ["✅", "❌"])]
    )
    active[2][-1] = "To'lanmagan"
    ws = FakeWS(title, old_block + active)
    sm = make_manager([ws], kids_group)

    res = sm.add_extra_lesson_column("Кидс 2", date(2026, 11, 30))
    assert res["ok"] and res["created"] and res["date_str"] == "30.11"
    assert res["cycle_title"].startswith("NOYABR 2026")
    header = [ws.cell_text(4, c) for c in range(8)]
    assert header == ["Talaba_ID", "F.I.O.", "25.11", "28.11", "30.11", "02.12", "05.12", "To'lov"]
    # Marks and payment status moved with their columns.
    assert ws.rows[5][:8] == ["S1", "Ali", "✅", "✅", "", "", "", "To'lanmagan"]
    assert ws.rows[6][3] == "❌"
    # The older cycle block above is untouched.
    assert ws.rows[1][:5] == ["Talaba_ID", "F.I.O.", "01.10", "04.10", "To'lov"]
    assert ws.rows[2][4] == "✅ To'langan"

    # Idempotent and immediately usable for attendance.
    again = sm.add_extra_lesson_column("Кидс 2", date(2026, 11, 30))
    assert again["created"] is False
    saved = sm.save_attendance_for_date(
        "Кидс 2", "30.11", {"S1": "✅", "S2": "✅"}, lesson_date=date(2026, 11, 30)
    )
    assert saved["lesson_number"] == 3
    assert ws.rows[5][4] == "✅"
