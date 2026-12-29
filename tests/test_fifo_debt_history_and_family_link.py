"""
FIFO month-by-month debt settlement + current-month lock, 📜 To'lov tarixi
(payment_history) and 🔗 Ota–Bola family links (buttons + AI agent).
"""

import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app import ai_assistant as ai
from app import database
from app.handlers import family_history as FH
from app.handlers import payments as P
from app.services import debt_queue, family_links, payment_history
from app.services.fin_texts import relation_debt_title, relation_title, resolve_relation
from tests.conftest import date_legacy_rows

ADMIN = 9_100_001
STRANGER = 9_100_099
STAMP_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}$")
LOCK_LATN = "⚠️ Talabada {n} oylik eski qarz mavjud. Avval 1-eski oy qarzi ({summa}) yopiladi."


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _db():
    run(database.init_db())


# ----------------------------------------------------------------------
# Fakes
# ----------------------------------------------------------------------


class FakeBot:
    def __init__(self):
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, **_kw):
        self.sent.append((int(chat_id), text))
        return SimpleNamespace(message_id=len(self.sent))

    def to(self, chat_id):
        return [text for cid, text in self.sent if cid == chat_id]


class FakeMsg:
    def __init__(self, bot=None, text=""):
        self.bot = bot or FakeBot()
        self.text = text
        self.edits: list[tuple[str, object]] = []
        self.answers: list[tuple[str, object]] = []
        self.from_user = SimpleNamespace(id=ADMIN, full_name="Admin Test")

    async def edit_text(self, text, reply_markup=None, **_kw):
        self.edits.append((text, reply_markup))

    async def answer(self, text, reply_markup=None, **_kw):
        self.answers.append((text, reply_markup))

    async def edit_reply_markup(self, reply_markup=None, **_kw):
        self.edits.append(("", reply_markup))


class FakeCB:
    def __init__(self, data, user_id=ADMIN, bot=None):
        self.data = data
        self.bot = bot or FakeBot()
        self.message = FakeMsg(self.bot)
        self.from_user = SimpleNamespace(id=user_id, full_name="Admin Test")
        self.alerts: list[str] = []

    async def answer(self, text=None, show_alert=False, **_kw):
        if text:
            self.alerts.append(text)


class FakeState:
    def __init__(self, data=None, state=None):
        self.data = dict(data or {})
        self.state = state

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kw):
        self.data.update(kw)

    async def set_state(self, value):
        self.state = getattr(value, "state", value)

    async def get_state(self):
        return self.state

    async def clear(self):
        self.data, self.state = {}, None


def _cycle(num, paid=False, year=2026, title=None):
    return {
        "cycle_title": title or f"C{num} 2026 (Sikl #{num})",
        "cycle_number": num,
        "cycle_year": year,
        "is_paid": paid,
        "lessons": [],
        "lesson_count": 8,
    }


class FakeSheets:
    """Cycles live in `self.cycles` (paid flags flip on confirmation)."""

    def __init__(self, students, cycles=None, fee="400000"):
        self.students = {s["Talaba_ID"]: dict(s) for s in students}
        self.cycles = cycles if cycles is not None else []
        self.fee = fee
        self.history_rows: list[dict] = []
        self.confirmed: list[str] = []

    async def a_get_student_by_id(self, sid):
        stu = self.students.get(sid)
        return dict(stu) if stu else None

    def get_student_by_id(self, sid):
        stu = self.students.get(sid)
        return dict(stu) if stu else None

    async def a_get_group(self, _name):
        return {"Guruh_Nomi": "FIFO Kids", "Oylik_Tolov_Summa": self.fee}

    async def a_confirm_student_payment(self, student_id, group_name, cycle_title):
        for c in self.cycles:
            if c["cycle_title"] == cycle_title:
                c["is_paid"] = True
        self.confirmed.append(cycle_title)
        return True

    async def a_revert_student_payment(self, student_id, group_name, cycle_title):
        for c in self.cycles:
            if c["cycle_title"] == cycle_title:
                c["is_paid"] = False
        return True

    async def a_record_partial_payment(self, *args):
        return True

    def append_payment_history_row(self, row):
        self.history_rows.append(dict(row))
        return True

    def sync_legacy_debt_queue(self, *args):
        return True

    def get_all_students(self, *_a, **_k):
        return list(self.students.values())

    def get_all_groups(self):
        return [{"Guruh_Nomi": "FIFO Kids", "Oylik_Tolov_Summa": self.fee},
                {"Guruh_Nomi": "Fee Group", "Oylik_Tolov_Summa": self.fee}]

    def update_student(self, sid, updates):
        if sid not in self.students:
            return False
        self.students[sid].update(updates)
        return True

    def get_unpaid_cycles_for_students(self, students):
        """Cycles are shared by the fake group: unpaid + started = owed."""
        unpaid = [
            {"title": c["cycle_title"], "cycle_number": c.get("cycle_number"), "dates": [],
             "date_strs": [], "lesson_count": c.get("lesson_count", 8), "payment_status": ""}
            for c in self.cycles if not c.get("is_paid")
        ]
        return {str(s.get("Talaba_ID")): [dict(u) for u in unpaid] for s in students}


def _student(sid, name, **extra):
    row = {"Talaba_ID": sid, "F.I.O.": name, "Guruh": "FIFO Kids", "Qarzdor_Oylar": ""}
    row.update(extra)
    return row


@pytest.fixture
def env(monkeypatch):
    """Payments wired to in-memory sheets; admin = ADMIN."""
    state = SimpleNamespace(sheets=None, audits=[])

    def install(students, cycles):
        state.sheets = FakeSheets(students, cycles)
        monkeypatch.setattr(P, "get_sheets_manager", lambda: state.sheets)
        monkeypatch.setattr(FH, "get_sheets_manager", lambda: state.sheets)
        monkeypatch.setattr(P, "_fetch_full_cycle_history_sync", lambda g, s: [dict(c) for c in state.sheets.cycles])
        return state.sheets

    async def admin_check(uid):
        return int(uid) == ADMIN

    async def can_manage(uid, _group):
        return int(uid) == ADMIN

    async def audit(**kw):
        state.audits.append(kw)

    monkeypatch.setattr(P, "_is_admin", admin_check)
    monkeypatch.setattr(P, "_can_manage_group", can_manage)
    monkeypatch.setattr(P, "log_audit_event", audit)
    monkeypatch.setattr(P, "_broadcast_payment_event", AsyncMock())
    monkeypatch.setattr(P, "get_user_lang", AsyncMock(return_value="latn"))
    state.install = install
    return state


# ----------------------------------------------------------------------
# FEATURE 1 — FIFO queue order
# ----------------------------------------------------------------------


def test_queue_orders_legacy_then_cycles_oldest_first():
    legacy = [
        {"id": 7, "amount": 300_000, "is_paid": 0, "cycle_label": "Oktyabr 2025", "created_at": "2026-01-02T10:00:00"},
        {"id": 3, "amount": 250_000, "is_paid": 0, "cycle_label": "Sentyabr 2025", "created_at": "2026-01-01T10:00:00"},
        {"id": 9, "amount": 999, "is_paid": 1, "cycle_label": "To'langan", "created_at": "2025-01-01T10:00:00"},
    ]
    cycles = [_cycle(4), _cycle(12, year=2025), _cycle(3, paid=True), _cycle(5)]
    q = debt_queue.build_queue(cycles, legacy, 400_000, 425_000)
    keys = [i["key"] for i in q["items"]]
    assert keys == ["L:3", "L:7", "C:C12 2026 (Sikl #12)", "C:C4 2026 (Sikl #4)", "C:C5 2026 (Sikl #5)"]
    assert [i["label"] for i in q["old"]] == ["1-eski oy qarzi", "2-eski oy qarzi", "3-eski oy qarzi", "4-eski oy qarzi"]
    assert q["current"]["cycle_title"] == "C5 2026 (Sikl #5)" and not q["current"]["is_old"]
    assert q["old_count"] == 4 and q["old_sum"] == 250_000 + 300_000 + 400_000 + 400_000
    assert debt_queue.blocks(q, "C5 2026 (Sikl #5)") and debt_queue.blocks(q, "C4 2026 (Sikl #4)")
    assert debt_queue.lock_notice(q, "latn") == LOCK_LATN.format(n=4, summa="250,000 so'm")
    assert debt_queue.lock_notice(q, "cyrl") == (
        "⚠️ Талабада 4 ойлик эски қарз мавжуд. Аввал 1-эски ой қарзи (250,000 сўм) ёпилади."
    )


def test_partial_cycle_counts_only_its_remaining_and_no_old_debt_means_no_lock():
    cycles = [dict(_cycle(4), partial_paid=150_000), _cycle(5)]
    q = debt_queue.build_queue(cycles, [], 400_000, 425_000)
    assert q["head"]["due"] == 250_000 and q["old_count"] == 1
    only_current = debt_queue.build_queue([_cycle(4, paid=True), _cycle(5)], [], 400_000, 0)
    assert only_current["old_count"] == 0 and not debt_queue.blocks(only_current, "C5 2026 (Sikl #5)")


