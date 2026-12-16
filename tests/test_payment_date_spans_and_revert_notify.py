"""
Exact lesson date spans on every payment / old debt, 📅 old-debt date
analysis + entry (buttons + AI), one-time 📢 new-cycle announcements
(roles + group chat) and the 2-button "notify the family?" revert prompt.
"""

import asyncio
import re
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import ai_assistant as ai
from app import database
from app.handlers import payments as P
from app.services import cycle_start_notice, debt_queue, legacy_dates, payment_history
from app.services.period_span import (
    cascade_spans,
    compute_lesson_period_span,
    parse_period_input,
    period_full,
    period_phrase,
    span_from_cycle,
    span_from_row,
    spanned_months_label,
)
from tests.test_fifo_debt_history_and_family_link import (
    FakeBot,
    FakeCB,
    FakeMsg,
    FakeSheets,
    FakeState,
)

ADMIN = 9_200_001
TEACHER = 9_200_002
GROUP = "Span Kids"
GROUP_CHAT = -100_920_000
SCHEDULE = {"Dars_Kunlari": "Du,Chor,Ju", "Oylik_Dars_Soni": "12"}
PHRASE_OCT = "15.10.2026 sanadan 11.11.2026 sanagacha bo'lib o'tgan darslar uchun"
STAMP_RE = re.compile(r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _db():
    run(database.init_db())


def _student(sid, name, base, **extra):
    row = {
        "Talaba_ID": sid, "F.I.O.": name, "Guruh": GROUP, "Qarzdor_Oylar": "",
        "Status": "O'qiyapti",
        "Talaba_Chat_ID": str(base + 1), "Otasi_Chat_ID": str(base + 2),
    }
    row.update(extra)
    return row


class SpanSheets(FakeSheets):
    """FakeSheets + a real lesson schedule, a teacher and the group chat."""

    def __init__(self, students, cycles=None, fee="425000", teacher_cid=None):
        super().__init__(students, cycles, fee=fee)
        self.teacher_cid = teacher_cid

    def _group(self):
        grp = {"Guruh_Nomi": GROUP, "Oylik_Tolov_Summa": self.fee, "Dars_Vaqti": "14:00",
               "Guruh_TG_Chat_ID": str(GROUP_CHAT)}
        grp.update(SCHEDULE)
        if self.teacher_cid:
            grp["Ustoz_Chat_ID"] = str(self.teacher_cid)
        return grp

    async def a_get_group(self, _name):
        return self._group()

    async def a_get_all_students(self):
        return list(self.students.values())

    async def a_get_all_groups(self):
        return [self._group()]

    def get_all_groups(self):
        return [self._group()]


def _cycle(num, paid=False, dates=("16.10", "19.10", "11.11")):
    return {
        "cycle_title": f"OKTABR 2026 (Sikl #{num})",
        "cycle_number": num,
        "cycle_year": 2026,
        "is_paid": paid,
        "lessons": [{"date": d, "mark": ""} for d in dates],
        "lesson_count": 12,
    }


@pytest.fixture
def penv(monkeypatch):
    """Payments + students handlers on SpanSheets; ADMIN and TEACHER may act."""
    import app.handlers.students as S

    state = SimpleNamespace(sheets=None, langs={})

    def install(students, cycles=(), teacher_cid=None):
        sheets = SpanSheets(students, list(cycles), teacher_cid=teacher_cid)
        state.sheets = sheets
        for mod in (P, S):
            monkeypatch.setattr(mod, "get_sheets_manager", lambda: sheets)
        monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sheets)
        monkeypatch.setattr(P, "_fetch_full_cycle_history_sync",
                            lambda g, s: [dict(c) for c in sheets.cycles])
        return sheets

    async def lang_of(uid):
        return state.langs.get(int(uid), "latn")

    monkeypatch.setattr(database, "get_user_lang", lang_of)
    monkeypatch.setattr(P, "get_user_lang", lang_of)
    monkeypatch.setattr(S, "get_user_lang", lang_of)
    monkeypatch.setattr(P, "_is_admin", AsyncMock(side_effect=lambda uid: int(uid) == ADMIN))
    monkeypatch.setattr(S, "_is_admin", AsyncMock(side_effect=lambda uid: int(uid) == ADMIN))
    monkeypatch.setattr(P, "_can_manage_group",
                        AsyncMock(side_effect=lambda uid, _g: int(uid) in {ADMIN, TEACHER}))
    monkeypatch.setattr(P, "log_audit_event", AsyncMock())
    monkeypatch.setattr(P, "has_dual_student_parent_role", AsyncMock(return_value=False))
    monkeypatch.setattr(P, "_build_parent_payment_context_lines", lambda **_k: "")
    monkeypatch.setattr(P, "_notify_admins_delivery_failure", AsyncMock())
    state.install = install
    state.S = S
    return state


