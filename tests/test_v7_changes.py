"""
v7: 4 roles only (no Rahbar), payment group-pick fix, partial payments
(buttons + AI), debt reminder wording, teacher menu, Sheets-synced lesson counter.
"""

import asyncio
import inspect
import re
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.sheets import make_safe_sheet_title
from tests.conftest import FakeWS, cycle_rows, make_manager


def run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------------
# 1. Rahbar / Director role is gone
# ----------------------------------------------------------------------


def test_no_rahbar_anywhere_in_code():
    import app.handlers.menus as menus
    import app.handlers.start as start
    import app.keyboards as keyboards
    import app.locales as locales
    import app.middlewares as middlewares

    for module in (menus, start, keyboards, locales, middlewares):
        src = inspect.getsource(module)
        assert not re.search(r"rahbar|раҳбар|director", src, re.IGNORECASE), module.__name__
    assert keyboards.MAIN_ROLE_CHOICES == ("admin", "teacher", "student", "parent")


# ----------------------------------------------------------------------
# 2. "To'lovni tasdiqlash" -> group pick never sends an empty message
# ----------------------------------------------------------------------


def test_card_line_stripper_keeps_prompts():
    from app.locales import strip_empty_card_lines, t

    assert t("payment_select_student", "latn", group="Kids 2") == "👤 Talabani tanlang (<b>Kids 2</b>):"
    assert t("payment_select_student", "cyrl", group="Кидс 2") == "👤 Талабани танланг (<b>Кидс 2</b>):"
    text = "A\n💳 To‘lov uchun karta: <code>—</code>\n👤 Karta egasi: <b></b>\nB"
    assert strip_empty_card_lines(text) == "A\nB"
    assert strip_empty_card_lines("👤 Ism:") == "👤 Ism:"


def test_payment_group_selection_loads_students(monkeypatch):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    import app.handlers.payments as P

    class FakeSheets:
        def get_all_students(self, group=None, active_only=False):
            return [{"Talaba_ID": "T1", "F.I.O.": "Ali Valiyev", "Status": "O'qiyapti", "Guruh": "Kids 2"}]

        async def a_get_group(self, name):
            return {"Guruh_Nomi": "Kids 2", "Oylik_Tolov_Summa": "400 000"}

    monkeypatch.setattr(P, "get_sheets_manager", lambda: FakeSheets())
    monkeypatch.setattr(P, "_can_manage_group", AsyncMock(return_value=True))
    monkeypatch.setattr(P, "get_user_lang", AsyncMock(return_value="latn"))

    async def scenario():
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        await state.set_state(P.PaymentStates.selecting_group)
        cb = MagicMock()
        cb.from_user.id = 1
        cb.data = "pay_grp:Kids 2"
        cb.message.edit_text = AsyncMock()
        cb.answer = AsyncMock()
        await P.cb_payment_select_group(cb, state)
        return cb, await state.get_state(), await state.get_data()

    cb, st, data = run(scenario())
    text = cb.message.edit_text.call_args.args[0]
    assert text.strip() and "Kids 2" in text
    assert st == P.PaymentStates.selecting_student.state
    assert data["monthly_fee"] == 400000


# ----------------------------------------------------------------------
# 3. Partial payments
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("300000", 300000),
        ("300 000", 300000),
        ("300 ming", 300000),
        ("Ali 300 ming to'ladi", 300000),
        ("300 минг", 300000),
        ("1,2 mln", 1200000),
        ("250k", 250000),
        ("abc", None),
        ("0", None),
    ],
)
def test_parse_money_amount(raw, expected):
    from app.utils import parse_money_amount

    assert parse_money_amount(raw) == expected