def test_multi_month_old_debt_becomes_n_chronological_rows():
    rows = run(database.add_legacy_debts_split(
        "FQ-SPLIT", "Eski qarz", 1_250_000, months=3, student_name="Split 9101",
        group_name="FIFO Kids", monthly_fee=425_000,
    ))
    assert [r["cycle_label"] for r in rows] == ["Eski qarz (1/3)", "Eski qarz (2/3)", "Eski qarz (3/3)"]
    # 1,250,000 = 400,000 remainder (oldest) + 2 x 425,000
    assert [r["amount"] for r in rows] == [400_000, 425_000, 425_000]
    assert all(int(r["months"]) == 1 and int(r["original_amount"]) == int(r["amount"]) for r in rows)
    stored = run(database.get_legacy_debts("FQ-SPLIT"))
    assert [r["id"] for r in stored] == [r["id"] for r in rows]
    q = debt_queue.build_queue([], stored)
    assert [i["debt_id"] for i in q["items"]] == [r["id"] for r in rows]


def test_ai_legacy_add_three_months_creates_three_rows(monkeypatch):
    drafts = []

    async def fake_create(draft_id, user_id, action, payload, ttl_minutes=10):
        drafts.append((action, payload))

    monkeypatch.setattr(ai, "create_ai_draft", fake_create)
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    stu = _student("FQ-AILEG", "Alisher 9102")
    monkeypatch.setattr(ai, "_match_student", AsyncMock(return_value=(stu, None)))
    monkeypatch.setattr(ctx, "groups", AsyncMock(return_value=[{"Guruh_Nomi": "FIFO Kids", "Oylik_Tolov_Summa": "400,000"}]))
    res = run(ai.tool_prepare_legacy_debt_add(ctx, student="Alisher", months=3))
    assert res["draft_created"]
    action, payload = drafts[-1]
    assert action == "legacy_add" and payload["amount"] == 1_200_000 and payload["months"] == 3
    card = ai.render_draft_card(action, payload, "latn")
    assert card.count("eski oy qarzi: <b>400,000 so'm</b>") == 3 and "3-eski oy qarzi" in card
    assert payload["monthly_fee"] == 400_000 and payload["parts"] == [400_000] * 3

    monkeypatch.setattr(ai, "resolve_ai_role", AsyncMock(return_value="admin"))
    monkeypatch.setattr(ai.ToolContext, "group_names_lower", AsyncMock(return_value={"fifo kids"}))
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: MagicMock())
    monkeypatch.setattr(ai, "log_audit_event", AsyncMock())
    monkeypatch.setattr(debt_queue, "sync_legacy_sheet", AsyncMock())
    out = run(ai._execute_draft_inner(None, ADMIN, "Admin", {"action": action, "payload": payload}, "latn"))
    assert "1,200,000" in out
    rows = run(database.get_legacy_debts("FQ-AILEG"))
    assert len(rows) == 3 and sum(int(r["amount"]) for r in rows) == 1_200_000


# ----------------------------------------------------------------------
# FEATURE 1 — FIFO settlement (oldest first, spill-over, receipts, history)
# ----------------------------------------------------------------------


def test_settle_fifo_pays_oldest_first_spills_and_sends_receipts(env, monkeypatch):
    sid = "FQ-SETTLE"
    run(database.add_legacy_debts_split(sid, "Sentyabr 2025", 800_000, months=2, student_name="Ali 9103",
                                        group_name="FIFO Kids", monthly_fee=400_000))
    date_legacy_rows(sid)
    sheets = env.install(
        [_student(sid, "Ali 9103", Talaba_Chat_ID="9103001", Otasi_Chat_ID="9103002")],
        [_cycle(3), _cycle(4)],
    )
    bot = FakeBot()
    calls = []

    async def fake_partial(bot_, actor_id, actor_name, group, s, title, amount, enforce_fifo=True, period_label=None):
        calls.append((title, amount, enforce_fifo, period_label))
        cycle = next(c for c in sheets.cycles if c["cycle_title"] == title)
        due = 400_000 - int(cycle.get("partial_paid") or 0)
        if amount >= due:
            cycle["is_paid"] = True
            return {"ok": True, "full": True, "remaining_debt": 0}
        cycle["partial_paid"] = int(cycle.get("partial_paid") or 0) + amount
        return {"ok": True, "full": False, "remaining_debt": due - amount}

    monkeypatch.setattr(P, "execute_partial_payment", fake_partial)
    res = run(debt_queue.settle_fifo(bot, ADMIN, "Admin Test", "FIFO Kids", sid, 1_000_000))
    assert res["ok"] and res["applied"] == 1_000_000 and res["leftover"] == 0
    steps = [(s["label"], s["applied"], s["closed"]) for s in res["settlements"]]
    assert steps == [
        ("1-eski oy qarzi", 400_000, True),
        ("2-eski oy qarzi", 400_000, True),
        ("3-eski oy qarzi", 200_000, False),
    ]
    # The current month (cycle 4) was never touched.
    assert [c[0] for c in calls] == ["C3 2026 (Sikl #3)"] and calls[0][2] is False
    assert res["old_after_count"] == 1 and res["old_after_sum"] == 200_000
    assert run(database.get_legacy_debts(sid)) == []
    # Receipts (student + father) for every old-DEBT-row settlement; the old
    # cycle month is confirmed by its own payment flow (no second receipt).
    receipts = bot.to(9103001)
    assert len(receipts) == 2 and all("Eski qarz bo‘yicha to‘lov qabul qilindi" in r for r in receipts)
    assert "1-eski oy qarzi" in receipts[0] and "400,000 so'm" in receipts[0]
    assert re.search(r"Sana va vaqt: <b>\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}</b>", receipts[0])
    assert "Qolgan eski qarz: <b>2 oy</b>" in receipts[0]
    assert len(bot.to(9103002)) == 2
    text = debt_queue.render_settlement(res, "latn")
    assert "Qolgan eski qarz: <b>1 oy</b>, <b>200,000 so'm</b>" in text
    # History rows for the two legacy months (cycle rows are written by the cycle flow).
    hist = run(database.list_payment_history(sid))
    assert [h["target_period_label"] for h in hist] == [
        # Dated old months: the exact months + lesson range, never a vague label.
        "1-eski oy qarzi — Sentabr 2025 · 01.09.2025 – 26.09.2025",
        "2-eski oy qarzi — Sentabr – Oktabr 2025 · 29.09.2025 – 24.10.2025",
    ]
    assert [int(h["legacy_debt_id"] or 0) > 0 for h in hist] == [True, True]
    assert all(STAMP_RE.match(h["confirmed_at"]) and h["confirmed_by_role"] == "Admin" for h in hist)
    assert len(sheets.history_rows) == 2  # Tolov_Tarixi sheet mirror


def test_overpayment_unlocks_and_reaches_current_month(env, monkeypatch):
    sid = "FQ-UNLOCK"
    run(database.add_legacy_debt(sid, "Avgust 2025", 300_000, student_name="Vali 9104", group_name="FIFO Kids"))
    date_legacy_rows(sid)
    sheets = env.install([_student(sid, "Vali 9104")], [_cycle(5)])

    async def fake_partial(bot_, actor_id, actor_name, group, s, title, amount, enforce_fifo=True, period_label=None):
        sheets.cycles[0]["partial_paid"] = amount
        return {"ok": True, "full": False, "remaining_debt": 400_000 - amount}

    monkeypatch.setattr(P, "execute_partial_payment", fake_partial)
    res = run(debt_queue.settle_fifo(FakeBot(), ADMIN, "Admin", "FIFO Kids", sid, 500_000))
    assert [s["applied"] for s in res["settlements"]] == [300_000, 200_000]
    assert res["settlements"][1]["is_old"] is False and res["old_after_count"] == 0
    assert "Eski qarzlar to‘liq yopildi" in debt_queue.render_settlement(res, "latn")


def test_execute_confirmation_locks_current_month_until_old_debt_is_zero(env):
    sid = "FQ-LOCK"
    sheets = env.install([_student(sid, "Lola 9105")], [_cycle(3), _cycle(4)])
    blocked = run(P.execute_payment_confirmation(FakeBot(), ADMIN, "Admin", "FIFO Kids", sid, "C4 2026 (Sikl #4)"))
    assert not blocked["ok"] and blocked["reason"] == "old_debt_first"
    assert blocked["notice"] == LOCK_LATN.format(n=1, summa="400,000 so'm")
    assert sheets.confirmed == []
    partial = run(P.execute_partial_payment(FakeBot(), ADMIN, "Admin", "FIFO Kids", sid, "C4 2026 (Sikl #4)", 100_000))
    assert partial["reason"] == "old_debt_first"
    # Oldest month first is allowed -> then the current month unlocks.
    ok_old = run(P.execute_payment_confirmation(FakeBot(), ADMIN, "Admin", "FIFO Kids", sid, "C3 2026 (Sikl #3)"))
    assert ok_old["ok"]
    ok_cur = run(P.execute_payment_confirmation(FakeBot(), ADMIN, "Admin", "FIFO Kids", sid, "C4 2026 (Sikl #4)"))
    assert ok_cur["ok"] and sheets.confirmed == ["C3 2026 (Sikl #3)", "C4 2026 (Sikl #4)"]
    hist = run(database.list_payment_history(sid))
    assert [h["target_period_label"] for h in hist][0].startswith("1-eski oy qarzi")
    assert [int(h["amount"]) for h in hist] == [400_000, 400_000]


