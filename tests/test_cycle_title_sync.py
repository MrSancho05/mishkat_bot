"""
🗓 Cycle titles follow the cycle's first lesson date:

1. derive_cycle_title(date(2026, 12, 13), 1) == "DEKABR 2026 (Sikl #1)";
2. moving a cycle's start from November to 13.12.2026 rewrites the Row 1
   banner, the Qarzdor_Oylar debt key and the SQLite keys to
   "DEKABR 2026 (Sikl #1)";
3. the startup / sync check heals a stale "NOYABR 2026 (Sikl #1)" above
   13.12 | 20.12 | 27.12 | 03.01 (year rollover safe, Sikl #1 untouched);
4. a banner that already matches its first date causes no Sheets write.
"""

import asyncio
from datetime import date, datetime

import pytest

import app.sheets as sheets_mod
from app import database
from app.config import TZ
from app.services.cycle_title import derive_cycle_title, parse_cycle_title, title_outside_span
from app.sheets import format_cycle_title
from tests.conftest import FakeWS, cycle_rows, make_manager

GROUP = "Dek Kids"
TAB = f"{GROUP}_2026"
OLD = "NOYABR 2026 (Sikl #1)"
NEW = "DEKABR 2026 (Sikl #1)"
SUNDAY_GROUP = {
    "Guruh_Nomi": GROUP,
    "Dars_Kunlari": "Yak",
    "Dars_Vaqti": "Yak 10:00",
    "Otilgan_Dars_Hisoblagich": "0",
    "Oylik_Dars_Soni": "8",
}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _december_2026(monkeypatch):
    fixed = datetime(2026, 12, 10, 9, 0, tzinfo=TZ)
    monkeypatch.setattr(sheets_mod, "now_tashkent", lambda: fixed)
    monkeypatch.setattr(sheets_mod, "today_tashkent", lambda: fixed.date())
    run(database.init_db())
    yield


class CountingWS(FakeWS):
    """FakeWS that records every write."""

    def __init__(self, title, rows):
        super().__init__(title, rows)
        self.writes: list[tuple[str, object]] = []

    def update(self, a1, values, **kw):
        self.writes.append(("update", a1))
        return super().update(a1, values, **kw)

    def batch_update(self, updates, **kw):
        self.writes.append(("batch_update", len(updates)))
        return super().batch_update(updates, **kw)


def _manager(rows, students):
    ws = CountingWS(TAB, rows)
    sm = make_manager([ws], SUNDAY_GROUP)
    store = {s["Talaba_ID"]: dict(s) for s in students}

    def all_students(group_name=None, active_only=True):
        return [dict(s) for s in store.values()]

    def update_student(sid, updates):
        store[sid].update(updates)
        return True

    sm.get_all_students = all_students
    sm.update_student = update_student
    sm.get_all_groups = lambda: [dict(SUNDAY_GROUP)]
    sm.mark_cycle_elapsed_columns = lambda *_a, **_k: None
    sm._students_cache = None
    return sm, ws, store


# ----------------------------------------------------------------------
# 1. Single source of truth
# ----------------------------------------------------------------------


def test_derive_cycle_title_from_first_lesson_date():
    assert derive_cycle_title(date(2026, 12, 13), 1) == "DEKABR 2026 (Sikl #1)"
    assert derive_cycle_title(date(2027, 1, 3), 2) == "YANVAR 2027 (Sikl #2)"
    assert parse_cycle_title("NOYABR 2026 (Sikl #1)") == (2026, 11, 1)
    # 13.12 … 24.01: December start wins (no "dominant month" -> YANVAR 2027).
    dates = [date(2026, 12, 13), date(2026, 12, 20), date(2026, 12, 27),
             date(2027, 1, 3), date(2027, 1, 10), date(2027, 1, 17), date(2027, 1, 24)]
    assert format_cycle_title(dates, 1) == NEW
    assert title_outside_span(OLD, dates) and not title_outside_span(NEW, dates)


# ----------------------------------------------------------------------
# 2. Start date moved Nov -> 13.12.2026: banner + DB + debt key
# ----------------------------------------------------------------------