def test_partial_payment_storage_is_cumulative():
    from app.database import (
        add_partial_payment,
        clear_partial_payment,
        get_partial_payment,
        get_partial_payments_for_students,
        get_partial_payments_sync,
        init_db,
    )

    async def scenario():
        await init_db()
        first = await add_partial_payment("P1", "Kids 2", "DEKABR 2026 (Sikl #4)", 300000, 400000)
        second = await add_partial_payment("P1", "Kids 2", "DEKABR 2026 (Sikl #4)", 50000, 400000)
        row = await get_partial_payment("P1", "DEKABR 2026 (Sikl #4)")
        many = await get_partial_payments_for_students(["P1"])
        sync_rows = get_partial_payments_sync("P1")
        await clear_partial_payment("P1", "DEKABR 2026 (Sikl #4)")
        gone = await get_partial_payment("P1", "DEKABR 2026 (Sikl #4)")
        return first, second, row, many, sync_rows, gone

    first, second, row, many, sync_rows, gone = run(scenario())
    assert first == {"paid_amount": 300000, "due_amount": 400000, "remaining_debt": 100000}
    assert second["paid_amount"] == 350000 and second["remaining_debt"] == 50000
    assert row["paid_amount"] == 350000 and row["remaining_debt"] == 50000
    assert many["P1"][0]["paid_amount"] == 350000
    assert sync_rows[0]["remaining_debt"] == 50000
    assert gone is None


def test_partial_cell_is_never_read_as_paid():
    from app.sheets import SheetsManager, _is_paid_status

    cell = SheetsManager.format_partial_payment_cell(300000, 100000)
    assert cell == "Qisman: 300 000 | Qoldi: 100 000"
    assert _is_paid_status(cell) is False


def test_record_partial_payment_writes_tolov_cell(kids_group):
    title = make_safe_sheet_title("Кидс 2", "2026")
    ws = FakeWS(
        title,
        cycle_rows("DEKABR 2026 (Sikl #4)", ["02.12", "05.12"], [("S1", "Ali", ["✅", ""])]),
    )
    sm = make_manager([ws], kids_group)
    sm.get_student_by_id = lambda sid: {"Talaba_ID": "S1", "F.I.O.": "Ali", "Guruh": "Кидс 2"}
    assert sm.record_partial_payment("S1", "Кидс 2", "DEKABR 2026 (Sikl #4)", 300000, 100000)
    assert ws.cell_text(2, 4) == "Qisman: 300 000 | Qoldi: 100 000"


def test_child_debt_subtracts_partial_payment():
    from app.debt_view import build_child_debt, build_debt_notice

    student = {"Talaba_ID": "S1", "F.I.O.": "Ali", "Guruh": "Kids 2",
               "Qarzdor_Oylar": "DEKABR 2026 (Sikl #4)"}
    child = build_child_debt(
        student, 400000, [], [], [],
        [{"cycle_title": "DEKABR 2026 (Sikl #4)", "paid_amount": 300000}],
    )
    assert child["paid_sum"] == 300000
    assert child["total_sum"] == 100000
    assert child["gross_sum"] == 400000
    short, detailed = build_debt_notice([child], "latn", "student", "", "", teacher_name="Ustoz A")
    for text in (short, detailed):
        assert "Umumiy oylik to‘lov: <b>400 000 so‘m</b>" in text
        assert "To‘langan summa: <b>300 000 so‘m</b>" in text
        assert "Qolgan qarz: <b>100 000 so‘m</b>" in text
        assert text.endswith(
            "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\nMishkat NTM Ma'muriyati"
        )
        assert "Iltimos" not in text and "iltimos" not in text and "Hurmat bilan" not in text
    cy_short, _ = build_debt_notice([child], "cyrl", "parent", "", "")
    assert cy_short.endswith("Тўловларни ўз вақтида амалга оширишингиз сўралади.\n\nMishkat NTM Маъмурияти")