def test_button_cycle_pick_and_confirm_are_routed_to_oldest_month(env, monkeypatch):
    sid = "FQ-BTN"
    env.install([_student(sid, "Bek 9106")], [_cycle(3), _cycle(4)])
    cycles = [_cycle(3), _cycle(4)]
    base = {"group_name": "FIFO Kids", "student_id": sid, "student_name": "Bek 9106",
            "monthly_fee": 400_000, "cycles": cycles}
    # pick the CURRENT month -> lock card
    state = FakeState(base, "PaymentStates:selecting_cycle")
    cb = FakeCB("pay_cyc:1")
    run(P.cb_payment_select_cycle(cb, state))
    text, kb = cb.message.edits[-1]
    assert LOCK_LATN.format(n=1, summa="400,000 so'm") in text and "1-eski oy qarzi" in text
    datas = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert datas[:2] == ["pay_fifo:full", "pay_fifo:amt"] and "pay_back:cycle" in datas
    # direct ✅ confirm of the current month is refused the same way
    state = FakeState(base, "PaymentStates:confirming")
    cb = FakeCB(f"pay_confirm:{sid}:1")
    run(P.cb_payment_confirm(cb, state))
    assert cb.alerts and cb.alerts[-1] == LOCK_LATN.format(n=1, summa="400,000 so'm")
    assert env.sheets.confirmed == []
    # 💳 Qisman to'lov of the current month is refused too
    cb = FakeCB(f"pay_partial:{sid}:1")
    run(P.cb_payment_partial_start(cb, FakeState(base, "PaymentStates:confirming")))
    assert "pay_fifo:full" in [b.callback_data for row in cb.message.edits[-1][1].inline_keyboard for b in row]
    # the oldest month itself opens the normal card
    cb = FakeCB("pay_cyc:0")
    run(P.cb_payment_select_cycle(cb, FakeState(base, "PaymentStates:selecting_cycle")))
    datas = [b.callback_data for row in cb.message.edits[-1][1].inline_keyboard for b in row]
    assert f"pay_confirm:{sid}:0" in datas
    # cycle list shows the notice + a top "1-eski oy" shortcut
    text, markup = run(P._cycle_list_view(cycles, sid, 400_000, "latn"))
    assert text.startswith("⚠️") and markup.inline_keyboard[0][0].callback_data == "pay_fifo:open"


def test_button_fifo_full_and_amount_run_the_settlement(env, monkeypatch):
    sid = "FQ-BTN2"
    env.install([_student(sid, "Gul 9107")], [_cycle(3), _cycle(4)])
    seen = []

    async def fake_settle(bot, actor_id, actor_name, group, s, amount=None):
        seen.append((group, s, amount))
        return {"ok": True, "settlements": [{"label": "1-eski oy qarzi", "label_latn": "1-eski oy qarzi",
                                             "source": "C3", "applied": amount or 400_000, "remaining": 0,
                                             "closed": True, "kind": "cycle", "is_old": True}],
                "leftover": 0, "applied": amount or 400_000, "old_before": 1, "old_after_count": 0, "old_after_sum": 0}

    monkeypatch.setattr(debt_queue, "settle_fifo", fake_settle)
    base = {"group_name": "FIFO Kids", "student_id": sid, "student_name": "Gul 9107", "monthly_fee": 400_000,
            "cycles": [_cycle(3), _cycle(4)]}
    cb = FakeCB("pay_fifo:full")
    run(P.cb_payment_fifo_full(cb, FakeState(base, "PaymentStates:confirming")))
    assert seen[-1] == ("FIFO Kids", sid, None)
    assert "To‘lov navbat bilan qabul qilindi" in cb.message.edits[-1][0]
    msg = FakeMsg(text="500 ming")
    state = FakeState(base, "PaymentStates:entering_fifo_amount")
    run(P.msg_payment_fifo_amount(msg, state))
    assert seen[-1] == ("FIFO Kids", sid, 500_000)


def test_ai_payment_is_routed_fifo_then_unlocks(env, monkeypatch):
    sid = "FQ-AI"
    debt = run(database.add_legacy_debt(sid, "Iyul 2025", 350_000, student_name="Aziz 9108", group_name="FIFO Kids"))
    env.install([_student(sid, "Aziz 9108")], [_cycle(6)])
    drafts = []

    async def fake_create(draft_id, user_id, action, payload, ttl_minutes=10):
        drafts.append((action, payload))

    monkeypatch.setattr(ai, "create_ai_draft", fake_create)
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    monkeypatch.setattr(ctx, "group_names_lower", AsyncMock(return_value={"fifo kids"}))
    monkeypatch.setattr(ctx, "groups", AsyncMock(return_value=[{"Guruh_Nomi": "FIFO Kids", "Oylik_Tolov_Summa": "400000"}]))
    monkeypatch.setattr(ai, "_match_student", AsyncMock(return_value=(_student(sid, "Aziz 9108"), None)))
    run(ai.tool_prepare_payment_confirmation(ctx, student="Aziz"))
    action, payload = drafts[-1]
    assert action == "payment_fifo" and payload["amount"] == 350_000 and payload["old_count"] == 1
    card = ai.render_draft_card(action, payload, "latn")
    assert LOCK_LATN.format(n=1, summa="350,000 so'm") in card and "1-eski oy qarzi" in card
    run(ai.tool_prepare_payment_confirmation(ctx, student="Aziz", amount="500 ming"))
    action, payload = drafts[-1]
    assert [(p["applied"], p["remaining"]) for p in payload["plan"]] == [(350_000, 0), (150_000, 250_000)]
    assert ai._ACTION_ROLES["payment_fifo"] == {"admin", "teacher"}

    settled = []

    async def fake_settle(bot, actor_id, actor_name, group, s, amount=None):
        settled.append(amount)
        return {"ok": True, "settlements": [], "leftover": 0, "applied": 0, "old_before": 1,
                "old_after_count": 0, "old_after_sum": 0, "reason": ""}

    monkeypatch.setattr(debt_queue, "settle_fifo", fake_settle)
    monkeypatch.setattr(ai, "resolve_ai_role", AsyncMock(return_value="admin"))
    monkeypatch.setattr(ai.ToolContext, "group_names_lower", AsyncMock(return_value={"fifo kids"}))
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: MagicMock())
    run(ai._execute_draft_inner(None, ADMIN, "Admin", {"action": action, "payload": payload}, "latn"))
    assert settled == [500_000]
    # Old debt reaches 0 -> the normal current-month draft again.
    run(database.apply_legacy_debt_payment(debt["id"], 350_000))
    run(ai.tool_prepare_payment_confirmation(ctx, student="Aziz"))
    assert drafts[-1][0] == "payment" and drafts[-1][1]["cycle_title"] == "C6 2026 (Sikl #6)"