def _link(sid, name, target, relation="father"):
    return run(database.add_family_link(sid, target, relation, student_name=name,
                                        group_name=GROUP, created_by=ADMIN))


def _buttons(markup):
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


# ----------------------------------------------------------------------
# 1. Span engine: single / cross month labels, cycles and old debts
# ----------------------------------------------------------------------


def test_span_from_group_schedule_and_month_labels():
    span = compute_lesson_period_span(SCHEDULE, "15.10.2026")
    assert span["start_date"] == "15.10.2026" and span["end_date"] == "11.11.2026"
    assert len(span["lesson_dates"]) == 12 and span["lesson_count"] == 12
    assert span["label_latn"] == "Oktabr – Noyabr 2026"
    assert span["label_cyrl"] == "Октябр – Ноябр 2026"
    single = compute_lesson_period_span({"Dars_Kunlari": "Du,Chor", "Oylik_Dars_Soni": "8"}, "02.11.2026")
    assert (single["end_date"], single["label_latn"], single["label_cyrl"]) == (
        "25.11.2026", "Noyabr 2026", "Ноябр 2026")
    assert spanned_months_label("20.12.2026", "15.01.2027") == "Dekabr 2026 – Yanvar 2027"
    assert period_phrase("15.10.2026", "11.11.2026") == PHRASE_OCT
    assert period_phrase("15.10.2026", "11.11.2026", "cyrl") == (
        "15.10.2026 санадан 11.11.2026 санагача бўлиб ўтган дарслар учун")
    explicit = compute_lesson_period_span(SCHEDULE, "15.10.2026", "12.11.2026")
    assert explicit["end_date"] == "12.11.2026"
    assert compute_lesson_period_span(SCHEDULE) == {}


def test_cascade_cycle_dates_and_typed_dates():
    spans = cascade_spans(SCHEDULE, "15.10.2026", 3)
    assert [(s["start_date"], s["end_date"]) for s in spans] == [
        ("15.10.2026", "11.11.2026"), ("13.11.2026", "09.12.2026"), ("11.12.2026", "06.01.2027")]
    assert spans[2]["label_latn"] == "Dekabr 2026 – Yanvar 2027"
    # Cycle sheet dates (DD.MM) with the Dec -> Jan rollover.
    assert span_from_cycle({"cycle_year": 2026, "lessons": [{"date": "28.12"}, {"date": "04.01"}]}) == {
        "start": date(2026, 12, 28), "end": date(2027, 1, 4)}
    assert span_from_row({"period_start_date": "15.10.2026", "period_end_date": "11.11.2026"}) == {
        "start": date(2026, 10, 15), "end": date(2026, 11, 11)}
    assert span_from_row({}) == {}
    today = date(2026, 12, 16)
    assert parse_period_input("1-eski qarzi 15-oktabrdan boshlangan", today) == (date(2026, 10, 15), None)
    assert parse_period_input("15 октябрдан", today) == (date(2026, 10, 15), None)
    assert parse_period_input("15.10.2026 - 12.11.2026", today) == (date(2026, 10, 15), date(2026, 11, 12))


def test_spans_are_persisted_on_old_debts_cycles_and_history():
    row = run(database.add_legacy_debt("SP-PERSIST", "Eski", 425_000, student_name="P", group_name=GROUP))
    saved = run(database.set_legacy_debt_period(row["id"], "15.10.2026", "11.11.2026", "Oktabr – Noyabr 2026"))
    assert (saved["period_start_date"], saved["period_end_date"], saved["spanned_months_label"]) == (
        "15.10.2026", "11.11.2026", "Oktabr – Noyabr 2026")
    run(database.upsert_cycle_period(GROUP, "DEKABR 2026 (Sikl #4)", "14.12.2026", "08.01.2027",
                                     "Dekabr 2026 – Yanvar 2027", 4, 12))
    rec = run(database.get_cycle_period(GROUP, "DEKABR 2026 (Sikl #4)"))
    assert rec["period_start_date"] == "14.12.2026" and int(rec["lesson_count"]) == 12
    # The sync writer used by the cycle sheet creation.
    database.record_cycle_period_sync(GROUP, "YANVAR 2027 (Sikl #1)", 1,
                                      [date(2027, 1, 11), date(2027, 2, 5)], 12)
    rec = run(database.get_cycle_period(GROUP, "YANVAR 2027 (Sikl #1)"))
    assert (rec["period_start_date"], rec["period_end_date"]) == ("11.01.2027", "05.02.2027")
    assert rec["spanned_months_label"] == "Yanvar – Fevral 2027"


# ----------------------------------------------------------------------
# 2. Old-debt dates: analysis + entry (buttons + AI) + closure notice
# ----------------------------------------------------------------------


