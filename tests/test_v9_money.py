"""
v9: universal smart money input (app/services/money_input.py), unified
"500,000 so'm" formatting, partial payment create + edit (buttons and AI).
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import money_input as mi


def run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------------
# 1. Parser
# ----------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["300", "45", "250", "9999", "300 so'm", "Ali 300 to'ladi", "350 qilib"])
def test_short_numbers_need_the_000_question(raw):
    parsed = mi.parse_money(raw)
    assert parsed.ambiguous and parsed.amount is None
    assert parsed.long == parsed.short * 1000


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("300000", 300_000),
        ("250 000", 250_000),
        ("1,500,000", 1_500_000),
        ("300.000 so'm", 300_000),
        ("300k", 300_000),
        ("300 ming", 300_000),
        ("300 минг", 300_000),
        ("350 mingga", 350_000),
        ("1.5 mln", 1_500_000),
        ("1,5 млн", 1_500_000),
        ("300 тысяч", 300_000),
        ("12000", 12_000),
        ("Ali 300 ming to'ladi", 300_000),
    ],
)
def test_explicit_amounts_parse_without_question(raw, expected):
    parsed = mi.parse_money(raw)
    assert parsed.amount == expected and not parsed.ambiguous


@pytest.mark.parametrize("raw", ["", "abc", "0", "1.5", None, True])
def test_invalid_amounts(raw):
    assert not mi.parse_money(raw).ok


def test_max_amount_and_internal_ints():
    assert mi.parse_money(300).amount == 300  # internal exact value (AI re-run)
    assert not mi.parse_money("200 mln", max_amount=100_000_000).ok


def test_format_uzs_everywhere():
    from app.debt_view import format_uzs as debt_format
    from app.locales import format_uzs as locale_format
    from app.utils import parse_money_amount

    assert mi.format_uzs(500_000) == "500,000 so'm"
    assert mi.format_uzs(500_000, "cyrl") == "500,000 сўм"
    assert mi.format_amount("1 200 000") == "1,200,000"
    assert locale_format(500_000) == "500,000 so'm"
    assert locale_format("500000", "cyrl") == "500,000 сўм"
    assert debt_format(500_000) == "500,000"
    assert parse_money_amount("1.5 mln") == 1_500_000
    assert mi.SHEETS_MONEY_FORMAT == '#,##0" so\'m"'


def test_choice_buttons_texts():
    yes, no = mi.choice_button_texts(300, "latn")
    assert yes == "✅ Ha, 300,000 so'm" and no == "🔹 Yo'q, 300 so'm"
    yes_c, no_c = mi.choice_button_texts(300, "cyrl")
    assert yes_c == "✅ Ҳа, 300,000 сўм" and no_c == "🔹 Йўқ, 300 сўм"
    assert "Oxiriga 000 qo'shilsinmi?" in mi.prompt_text(300, "latn")
    assert "Охирига 000 қўшилсинми?" in mi.prompt_text(300, "cyrl")
    kb = mi.choice_keyboard("abc", 300, "latn")
    assert [b.callback_data for row in kb.inline_keyboard for b in row] == ["money:abc:1", "money:abc:0"]


def test_handle_amount_input_asks_or_applies():
    applied: list[int] = []
    sent: list[tuple[str, object]] = []

    async def apply(amount):
        applied.append(amount)

    async def answer(text, reply_markup=None, **_kw):
        sent.append((text, reply_markup))

    target = SimpleNamespace(answer=answer)
    assert run(mi.handle_amount_input(target, 5, "latn", "300k", "k1", apply)) == "applied"
    assert applied == [300_000] and sent == []
    assert run(mi.handle_amount_input(target, 5, "latn", "300", "k1", apply, state="S:x")) == "asked"
    assert applied == [300_000] and "Oxiriga 000" in sent[0][0]
    token = sent[0][1].inline_keyboard[0][0].callback_data.split(":")[1]
    pending = mi.peek_pending(token)
    assert pending.kind == "k1" and pending.short == 300 and pending.state == "S:x"
    assert mi.pop_pending(token, 999) is None  # another user cannot use it
    assert mi.chosen_amount(mi.pop_pending(token, 5), True) == 300_000
    assert run(mi.handle_amount_input(target, 5, "latn", "abc", "k1", apply)) == "invalid"


# ----------------------------------------------------------------------
# 2. The money:<token> callback completes the original action
# ----------------------------------------------------------------------


class _State:
    def __init__(self, state):
        self.value = state

    async def get_state(self):
        return self.value


def _money_callback(data, user_id=5):
    edits: list[str] = []
    answers: list[tuple] = []

    async def edit_text(text, **_kw):
        edits.append(text)

    async def edit_reply_markup(**_kw):
        edits.append("<markup removed>")

    async def answer(text=None, show_alert=False, **_kw):
        answers.append((text, show_alert))

    message = SimpleNamespace(edit_text=edit_text, edit_reply_markup=edit_reply_markup, answer=AsyncMock())
    cb = SimpleNamespace(
        from_user=SimpleNamespace(id=user_id, full_name="Admin"), data=data, message=message, answer=answer
    )
    return cb, edits, answers


def test_money_callback_runs_registered_resolver(monkeypatch):
    from app.handlers import money as money_router

    monkeypatch.setattr(money_router, "get_user_lang", AsyncMock(return_value="latn"))
    got: list[tuple] = []

    @mi.register_money_resolver("test_kind")
    async def _resolver(target, state, user, lang, amount, context):
        got.append((amount, context["x"], user.id))

    token = mi.create_pending(5, "test_kind", 300, {"x": "ctx"}, state="PaymentStates:entering")
    cb, edits, _ = _money_callback(f"money:{token}:1")
    run(money_router.cb_money_choice(cb, _State("PaymentStates:entering")))
    assert got == [(300_000, "ctx", 5)]
    assert "300,000 so'm" in edits[0]

    token = mi.create_pending(5, "test_kind", 300, {"x": "ctx2"}, state=None)
    cb, _, _ = _money_callback(f"money:{token}:0")
    run(money_router.cb_money_choice(cb, _State(None)))
    assert got[-1] == (300, "ctx2", 5)


def test_money_callback_rejects_stale_state(monkeypatch):
    from app.handlers import money as money_router

    monkeypatch.setattr(money_router, "get_user_lang", AsyncMock(return_value="latn"))
    got: list[int] = []

    @mi.register_money_resolver("stale_kind")
    async def _resolver(target, state, user, lang, amount, context):
        got.append(amount)

    token = mi.create_pending(5, "stale_kind", 300, {}, state="A:one")
    cb, _, answers = _money_callback(f"money:{token}:1")
    run(money_router.cb_money_choice(cb, _State("A:other")))
    assert got == [] and answers[0][1] is True
    cb, _, answers = _money_callback(f"money:{token}:1")
    run(money_router.cb_money_choice(cb, _State("A:one")))
    assert got == []  # already discarded: never applied twice


def test_every_money_input_registers_a_resolver():
    import app.handlers.groups_info  # noqa: F401
    import app.handlers.guest  # noqa: F401
    import app.handlers.payments  # noqa: F401
    import app.handlers.students  # noqa: F401

    for kind in (
        "pay_partial", "pay_partial_edit", "grp_add_fee", "grp_edit_price", "grp_full_fee",
        "course_price_edit", "course_price_new", "legacy_amount",
    ):
        assert mi.get_resolver(kind) is not None, kind


# ----------------------------------------------------------------------
# 3. Partial payment create + edit
# ----------------------------------------------------------------------


def test_set_partial_payment_overwrites_and_recalculates():
    from app.database import add_partial_payment, get_partial_payment, init_db, set_partial_payment

    async def scenario():
        await init_db()
        title = "DEKABR 2026 (Sikl #9)"
        first = await add_partial_payment("E1", "Kids 2", title, 300_000, 400_000)
        assert (first["paid_amount"], first["remaining_debt"]) == (300_000, 100_000)
        edited = await set_partial_payment("E1", "Kids 2", title, 350_000, 400_000)
        assert (edited["paid_amount"], edited["remaining_debt"]) == (350_000, 50_000)
        row = await get_partial_payment("E1", title)
        assert row["paid_amount"] == 350_000 and row["remaining_debt"] == 50_000
        lower = await set_partial_payment("E1", "Kids 2", title, 100_000, 400_000)
        assert lower["remaining_debt"] == 300_000

    run(scenario())


def _patch_edit_env(monkeypatch, P, existing, sqlite_fails=False):
    calls = {"record": [], "set": [], "audit": [], "full": []}
    cycles = [{"cycle_title": "DEKABR 2026 (Sikl #4)", "cycle_number": 4, "is_paid": False}]

    class FakeSheets:
        async def a_get_student_by_id(self, sid):
            return {"Talaba_ID": sid, "F.I.O.": "Ali", "Guruh": "Kids 2", "Talaba_Chat_ID": ""}

        async def a_get_group(self, name):
            return {"Guruh_Nomi": "Kids 2", "Oylik_Tolov_Summa": "400000"}

        async def a_record_partial_payment(self, *args):
            calls["record"].append(args[3:])
            return True

    async def fake_set(sid, grp, title, paid, due):
        if sqlite_fails:
            raise RuntimeError("db locked")
        calls["set"].append((paid, due))
        return {"paid_amount": paid, "due_amount": due, "remaining_debt": max(0, due - paid)}

    async def fake_audit(**kw):
        calls["audit"].append(kw)

    async def fake_full(bot, actor_id, actor_name, group, sid, title, revert=False):
        calls["full"].append(title)
        return {"ok": True, "reason": "", "amount": 400_000 - existing}

    monkeypatch.setattr(P, "get_sheets_manager", lambda: FakeSheets())
    monkeypatch.setattr(P, "_can_manage_group", AsyncMock(return_value=True))
    monkeypatch.setattr(P, "_fetch_full_cycle_history_sync", lambda g, s: cycles)
    monkeypatch.setattr(P, "get_partial_payment", AsyncMock(return_value={"paid_amount": existing}))
    monkeypatch.setattr(P, "set_partial_payment", fake_set)
    monkeypatch.setattr(P, "log_audit_event", fake_audit)
    monkeypatch.setattr(P, "execute_payment_confirmation", fake_full)
    return calls


def test_partial_payment_edit_recalculates_remaining(monkeypatch):
    import app.handlers.payments as P

    calls = _patch_edit_env(monkeypatch, P, existing=300_000)
    res = run(P.execute_partial_payment_edit(MagicMock(), 1, "Admin", "Kids 2", "S1",
                                             "DEKABR 2026 (Sikl #4)", 350_000))
    assert res["ok"] and not res["full"]
    assert (res["old_paid"], res["paid_amount"], res["remaining_debt"]) == (300_000, 350_000, 50_000)
    assert calls["record"] == [(350_000, 50_000)]  # Google Sheets To'lov cell
    assert calls["set"] == [(350_000, 400_000)]  # SQLite overwrite (not +350,000)
    assert "300000 -> 350000" in calls["audit"][0]["details"]
    assert not calls["full"]


def test_partial_payment_edit_closes_cycle_when_fully_paid(monkeypatch):
    import app.handlers.payments as P

    calls = _patch_edit_env(monkeypatch, P, existing=300_000)
    res = run(P.execute_partial_payment_edit(MagicMock(), 1, "Admin", "Kids 2", "S1",
                                             "DEKABR 2026 (Sikl #4)", 400_000))
    assert res["ok"] and res["full"] and res["remaining_debt"] == 0
    assert calls["full"] == ["DEKABR 2026 (Sikl #4)"] and not calls["record"]


def test_partial_payment_store_is_atomic(monkeypatch):
    import app.handlers.payments as P

    calls = _patch_edit_env(monkeypatch, P, existing=300_000, sqlite_fails=True)
    res = run(P.execute_partial_payment_edit(MagicMock(), 1, "Admin", "Kids 2", "S1",
                                             "DEKABR 2026 (Sikl #4)", 350_000))
    assert not res["ok"] and res["reason"] == "save_failed"
    # Sheets written, SQLite failed -> Sheets cell restored to the old values.
    assert calls["record"] == [(350_000, 50_000), (300_000, 100_000)]
    assert calls["audit"] == []


def test_partial_payment_create_accumulates(monkeypatch):
    import app.handlers.payments as P

    calls = _patch_edit_env(monkeypatch, P, existing=100_000)
    res = run(P.execute_partial_payment(MagicMock(), 1, "Admin", "Kids 2", "S1",
                                        "DEKABR 2026 (Sikl #4)", 150_000))
    assert res["ok"] and res["paid_amount"] == 250_000 and res["remaining_debt"] == 150_000
    assert calls["set"] == [(250_000, 400_000)]


def test_payment_card_shows_edit_button_only_with_partial():
    from app.keyboards import payment_confirm_kb
    from app.locales import t

    def datas(**kw):
        return [b.callback_data for row in payment_confirm_kb("S1", 0, False, "latn", **kw).inline_keyboard
                for b in row]

    assert "pay_pedit:S1:0" not in datas()
    with_partial = datas(has_partial=True)
    assert {"pay_confirm:S1:0", "pay_partial:S1:0", "pay_pedit:S1:0"} <= set(with_partial)
    assert t("btn_payment_full", "latn") == "✅ To'liq to'lov"
    assert t("btn_payment_partial", "latn") == "💳 Qisman to'lov"
    assert t("btn_payment_partial_edit", "latn") == "✏️ Qisman to'lovni o'zgartirish"
    lines = t("payment_partial_card_lines", "latn", due="400,000", paid="300,000", remaining="100,000")
    assert "To‘langan summa: <b>300,000 so'm</b>" in lines and "Qolgan qarz: <b>100,000 so'm</b>" in lines


def test_partial_amount_message_short_number_asks_then_applies(monkeypatch):
    import app.handlers.payments as P

    applied: list[tuple] = []

    async def fake_apply(target, state, user_id, actor_name, lang, amount, edit=False):
        applied.append((amount, edit))

    monkeypatch.setattr(P, "_apply_partial_amount", fake_apply)
    monkeypatch.setattr(P, "get_user_lang", AsyncMock(return_value="latn"))
    sent: list[tuple] = []

    async def answer(text, reply_markup=None, **_kw):
        sent.append((text, reply_markup))

    msg = SimpleNamespace(from_user=SimpleNamespace(id=77, full_name="Ustoz"), text="300", answer=answer)
    state = _State("PaymentStates:entering_partial_edit_amount")
    run(P.msg_payment_partial_edit_amount(msg, state))
    assert applied == [] and "Oxiriga 000" in sent[0][0]
    token = sent[0][1].inline_keyboard[0][0].callback_data.split(":")[1]
    pending = mi.pop_pending(token, 77)
    resolver = mi.get_resolver(pending.kind)
    run(resolver(target=msg, state=state, user=msg.from_user, lang="latn",
                 amount=mi.chosen_amount(pending, True), context=pending.context))
    assert applied == [(300_000, True)]
    msg.text = "350 ming"
    run(P.msg_payment_partial_amount(msg, state))
    assert applied[-1] == (350_000, False)


# ----------------------------------------------------------------------
# 4. AI: create / edit partial payments with the same 000 question
# ----------------------------------------------------------------------


def _ai_ctx(monkeypatch, drafts):
    from app import ai_assistant as ai

    async def fake_create(draft_id, user_id, action, payload, ttl_minutes=10):
        drafts.append((action, payload))

    monkeypatch.setattr(ai, "create_ai_draft", fake_create)
    return ai, ai.ToolContext(1, "admin", "latn", "Admin")


def test_ai_short_amount_creates_money_choice_card(monkeypatch):
    drafts: list[tuple] = []
    ai, ctx = _ai_ctx(monkeypatch, drafts)
    value, early = run(ai._ai_money(ctx, "prepare_payment_confirmation",
                                    {"student": "S1", "amount": "300"}, "amount", "300", "👤 Ali"))
    assert value is None and early["draft_created"]
    action, payload = drafts[0]
    assert action == "money_choice"
    assert payload["short"] == 300 and payload["tool"] == "prepare_payment_confirmation"
    assert "amount" not in payload["args"]
    card = ai.render_draft_card("money_choice", payload, "latn")
    assert "Oxiriga 000 qo'shilsinmi?" in card
    exact, none = run(ai._ai_money(ctx, "t", {}, "amount", "300 ming"))
    assert exact == 300_000 and none is None


def test_ai_money_choice_keyboard_matches_button_flow():
    from app.handlers import ai as ai_handlers

    kb = ai_handlers._money_choice_kb("d1", 300, "latn")
    texts = [b.text for row in kb.inline_keyboard for b in row]
    datas = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert texts[:2] == ["✅ Ha, 300,000 so'm", "🔹 Yo'q, 300 so'm"]
    assert datas == ["ai_mk_amt:d1:1", "ai_mk_amt:d1:0", "ai_mk_cancel:d1"]


def test_ai_partial_edit_tool_builds_overwrite_draft(monkeypatch):
    import app.database as database
    import app.handlers.payments as P

    drafts: list[tuple] = []
    ai, ctx = _ai_ctx(monkeypatch, drafts)
    student = {"Talaba_ID": "S1", "F.I.O.": "Ali Valiyev", "Guruh": "Kids 2", "Status": "O'qiyapti"}
    group = {"Guruh_Nomi": "Kids 2", "Oylik_Tolov_Summa": "400000"}

    async def students():
        return [student]

    async def groups():
        return [group]

    async def names():
        return {"kids 2"}

    monkeypatch.setattr(ctx, "students", students)
    monkeypatch.setattr(ctx, "groups", groups)
    monkeypatch.setattr(ctx, "group_names_lower", names)
    monkeypatch.setattr(P, "_fetch_full_cycle_history_sync", lambda g, s: [
        {"cycle_title": "DEKABR 2026 (Sikl #4)", "is_paid": False}])
    monkeypatch.setattr(database, "get_partial_payment",
                        AsyncMock(return_value={"paid_amount": 300_000, "due_amount": 400_000}))
    res = run(ai.tool_prepare_partial_payment_edit(ctx, "Ali", amount="350 ming"))
    assert res["draft_created"]
    action, payload = drafts[-1]
    assert action == "payment_partial_edit"
    assert (payload["old_paid"], payload["amount"], payload["remaining_after"]) == (300_000, 350_000, 50_000)
    card = ai.render_draft_card(action, payload, "latn")
    assert "350,000 so'm" in card and "50,000 so'm" in card

    res = run(ai.tool_prepare_partial_payment_edit(ctx, "Ali", amount="350"))
    assert drafts[-1][0] == "money_choice" and drafts[-1][1]["short"] == 350
    assert "prepare_partial_payment_edit" in ai.TOOLS
    assert ai._ACTION_ROLES["payment_partial_edit"] == {"admin", "teacher"}


def test_ai_execute_money_choice_reruns_tool_and_executes(monkeypatch):
    from app import ai_assistant as ai

    seen: dict = {}

    async def fake_role(_uid):
        return "admin"

    async def fake_dispatch(ctx, name, args):
        seen["tool"], seen["args"] = name, dict(args)
        ctx.drafts.append({"draft_id": "new1", "action": "payment_partial",
                           "payload": {"amount": args["amount"]}})
        return {"draft_created": True, "draft_id": "new1"}

    async def fake_claim(draft_id, user_id, status):
        return "ok", {"action": "payment_partial", "payload": {
            "student_id": "S1", "student_name": "Ali", "group": "Kids 2", "cycle_title": "C",
            "due_amount": 400_000, "amount": 300_000, "paid_after": 300_000, "remaining_after": 100_000}}

    async def fake_execute(bot, actor_id, actor_name, draft, lang):
        seen["executed"] = draft["payload"]["amount"]
        return "OK"

    monkeypatch.setattr(ai, "resolve_ai_role", fake_role)
    monkeypatch.setattr(ai, "dispatch_tool", fake_dispatch)
    monkeypatch.setattr(ai.database, "claim_ai_draft", fake_claim)
    monkeypatch.setattr(ai, "execute_draft", fake_execute)
    draft = {"payload": {"tool": "prepare_payment_confirmation", "args": {"student": "S1"},
                         "field": "amount", "short": 300}}
    out = run(ai.execute_money_choice(None, 1, "Admin", draft, "latn", True))
    assert seen["tool"] == "prepare_payment_confirmation" and seen["args"]["amount"] == 300_000
    assert seen["executed"] == 300_000 and out.endswith("OK")