def test_legacy_paid_button_and_ai_close_the_oldest_row_first(monkeypatch):
    sid = "FQ-LEGPAID"
    first = run(database.add_legacy_debt(sid, "Mart 2025", 200_000, student_name="Nodir 9109"))
    second = run(database.add_legacy_debt(sid, "Aprel 2025", 300_000, student_name="Nodir 9109"))
    date_legacy_rows(sid)
    import app.handlers.students as S

    notified = []

    async def notify(bot, row):
        notified.append((row["id"], row.get("fifo_applied")))

    monkeypatch.setattr(S, "_notify_legacy_paid", notify)
    monkeypatch.setattr(P, "_is_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(debt_queue, "sync_legacy_sheet", AsyncMock())
    res = run(S._legacy_close_fifo(FakeBot(), ADMIN, "Admin", second, second["id"]))
    assert res["ok"] and res["rerouted"] and int(res["row"]["id"]) == first["id"]
    assert notified == [(first["id"], 200_000)]
    assert [r["id"] for r in run(database.get_legacy_debts(sid))] == [second["id"]]
    hist = run(database.list_payment_history(sid))
    assert hist[-1]["target_period_label"] == "1-eski oy qarzi — Sentabr 2025 · 01.09.2025 – 26.09.2025"
    assert int(hist[-1]["amount"]) == 200_000 and int(hist[-1]["legacy_debt_id"]) == first["id"]


# ----------------------------------------------------------------------
# FEATURE 2 — 📜 To'lov tarixi
# ----------------------------------------------------------------------


def test_history_ledger_format_and_pagination(monkeypatch):
    sid = "FQ-HIST"
    for i in range(12):
        run(payment_history.record_payment(sid, 100_000 + i, f"Davr {i + 1}", actor_name="Admin", actor_role="Admin",
                                           student_name="Sardor 9110", group_name="FIFO Kids"))
    rows = run(database.list_payment_history(sid))
    assert len(rows) == 12 and all(STAMP_RE.match(r["confirmed_at"]) for r in rows)
    assert [r["target_period_label"] for r in rows][:2] == ["Davr 1", "Davr 2"]  # chronological
    text, page, pages = run(payment_history.render_history(sid, "Sardor 9110", "latn"))
    assert pages == 2 and page == 0 and "1. 🕒" in text and "10. 🕒" in text and "11. 🕒" not in text
    assert "Sahifa 1/2" in text
    text2, _p, _n = run(payment_history.render_history(sid, "Sardor 9110", "cyrl", page=1))
    assert "11. 🕒" in text2 and "Тўлов тарихи" in text2 and "Саҳифа 2/2" in text2
    kb = FH._history_kb(sid, 0, 2, "c", "latn")
    datas = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert datas == [f"phist:{sid}:1:c:e", f"legacy:card:{sid}"]


def test_history_access_admin_student_parent_family_and_denied(env, monkeypatch):
    sid = "FQ-ACC"
    env.install([_student(sid, "Madina 9111", Otasi_Chat_ID="9111002")], [])
    run(payment_history.record_payment(sid, 400_000, "Dekabr 2026 (1-sikl)", actor_name="Admin", actor_role="Admin"))
    run(database.upsert_user(9111001, role="student", linked_student_id=sid, full_name="Madina 9111"))
    run(database.add_family_link(sid, 9111003, "akasi", "Akasi", student_name="Madina 9111"))
    for viewer in (ADMIN, 9111001, 9111002, 9111003):
        assert run(FH.can_view_history(viewer, sid)), viewer
    assert not run(FH.can_view_history(STRANGER, sid))
    cb = FakeCB(f"phist:{sid}:0:s", user_id=9111001)
    run(FH.cb_payment_history(cb))
    text = cb.message.answers[-1][0]
    assert "To‘lov tarixi — Madina 9111" in text and "400,000 so'm" in text
    assert re.search(r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}", text)
    cb = FakeCB(f"phist:{sid}:0:s", user_id=STRANGER)
    run(FH.cb_payment_history(cb))
    assert "ruxsat yo‘q" in cb.message.answers[-1][0]
    cb = FakeCB(f"phist:{sid}:0:c", user_id=ADMIN)
    run(FH.cb_payment_history(cb))
    assert cb.message.edits and f"legacy:card:{sid}" in str(cb.message.edits[-1][1])


def test_admin_card_has_history_and_family_buttons():
    from app.keyboards import TEACHER_MENU_KEYS, student_links_menu_kb, student_payments_menu_kb

    pay = student_payments_menu_kb("S9", "latn")
    links = student_links_menu_kb("S9", "latn")
    datas = [b.callback_data for kb in (pay, links) for row in kb.inline_keyboard for b in row]
    assert "phist:S9:0:c" in datas and "fam:start:S9" in datas and "fam:manage:S9" not in datas
    linked = student_links_menu_kb("S9", "latn", has_family_links=True)
    assert "fam:manage:S9" in [b.callback_data for row in linked.inline_keyboard for b in row]
    labels = [b.text for kb in (pay, linked) for row in kb.inline_keyboard for b in row]
    assert "📜 To‘lov tarixi" in labels and "✏️ Qarindoshlik rolini o‘zgartirish / Uzish" in labels
    assert len(TEACHER_MENU_KEYS) == 3  # non-regression: Ustoz keeps exactly 3 tabs


def test_ai_history_tool_for_admin_student_and_parent(env, monkeypatch):
    sid = "FQ-AIH"
    env.install([_student(sid, "Alisher Karimov 9112")], [])
    run(payment_history.record_payment(sid, 425_000, "1-eski oy qarzi — Sentyabr 2025", actor_name="Admin", actor_role="Admin"))
    run(payment_history.record_payment(sid, 425_000, "Dekabr 2026 (1-sikl)", actor_name="Ustoz", actor_role="Ustoz"))
    admin_ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    monkeypatch.setattr(ai, "_match_student", AsyncMock(return_value=(_student(sid, "Alisher Karimov 9112"), None)))
    out = run(ai.tool_get_student_payment_history(admin_ctx, student="Alisher Karimov"))
    pays = out["history"][0]["payments"]
    assert [p["settled"] for p in pays] == ["1-eski oy qarzi — Sentyabr 2025", "Dekabr 2026 (1-sikl)"]
    assert STAMP_RE.match(pays[0]["date_time"]) and pays[0]["amount"] == "425,000 so'm"
    assert out["history"][0]["total_paid"] == "850,000 so'm"
    assert "student" in ai.TOOLS["get_student_payment_history"][0]
    assert "get_student_payment_history" not in ai.TEACHER_TOOLS

    run(database.upsert_user(9112001, role="student", linked_student_id=sid, full_name="Alisher 9112"))
    monkeypatch.setattr(P, "_find_role_linked_students_sync",
                        lambda uid, fb=None: ([_student(sid, "Alisher Karimov 9112")], []) if uid == 9112001 else ([], []))
    stu_ctx = ai.ToolContext(9112001, "student", "latn", "Alisher")
    assert run(ai.tool_get_student_payment_history(stu_ctx))["history"][0]["records"] == 2
    monkeypatch.setattr(P, "_find_role_linked_students_sync",
                        lambda uid, fb=None: ([], [_student(sid, "Alisher Karimov 9112", Otasi_Chat_ID="9112002")]))
    env.sheets.students[sid]["Otasi_Chat_ID"] = "9112002"
    par_ctx = ai.ToolContext(9112002, "parent", "latn", "Ota")
    assert run(ai.tool_get_student_payment_history(par_ctx, limit=1))["history"][0]["payments"][0]["settled"] == "Dekabr 2026 (1-sikl)"
    monkeypatch.setattr(P, "_find_role_linked_students_sync", lambda uid, fb=None: ([], []))
    assert run(ai.tool_get_student_payment_history(ai.ToolContext(STRANGER, "student", "latn", "X")))["error"] == "no_linked_student"


# ----------------------------------------------------------------------
# FEATURE 3 — 🔗 Ota–Bola family links
# ----------------------------------------------------------------------


def test_relation_inflection_latn_cyrl_and_custom():
    assert relation_debt_title("otasi", "", "Otabek", "latn") == "Otangizning qarzi (Otabek)"
    assert relation_debt_title("otasi", "", "Otabek", "cyrl") == "Отангизнинг қарзи (Otabek)"
    assert relation_title("singlisi", "", "Lola", "latn") == "Singlingiz (Lola)"
    assert relation_title("turmush", "", "Aziza", "cyrl") == "Турмуш ўртоғингиз (Aziza)"
    assert relation_debt_title("other", "Amakisi", "Otabek", "latn") == "Amakisi (Otabek)"
    assert relation_debt_title("other", "Amakisi", "Otabek", "cyrl") == "Амакиси (Otabek)"
    assert resolve_relation("otasi sifatida") == ("otasi", "")
    assert resolve_relation("Отаси") == ("otasi", "")
    assert resolve_relation("amakisi") == ("other", "Amakisi")


def test_add_student_offers_link_or_later():
    from app.handlers.students import _family_link_after_add_kb

    kb = _family_link_after_add_kb([("S77", "Otabek")], "latn")
    assert [(b.text, b.callback_data) for b in kb.inline_keyboard[0]] == [
        ("🔗 Qarindoshiga biriktirish", "fam:start:S77"),
        ("✅ Tayyor (Keyinroq)", "fam:later"),
    ]
    multi = _family_link_after_add_kb([("S1", "Ali"), ("S2", "Vali")], "cyrl")
    assert [r[0].callback_data for r in multi.inline_keyboard] == ["fam:start:S1", "fam:start:S2", "fam:later"]
    assert multi.inline_keyboard[-1][0].text == "✅ Тайёр (Кейинроқ)"


def test_button_link_flow_preset_and_custom_role(env, monkeypatch):
    sid = "FQ-FAM"
    env.install([_student(sid, "Otabek Karimov 9113")], [])
    run(database.upsert_user(9113001, role="student", full_name="Sanjarbek 9113"))
    bot = FakeBot()
    state = FakeState()
    cb = FakeCB(f"fam:start:{sid}", bot=bot)
    run(FH.cb_family_start(cb, state))
    assert state.state == "FamilyLinkStates:searching_target"
    msg = FakeMsg(bot, text="Sanjarbek 9113")
    run(FH.msg_family_search(msg, state))
    pick = [b.callback_data for row in msg.answers[-1][1].inline_keyboard for b in row]
    assert f"fam:pick:{sid}:9113001" in pick
    cb = FakeCB(f"fam:pick:{sid}:9113001", bot=bot)
    run(FH.cb_family_pick_target(cb, state))
    rel = [b.callback_data for row in cb.message.edits[-1][1].inline_keyboard for b in row]
    assert f"fam:rel:{sid}:9113001:otasi" in rel and f"fam:rel:{sid}:9113001:other" in rel
    cb = FakeCB(f"fam:rel:{sid}:9113001:otasi", bot=bot)
    run(FH.cb_family_relation(cb, state))
    link = run(database.get_family_links_for_student(sid))[0]
    assert (link["target_telegram_id"], link["relation_key"], link["relation_label"]) == (9113001, "otasi", "Otasi")
    assert "Otasi" in cb.message.edits[-1][0]
    assert any("Qarindoshingiz biriktirildi" in t_ and "Otangiz" in t_ for t_ in bot.to(9113001))
    # ✏️ change the role to a custom one ("Amakisi")
    cb = FakeCB(f"fam:erel:{link['id']}:other", bot=bot)
    run(FH.cb_family_edit_relation(cb, state))
    assert state.state == "FamilyLinkStates:entering_custom_relation"
    run(FH.msg_family_custom_relation(FakeMsg(bot, text="amakisi"), state))
    fresh = run(database.get_family_link(link["id"]))
    assert (fresh["relation_key"], fresh["relation_label"]) == ("other", "Amakisi")
    # 🗑 unlink
    cb = FakeCB(f"fam:del:{link['id']}", bot=bot)
    run(FH.cb_family_unlink(cb))
    assert run(database.get_family_links_for_student(sid)) == []
    # non-admins cannot link
    cb = FakeCB(f"fam:start:{sid}", user_id=STRANGER)
    run(FH.cb_family_start(cb, FakeState()))
    assert cb.alerts == ["⛔️ Bu amal faqat Admin uchun."]


def test_ai_link_family_draft_update_and_execute(env, monkeypatch):
    sid = "FQ-FAMAI"
    env.install([_student(sid, "Otabek Karimov 9114")], [])
    run(database.upsert_user(9114001, role="parent", full_name="Sanjarbek 9114"))
    drafts = []

    async def fake_create(draft_id, user_id, action, payload, ttl_minutes=10):
        drafts.append((action, payload))

    monkeypatch.setattr(ai, "create_ai_draft", fake_create)
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    monkeypatch.setattr(ai, "_match_student", AsyncMock(return_value=(_student(sid, "Otabek Karimov 9114"), None)))
    run(ai.tool_prepare_link_family_debt(ctx, student="Otabek Karimov", target="Sanjarbek 9114", relation="otasi sifatida"))
    action, payload = drafts[-1]
    assert action == "family_link" and payload["mode"] == "link"
    assert (payload["target_id"], payload["relation_key"]) == (9114001, "otasi")
    assert "Otasi" in ai.render_draft_card(action, payload, "latn")
    assert ai._ACTION_ROLES["family_link"] == {"admin"}

    from app.services import ai_extra_actions as extra

    monkeypatch.setattr(extra, "_is_admin", AsyncMock(return_value=True))
    bot = FakeBot()
    out = run(extra.exec_family_link(bot, ADMIN, "Admin", payload, "latn"))
    assert "biriktirildi" in out and run(database.get_family_links_for_student(sid))[0]["relation_key"] == "otasi"
    # "Otabek akaning rolini amakisi qil"
    run(ai.tool_prepare_link_family_debt(ctx, student="Otabek", relation="amakisi", action="update"))
    action, payload = drafts[-1]
    assert payload["mode"] == "update" and (payload["relation_key"], payload["relation_label"]) == ("other", "Amakisi")
    out = run(extra.exec_family_link(bot, ADMIN, "Admin", payload, "latn"))
    assert "Amakisi" in out
    assert run(database.get_family_links_for_student(sid))[0]["relation_label"] == "Amakisi"
    assert "prepare_link_family_debt" not in ai.TEACHER_TOOLS


def test_family_view_keeps_debts_separate_with_total(env, monkeypatch):
    own = _student("FQ-OWN", "Sanjarbek 9115")
    rel = _student("FQ-REL", "Otabek 9115")
    env.install([own, rel], [])
    run(database.add_family_link("FQ-REL", 9115001, "otasi", "Otasi", student_name="Otabek 9115"))
    run(database.upsert_user(9115001, role="student", linked_student_id="FQ-OWN", full_name="Sanjarbek 9115"))

    async def details(_sheets, students):
        return {"FQ-OWN": {"total_sum": 400_000}, "FQ-REL": {"total_sum": 850_000}}

    import app.debt_view as dv

    monkeypatch.setattr(dv, "compute_debt_details_map", details)
    text, kb = run(FH.family_payments_block(9115001, [own], "latn"))
    assert "👤 Sizning qarzingiz (Sanjarbek 9115): <b>400,000 so'm</b>" in text
    assert "👨‍👦 Otangizning qarzi (Otabek 9115): <b>850,000 so'm</b>" in text
    assert "💰 Jami oilaviy qarzdorlik: <b>1,250,000 so'm</b>" in text
    datas = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert datas == ["phist:FQ-OWN:0:s", "phist:FQ-REL:0:s"]
    assert kb.inline_keyboard[0][0].text == "📜 To‘lov tarixim"
    cyr, _kb = run(FH.family_payments_block(9115001, [own], "cyrl"))
    assert "Отангизнинг қарзи (Otabek 9115)" in cyr and "Жами оилавий қарздорлик" in cyr


def test_family_notifications_fee_reminder_payment(env, monkeypatch):
    sid = "FQ-NOTE"
    stu = _student(sid, "Otabek 9116")
    env.install([stu], [])
    run(database.add_family_link(sid, 9116001, "otasi", "Otasi", student_name="Otabek 9116", group_name="FIFO Kids"))
    bot = FakeBot()
    # New-month fee (after the 1st lesson) -> separate titled DM to the linked user.
    from datetime import date

    from app.handlers import attendance

    run(attendance._send_cycle_fee_notices(bot, "FIFO Kids", "DEKABR 2026", date(2026, 12, 2),
                                           [{"student": stu, "amount": 400_000}]))
    fee = bot.to(9116001)
    assert len(fee) == 1 and "Otangiz (Otabek 9116): yangi oy to‘lovi hisoblandi" in fee[0]
    assert fee[0].rstrip().endswith("Mishkat NTM Ma'muriyati")
    # Partial payment confirmation -> titled payment DM.
    run(P._notify_partial_payment(bot, stu, "FIFO Kids", "Dekabr 2026", 400_000, 100_000, 300_000, ADMIN))
    assert "to‘lov tasdiqlandi" in bot.to(9116001)[-1]
    # Debt reminder; excluded chats are skipped.
    n = run(family_links.notify_family_links(bot, sid, "reminder", student_name="Otabek 9116", amount=300_000))
    assert n == 1 and "qarzdorlik eslatmasi" in bot.to(9116001)[-1]
    assert run(family_links.notify_family_links(bot, sid, "reminder", exclude=[9116001])) == 0
    # Old-debt receipts go to the linked user too.
    sent = run(debt_queue.send_old_debt_receipt(
        bot, stu, "FIFO Kids",
        {"label": "1-eski oy qarzi", "source": "Sentyabr 2025", "applied": 400_000, "remaining": 0, "closed": True},
        1, 400_000,
    ))
    assert sent == 1 and "1-eski oy qarzi" in bot.to(9116001)[-1]


def test_teacher_scope_blocks_family_and_history_panels():
    from app.teacher_scope import is_teacher_blocked_callback, is_teacher_blocked_state

    assert is_teacher_blocked_callback("fam:start:S1") and is_teacher_blocked_callback("phist:S1:0:c")
    assert is_teacher_blocked_state("FamilyLinkStates:searching_target")
    # The teacher's own payment confirmation (incl. FIFO routing) stays open.
    assert not is_teacher_blocked_callback("pay_fifo:full")
    assert not is_teacher_blocked_callback("pay_confirm:S1:0")


# ----------------------------------------------------------------------
# Old debts are always split by the group's monthly fee (425,000 so'm)
# ----------------------------------------------------------------------

FEE = 425_000


def _amounts(rows):
    return [int(r["amount"]) for r in rows]


def test_plan_debt_split_by_group_fee():
    assert database.plan_debt_split(FEE, months=3) == [FEE] * 3
    assert database.plan_debt_split(FEE, 1_275_000) == [FEE] * 3
    assert database.plan_debt_split(FEE, 1_000_000) == [150_000, FEE, FEE]  # remainder = oldest
    assert database.plan_debt_split(FEE, 300_000) == [300_000]
    assert database.plan_debt_split(FEE, 1_275_000, months=5) == [FEE] * 3  # the total wins
    plan = run(database.split_debt_by_group_fee("FQ-PLAN", 1_275_000, monthly_fee=FEE))
    assert [(e["label"], e["amount"], e["months"]) for e in plan["entries"]] == [
        ("1-eski oy qarzi", FEE, 1), ("2-eski oy qarzi", FEE, 1), ("3-eski oy qarzi", FEE, 1),
    ]


def test_split_looks_up_group_fee_and_falls_back_to_default(monkeypatch):
    sheets = FakeSheets([_student("FQ-LOOK", "Look 9120", Guruh="Fee Group")], fee="425,000")
    monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sheets)
    plan = run(database.split_debt_by_group_fee("FQ-LOOK", months=3))
    assert plan["fee"] == FEE and [e["amount"] for e in plan["entries"]] == [FEE] * 3
    sheets.fee = ""  # unconfigured group -> silent 425,000 default
    assert run(database.split_debt_by_group_fee("FQ-LOOK", 850_000))["fee"] == 425_000

    def broken():
        raise RuntimeError("sheets down")

    monkeypatch.setattr("app.sheets.get_sheets_manager", broken)
    assert [e["amount"] for e in run(database.split_debt_by_group_fee("FQ-LOOK", 850_000))["entries"]] == [FEE, FEE]