def test_button_analysis_and_date_entry_with_cascade(penv):
    S = penv.S
    sid = "SP-BTN"
    run(database.add_legacy_debts_split(sid, "Eski qarz", 1_275_000, months=3, student_name="Muhammad 9201",
                                        group_name=GROUP, monthly_fee=425_000))
    penv.install([_student(sid, "Muhammad 9201", 9_201_000)])
    rows = run(database.get_legacy_debts(sid, include_paid=True))
    text, kb = S.render_legacy_list("Muhammad 9201", rows, "latn", sid)
    assert "📊 <b>Eski qarzlar tahlili</b>" in text
    assert "To‘lanmagan oylar: <b>3 ta</b> · Jami: <b>1,275,000 so'm</b>" in text
    assert text.count("Sana kiritilmagan") == 3
    assert ("📅 Sanalarni tahlil / kiritish", f"legacy:dates:{sid}") in _buttons(kb)

    cb = FakeCB(f"legacy:dates:{sid}", user_id=ADMIN)
    state = FakeState()
    run(S.cb_legacy_dates(cb, state))
    pick_text, pick_kb = cb.message.edits[-1]
    assert "Eski qarzlar tahlili" in pick_text and "#1, #2" in pick_text
    assert [d for _t, d in _buttons(pick_kb)][:3] == [f"legacy:dpick:{sid}:{i}" for i in (1, 2, 3)]

    cb = FakeCB(f"legacy:dpick:{sid}:1", user_id=ADMIN)
    run(S.cb_legacy_dates_pick(cb, state))
    assert state.state == "LegacyDebtStates:entering_period"
    assert "#1-eski oy" in cb.message.edits[-1][0] and "425,000" in cb.message.edits[-1][0]

    bad = FakeMsg(text="ertaga")
    bad.from_user = SimpleNamespace(id=ADMIN, full_name="Admin")
    run(S.msg_legacy_dates_period(bad, state))
    assert "Sana tushunarsiz" in bad.answers[-1][0] and state.state == "LegacyDebtStates:entering_period"

    msg = FakeMsg(text="15.10.2026")
    msg.from_user = SimpleNamespace(id=ADMIN, full_name="Admin")
    run(S.msg_legacy_dates_period(msg, state))
    preview, ckb = msg.answers[-1]
    assert "15.10.2026 — 11.11.2026" in preview and "Oktabr – Noyabr 2026" in preview
    assert "(#2–#3)" in preview and state.state == "LegacyDebtStates:confirming_period"
    assert [d for _t, d in _buttons(ckb)][:2] == ["legacy:dcasc:1", "legacy:dcasc:0"]

    cb = FakeCB("legacy:dcasc:1", user_id=ADMIN)
    run(S.cb_legacy_dates_cascade(cb, state))
    final = cb.message.edits[-1][0]
    assert "Sanalar saqlandi (3 ta oy)" in final
    rows = run(database.get_legacy_debts(sid, include_paid=True))
    assert [(r["period_start_date"], r["period_end_date"]) for r in rows] == [
        ("15.10.2026", "11.11.2026"), ("13.11.2026", "09.12.2026"), ("11.12.2026", "06.01.2027")]
    assert "#3 ❗️ <b>425,000 so'm</b> — 📅 11.12.2026 — 06.01.2027 · <b>Dekabr 2026 – Yanvar 2027</b>" in final
    assert "Sana kiritilmagan" not in final

    # "Faqat shu oy" + an explicit range touches only that month.
    state = FakeState({"legacy_sid": sid, "legacy_dates_idx": 2}, "LegacyDebtStates:entering_period")
    msg = FakeMsg(text="01.11.2026 - 30.11.2026")
    msg.from_user = SimpleNamespace(id=ADMIN, full_name="Admin")
    run(S.msg_legacy_dates_period(msg, state))
    run(S.cb_legacy_dates_cascade(FakeCB("legacy:dcasc:0", user_id=ADMIN), state))
    rows = run(database.get_legacy_debts(sid, include_paid=True))
    assert [(r["period_start_date"], r["period_end_date"]) for r in rows] == [
        ("15.10.2026", "11.11.2026"), ("01.11.2026", "30.11.2026"), ("11.12.2026", "06.01.2027")]


