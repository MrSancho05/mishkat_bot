"""Attendance: automatic next-cycle rollover and the 1-tap extra lesson service."""

import asyncio
from datetime import date

from app.sheets import make_safe_sheet_title
from tests.conftest import FakeWS, cycle_rows, make_manager


def _setup(monkeypatch, kids_group):
    from app import sheets as sheets_mod
    from app.handlers import attendance

    class _Now:
        year = 2026

    monkeypatch.setattr(sheets_mod, "now_tashkent", lambda: _Now)
    ws = FakeWS(
        make_safe_sheet_title("Кидс 2", "2026"),
        cycle_rows(
            "NOYABR 2026 (Sikl #1)",
            ["14.11", "18.11", "21.11", "25.11"],
            [("S1", "Ali", ["✅", "✅", "✅", "✅"])],
        ),
    )
    sm = make_manager([ws], kids_group)
    sm.get_all_students = lambda group_name=None, active_only=False: [
        {"Talaba_ID": "S1", "F.I.O.": "Ali", "Guruh": "Кидс 2", "Status": "O'qiyapti"}
    ]

    async def _a_get_group(name):
        return sm.get_group(name)

    sm.a_get_group = _a_get_group
    monkeypatch.setattr(attendance, "get_sheets_manager", lambda: sm)
    calls = []

    async def fake_completion(bot, sheets, group, group_name, cycle_title, ref_date, students, uid, **_kw):
        # What the real completion does to the sheet: open the next cycle
        # starting at the first lesson day after `ref_date`.
        calls.append((group_name, cycle_title, ref_date))
        block = cycle_rows(
            "DEKABR 2026 (Sikl #2)",
            ["02.12", "05.12", "09.12", "12.12"],
            [("S1", "Ali", [])],
        )
        ws.rows.extend(block)

    monkeypatch.setattr(attendance, "_trigger_cycle_completion", fake_completion)
    return attendance, sm, ws, calls


def test_date_after_cycle_end_rolls_over(monkeypatch, kids_group):
    attendance, sm, ws, calls = _setup(monkeypatch, kids_group)
    res = asyncio.run(attendance.ensure_lesson_date_ready(None, 1, "Кидс 2", date(2026, 12, 2)))
    assert res["status"] == "rolled_over"
    assert res["cycle_title"].startswith("DEKABR 2026")
    # Completion was asked with the day BEFORE the target -> next cycle starts on it.
    assert [(g, c.split(" (")[0], d) for g, c, d in calls] == [("Кидс 2", "NOYABR 2026", date(2026, 12, 1))]
    saved = sm.save_attendance_for_date("Кидс 2", "02.12", {"S1": "✅"}, lesson_date=date(2026, 12, 2))
    assert saved["cycle_title"].startswith("DEKABR 2026")
    assert saved["lesson_number"] == 1


def test_present_date_needs_nothing(monkeypatch, kids_group):
    attendance, _sm, _ws, calls = _setup(monkeypatch, kids_group)
    res = asyncio.run(attendance.ensure_lesson_date_ready(None, 1, "Кидс 2", date(2026, 11, 21)))
    assert res["status"] == "ok" and calls == []


def test_off_schedule_date_offers_then_adds_extra(monkeypatch, kids_group):
    attendance, sm, ws, calls = _setup(monkeypatch, kids_group)
    target = date(2026, 11, 23)  # Monday, inside the cycle, not a lesson day
    res = asyncio.run(attendance.ensure_lesson_date_ready(None, 1, "Кидс 2", target))
    assert res["status"] == "needs_extra" and calls == []
    res = asyncio.run(
        attendance.ensure_lesson_date_ready(None, 1, "Кидс 2", target, allow_extra=True)
    )
    assert res["status"] == "extra_added"
    assert [ws.cell_text(1, c) for c in range(2, 8)] == ["14.11", "18.11", "21.11", "23.11", "25.11", "To'lov"]


def test_extra_prompt_keyboard_has_one_tap_button():
    from app.handlers.attendance import _extra_lesson_prompt_kb

    kb = _extra_lesson_prompt_kb(date(2026, 12, 2), "latn", "att_grp:__back__")
    first = kb.inline_keyboard[0][0]
    assert first.text == "➕ 02.12 qo‘shimcha dars sifatida qo‘shish"
    assert first.callback_data == "att_extra:2026-12-02"
