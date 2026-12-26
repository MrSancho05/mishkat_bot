"""Phase 2: ↩️ Undo, lesson-end reminder, light model for typed text."""

import asyncio
import re
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import ai_assistant as ai
from app import database, scheduler
from app.handlers import undo as undo_ui
from app.services import undo
from tests.test_receipt_direct_and_cheklar_errors import ApiBot
from tests.test_sqlite_first import YEAR, drain, env, same_as_google  # noqa: F401

TITLE = f"DEKABR {YEAR} (Sikl #1)"
ADMIN = 9_880_001


def run(coro):
    return asyncio.run(coro)


def cells(sm):
    out = {}
    for tab in sm._mirror.store.tabs.values():
        if tab.title == "Audit_Log":
            continue
        rows = [list(r) for r in tab.grid()]
        for r in rows:
            while r and r[-1] == "":
                r.pop()
        out[tab.title] = (rows, [dict(r.colors) for r in tab.rows])
    return out


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
    run(database.init_db())
    sm, g = env()
    monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sm)
    undo._ENTRIES.clear()
    return sm, g


async def _do(kind, action, **scope):
    async with undo.capture(**scope) as cap:
        await asyncio.to_thread(action)
    return undo.register(cap, kind, ADMIN, {"target": "x"})


@pytest.mark.parametrize("kind,scope,action", [
    ("attendance", {"group_name": "Kids"},
     lambda sm: sm.mark_attendance_for_date("Kids", date(YEAR, 12, 3), {"ST001": "✅", "ST002": "❌"})),
    ("payment", {"student_id": "ST001"}, lambda sm: sm.confirm_student_payment("ST001", "Kids", TITLE)),
    ("payment", {"student_id": "ST002"},
     lambda sm: sm.record_partial_payment("ST002", "Kids", TITLE, 200000, 225000)),
    ("reserve", {"student_id": "ST002"}, lambda sm: sm.move_student_to_reserve("ST002")),
])
def test_undo_restores_everything_here_and_in_google(world, kind, scope, action):
    sm, g = world
    sm.ensure_master_sheets()
    drain(sm)
    before = cells(sm)
    token = run(_do(kind, lambda: action(sm), **scope))
    assert token and cells(sm) != before
    drain(sm)
    assert run(undo.run(token, ADMIN))["ok"]
    assert cells(sm) == before
    drain(sm)
    assert sm.sync.status()["state"] == "synced"
    same_as_google(sm, g)
    assert run(undo.run(token, ADMIN)) == {"ok": False, "reason": "expired"}


def test_undo_of_a_restore_puts_the_student_back_into_reserve(world):
    sm, g = world
    sm.ensure_master_sheets()
    sm.move_student_to_reserve("ST003")
    before = cells(sm)
    token = run(_do("reserve", lambda: sm.restore_student_from_reserve("ST003", "Kids"), student_id="ST003"))
    assert run(undo.run(token, ADMIN))["ok"] and cells(sm) == before
    drain(sm)
    same_as_google(sm, g)


def test_undo_before_the_change_reached_google(world):
    sm, g = world
    before = cells(sm)
    token = run(_do("payment", lambda: sm.confirm_student_payment("ST001", "Kids", TITLE), student_id="ST001"))
    assert run(undo.run(token, ADMIN))["ok"]
    drain(sm)
    assert cells(sm) == before
    same_as_google(sm, g)


def test_undo_keeps_other_changes_and_refuses_when_the_same_row_changed(world):
    sm, _ = world
    token = run(_do("payment", lambda: sm.confirm_student_payment("ST001", "Kids", TITLE), student_id="ST001"))
    sm.confirm_student_payment("ST002", "Kids", TITLE)
    assert run(undo.run(token, ADMIN))["ok"]
    rows = {r[0]: r for r in cells(sm)[f"Kids_{YEAR}"][0] if r}
    assert rows["ST001"][-1] == "To'lanmagan" and rows["ST002"][-1] != "To'lanmagan"

    token = run(_do("payment", lambda: sm.confirm_student_payment("ST003", "Kids", TITLE), student_id="ST003"))
    sm.mark_attendance_for_date("Kids", date(YEAR, 12, 3), {"ST003": "✅"})
    now = cells(sm)
    assert run(undo.run(token, ADMIN))["reason"] == "changed" and cells(sm) == now


def test_undo_restores_database_rows(world):
    run(database.add_legacy_debts_split("ST001", "Eski", 425000, months=1, student_name="T", group_name="Kids",
                                        monthly_fee=425000))
    before = run(database.get_legacy_debts("ST001", include_paid=True))

    async def pay():
        async with undo.capture(student_id="ST001") as cap:
            await database.apply_legacy_debt_payment(before[0]["id"], 100000)
        return undo.register(cap, "payment", ADMIN)

    token = run(pay())
    assert run(database.get_legacy_debts("ST001", include_paid=True)) != before
    assert run(undo.run(token, ADMIN))["ok"]
    assert run(database.get_legacy_debts("ST001", include_paid=True)) == before


def test_window_owner_and_forbidden_kinds(world, monkeypatch):
    sm, _ = world

    def pay(sid):
        return lambda: sm.confirm_student_payment(sid, "Kids", TITLE)

    token = run(_do("payment", pay("ST001"), student_id="ST001"))
    assert run(undo.run(token, ADMIN + 1))["reason"] == "expired"  # somebody else's button
    undo._ENTRIES[token]["until"] = 0
    assert run(undo.run(token, ADMIN))["reason"] == "expired"
    for kind in ("receipt", "broadcast", "announcement"):
        assert run(_do(kind, pay("ST002" if kind == "receipt" else "ST003"), student_id="ST002")) is None
    # nothing changed -> no button
    assert run(_do("payment", lambda: None, student_id="ST001")) is None