def test_reschedule_to_december_updates_banner_db_and_debt_key():
    sid = "CT-RES-1"
    rows = cycle_rows(OLD, ["15.11", "22.11", "29.11", "06.12", "13.12", "20.12", "27.12", "03.01"],
                      [(sid, "Ali Valiyev", [])])
    sm, ws, store = _manager(rows, [{"Talaba_ID": sid, "F.I.O.": "Ali Valiyev", "Guruh": GROUP,
                                     "Qarzdor_Oylar": f"{OLD}; Avvalgi qarz: 1 oy"}])
    run(database.add_partial_payment(sid, GROUP, OLD, 100_000, 425_000))
    run(database.upsert_cycle_period(GROUP, OLD, "15.11.2026", "03.01.2027", "Noyabr 2026 – Yanvar 2027", 1, 8))

    res = sm.reschedule_active_cycle_start(GROUP, date(2026, 12, 13), today=date(2026, 12, 10))

    assert res["ok"] and res["cycle_title"] == NEW
    assert ws.rows[0][0] == NEW  # Row 1 banner (top-left cell of the merge)
    assert [ws.cell_text(1, c) for c in range(2, 6)] == ["13.12", "20.12", "27.12", "03.01"]
    assert store[sid]["Qarzdor_Oylar"] == f"{NEW}; Avvalgi qarz: 1 oy"  # legacy token kept
    assert run(database.get_partial_payment(sid, NEW))["paid_amount"] == 100_000
    assert run(database.get_partial_payment(sid, OLD)) is None
    assert run(database.get_cycle_period(GROUP, NEW)) is not None
    assert run(database.get_cycle_period(GROUP, OLD)) is None
    assert parse_cycle_title(ws.rows[0][0])[2] == 1  # Sikl #1 untouched


# ----------------------------------------------------------------------
# 3. Startup / sync heal of an existing stale banner
# ----------------------------------------------------------------------


def test_startup_check_heals_stale_banner_without_touching_cycle_number():
    sid = "CT-HEAL-1"
    rows = cycle_rows(OLD, ["13.12", "20.12", "27.12", "03.01"], [(sid, "Vali", ["+"])])
    sm, ws, store = _manager(rows, [{"Talaba_ID": sid, "F.I.O.": "Vali", "Guruh": GROUP,
                                     "Qarzdor_Oylar": OLD}])

    fixed = sm.heal_all_cycle_titles()

    assert fixed == [{"group": GROUP, "old": OLD, "title": NEW}]
    assert ws.rows[0][0] == NEW  # 13.12 resolved in 2026 (tab year), not 2027
    assert ws.rows[1][2:6] == ["13.12", "20.12", "27.12", "03.01"]  # lesson columns intact
    assert ws.rows[2][2] == "+"  # attendance intact
    assert store[sid]["Qarzdor_Oylar"] == NEW
    assert ws.writes == [("update", "A1")]  # one banner-cell write, nothing else


def test_running_cycle_with_in_span_title_is_not_churned():
    """A started cycle whose title month has lessons (old 'dominant month'
    rule) is left alone by the startup check."""
    rows = cycle_rows("DEKABR 2026 (Sikl #2)", ["29.11", "06.12", "13.12", "20.12"], [("S", "X", ["+"])])
    sm, ws, _store = _manager(rows, [])
    assert sm.heal_all_cycle_titles() == []
    assert ws.rows[0][0] == "DEKABR 2026 (Sikl #2)" and ws.writes == []


# ----------------------------------------------------------------------
# 4. Already correct -> zero Sheets writes
# ----------------------------------------------------------------------


def test_matching_banner_causes_no_sheets_write():
    rows = cycle_rows(NEW, ["13.12", "20.12", "27.12", "03.01"], [("S2", "Y", [])])
    sm, ws, _store = _manager(rows, [])
    res = sm.sync_active_cycle_title(GROUP, strict=True)
    assert res["changed"] is False and res["title"] == NEW
    assert sm.heal_all_cycle_titles() == []
    assert ws.writes == []