def _patch_partial_env(monkeypatch, P, *, cycles, existing=None):
    calls = {"record": [], "add": [], "audit": [], "full": []}

    class FakeSheets:
        async def a_get_student_by_id(self, sid):
            return {"Talaba_ID": sid, "F.I.O.": "Ali", "Guruh": "Kids 2", "Talaba_Chat_ID": ""}

        async def a_get_group(self, name):
            return {"Guruh_Nomi": "Kids 2", "Oylik_Tolov_Summa": "400 000"}

        async def a_record_partial_payment(self, *args):
            calls["record"].append(args)
            return True

    async def fake_add(sid, grp, title, amount, due):
        calls["add"].append((sid, title, amount, due))
        paid = amount + (existing or 0)
        return {"paid_amount": paid, "due_amount": due, "remaining_debt": max(0, due - paid)}

    async def fake_audit(**kw):
        calls["audit"].append(kw)

    async def fake_full(bot, actor_id, actor_name, group, sid, title, revert=False):
        calls["full"].append((sid, title))
        return {"ok": True, "reason": "", "amount": 400000 - (existing or 0)}

    monkeypatch.setattr(P, "get_sheets_manager", lambda: FakeSheets())
    monkeypatch.setattr(P, "_can_manage_group", AsyncMock(return_value=True))
    monkeypatch.setattr(P, "_fetch_full_cycle_history_sync", lambda g, s: cycles)
    monkeypatch.setattr(
        P,
        "get_partial_payment",
        AsyncMock(return_value={"paid_amount": existing} if existing else None),
    )
    monkeypatch.setattr(P, "add_partial_payment", fake_add)
    monkeypatch.setattr(P, "log_audit_event", fake_audit)
    monkeypatch.setattr(P, "execute_payment_confirmation", fake_full)
    return calls


def test_execute_partial_payment_records_paid_and_remaining(monkeypatch):
    import app.handlers.payments as P

    cycles = [{"cycle_title": "DEKABR 2026 (Sikl #4)", "cycle_number": 4, "is_paid": False}]
    calls = _patch_partial_env(monkeypatch, P, cycles=cycles)
    res = run(P.execute_partial_payment(MagicMock(), 1, "Admin", "Kids 2", "S1", "DEKABR 2026 (Sikl #4)", 300000))
    assert res["ok"] and not res["full"]
    assert res["paid_amount"] == 300000 and res["remaining_debt"] == 100000 and res["due"] == 400000
    assert calls["record"][0][3:] == (300000, 100000)
    assert calls["audit"][0]["action"] == P.AUDIT_PAYMENT_PARTIAL
    assert calls["audit"][0]["amount"] == 300000
    assert not calls["full"]


def test_execute_partial_payment_closes_cycle_when_remainder_paid(monkeypatch):
    import app.handlers.payments as P

    cycles = [{"cycle_title": "DEKABR 2026 (Sikl #4)", "cycle_number": 4, "is_paid": False}]
    calls = _patch_partial_env(monkeypatch, P, cycles=cycles, existing=300000)
    res = run(P.execute_partial_payment(MagicMock(), 1, "Admin", "Kids 2", "S1", "DEKABR 2026 (Sikl #4)", 100000))
    assert res["ok"] and res["full"]
    assert res["remaining_debt"] == 0 and res["paid_amount"] == 400000
    assert calls["full"] == [("S1", "DEKABR 2026 (Sikl #4)")]
    assert not calls["record"]


def test_payment_card_has_full_and_partial_buttons():
    from app.keyboards import payment_confirm_kb

    unpaid = [b.callback_data for row in payment_confirm_kb("S1", 0, False, "latn").inline_keyboard for b in row]
    assert "pay_confirm:S1:0" in unpaid and "pay_partial:S1:0" in unpaid
    paid = [b.callback_data for row in payment_confirm_kb("S1", 0, False, "latn", is_paid=True).inline_keyboard for b in row]
    assert "pay_revert:S1:0" in paid and "pay_partial:S1:0" not in paid


def test_cash_summary_counts_partial_payments():
    from datetime import date

    from app.database import AUDIT_PAYMENT_CONFIRMED, AUDIT_PAYMENT_PARTIAL
    from app.handlers.menus import summarize_cash

    rows = [
        ("07.12.2026 10:00:00", AUDIT_PAYMENT_PARTIAL, 300000),
        ("07.12.2026 12:00:00", AUDIT_PAYMENT_CONFIRMED, 100000),
    ]
    cash = summarize_cash(rows, date(2026, 12, 7))
    assert cash["today_amount"] == 400000 and cash["today_count"] == 2