def test_confirmed_receipts_and_broadcasts_have_no_undo_button():
    import inspect

    from app import announcements
    from app.handlers import receipt_announce
    from app.services import payment_receipts

    for module in (payment_receipts, announcements, receipt_announce):
        assert "undo" not in inspect.getsource(module)


def test_undo_button_reports_result(world):
    sm, _ = world
    token = run(_do("payment", lambda: sm.confirm_student_payment("ST001", "Kids", TITLE), student_id="ST001"))
    kb = undo_ui.with_undo(None, token, "latn")
    assert kb.inline_keyboard[0][0].text == "↩️ Bekor qilish"
    assert undo_ui.with_undo(None, None, "latn") is None
    msg = SimpleNamespace(edit_text=AsyncMock(), reply_markup=kb, edit_reply_markup=AsyncMock())
    cb = SimpleNamespace(data=f"undo:{token}", from_user=SimpleNamespace(id=ADMIN), message=msg,
                         answer=AsyncMock(), bot=None)
    run(undo_ui.cb_undo(cb))
    assert "bekor qilindi" in msg.edit_text.await_args.args[0]
    run(undo_ui.cb_undo(cb))  # second tap
    assert cb.answer.await_args.kwargs["show_alert"] and msg.edit_reply_markup.await_args.kwargs == {"reply_markup": None}


def test_cyrillic_texts_are_pure():
    for texts in (undo_ui.T["cyrl"], scheduler.LESSON_END_TEXTS["cyrl"]):
        for value in texts.values():
            assert not re.search(r"[A-Za-z]", re.sub(r"\{\w+\}|</?b>", "", value))


# ---------------------------------------------------------------- reminder


@pytest.fixture
def lesson(world, monkeypatch):
    sm, _ = world
    monkeypatch.setattr(scheduler, "get_sheets_manager", lambda: sm)
    monkeypatch.setattr(scheduler, "_group_teacher_info", AsyncMock(return_value=(777001, "Ustoz")))
    monkeypatch.setattr(scheduler.group_freeze, "active_groups", AsyncMock(side_effect=lambda g: g))
    # 3 December as a lesson day of Kids whatever the year's weekday is.
    names = ["Du", "Se", "Chor", "Pay", "Jum", "Shan", "Yak"]
    sm.update_group("Kids", {"Dars_Kunlari": names[date(YEAR, 12, 3).weekday()], "Dars_Vaqti": "14:00 - 15:30"})
    with database.sqlite3.connect(database.DB_PATH) if hasattr(database, "sqlite3") else __import__(
        "sqlite3").connect(database.DB_PATH) as db:
        db.execute("DELETE FROM attendance_escalations WHERE group_id = 'Kids'")
        db.execute("DELETE FROM cancelled_lessons WHERE group_name = 'Kids'")

    def at(hhmm):
        h, m = map(int, hhmm.split(":"))
        monkeypatch.setattr(scheduler, "now_tashkent", lambda: datetime(YEAR, 12, 3, h, m, tzinfo=scheduler.TZ))
        bot = ApiBot()
        return run(scheduler.process_lesson_end_reminders(bot)), bot

    return sm, at


def test_reminder_once_shortly_before_the_end(lesson):
    _, at = lesson
    assert at("15:10")[0] == 0
    count, bot = at("15:16")
    sent = bot.of("SendMessage")
    assert count == 1 and len(sent) == 1 and sent[0].chat_id == 777001
    assert sent[0].text.count("\n") == 0
    button = sent[0].reply_markup.inline_keyboard[0][0]
    assert button.text == "📋 Yo‘qlama (Kids)" and button.callback_data == f"att_now:0:{YEAR}-12-03:Kids"
    assert at("15:17")[0] == 0 and at("15:31")[0] == 0


def test_no_reminder_when_already_marked(lesson):
    sm, at = lesson
    sm.mark_attendance_for_date("Kids", date(YEAR, 12, 3), {"ST001": "✅", "ST002": "✅", "ST003": "❌"})
    assert at("15:20")[0] == 0


def test_no_reminder_for_a_cancelled_lesson_or_long_after(lesson, monkeypatch):
    _, at = lesson
    assert at("16:30")[0] == 0
    monkeypatch.setattr(scheduler, "is_lesson_cancelled", AsyncMock(return_value=True))
    assert at("15:20")[0] == 0


# ---------------------------------------------------------------- models


def test_typed_text_uses_the_light_model_and_media_the_accurate_one(monkeypatch):
    from google.genai import types

    monkeypatch.setattr(ai, "GEMINI_TEXT_MODEL", "light")
    monkeypatch.setattr(ai, "GEMINI_PRIMARY_MODEL", "accurate")
    monkeypatch.setattr(ai, "GEMINI_FALLBACK_MODEL", "light")
    text = types.Content(role="user", parts=[types.Part.from_text(text="qarzdorlar")])
    voice = types.Content(role="user", parts=[types.Part.from_bytes(data=b"x", mime_type="audio/ogg")])
    assert ai._model_order([text]) == ("light", "accurate")
    assert ai._model_order([text, voice]) == ("accurate", "light")