def test_startup_migration_splits_existing_lumped_rows():
    sid = "FQ-MIG-1"
    lump = run(database.add_legacy_debt(sid, "Sentyabr-Noyabr 2025", 1_275_000, months=3,
                                        student_name="Bahodirov Muhammad", group_name="FIFO Kids"))
    later = run(database.add_legacy_debt(sid, "Dekabr 2025", FEE, student_name="Bahodirov Muhammad"))
    odd = run(database.add_legacy_debt("FQ-MIG-2", "Eski", 1_000_000, months=1, student_name="Odd 9121"))
    paid = run(database.add_legacy_debt("FQ-MIG-3", "Eski", 1_275_000, months=3, student_name="Paid 9122"))
    run(database.set_legacy_debt_paid(paid["id"], True))

    async def resolver(student_id, _group):
        return FEE if student_id.startswith("FQ-MIG") else 0

    out = run(database.migrate_split_lumped_legacy_debts(resolver))
    assert out["rows"] == 2 and out["created"] == 4 and set(out["students"]) == {"FQ-MIG-1", "FQ-MIG-2"}
    rows = run(database.get_legacy_debts(sid))
    assert _amounts(rows) == [FEE, FEE, FEE, FEE]
    assert all(int(r["months"]) == 1 for r in rows)
    assert [r["cycle_label"] for r in rows] == [
        "Sentyabr-Noyabr 2025 (1/3)", "Sentyabr-Noyabr 2025 (2/3)", "Sentyabr-Noyabr 2025 (3/3)", "Dekabr 2025",
    ]
    # The first month keeps the row id and every split month keeps its chronological place.
    assert rows[0]["id"] == lump["id"] and rows[-1]["id"] == later["id"]
    assert {r["created_at"] for r in rows[:3]} == {lump["created_at"]}
    assert debt_queue.build_queue([], rows)["items"][0]["debt_id"] == lump["id"]
    assert _amounts(run(database.get_legacy_debts("FQ-MIG-2"))) == [150_000, FEE, FEE]
    assert odd["id"] == run(database.get_legacy_debts("FQ-MIG-2"))[0]["id"]
    # Paid rows are never touched; a second run is a no-op (idempotent).
    assert _amounts(run(database.get_legacy_debts("FQ-MIG-3", include_paid=True))) == [1_275_000]
    assert run(database.migrate_split_lumped_legacy_debts(resolver))["rows"] == 0