def test_ai_analyze_and_set_old_debt_dates(penv, monkeypatch):
    sid = "SP-AI"
    stu = _student(sid, "Bahodirov Muhammad", 9_202_000)
    run(database.add_legacy_debts_split(sid, "Eski qarz", 850_000, months=2, student_name=stu["F.I.O."],
                                        group_name=GROUP, monthly_fee=425_000))
    penv.install([stu])
    drafts = []

    async def fake_create(draft_id, user_id, action, payload, ttl_minutes=10):
        drafts.append((action, payload))

    monkeypatch.setattr(ai, "create_ai_draft", fake_create)
    monkeypatch.setattr(ai, "_match_student", AsyncMock(return_value=(stu, None)))
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    analysis = run(ai.tool_analyze_student_debts(ctx, student="Muhammad"))
    data = analysis["old_debt_analysis"]
    assert data["unpaid_months"] == 2 and data["unpaid_total"] == 850_000
    assert data["missing_dates"] == [1, 2] and data["months"][0]["dates"] == "Sana kiritilmagan"

    res = run(ai.tool_prepare_set_legacy_debt_dates(ctx, student="Bahodirov Muhammad", index=1,
                                                    start_date="15.10.2026", cascade=True))
    assert res["draft_created"]
    action, payload = drafts[-1]
    assert action == "legacy_dates" and payload["index"] == 1 and payload["cascade"] is True
    assert [i["range"] for i in payload["items"]] == ["15.10.2026 — 11.11.2026", "13.11.2026 — 09.12.2026"]
    card = ai.render_draft_card(action, payload, "latn")
    assert "Eski qarz sanalari" in card and "Oktabr – Noyabr 2026" in card
    assert "Октябр – Ноябр 2026" in ai.render_draft_card(action, payload, "cyrl")
    assert ai._ACTION_ROLES["legacy_dates"] == {"admin"}
    assert "analyze_student_debts" in ai.TOOLS and "prepare_set_legacy_debt_dates" in ai.TOOLS
    assert ai.TOOLS["prepare_set_legacy_debt_dates"][0] == ai.TOOLS["list_legacy_debts"][0]

    monkeypatch.setattr(ai, "resolve_ai_role", AsyncMock(return_value="admin"))
    monkeypatch.setattr(ai.ToolContext, "group_names_lower", AsyncMock(return_value={GROUP.lower()}))
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: penv.sheets)
    monkeypatch.setattr(ai, "log_audit_event", AsyncMock())
    out = run(ai._execute_draft_inner(None, ADMIN, "Admin", {"action": action, "payload": payload}, "latn"))
    assert "eski qarz sanalari saqlandi (2 ta oy)" in out
    after = run(ai.tool_analyze_student_debts(ctx, student="Muhammad"))["old_debt_analysis"]
    assert after["missing_dates"] == []
    assert after["months"][1]["months"] == "Noyabr – Dekabr 2026"
    # Spoken form: "1-eski qarzi 15-oktabrdan boshlangan" (no cascade).
    run(ai.tool_prepare_set_legacy_debt_dates(ctx, student="Muhammad", index=2, start_date="15-oktabrdan"))
    assert drafts[-1][1]["items"][0]["start"].startswith("15.10.")
    assert len(drafts[-1][1]["items"]) == 1


def test_old_debt_closure_notice_with_span_to_student_parent_and_relatives(penv):
    S = penv.S
    sid = "SP-CLOSE"
    stu = _student(sid, "Ali 9203", 9_203_000)
    rows = run(database.add_legacy_debts_split(sid, "Eski qarz", 850_000, months=2, student_name=stu["F.I.O."],
                                               group_name=GROUP, monthly_fee=425_000))
    penv.install([stu])
    run(legacy_dates.apply_legacy_dates(sid, 1, "15.10.2026", cascade=True))
    uncle = 9_203_050
    _link(sid, stu["F.I.O."], uncle, relation="uncle")
    bot = FakeBot()
    cb = FakeCB(f"legacy:paid:{rows[0]['id']}:1", user_id=ADMIN, bot=bot)
    run(S.cb_legacy_toggle_paid(cb))
    for cid in (9_203_001, 9_203_002):
        msgs = bot.to(cid)
        assert len(msgs) == 1, cid
        text = msgs[0]
        assert "✅ <b>Eski qarz yopildi</b>" in text
        assert "🗓 Oy(lar): <b>Oktabr – Noyabr 2026</b>" in text
        assert f"📅 <b>{PHRASE_OCT}</b>" in text
        assert "425,000 so'm" in text and STAMP_RE.search(text)
        assert "Qolgan eski qarz: <b>1 oy</b>, <b>425,000 so'm</b>" in text
    fam = bot.to(uncle)
    assert len(fam) == 1 and "eski qarz yopildi" in fam[0]
    assert PHRASE_OCT in fam[0] and "Qolgan eski qarz" in fam[0] and STAMP_RE.search(fam[0])
    hist = run(database.list_payment_history(sid))
    assert hist[-1]["period_start_date"] == "15.10.2026" and hist[-1]["period_end_date"] == "11.11.2026"


# ----------------------------------------------------------------------
# 3. Every confirmation carries the months + exact range
# ----------------------------------------------------------------------


