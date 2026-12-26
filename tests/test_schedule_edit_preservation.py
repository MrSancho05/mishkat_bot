"""
Schedule editing never regenerates the taqvim on a time-only change, and a
lesson-day change keeps the completed lessons' dates and recalculates ONLY the
remaining future dates (Asia/Tashkent).
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.config import TZ
from tests.conftest import FakeWS, cycle_rows, make_manager

KIDS_DATES = ["02.12", "05.12", "09.12", "12.12", "16.12", "19.12", "23.12", "26.12"]


def run(coro):
    return asyncio.run(coro)


def _kids2(completed: int, monkeypatch, now: datetime):
    import app.sheets as sheets_mod

    group = {
        "Guruh_Nomi": "Кидс 2",
        "Dars_Kunlari": "Chor, Shan",
        "Dars_Vaqti": "Chor 13:30, Shan 13:30",
        "Oylik_Dars_Soni": "8",
        "Otilgan_Dars_Hisoblagich": str(completed),
        "Kunlik_Dars_Soni": "1",
    }
    marks = ["✅", "❌", "✅", "✅"][:completed]
    ws = FakeWS(
        "Кидс 2_2026",
        cycle_rows(
            "DEKABR 2026 (Sikl #4)",
            KIDS_DATES,
            [("K1", "Ali", marks), ("K2", "Vali", ["✅"] * completed)],
        ),
    )
    sm = make_manager([ws], group)
    monkeypatch.setattr(sheets_mod, "now_tashkent", lambda: now)
    return sm, ws


def _headers(ws) -> list[str]:
    return [ws.cell_text(1, c) for c in range(2, 10)]


# ----------------------------------------------------------------------
# 1. Time only: Chor 13:30, Shan 13:30 -> Chor 15:00, Shan 15:00
# ----------------------------------------------------------------------


def test_time_only_edit_updates_only_dars_vaqti(monkeypatch):
    sm, ws = _kids2(2, monkeypatch, datetime(2026, 12, 7, 9, 0, tzinfo=TZ))
    before = [list(r) for r in ws.rows]
    rebuild_calls: list = []
    real_rebuild = sm.rebuild_active_cycle_sheet
    sm.rebuild_active_cycle_sheet = lambda *a, **k: rebuild_calls.append(a) or real_rebuild(*a, **k)

    plan = sm.preview_schedule_change("Кидс 2", 8, "Chor, Shan", "Chor 15:00, Shan 15:00")
    assert plan["rebuild"] is False and plan["current"] == KIDS_DATES and plan["upcoming"] == []

    dates, rebuilt = sm.apply_schedule_change("Кидс 2", 8, "Chor, Shan", "Chor 15:00, Shan 15:00")
    assert rebuilt is False and rebuild_calls == []
    assert dates == KIDS_DATES
    assert ws.rows == before  # all 8 cycle dates + attendance untouched
    group = sm._fake_state["group"]
    assert group["Dars_Vaqti"] == "Chor 15:00, Shan 15:00"
    assert group["Dars_Kunlari"] == "Chor, Shan" and group["Otilgan_Dars_Hisoblagich"] == "2"


def test_time_only_card_has_no_new_cycle_dates():
    from app.handlers.groups_info import schedule_preview_text

    plan = {"rebuild": False, "current": KIDS_DATES, "preserved": KIDS_DATES, "upcoming": []}
    text = schedule_preview_text(plan, "Кидс 2", 8, "Chor, Shan", "Chor 15:00, Shan 15:00", "latn")
    assert "Yangilangan sikl sanalari" not in text
    assert "📚 Guruh: <b>Кидс 2</b>" in text
    assert "📆 Dars kunlari: <b>Chor, Shan</b>" in text
    assert "⏰ Yangi dars vaqti:" in text and "15:00" in text
    assert "ℹ️ Joriy sikl sanalari o‘zgarishsiz qoldirildi" in text
    cyr = schedule_preview_text(plan, "Кидс 2", 8, "Чор, Шан", "Chor 15:00, Shan 15:00", "cyrl")
    assert "Жорий сикл саналари ўзгаришсиз қолдирилди" in cyr


class _State:
    def __init__(self, data):
        self.data = dict(data)
        self.cleared = False

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, _state):
        self.cleared = False

    async def clear(self):
        self.cleared = True


def test_button_confirm_time_only_queues_the_notice_without_dates(monkeypatch):
    import app.handlers.groups_info as G

    sm, ws = _kids2(2, monkeypatch, datetime(2026, 12, 7, 9, 0, tzinfo=TZ))
    before = [list(r) for r in ws.rows]
    broadcasts: list[dict] = []
    shown: list[str] = []

    async def fake_broadcast(bot, sheets, group_name, change_items, dates_list=None,
                             triggered_by_user_id=None):
        broadcasts.append({"items": change_items, "dates": dates_list})
        return 5

    async def edit_text(text, **_kw):
        shown.append(text)

    run(G.database.init_db())
    run(G.database.take_group_pending_changes(1, "Кидс 2"))

    monkeypatch.setattr(G, "get_sheets_manager", lambda: sm)
    monkeypatch.setattr(G, "_is_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(G, "get_user_lang", AsyncMock(return_value="latn"))
    monkeypatch.setattr(G.database, "set_group_lesson_time", AsyncMock())
    monkeypatch.setattr(G, "_broadcast_group_update", fake_broadcast)

    state = _State({
        "edit_group_name": "Кидс 2",
        "pending_sched_count": 8,
        "pending_sched_days_indices": [2, 5],
        "pending_sched_days_str": "Chor, Shan",
        "pending_sched_time": "Chor 15:00, Shan 15:00",
    })
    cb = SimpleNamespace(from_user=SimpleNamespace(id=1), message=SimpleNamespace(edit_text=edit_text), bot=None,
                         answer=AsyncMock())
    run(G.cb_edit_group_schedule_confirm(cb, state))

    assert ws.rows == before
    assert broadcasts == []  # one message later, on «📢 Guruhga yuborish»
    assert run(G.database.take_group_pending_changes(1, "Кидс 2")) == {
        "items": [["Dars_Vaqti", "Chor 13:30, Shan 13:30", "Chor 15:00, Shan 15:00"]],
        "dates": None,
    }
    assert "Hozircha 1 ta" in shown[-1].replace("<b>", "").replace("</b>", "")
    G.database.set_group_lesson_time.assert_awaited_once_with("Кидс 2", "Chor 15:00, Shan 15:00")


def test_ai_time_only_change_keeps_dates(monkeypatch):
    from app import ai_assistant as ai

    sm, ws = _kids2(2, monkeypatch, datetime(2026, 12, 7, 9, 0, tzinfo=TZ))
    before = [list(r) for r in ws.rows]
    broadcasts: list[dict] = []

    async def fake_broadcast(bot, sheets, group_name, change_items, dates_list=None,
                             triggered_by_user_id=None):
        broadcasts.append({"items": change_items, "dates": dates_list})
        return 3

    import app.handlers.groups_info as G

    monkeypatch.setattr(ai, "get_sheets_manager", lambda: sm)
    monkeypatch.setattr(G, "_broadcast_group_update", fake_broadcast)
    monkeypatch.setattr(ai.database, "set_group_lesson_time", AsyncMock())
    monkeypatch.setattr(ai, "log_audit_event", AsyncMock())
    old = {"count": "8", "days": "Chor, Shan", "time": "Chor 13:30, Shan 13:30"}
    new = {"count": 8, "days": "Chor, Shan", "days_idx": [2, 5], "time": "Chor 15:00, Shan 15:00"}
    run(ai._run_schedule_change(None, 1, "Admin", "Кидс 2", old, new))
    assert ws.rows == before
    assert broadcasts[0]["dates"] is None
    assert [k for k, _a, _b in broadcasts[0]["items"]] == ["Dars_Vaqti"]

    plan_lines = ai._schedule_plan_lines({"rebuild": False}, "latn")
    assert "ℹ️ Joriy sikl sanalari o‘zgarishsiz qoldirildi." in plan_lines


# ----------------------------------------------------------------------
# 2. Days: Chor, Shan -> Du, Chor, Ju after 4 completed lessons
# ----------------------------------------------------------------------

# Today: Monday 14.12.2026 09:00 (Asia/Tashkent), lesson at 15:00 -> today counts.
NOW_MON = datetime(2026, 12, 14, 9, 0, tzinfo=TZ)
EXPECTED_PRESERVED = ["02.12", "05.12", "09.12", "12.12"]
EXPECTED_UPCOMING = ["14.12", "16.12", "18.12", "21.12"]  # Du, Chor, Ju, Du


def test_days_change_preview_separates_completed_and_remaining(monkeypatch):
    from app.handlers.groups_info import schedule_preview_text

    sm, _ws = _kids2(4, monkeypatch, NOW_MON)
    plan = sm.preview_schedule_change("Кидс 2", 8, "Du, Chor, Ju", "15:00")
    assert plan["rebuild"] is True
    assert plan["preserved"] == EXPECTED_PRESERVED
    assert plan["upcoming"] == EXPECTED_UPCOMING
    text = schedule_preview_text(plan, "Кидс 2", 8, "Du, Chor, Ju", "15:00", "latn")
    assert "O‘tilgan darslar (4 ta) — sanalari o‘zgarmaydi" in text
    assert "Qolgan darslar (4 ta) — yangi sanalar" in text
    assert "Yangilangan sikl sanalari" not in text


def test_days_change_keeps_completed_dates_and_recalculates_only_remaining(monkeypatch):
    sm, ws = _kids2(4, monkeypatch, NOW_MON)
    marks_before = [row[2:6] for row in ws.rows[2:4]]

    dates, rebuilt = sm.apply_schedule_change("Кидс 2", 8, "Du, Chor, Ju", "15:00")
    assert rebuilt is True
    assert dates == EXPECTED_PRESERVED + EXPECTED_UPCOMING
    headers = _headers(ws)
    assert headers[:4] == EXPECTED_PRESERVED  # 4 completed dates untouched
    assert headers[4:] == EXPECTED_UPCOMING  # only the remaining 4 recalculated
    assert [row[2:6] for row in ws.rows[2:4]] == marks_before  # attendance kept
    assert all(cell == "" for row in ws.rows[2:4] for cell in row[6:10])  # new slots empty
    assert ws.cell_text(0, 0) == "DEKABR 2026 (Sikl #4)"
    assert sm._fake_state["group"]["Dars_Kunlari"] == "Du, Chor, Ju"
    assert sm._fake_state["group"]["Otilgan_Dars_Hisoblagich"] == "4"


def test_same_days_written_differently_is_still_time_only(monkeypatch):
    sm, ws = _kids2(4, monkeypatch, NOW_MON)
    before = [list(r) for r in ws.rows]
    plan = sm.preview_schedule_change("Кидс 2", 8, "Чор, Шан", "15:00")
    assert plan["rebuild"] is False
    _dates, rebuilt = sm.apply_schedule_change("Кидс 2", 8, [5, 2], "15:00")
    assert rebuilt is False and ws.rows == before


def test_remaining_dates_helper_for_broadcast():
    from app.handlers.groups_info import remaining_schedule_dates

    assert remaining_schedule_dates(EXPECTED_PRESERVED + EXPECTED_UPCOMING, 4) == EXPECTED_UPCOMING
    assert remaining_schedule_dates(EXPECTED_UPCOMING, 0) == EXPECTED_UPCOMING