def test_migration_changes_nothing_when_sheets_unavailable(monkeypatch):
    row = run(database.add_legacy_debt("FQ-MIG-4", "Eski", 1_275_000, months=3, student_name="Down 9123"))

    async def boom():
        raise RuntimeError("sheets down")

    monkeypatch.setattr(database, "_sheet_fee_resolver", boom)
    assert run(database.migrate_split_lumped_legacy_debts())["rows"] == 0
    assert _amounts(run(database.get_legacy_debts("FQ-MIG-4"))) == [1_275_000]
    assert run(database.get_legacy_debt(row["id"]))["months"] == 3


@pytest.fixture
def legacy_env(env, monkeypatch):
    """students.py legacy handlers wired to FakeSheets (fee 425,000)."""
    import app.handlers.students as S

    class Sheets(FakeSheets):
        def update_student(self, sid, updates):
            self.students[sid].update(updates)
            return True

        def _increment_debt_field(self, sid, cycle_title=None):
            raw = str(self.students[sid].get("Qarzdor_Oylar") or "0")
            self.students[sid]["Qarzdor_Oylar"] = str(int(raw or 0) + 1) if raw.isdigit() else raw
            return True

        def add_debt_cycle(self, sid, title):
            raw = str(self.students[sid].get("Qarzdor_Oylar") or "")
            items = [x.strip() for x in raw.split(";") if x.strip() and x.strip() != "0"]
            self.students[sid]["Qarzdor_Oylar"] = "; ".join(items + [title])
            return True

    def install(students, cycles=()):
        sheets = Sheets(students, list(cycles), fee="425000")
        env.sheets = sheets
        for mod in (P, FH, S):
            monkeypatch.setattr(mod, "get_sheets_manager", lambda: sheets)
        monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sheets)
        monkeypatch.setattr(P, "_fetch_full_cycle_history_sync",
                            lambda g, s: [dict(c) for c in sheets.cycles])
        return sheets

    monkeypatch.setattr(S, "_is_admin", AsyncMock(side_effect=lambda uid: int(uid) == ADMIN))
    monkeypatch.setattr(S, "get_user_lang", AsyncMock(return_value="latn"))
    monkeypatch.setattr(S, "_show_student_card_after_legacy", AsyncMock())
    env.install_legacy = install
    env.S = S
    return env


def _legacy_state(sid, name):
    return FakeState({"legacy_sid": sid, "legacy_name": name, "legacy_group": "FIFO Kids",
                      "legacy_sobiq": "", "legacy_label": "Sentyabr-Noyabr 2025", "legacy_dates": ""},
                     "LegacyDebtStates:entering_months")


def test_button_add_three_months_creates_three_fee_rows(legacy_env):
    S = legacy_env.S
    sid = "FQ-BADD-1"
    legacy_env.install_legacy([_student(sid, "Muhammad 9124")])
    state = _legacy_state(sid, "Muhammad 9124")
    msg = FakeMsg(text="3")
    run(S.msg_legacy_months(msg, state))
    assert "1,275,000" in msg.answers[-1][0] and state.data["legacy_fee"] == FEE
    cb = FakeCB("legacy:use_suggested")
    run(S.cb_legacy_use_suggested(cb, state))
    confirm = cb.message.answers[-1][0]
    assert "🔢 Oylar soni: <b>3</b>" in confirm
    assert confirm.count("eski oy qarzi — <b>425,000 so'm</b>") == 3
    run(S.cb_legacy_save(FakeCB("legacy:save"), state))
    rows = run(database.get_legacy_debts(sid))
    assert _amounts(rows) == [FEE] * 3 and all(int(r["months"]) == 1 for r in rows)


def test_button_add_lump_sum_is_split_by_fee(legacy_env):
    S = legacy_env.S
    sid = "FQ-BADD-2"
    legacy_env.install_legacy([_student(sid, "Muhammad 9125")])
    state = _legacy_state(sid, "Muhammad 9125")
    msg = FakeMsg(text="1 275 000 so'm")
    run(S.msg_legacy_months(msg, state))  # a lump sum typed at the months step
    assert state.state == "LegacyDebtStates:confirming"
    assert msg.answers[-1][0].count("425,000 so'm</b>") >= 3
    run(S.cb_legacy_save(FakeCB("legacy:save"), state))
    assert _amounts(run(database.get_legacy_debts(sid))) == [FEE] * 3
    # 1,000,000 typed on the amount step -> 150,000 (1-eski oy) + 2 x 425,000
    sid2 = "FQ-BADD-3"
    legacy_env.install_legacy([_student(sid2, "Rem 9126")])
    state = _legacy_state(sid2, "Rem 9126")
    run(S.msg_legacy_months(FakeMsg(text="3"), state))
    run(S._legacy_show_confirm(FakeMsg(), state, "latn", 1_000_000))
    run(S.cb_legacy_save(FakeCB("legacy:save"), state))
    assert _amounts(run(database.get_legacy_debts(sid2))) == [150_000, FEE, FEE]


def test_ai_add_lump_sum_or_months_creates_three_fee_rows(legacy_env, monkeypatch):
    drafts = []

    async def fake_create(draft_id, user_id, action, payload, ttl_minutes=10):
        drafts.append((action, payload))

    monkeypatch.setattr(ai, "create_ai_draft", fake_create)
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    monkeypatch.setattr(ctx, "groups", AsyncMock(return_value=[{"Guruh_Nomi": "FIFO Kids", "Oylik_Tolov_Summa": "425 000"}]))
    monkeypatch.setattr(ai, "resolve_ai_role", AsyncMock(return_value="admin"))
    monkeypatch.setattr(ai.ToolContext, "group_names_lower", AsyncMock(return_value={"fifo kids"}))
    monkeypatch.setattr(ai, "log_audit_event", AsyncMock())
    for sid, kwargs in (("FQ-AIS-1", {"amount": "1,275,000 so'm"}), ("FQ-AIS-2", {"months": 3})):
        legacy_env.install_legacy([_student(sid, "Bahodirov 9127")])
        monkeypatch.setattr(ai, "_match_student", AsyncMock(return_value=(_student(sid, "Bahodirov 9127"), None)))
        run(ai.tool_prepare_legacy_debt_add(ctx, student="Bahodirov", **kwargs))
        action, payload = drafts[-1]
        assert payload["parts"] == [FEE] * 3 and payload["months"] == 3 and payload["amount"] == 1_275_000
        run(ai._execute_draft_inner(None, ADMIN, "Admin", {"action": action, "payload": payload}, "latn"))
        rows = run(database.get_legacy_debts(sid))
        assert _amounts(rows) == [FEE] * 3 and all(int(r["months"]) == 1 for r in rows)


def test_ai_add_student_with_prior_debt_months(legacy_env, monkeypatch):
    from app.services import ai_extra_actions as extra

    drafts = []

    async def fake_create(draft_id, user_id, action, payload, ttl_minutes=10):
        drafts.append((action, payload))

    monkeypatch.setattr(ai, "create_ai_draft", fake_create)
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    monkeypatch.setattr(ctx, "groups", AsyncMock(return_value=[{"Guruh_Nomi": "FIFO Kids", "Oylik_Tolov_Summa": "425000"}]))
    monkeypatch.setattr(ai, "_match_group", AsyncMock(return_value=({"Guruh_Nomi": "FIFO Kids"}, None)))
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: SimpleNamespace(
        a_get_active_cycle_elapsed_info=AsyncMock(return_value={})))
    run(ai.tool_prepare_add_student(ctx, student_name="Yangi Talaba", group="FIFO Kids", old_debt_months=3))
    action, payload = drafts[-1]
    assert action == "add_student" and payload["old_debt_amount"] == 1_275_000
    assert payload["old_debt_parts"] == [FEE] * 3
    assert "3-eski oy qarzi: <b>425,000 so'm</b>" in ai.render_draft_card(action, payload, "latn")

    sheets = legacy_env.install_legacy([])

    async def add_student(**kw):
        sheets.students["FQ-NEW-1"] = _student("FQ-NEW-1", kw["full_name"])
        return {"Talaba_ID": "FQ-NEW-1"}

    sheets.a_add_student = add_student
    sheets.a_enroll_student_in_active_cycle = AsyncMock(return_value={"mode": ""})
    monkeypatch.setattr(extra, "_is_admin", AsyncMock(return_value=True))
    monkeypatch.setattr("app.scheduler.schedule_group_initial_notice", lambda bot, g: None)
    out = run(extra.exec_add_student(None, ADMIN, "Admin", payload, "latn"))
    assert "3 ta alohida oy" in out
    assert _amounts(run(database.get_legacy_debts("FQ-NEW-1"))) == [FEE] * 3