def test_admin_and_teacher_button_confirmation_receipts_and_history(penv):
    sid = "SP-CONF"
    stu = _student(sid, "Lola 9204", 9_204_000)
    penv.install([stu], [_cycle(3)], teacher_cid=TEACHER)
    uncle = 9_204_050
    _link(sid, stu["F.I.O."], uncle)
    penv.langs[9_204_002] = "cyrl"
    bot = FakeBot()
    base = {"group_name": GROUP, "student_id": sid, "student_name": stu["F.I.O."],
            "monthly_fee": 425_000, "cycles": [_cycle(3)]}
    cb = FakeCB(f"pay_confirm:{sid}:0", user_id=ADMIN, bot=bot)
    run(P.cb_payment_confirm(cb, FakeState(base, "PaymentStates:confirming")))
    phrase = "16.10.2026 sanadan 11.11.2026 sanagacha bo'lib o'tgan darslar uchun"
    student_msg = bot.to(9_204_001)[-1]
    assert f"📅 Davr: <b>Oktabr – Noyabr 2026 ({phrase})</b>" in student_msg
    assert "📅 Давр: <b>Октябр – Ноябр 2026 (16.10.2026 санадан 11.11.2026 санагача" in bot.to(9_204_002)[-1]
    assert phrase in bot.to(TEACHER)[-1]
    fam = bot.to(uncle)[-1]
    assert "to‘lov tasdiqlandi" in fam and phrase in fam
    hist = run(database.list_payment_history(sid))
    assert (hist[-1]["period_start_date"], hist[-1]["period_end_date"]) == ("16.10.2026", "11.11.2026")
    text, _page, _pages = run(payment_history.render_history(sid, stu["F.I.O."], "latn"))
    assert re.search(
        r"✅ 425,000 so'm \| Oktabr – Noyabr 2026 \(" + re.escape(phrase) + r"\) \| Tasdiqlandi: "
        + STAMP_RE.pattern, text)

    # Ustoz confirms another month through the same flow.
    sid2 = "SP-CONF-T"
    stu2 = _student(sid2, "Gul 9205", 9_205_000)
    penv.install([stu2], [_cycle(3)], teacher_cid=TEACHER)
    bot = FakeBot()
    base2 = dict(base, student_id=sid2, student_name=stu2["F.I.O."], cycles=[_cycle(3)])
    cb = FakeCB(f"pay_confirm:{sid2}:0", user_id=TEACHER, bot=bot)
    run(P.cb_payment_confirm(cb, FakeState(base2, "PaymentStates:confirming")))
    assert phrase in bot.to(9_205_001)[-1] and phrase in bot.to(9_205_002)[-1]
    hist = run(database.list_payment_history(sid2))
    assert hist[-1]["confirmed_by_role"] == "Ustoz" and hist[-1]["period_start_date"] == "16.10.2026"


def test_ai_confirmation_uses_stored_cycle_period_and_returns_span(penv):
    sid = "SP-AICONF"
    stu = _student(sid, "Aziz 9206", 9_206_000)
    cycle = _cycle(5, dates=())
    cycle["cycle_title"] = "DEKABR 2026 (Sikl #5)"
    penv.install([stu], [cycle])
    run(database.upsert_cycle_period(GROUP, "DEKABR 2026 (Sikl #5)", "14.12.2026", "08.01.2027",
                                     "Dekabr 2026 – Yanvar 2027", 5, 12))
    bot = FakeBot()
    res = run(P.execute_payment_confirmation(bot, ADMIN, "Admin", GROUP, sid, "DEKABR 2026 (Sikl #5)"))
    assert res["ok"] and res["span"] == {"start": "14.12.2026", "end": "08.01.2027"}
    assert ("Dekabr 2026 – Yanvar 2027 (14.12.2026 sanadan 08.01.2027 sanagacha bo'lib o'tgan "
            "darslar uchun)") in bot.to(9_206_001)[-1]
    hist = run(database.list_payment_history(sid))
    assert hist[-1]["spanned_months_label"] == "Dekabr 2026 – Yanvar 2027"


def test_partial_and_fifo_receipts_carry_the_span(penv):
    sid = "SP-PART"
    stu = _student(sid, "Nodir 9207", 9_207_000)
    penv.install([stu], [_cycle(3)])
    bot = FakeBot()
    res = run(P.execute_partial_payment(bot, ADMIN, "Admin", GROUP, sid, "OKTABR 2026 (Sikl #3)", 100_000))
    assert res["ok"]
    assert "16.10.2026 sanadan 11.11.2026 sanagacha" in bot.to(9_207_001)[-1]
    hist = run(database.list_payment_history(sid))
    assert hist[-1]["period_start_date"] == "16.10.2026"
    # FIFO old-month receipt: months + range (or "Sana kiritilmagan").
    text_none = debt_queue.old_debt_period_lines({}, "latn")
    assert text_none.strip() == "📅 Sana kiritilmagan"
    lines = debt_queue.old_debt_period_lines({"start": date(2026, 10, 15), "end": date(2026, 11, 11)}, "cyrl")
    assert "Октябр – Ноябр 2026" in lines and "санадан" in lines
    assert period_full("15.10.2026", "11.11.2026") == f"Oktabr – Noyabr 2026 ({PHRASE_OCT})"