def test_ai_payment_tool_accepts_amount():
    from app import ai_assistant as ai

    roles, desc, schema, _fn = ai.TOOLS["prepare_payment_confirmation"]
    assert "amount" in schema["properties"]
    assert "300 ming" in desc
    assert "payment_partial" in ai._ACTION_ROLES and ai._ACTION_ROLES["payment_partial"] == {"admin", "teacher"}


def test_ai_prepares_partial_draft(monkeypatch):
    from app import ai_assistant as ai
    import app.database as database
    import app.handlers.payments as P

    ctx = MagicMock()
    ctx.group_names_lower = AsyncMock(return_value={"kids 2"})
    ctx.groups = AsyncMock(return_value=[{"Guruh_Nomi": "Kids 2", "Oylik_Tolov_Summa": "400 000"}])
    monkeypatch.setattr(ai, "_match_student", AsyncMock(return_value=(
        {"Talaba_ID": "S1", "F.I.O.": "Ali Valiyev", "Guruh": "Kids 2"}, None)))
    monkeypatch.setattr(P, "_fetch_full_cycle_history_sync", lambda g, s: [
        {"cycle_title": "DEKABR 2026 (Sikl #4)", "cycle_number": 4, "is_paid": False}
    ])
    monkeypatch.setattr(database, "get_partial_payment", AsyncMock(return_value=None))
    drafts = []

    async def fake_make_draft(_ctx, action, payload):
        drafts.append((action, payload))
        return {"draft": action}

    monkeypatch.setattr(ai, "_make_draft", fake_make_draft)
    run(ai.tool_prepare_payment_confirmation(ctx, student="Ali", amount="300 ming"))
    action, payload = drafts[-1]
    assert action == "payment_partial"
    assert payload["amount"] == 300000 and payload["remaining_after"] == 100000
    run(ai.tool_prepare_payment_confirmation(ctx, student="Ali"))
    assert drafts[-1][0] == "payment"


# ----------------------------------------------------------------------
# 4. Debt reminder wording
# ----------------------------------------------------------------------

DEBT_KEYS = (
    "cycle_completed_remind_student",
    "cycle_completed_remind_parent",
    "weekly_debt_student_dm",
    "weekly_debt_parent_single_dm",
    "weekly_debt_parent_multi_dm",
    "group_initial_notice",
    "group_weekly_reminder",
    "payment_partial_notice",
    "attendance_student_debt_note",
    "attendance_parent_debt_note",
    "attendance_multi_debt_item",
)


@pytest.mark.parametrize("lang", ["latn", "cyrl"])
def test_debt_reminders_have_no_iltimos_or_hurmat_bilan(lang):
    from app.handlers import attendance, payments
    from app.locales import TEXTS

    texts = [TEXTS[lang][k] for k in DEBT_KEYS]
    texts += [payments.LOCAL_TEXTS[lang][k] for k in (
        "reminder_student", "reminder_parent_same_group", "reminder_parent_multi_group",
        "parent_total_debt_footer",
    )]
    texts.append(attendance.LOCAL_TEXTS[lang]["cycle_end_notice"] if hasattr(attendance, "LOCAL_TEXTS")
                 else "")
    for text in texts:
        low = text.lower()
        assert "iltimos" not in low and "илтимос" not in low, text
        assert "hurmat bilan" not in low and "ҳурмат билан" not in low, text
    sig = "Mishkat NTM Ma'muriyati" if lang == "latn" else "Mishkat NTM Маъмурияти"
    for key in DEBT_KEYS[:8]:
        assert TEXTS[lang][key].rstrip().endswith(sig), key