def test_after_add_keyboard_offers_old_debt_entry():
    from app.handlers.students import _family_link_after_add_kb

    kb = _family_link_after_add_kb([("S78", "Otabek")], "latn")
    assert [b.callback_data for b in kb.inline_keyboard[1]] == ["legacy:add:S78"]
    assert kb.inline_keyboard[1][0].text == "➕ Eski qarz qo‘shish"


def _three_old_months(sid, name, chat="", qarzdor="3"):
    rows = run(database.add_legacy_debts_split(sid, "Sentyabr-Noyabr 2025", 1_275_000, student_name=name,
                                               group_name="FIFO Kids", monthly_fee=FEE))
    date_legacy_rows(sid)
    return rows, _student(sid, name, Talaba_Chat_ID=chat, Qarzdor_Oylar=qarzdor)


def test_list_shows_separate_months_and_only_number_one_can_be_paid(legacy_env):
    S = legacy_env.S
    sid = "FQ-LIST"
    rows, _stu = _three_old_months(sid, "Muhammad 9128")
    text, kb = S.render_legacy_list("Muhammad 9128", run(database.get_legacy_debts(sid, include_paid=True)), "latn", sid)
    for n in (1, 2, 3):
        assert f"{n}. <b>{n}-eski oy qarzi</b> — <b>425,000 so'm</b> ❗️ to‘lanmagan" in text
    buttons = [(b.text, b.callback_data) for row in kb.inline_keyboard[:3] for b in row[:1]]
    assert buttons == [
        ("✅ #1 to‘landi", f"legacy:paid:{rows[0]['id']}:1"),
        ("🔒 #2", "legacy:lock:1"),
        ("🔒 #3", "legacy:lock:1"),
    ]
    assert "Qolgan: <b>3 oy — 1,275,000 so'm</b>" in text
    cb = FakeCB("legacy:lock:1")
    run(S.cb_legacy_locked(cb))
    assert cb.alerts == ["🔒 Avval #1 to‘lansin"]


def test_number_one_paid_settles_only_first_month_and_blocks_out_of_order(legacy_env):
    S = legacy_env.S
    sid = "FQ-PAY1"
    rows, stu = _three_old_months(sid, "Muhammad 9129", chat="9129001", qarzdor="3")
    sheets = legacy_env.install_legacy([stu])
    # #2 tapped first (stale keyboard) -> refused, nothing is paid.
    cb = FakeCB(f"legacy:paid:{rows[1]['id']}:1")
    run(S.cb_legacy_toggle_paid(cb))
    assert cb.alerts == ["🔒 Avval #1 to‘lansin"]
    assert len(run(database.get_legacy_debts(sid))) == 3
    # ✅ #1 to‘landi
    cb = FakeCB(f"legacy:paid:{rows[0]['id']}:1")
    run(S.cb_legacy_toggle_paid(cb))
    left = run(database.get_legacy_debts(sid))
    assert [r["id"] for r in left] == [rows[1]["id"], rows[2]["id"]] and sum(_amounts(left)) == 850_000
    first = run(database.get_legacy_debt(rows[0]["id"]))
    assert int(first["is_paid"]) == 1 and int(first["paid_amount"]) == FEE
    hist = run(database.list_payment_history(sid))
    assert len(hist) == 1 and int(hist[0]["amount"]) == FEE
    assert hist[0]["target_period_label"].startswith("1-eski oy qarzi") and STAMP_RE.match(hist[0]["confirmed_at"])
    # Baza_Talabalar: the hand-entered "3" (no unpaid cycle backs it) becomes the
    # mirrored old-debt token — 2 old months left, nothing billed twice.
    assert sheets.students[sid]["Qarzdor_Oylar"] == "Avvalgi qarz: 2 oy"
    receipt = cb.bot.to(9129001)[-1]
    assert "1-eski oy qarzi" in receipt and "425,000 so'm" in receipt
    assert "Qolgan eski qarz: <b>2 oy</b>" in receipt and "850,000 so'm" in receipt
    text = cb.message.edits[-1][0]
    assert "1. <b>1-eski oy qarzi</b> — <b>425,000 so'm</b> ✅ to‘langan" in text
    datas = [b.callback_data for row in cb.message.edits[-1][1].inline_keyboard for b in row]
    assert f"legacy:paid:{rows[1]['id']}:1" in datas and f"legacy:paid:{rows[2]['id']}:1" not in datas
    # ↩️ #1 qaytarish puts the month back.
    run(S.cb_legacy_toggle_paid(FakeCB(f"legacy:paid:{rows[0]['id']}:0")))
    assert sheets.students[sid]["Qarzdor_Oylar"] == "Avvalgi qarz: 3 oy"
    assert len(run(database.get_legacy_debts(sid))) == 3


def test_qarzdor_oylar_never_loses_a_real_cycle_debt(legacy_env):
    S = legacy_env.S
    sid = "FQ-PAY2"
    rows, stu = _three_old_months(sid, "Cycle 9130", qarzdor="C5 2026 (Sikl #5)")
    sheets = legacy_env.install_legacy([stu], [_cycle(5)])
    run(S.cb_legacy_toggle_paid(FakeCB(f"legacy:paid:{rows[0]['id']}:1")))
    assert int(run(database.get_legacy_debt(rows[0]["id"]))["is_paid"]) == 1
    # The current month stays billed; the old months are mirrored next to it.
    assert sheets.students[sid]["Qarzdor_Oylar"] == "C5 2026 (Sikl #5); Avvalgi qarz: 2 oy"


def test_ai_mark_paid_is_fifo_locked(legacy_env, monkeypatch):
    from app.services import ai_extra_actions as extra

    sid = "FQ-PAY3"
    rows, stu = _three_old_months(sid, "Ai 9131")
    legacy_env.install_legacy([stu])
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    res = run(ai.tool_prepare_mark_legacy_paid(ctx, debt_id=f"#{rows[2]['id']}"))
    assert res["error"] == "fifo_locked" and res["oldest_debt_id"] == rows[0]["id"]
    assert res["message"] == "🔒 Avval #1 to‘lansin"
    monkeypatch.setattr(extra, "_is_admin", AsyncMock(return_value=True))
    out = run(extra.exec_legacy_paid(FakeBot(), ADMIN, "Admin", {"debt_id": rows[1]["id"], "paid": True}, "latn"))
    assert out == "🔒 Avval #1 to‘lansin" and len(run(database.get_legacy_debts(sid))) == 3
    out = run(extra.exec_legacy_paid(FakeBot(), ADMIN, "Admin", {"debt_id": rows[0]["id"], "paid": True}, "latn"))
    assert "to‘landi" in out and sum(_amounts(run(database.get_legacy_debts(sid)))) == 850_000


# ----------------------------------------------------------------------
# ONE financial source of truth: every screen / sheet / AI tool / reminder
# reads compute_student_debt_summary() and Qarzdor_Oylar is kept in step.
# ----------------------------------------------------------------------

from app.services import debt_raw as debt_grammar  # noqa: E402

JAMI_BOTH = "💵 Jami qarz: <b>1,275,000 so'm</b>"
BREAKDOWN = "   └ Joriy: 425,000 so'm | Avvalgi (2 oy): 850,000 so'm"


def test_debt_raw_grammar_and_total_line():
    raw = "NOYABR 2026 (Sikl #1); Avvalgi qarz: 2 oy"
    assert debt_grammar.split_debt_raw(raw) == ("NOYABR 2026 (Sikl #1)", 2)
    assert debt_grammar.cycle_titles(raw) == ["NOYABR 2026 (Sikl #1)"]
    assert debt_grammar.cycle_months(raw) == 1 and debt_grammar.total_months(raw) == 3
    assert debt_grammar.split_debt_raw("Аввалги қарз: 4 ой") == ("", 4)
    assert debt_grammar.compose_debt_raw("", 0) == "0"
    assert debt_grammar.compose_debt_raw("3", 2) == "3; Avvalgi qarz: 2 oy"
    assert debt_grammar.with_cycle_part(raw, "0") == "Avvalgi qarz: 2 oy"
    from app.debt_view import format_total_debt_lines

    assert format_total_debt_lines(425_000, 850_000, 2, "latn") == JAMI_BOTH + "\n" + BREAKDOWN
    assert format_total_debt_lines(0, 850_000, 2, "latn") == "💵 Jami qarz: <b>850,000 so'm</b> (Avvalgi: 2 oy)"
    assert format_total_debt_lines(425_000, 0, 0, "latn") == "💵 Jami qarz: <b>425,000 so'm</b>"
    assert format_total_debt_lines(425_000, 850_000, 2, "cyrl").endswith(
        "└ Жорий: 425,000 сўм | Аввалги (2 ой): 850,000 сўм"
    )