# ----------------------------------------------------------------------
# 4. New-cycle announcement: roles + group chat, exactly once
# ----------------------------------------------------------------------


def test_new_cycle_announcement_to_roles_and_group_chat_once(penv):
    sid1, sid2, sid3 = "SP-NC-1", "SP-NC-2", "SP-NC-3"
    students = [
        _student(sid1, "Alisher 9208", 9_208_000),
        _student(sid2, "Bobur 9208", 9_208_100),
        _student(sid3, "Ketgan 9208", 9_208_200, Status="Ketgan"),
    ]
    sheets = penv.install(students, teacher_cid=TEACHER)
    penv.langs[TEACHER] = "cyrl"
    penv.langs[9_208_102] = "cyrl"
    aunt = 9_208_050
    _link(sid1, "Alisher 9208", aunt, relation="aunt")
    group = run(sheets.a_get_group(GROUP))
    title = "DEKABR 2026 (Sikl #7)"
    bot = FakeBot()
    out = run(cycle_start_notice.announce_cycle_start(
        bot, group, GROUP, title, students, teacher_name="Aziza Rahimova",
        first_lesson_date=date(2026, 12, 14), lesson_count=12))
    assert out["announced"] and out["group_chat"]
    post = bot.to(GROUP_CHAT)
    assert len(post) == 1
    assert post[0] == (
        "📢 <b>Янги ўқув ойи бошланди!</b> | <b>Span Kids</b>\n"
        "🗓 Давр: <b>Декабр 2026 – Январ 2027 (Сикл #7)</b>\n"
        "📅 Дарслар оралиғи: <b>14.12.2026 санадан 08.01.2027 санагача (12 та дарс)</b>\n"
        "⏰ Дарс кунлари ва вақти: <b>Душанба, Чоршанба, Жума · 14:00</b>\n"
        "👨‍🏫 Гуруҳ устози: <b>Aziza Rahimova</b>\n"
        "— Мишкат НТМ Маъмурияти"
    )
    for cid in (9_208_001, 9_208_002, 9_208_101):
        msgs = bot.to(cid)
        assert len(msgs) == 1, cid
        assert "📢 <b>Yangi o'quv oyi boshlandi!</b>" in msgs[0]
        assert "14.12.2026 sanadan 08.01.2027 sanagacha (12 ta dars)" in msgs[0]
        assert "Dekabr 2026 – Yanvar 2027 (Sikl #7)" in msgs[0]
        assert msgs[0].endswith("Mishkat NTM Ma'muriyati")
    assert "14.12.2026 санадан 08.01.2027 санагача" in bot.to(9_208_102)[0]
    assert bot.to(9_208_201) == [] and bot.to(9_208_202) == []
    fam = bot.to(aunt)
    assert len(fam) == 1 and "yangi o‘quv oyi boshlandi" in fam[0] and "14.12.2026 sanadan" in fam[0]
    # Stored as the active cycle record.
    rec = run(database.get_cycle_period(GROUP, title))
    assert (rec["period_start_date"], rec["period_end_date"]) == ("14.12.2026", "08.01.2027")
    # Re-saving attendance: nothing is sent again.
    again = run(cycle_start_notice.announce_cycle_start(
        bot, group, GROUP, title, students, teacher_name="Aziza Rahimova",
        first_lesson_date=date(2026, 12, 14), lesson_count=12))
    assert not again["announced"] and len(bot.sent) == 6
    assert again["period_lines"]["latn"].startswith("📅 Darslar oralig'i:")