def test_group_reminder_is_count_only_and_stops_at_zero(monkeypatch):
    from app import scheduler

    sent = []
    monkeypatch.setattr(scheduler, "resolve_group_chat_id", AsyncMock(return_value=-100))
    monkeypatch.setattr(scheduler, "get_group_reminder_state",
                        AsyncMock(return_value={"initial_sent": 1, "last_weekly_iso_week": ""}))
    monkeypatch.setattr(scheduler, "claim_group_weekly_reminder", AsyncMock(return_value=(True, "")))

    async def fake_send(bot, group, text, **kw):
        sent.append(text)
        return True

    monkeypatch.setattr(scheduler, "send_group_chat_message", fake_send)
    group = {"Guruh_Nomi": "Kids 2"}
    assert run(scheduler.maybe_send_group_weekly_reminder(MagicMock(), "Kids 2", group=group, unpaid_count=0)) is False
    assert not sent
    assert run(scheduler.maybe_send_group_weekly_reminder(MagicMock(), "Kids 2", group=group, unpaid_count=4))
    text = sent[-1]
    month = scheduler.reminder_month_name("", "latn")
    assert text.startswith(f"Hurmatli talabalar! {month} oyi uchun")
    assert "<b>4 nafar</b>" in text
    assert text.endswith("To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\nMishkat NTM Ma'muriyati")
    assert "Kids 2" not in text and "so‘m" not in text


def test_reminder_month_name_from_cycle_title():
    from datetime import date

    from app.scheduler import reminder_month_name

    assert reminder_month_name("NOYABR 2026 (Sikl #3)", "latn") == "Noyabr"
    assert reminder_month_name("", "latn", today=date(2026, 12, 7)) == "Dekabr"


# ----------------------------------------------------------------------
# 5. Teacher menu + no teacher announcements
# ----------------------------------------------------------------------


def test_teacher_cannot_announce(monkeypatch):
    from app import ai_assistant as ai
    import app.handlers.announcements as A

    assert ai.TOOLS["publish_group_announcement"][0] == {"admin"}
    assert ai._ACTION_ROLES["announcement"] == {"admin"}
    assert "teacher" in ai.TOOLS["send_homework"][0]

    monkeypatch.setattr(A, "resolve_actor", AsyncMock(return_value=("teacher", ["Kids 2"], "Ustoz A")))
    monkeypatch.setattr(A, "get_user_lang", AsyncMock(return_value="latn"))
    msg = MagicMock()
    msg.from_user.id = 5
    msg.answer = AsyncMock()
    state = MagicMock()
    state.set_state = AsyncMock()
    state.clear = AsyncMock()
    state.update_data = AsyncMock()
    run(A._start(msg, state, "announce"))
    assert "faqat adminlar" in msg.answer.call_args.args[0]
    state.set_state.assert_not_called()
    run(A._start(msg, state, "homework"))
    state.set_state.assert_called_once()


# ----------------------------------------------------------------------
# 6. "Oylik / Darslarim" counter = Google Sheets cycle tab
# ----------------------------------------------------------------------


def test_active_cycle_progress_counts_marked_columns(kids_group):
    title = make_safe_sheet_title("Кидс 2", "2026")
    headers = ["02.12", "05.12", "09.12", "12.12", "16.12", "19.12", "23.12", "26.12"]
    marks_a = ["✅", "✅", "❌", "✅", "✅", "✅", "✅", ""]
    marks_b = ["✅", "❌", "✅", "✅", "✅", "✅", "", ""]
    ws = FakeWS(title, cycle_rows("DEKABR 2026 (Sikl #4)", headers, [("S1", "Ali", marks_a), ("S2", "Vali", marks_b)]))
    sm = make_manager([ws], {**kids_group, "Otilgan_Dars_Hisoblagich": "3"})
    progress = sm.get_active_cycle_progress("Кидс 2")
    assert progress["found"] and progress["done"] == 7 and progress["total"] == 8

    from app.handlers.menus import build_teacher_lessons

    text = build_teacher_lessons("latn", [{"Guruh_Nomi": "Кидс 2", "Otilgan_Dars_Hisoblagich": "3",
                                           "Oylik_Dars_Soni": "8"}], {"Кидс 2": progress})
    assert "Joriy siklda: <b>7/8</b> dars o'tildi" in text