@pytest.fixture
def engine_env(legacy_env, monkeypatch):
    """Every debt consumer (payments, students, AI, family) on one FakeSheets."""
    import app.handlers.students as S

    class EngineSheets(FakeSheets):
        def update_student(self, sid, updates):
            self.students[sid].update(updates)
            return True

        def get_debtors(self, group=None):
            return [
                dict(s) for s in self.students.values()
                if str(s.get("Qarzdor_Oylar") or "").strip() not in ("", "0")
                and (group is None or s.get("Guruh") == group)
            ]

        async def a_get_all_students(self, *_a, **_k):
            return [dict(s) for s in self.students.values()]

        async def a_confirm_student_payment(self, student_id, group_name, cycle_title):
            await super().a_confirm_student_payment(student_id, group_name, cycle_title)
            raw = str(self.students[student_id].get("Qarzdor_Oylar") or "")
            left = [t for t in debt_grammar.cycle_titles(raw) if t != cycle_title]
            self.students[student_id]["Qarzdor_Oylar"] = debt_grammar.with_cycle_part(raw, "; ".join(left))
            return True

    def install(students, cycles=()):
        sheets = EngineSheets(students, list(cycles), fee="425000")
        legacy_env.sheets = sheets
        for mod in (P, FH, S, ai):
            monkeypatch.setattr(mod, "get_sheets_manager", lambda: sheets)
        monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sheets)
        monkeypatch.setattr(P, "_fetch_full_cycle_history_sync",
                            lambda g, s: [dict(c) for c in sheets.cycles])
        return sheets

    async def stats(*_a):
        return {"cycle_title": "", "total_held_lessons": 0, "attended_lessons": 0, "missed_lessons": 0}

    monkeypatch.setattr(P, "_resolve_debtor_stats", stats)
    monkeypatch.setattr(P, "_sync_collect_unpaid_cycles", lambda *_a: {})
    legacy_env.install_engine = install
    return legacy_env


def _strip_tags(text):
    return re.sub(r"<[^>]+>", "", text)


def _every_view(env, sid):
    """Debt as each screen / tool / sheet / reminder sees it."""
    S = env.S
    sheets = env.sheets
    out = {"summary": run(database.compute_student_debt_summary(sid, sheets=sheets))}
    out["sheet_raw"] = sheets.students[sid]["Qarzdor_Oylar"]
    views = run(P._get_debtor_views(ADMIN, "latn", refresh=True))
    out["compact"] = "" if views.get("empty") else "\n".join(views["compact"])
    out["detailed"] = "" if views.get("empty") else "\n".join(views["detailed"])
    out["card"] = run(S._format_student_card_full(dict(sheets.students[sid]), "latn"))
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    out["ai"] = {d["id"]: d for d in run(ai.tool_list_debtors(ctx))["debtors"]}
    msg = FakeMsg()
    msg.from_user = SimpleNamespace(id=9_200_777, full_name="Talaba")
    run(P._send_combined_debt_view(msg, [dict(sheets.students[sid])], "latn", "student"))
    out["qarzim"] = msg.answers[-1][0]
    from app.debt_view import compute_debt_details_map

    out["relative"] = run(compute_debt_details_map(sheets, [dict(sheets.students[sid])]))[sid]
    bot = FakeBot()
    run(P.cb_remind_all_debtors(FakeCB("debt_remind_all", bot=bot)))
    out["reminders"] = bot.to(int(sheets.students[sid].get("Talaba_Chat_ID") or 0))
    return out


def test_paying_number_one_updates_every_view_identically(engine_env):
    S = engine_env.S
    sid = "FQ-ONE-1"
    rows, stu = _three_old_months(sid, "Bahodirov Muhammad", chat="9132001", qarzdor="C5 2026 (Sikl #5)")
    engine_env.install_engine([stu], [_cycle(5)])
    # ✅ #1 to‘landi (button) -> one sync rewrites the sheet and clears every cache.
    run(S.cb_legacy_toggle_paid(FakeCB(f"legacy:paid:{rows[0]['id']}:1")))
    v = _every_view(engine_env, sid)
    s = v["summary"]
    assert (s["cycle_unpaid_months"], s["cycle_unpaid_amount"]) == (1, 425_000)
    assert (s["legacy_unpaid_months"], s["legacy_unpaid_amount"]) == (2, 850_000)
    assert (s["total_unpaid_months"], s["total_debt_amount"]) == (3, 1_275_000)
    assert s["unpaid_cycle_labels"] == ["C5 2026 (Sikl #5)"]
    # Google Sheet: Qarzdor_Oylar count == total unpaid months, nothing doubled.
    assert v["sheet_raw"] == "C5 2026 (Sikl #5); Avvalgi qarz: 2 oy"
    assert debt_grammar.total_months(v["sheet_raw"]) == s["total_unpaid_months"]
    # Qarzdorlar (Qisqacha + Batafsil), Talaba kartasi: the same two lines.
    for key in ("compact", "detailed", "card"):
        assert JAMI_BOTH in v[key] and BREAKDOWN in v[key], key
    assert "C5 2026 (Sikl #5); Avvalgi qarz: 2 oy" in v["card"]
    # AI tool_list_debtors
    row = v["ai"][sid]
    assert (row["debt_uzs"], row["months"], row["old_months"], row["old_debt_uzs"], row["current_debt_uzs"]) == (
        1_275_000, 3, 2, 850_000, 425_000)
    assert row["display"] == _strip_tags(JAMI_BOTH + "\n" + BREAKDOWN)
    # Talaba "Qarzim", qarindosh view, reminders: the same total.
    assert "1,275,000" in v["qarzim"]
    assert int(v["relative"]["total_sum"]) == 1_275_000 and int(v["relative"]["total_months"]) == 3
    assert v["reminders"] and "1,275,000" in v["reminders"][-1]


def test_paying_everything_removes_student_from_every_debtor_view(engine_env):
    S = engine_env.S
    sid = "FQ-ALL-1"
    rows, stu = _three_old_months(sid, "Hammasi 9133", chat="9133001", qarzdor="C5 2026 (Sikl #5)")
    sheets = engine_env.install_engine([stu], [_cycle(5)])
    for row in rows:  # #1, #2, #3 strictly in order
        run(S.cb_legacy_toggle_paid(FakeCB(f"legacy:paid:{row['id']}:1")))
    assert sheets.students[sid]["Qarzdor_Oylar"] == "C5 2026 (Sikl #5)"
    res = run(P.execute_payment_confirmation(FakeBot(), ADMIN, "Admin", "FIFO Kids", sid, "C5 2026 (Sikl #5)"))
    assert res["ok"]
    v = _every_view(engine_env, sid)
    assert v["summary"]["total_debt_amount"] == 0 and not v["summary"]["has_debt"]
    assert v["summary"]["total_unpaid_months"] == 0
    assert v["sheet_raw"] == "0"
    assert "Hammasi 9133" not in v["compact"] and "Hammasi 9133" not in v["detailed"]
    assert sid not in v["ai"]
    assert int(v["relative"]["total_sum"]) == 0
    assert v["reminders"] == []
    assert "1,275,000" not in v["card"] and "Jami qarz" not in v["card"]


def test_startup_reconciliation_fixes_sheet_mismatch_and_is_idempotent(engine_env):
    # ST009-style mismatch: the 3 old months were typed into Qarzdor_Oylar by
    # hand ("3") AND recorded in SQLite -> shown as 6 months before.
    sid = "FQ-REC-1"
    _rows, stu = _three_old_months(sid, "Bahodirov Muhammad 9134", qarzdor="3")
    # Mirror token drifted: SQLite has 3 unpaid months, the sheet says 5.
    sid2 = "FQ-REC-2"
    run(database.add_legacy_debts_split(sid2, "Eski", 850_000, student_name="Drift 9135",
                                        group_name="FIFO Kids", monthly_fee=FEE))
    stu2 = _student(sid2, "Drift 9135", Qarzdor_Oylar="C5 2026 (Sikl #5); Avvalgi qarz: 5 oy")
    # Paid-up student whose sheet still shows an old-debt token.
    stu3 = _student("FQ-REC-3", "Toza 9136", Qarzdor_Oylar="Avvalgi qarz: 1 oy")
    # Every cycle is paid: no unpaid cycle backs the hand-typed "3".
    sheets = engine_env.install_engine([stu, stu2, stu3], [_cycle(5, paid=True), _cycle(6, paid=True)])
    out = run(database.reconcile_all_student_debts(sheets=sheets))
    assert {sid, sid2, "FQ-REC-3"} <= set(out["students"])
    assert sheets.students[sid]["Qarzdor_Oylar"] == "Avvalgi qarz: 3 oy"
    assert sheets.students[sid2]["Qarzdor_Oylar"] == "C5 2026 (Sikl #5); Avvalgi qarz: 2 oy"
    assert sheets.students["FQ-REC-3"]["Qarzdor_Oylar"] == "0"
    summary = run(database.compute_student_debt_summary(sid, sheets=sheets))
    assert (summary["total_unpaid_months"], summary["total_debt_amount"]) == (3, 1_275_000)
    assert debt_grammar.total_months(sheets.students[sid]["Qarzdor_Oylar"]) == 3
    # Idempotent: a second start changes nothing.
    again = run(database.reconcile_all_student_debts(sheets=sheets))
    assert again["updated"] == 0
    assert sheets.students[sid]["Qarzdor_Oylar"] == "Avvalgi qarz: 3 oy"