def test_new_cycle_latin_group_post_and_charged_students_get_one_message(penv):
    sid1, sid2 = "SP-NCL-1", "SP-NCL-2"
    students = [_student(sid1, "Dilshod 9209", 9_209_000), _student(sid2, "Erkin 9209", 9_209_100)]
    sheets = penv.install(students, teacher_cid=TEACHER + 1)
    group = run(sheets.a_get_group(GROUP))
    bot = FakeBot()
    out = run(cycle_start_notice.announce_cycle_start(
        bot, group, GROUP, "YANVAR 2027 (Sikl #1)", students, teacher_name="Aziza",
        first_lesson_date=date(2027, 1, 11), lesson_count=12, skip_student_ids={sid1}))
    assert out["announced"]
    post = bot.to(GROUP_CHAT)[0]
    assert post.startswith("📢 <b>Yangi o'quv oyi boshlandi!</b> | <b>Span Kids</b>\n🗓 Davr: <b>Yanvar – Fevral 2027 (Sikl #1)</b>")
    assert "📅 Darslar oralig'i: <b>11.01.2027 sanadan 05.02.2027 sanagacha (12 ta dars)</b>" in post
    assert "⏰ Dars kunlari va vaqti: <b>Dushanba, Chorshanba, Juma · 14:00</b>" in post
    assert post.endswith("👨‍🏫 Guruh ustozi: <b>Aziza</b>\n— Mishkat NTM Ma'muriyati")
    # sid1 is charged now: its fee notice carries the lines, no 2nd DM here.
    assert bot.to(9_209_001) == [] and len(bot.to(9_209_101)) == 1
    # Same cycle number next year is a NEW announcement.
    assert run(database.claim_cycle_start_announcement(GROUP, 1, "YANVAR 2028 (Sikl #1)"))
    assert not run(database.claim_cycle_start_announcement(GROUP, 1, "YANVAR 2027 (Sikl #1)"))


def test_fee_notice_gets_the_cycle_period_lines(monkeypatch):
    from app.handlers import attendance

    sent = []

    async def fake_send(bot, cid, text, dedupe=None):
        sent.append((cid, text))
        return True

    monkeypatch.setattr(attendance, "_safe_send", fake_send)
    monkeypatch.setattr(attendance, "get_user_lang", AsyncMock(return_value="latn"))
    item = {"student": {"Talaba_ID": "SP-FEE", "F.I.O.": "Fee 9210", "Talaba_Chat_ID": "9210001"},
            "amount": 425_000}
    lines = {"latn": "📅 Darslar oralig'i: <b>14.12.2026 sanadan 08.01.2027 sanagacha (12 ta dars)</b>",
             "cyrl": "📅 Дарслар оралиғи: <b>14.12.2026 санадан 08.01.2027 санагача (12 та дарс)</b>"}
    run(attendance._send_cycle_fee_notices(None, GROUP, "DEKABR 2026", date(2026, 12, 14), [item],
                                           period_lines=lines))
    text = sent[0][1]
    assert "🆕 <b>Yangi o‘quv oyi boshlandi</b>" in text
    assert text.index("🗓 O‘quv oyi") < text.index("📅 Darslar oralig'i") < text.index("💰 Oylik to‘lov")


# ----------------------------------------------------------------------
# 5. Revert: exactly 2 buttons; "Yo'q" = 0 messages, "Ha" = delivered
# ----------------------------------------------------------------------


def _revert_setup(penv, sid, name, base):
    stu = _student(sid, name, base)
    penv.install([stu], [_cycle(3, paid=True)], teacher_cid=TEACHER)
    _link(sid, name, base + 50)
    return stu, {"group_name": GROUP, "student_id": sid, "student_name": name,
                 "monthly_fee": 425_000, "cycles": [_cycle(3, paid=True)]}


def test_button_revert_no_sends_nothing_to_anyone(penv):
    sid = "SP-REV-NO"
    stu, base = _revert_setup(penv, sid, "Rano 9211", 9_211_000)
    bot = FakeBot()
    cb = FakeCB(f"pay_revert:{sid}:0", user_id=ADMIN, bot=bot)
    run(P.cb_payment_revert(cb, FakeState(base, "PaymentStates:confirming")))
    # Sheets / SQLite / history already updated.
    assert penv.sheets.cycles[0]["is_paid"] is False
    hist = run(database.list_payment_history(sid))
    assert int(hist[-1]["amount"]) == -425_000 and hist[-1]["period_start_date"] == "16.10.2026"
    # Only the actor got the prompt with EXACTLY 2 buttons.
    assert [cid for cid, _t in bot.sent] == [ADMIN]
    prompt = P.REVERT_NOTIFY_TEXTS["latn"]
    assert "16.10.2026 sanadan 11.11.2026 sanagacha" in bot.sent[0][1]
    token = run(_latest_token(ADMIN))
    kb = P.revert_notify_kb(token, "latn")
    assert _buttons(kb) == [(prompt["btn_yes"], f"rev_notify:yes:{token}"),
                            (prompt["btn_no"], f"rev_notify:no:{token}")]
    assert _buttons(kb)[0][0] == "✅ Ha, xabar yuborilsin" and _buttons(kb)[1][0] == "🔕 Yo'q, xabar yuborilmasin"

    no = FakeCB(f"rev_notify:no:{token}", user_id=ADMIN, bot=bot)
    run(P.cb_revert_notify(no))
    assert no.message.edits[-1][0] == "🔕 To'lov bekor qilindi. Foydalanuvchilarga xabar yuborilmadi."
    assert [cid for cid, _t in bot.sent] == [ADMIN]
    # A late "Ha" click on the same prompt changes nothing.
    late = FakeCB(f"rev_notify:yes:{token}", user_id=ADMIN, bot=bot)
    run(P.cb_revert_notify(late))
    assert late.alerts and [cid for cid, _t in bot.sent] == [ADMIN]


async def _latest_token(actor_id):
    import aiosqlite

    async with aiosqlite.connect(database.DB_PATH) as db:
        async with db.execute(
            "SELECT token FROM revert_notice_prompts WHERE actor_id = ? ORDER BY rowid DESC LIMIT 1;",
            (int(actor_id),),
        ) as cur:
            row = await cur.fetchone()
    return row[0]


def test_teacher_revert_yes_delivers_to_student_parent_relatives(penv):
    sid = "SP-REV-YES"
    stu, base = _revert_setup(penv, sid, "Sardor 9212", 9_212_000)
    bot = FakeBot()
    cb = FakeCB(f"pay_revert:{sid}:0", user_id=TEACHER, bot=bot)
    run(P.cb_payment_revert(cb, FakeState(base, "PaymentStates:confirming")))
    assert [cid for cid, _t in bot.sent] == [TEACHER]
    token = run(_latest_token(TEACHER))
    # Somebody else cannot answer the actor's prompt.
    stranger = FakeCB(f"rev_notify:yes:{token}", user_id=ADMIN, bot=bot)
    run(P.cb_revert_notify(stranger))
    assert stranger.alerts and [cid for cid, _t in bot.sent] == [TEACHER]
    yes = FakeCB(f"rev_notify:yes:{token}", user_id=TEACHER, bot=bot)
    run(P.cb_revert_notify(yes))
    assert "xabar yuborildi" in yes.message.edits[-1][0]
    phrase = "16.10.2026 sanadan 11.11.2026 sanagacha"
    for cid in (9_212_001, 9_212_002, 9_212_050):
        msgs = bot.to(cid)
        assert len(msgs) == 1 and phrase in msgs[0], cid
    assert "to‘lov bekor qilindi" in bot.to(9_212_050)[0] and "425,000 so'm" in bot.to(9_212_050)[0]


def test_ai_revert_prompts_actor_and_old_debt_revert_yes(penv, monkeypatch):
    sid = "SP-REV-AI"
    stu, _base = _revert_setup(penv, sid, "Umid 9213", 9_213_000)
    bot = FakeBot()
    res = run(P.execute_payment_confirmation(bot, ADMIN, "Admin", GROUP, sid, "OKTABR 2026 (Sikl #3)",
                                             revert=True))
    assert res["ok"] and res["revert_token"]
    assert [cid for cid, _t in bot.sent] == [ADMIN]
    run(P.cb_revert_notify(FakeCB(f"rev_notify:no:{res['revert_token']}", user_id=ADMIN, bot=bot)))
    assert [cid for cid, _t in bot.sent] == [ADMIN]

    # Old-debt "↩️ To‘lanmagan" (button) -> prompt; "Ha" -> notice with span.
    S = penv.S
    sid2 = "SP-REV-OLD"
    stu2 = _student(sid2, "Zafar 9214", 9_214_000)
    rows = run(database.add_legacy_debts_split(sid2, "Eski qarz", 425_000, months=1, student_name=stu2["F.I.O."],
                                               group_name=GROUP, monthly_fee=425_000))
    penv.install([stu2])
    _link(sid2, stu2["F.I.O."], 9_214_050)
    run(legacy_dates.apply_legacy_dates(sid2, 1, "15.10.2026"))
    bot = FakeBot()
    run(S.cb_legacy_toggle_paid(FakeCB(f"legacy:paid:{rows[0]['id']}:1", user_id=ADMIN, bot=bot)))
    receipts = len(bot.sent)
    run(S.cb_legacy_toggle_paid(FakeCB(f"legacy:paid:{rows[0]['id']}:0", user_id=ADMIN, bot=bot)))
    assert [cid for cid, _t in bot.sent[receipts:]] == [ADMIN]
    token = run(_latest_token(ADMIN))
    run(P.cb_revert_notify(FakeCB(f"rev_notify:yes:{token}", user_id=ADMIN, bot=bot)))
    for cid in (9_214_001, 9_214_002, 9_214_050):
        last = bot.to(cid)[-1]
        assert "bekor qilindi" in last and PHRASE_OCT in last, cid
    hist = run(database.list_payment_history(sid2))
    assert int(hist[-1]["amount"]) == -425_000 and hist[-1]["period_start_date"] == "15.10.2026"
