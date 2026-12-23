"""
📅 Oy boshidan / 🆕 Bugundan on group transfers: the prompt, the ✅ backfill in
Sheets + SQLite, and nobody else's attendance touched — end to end through the
handlers with an in-memory sheet.
"""

import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import database
from app.handlers import students as H
from app.keyboards import enroll_choice_kb
from app.services import group_start
from app.services import lesson_backfill as LB
from app.states import StudentManageStates
from tests.conftest import FakeWS, cycle_rows, make_manager
from tests.test_fifo_debt_history_and_family_link import FakeState

TITLE = "DEKABR 2026 (Sikl #2)"
HEADERS = ["18.12", "22.12", "25.12", "29.12"]
D22, D23 = date(2026, 12, 22), date(2026, 12, 23)
OTHERS = {"ST002": ["✅", "✅"], "ST003": ["❌", "✅"], "ST004": ["✅", "❌"]}


def run(coro):
    return asyncio.run(coro)


class SheetWS(FakeWS):
    def insert_row(self, values, index=1, **_kw):
        self.rows.insert(index - 1, list(values))


class Env:
    """Old group -> target group with an active cycle, wired into the handlers."""

    seq = 0

    def __init__(self, monkeypatch, today, others=None, headers=HEADERS, counter=2):
        Env.seq += 1
        self.group = f"Yangi {Env.seq}"
        marks = OTHERS if others is None else others
        self.ws = SheetWS(f"{self.group}_2026", cycle_rows(TITLE, headers, [(s, s, m) for s, m in marks.items()]))
        self.sm = make_manager([self.ws], {
            "Guruh_Nomi": self.group, "Oylik_Dars_Soni": "4", "Oylik_Narx": "400000",
            "Otilgan_Dars_Hisoblagich": str(counter), "Dars_Kunlari": "Se, Ju",
        })
        self.students = {
            sid: {"Talaba_ID": sid, "F.I.O.": sid, "Guruh": self.group, "Status": "O'qiyapti", "Qarzdor_Oylar": "0"}
            for sid in marks
        }
        self.students["ST024"] = {
            "Talaba_ID": "ST024", "F.I.O.": "Аҳмаджон", "Guruh": "Eski", "Status": "O'qiyapti", "Qarzdor_Oylar": "0",
        }
        sm = self.sm
        sm.get_student_by_id = lambda sid: dict(self.students[sid]) if sid in self.students else None
        sm.update_student = lambda sid, up: self.students[sid].update(up) or True
        sm.get_all_students = lambda group_name=None, active_only=False: [
            dict(s) for s in self.students.values() if group_name in (None, s["Guruh"])
        ]
        sm.remove_student_from_cycle_sheet = lambda *_a, **_k: True

        def add_student(full_name, group_name, **_kw):
            self.students["ST099"] = {"Talaba_ID": "ST099", "F.I.O.": full_name, "Guruh": group_name,
                                      "Status": "O'qiyapti", "Qarzdor_Oylar": ""}
            return dict(self.students["ST099"])

        sm.add_student = add_student
        sm.a_sync_student_across_all_sheets = AsyncMock()
        monkeypatch.setattr("app.sheets.today_tashkent", lambda: today)
        monkeypatch.setattr(H, "get_sheets_manager", lambda: sm)
        monkeypatch.setattr(H, "_is_admin", AsyncMock(return_value=True))
        monkeypatch.setattr(H, "get_user_lang", AsyncMock(return_value="latn"))
        monkeypatch.setattr(H, "schedule_group_initial_notice", lambda *_a: None)
        monkeypatch.setattr(H, "_format_student_card", lambda *_a, **_k: "CARD")
        monkeypatch.setattr(H, "_student_actions_kb_async", AsyncMock(return_value=None))
        self.shown = []

        async def edit_text(text, reply_markup=None, **_kw):
            self.shown.append((text, reply_markup))

        self.message = SimpleNamespace(edit_text=edit_text)
        self.state = FakeState({"student_id": "ST024", "target_group": self.group})

    def tap(self, handler, data):
        run(handler(SimpleNamespace(
            data=data, from_user=SimpleNamespace(id=1, full_name="Admin"), message=self.message,
            bot=SimpleNamespace(send_message=AsyncMock()), answer=AsyncMock(),
        ), self.state))

    def marks(self, sid):
        row = next(r for r in self.ws.rows if r and r[0] == sid)
        return (row + [""] * 8)[2:2 + len(self.ws.rows[1]) - 3]

    def in_sheet(self, sid):
        return any(r and r[0] == sid for r in self.ws.rows)

    def sqlite(self, sid="ST024"):
        return run(database.get_enrollment_marks(self.group, sid))

    def others_unchanged(self):
        return all(self.marks(s)[:2] == m and self.marks(s)[2:] == ["", ""] for s, m in OTHERS.items())


@pytest.fixture(autouse=True)
def _db():
    run(database.init_db())


def test_transfer_asks_before_anything_is_saved(monkeypatch):
    env = Env(monkeypatch, D23)
    env.tap(H.stu_transfer_keep_confirmed, "transfer_keep:no")
    text, kb = env.shown[-1]
    assert [(b.text, b.callback_data) for r in kb.inline_keyboard for b in r] == [
        ("📅 Oy boshidan beri o'qiyapti", "transfer_start:cycle"),
        ("🆕 Bugundan (yangi qo'shilgan)", "transfer_start:today"),
        ("❌ Bekor qilish", "transfer_start:cancel"),
    ]
    assert TITLE in text and "2 ta" in text
    assert env.state.state == StudentManageStates.choosing_start.state
    assert env.students["ST024"]["Guruh"] == "Eski" and not env.in_sheet("ST024")
    env.tap(H.cb_transfer_start_selected, "transfer_start:cancel")
    assert env.state.state is None
    assert env.students["ST024"]["Guruh"] == "Eski" and not env.in_sheet("ST024")


@pytest.mark.parametrize("today,choice,expected", [
    (D23, "cycle", ["✅", "✅", "", ""]),
    (D22, "cycle", ["✅", "✅", "", ""]),
    (D23, "today", ["", "", "", ""]),
    (D22, "today", ["", "✅", "", ""]),
])
def test_choice_marks_sheets_and_sqlite(monkeypatch, today, choice, expected):
    env = Env(monkeypatch, today)
    env.tap(H.stu_transfer_keep_confirmed, "transfer_keep:no")
    env.tap(H.cb_transfer_start_selected, f"transfer_start:{choice}")
    assert env.students["ST024"]["Guruh"] == env.group
    assert env.marks("ST024") == expected
    isos = ["2026-12-18", "2026-12-22", "2026-12-25", "2026-12-29"]
    assert env.sqlite() == [iso for iso, m in zip(isos, expected) if m]
    assert env.others_unchanged()
    assert env.sm._fake_state["group"]["Otilgan_Dars_Hisoblagich"] == "2"
    rec = run(database.get_group_enrollments(env.group))["ST024"]
    assert rec["from_cycle_start"] is (choice == "cycle") and rec["joined_from"] == today
    # A move never changes what the student owes.
    assert env.students["ST024"]["Qarzdor_Oylar"] == "0"
    assert run(database.get_cycle_override("ST024", env.group, TITLE)) is None
    # The nightly pass agrees with the choice and changes nothing.
    run(LB.reconcile_group_lessons(None, env.sm, env.group, include_today=True, today=today))
    assert env.marks("ST024") == expected and env.others_unchanged()


def test_no_question_when_no_lesson_was_held(monkeypatch):
    env = Env(monkeypatch, date(2026, 12, 17), others={"ST002": []}, counter=0)
    env.tap(H.stu_transfer_keep_confirmed, "transfer_keep:no")
    assert env.students["ST024"]["Guruh"] == env.group and env.marks("ST024") == [""] * 4
    assert env.sqlite() == []


def test_todays_first_lesson_already_asks(monkeypatch):
    env = Env(monkeypatch, D22, others={"ST002": []}, headers=["22.12", "25.12"], counter=0)
    env.tap(H.stu_transfer_keep_confirmed, "transfer_keep:no")
    assert env.state.state == StudentManageStates.choosing_start.state


def test_second_group_is_billed_like_a_new_student(monkeypatch):
    env = Env(monkeypatch, D22)
    env.tap(H.stu_transfer_keep_confirmed, "transfer_keep:yes")
    env.tap(H.cb_transfer_start_selected, "transfer_start:today")
    assert env.students["ST024"]["Guruh"] == "Eski"
    assert env.marks("ST099") == ["", "✅", "", ""]
    # 22.12 (attended) + 25.12 + 29.12, although the teacher already counted 22.12.
    override = run(database.get_cycle_override("ST099", env.group, TITLE))
    assert override["remaining_lessons"] == 3


def test_restore_from_reserve_uses_the_same_choice(monkeypatch):
    env = Env(monkeypatch, D23)
    monkeypatch.setattr(H, "_notify_restore_from_reserve", AsyncMock())
    monkeypatch.setattr(H, "log_audit_event", AsyncMock())
    env.sm.sync_student_across_all_sheets = lambda **_kw: None
    env.state = FakeState({"restore_student_id": "ST024"})
    env.tap(H.cb_reserve_restore_group_selected, f"res_grp:{env.group}")
    assert env.state.state == StudentManageStates.choosing_start.state and not env.in_sheet("ST024")
    env.tap(H.cb_transfer_start_selected, "transfer_start:cycle")
    assert env.marks("ST024") == ["✅", "✅", "", ""] and env.others_unchanged()


def test_lone_enrollment_mark_does_not_hide_an_unmarked_lesson(monkeypatch):
    """Joining before today's attendance must not mark the lesson for the group."""
    env = Env(monkeypatch, D22, others={"ST002": ["✅"], "ST003": ["❌"]}, counter=1)
    env.tap(H.stu_transfer_keep_confirmed, "transfer_keep:no")
    env.tap(H.cb_transfer_start_selected, "transfer_start:today")
    assert env.marks("ST024") == ["", "✅", "", ""] and env.marks("ST002")[1] == ""

    def held():
        ws, cycle, _d = env.sm._locate_active_cycle_with_dates(env.group)
        from app.sheets import column_has_attendance, provisional_enrollment_marks

        return column_has_attendance(cycle, 3, provisional_enrollment_marks(env.group))

    assert held() is False
    run(LB.reconcile_group_lessons(None, env.sm, env.group, include_today=True, today=D22))
    assert env.marks("ST002")[:2] == ["✅", "✅"] and env.marks("ST003")[:2] == ["❌", "✅"]
    assert env.marks("ST024") == ["", "✅", "", ""]
    assert held() is True
    assert env.sm._fake_state["group"]["Otilgan_Dars_Hisoblagich"] == "2"


def test_group_of_only_new_students_still_counts_the_lesson(monkeypatch):
    env = Env(monkeypatch, D22, others={}, counter=0)
    env.tap(H.stu_transfer_keep_confirmed, "transfer_keep:no")
    env.tap(H.cb_transfer_start_selected, "transfer_start:cycle")
    first = run(LB.reconcile_group_lessons(None, env.sm, env.group, include_today=True, today=D22))
    assert len(first["filled"]) == 2
    assert env.sm._fake_state["group"]["Otilgan_Dars_Hisoblagich"] == "2"
    again = run(LB.reconcile_group_lessons(None, env.sm, env.group, include_today=True, today=D22))
    assert again["filled"] == []


def test_teacher_attendance_after_enrollment_counts_the_lesson(monkeypatch):
    env = Env(monkeypatch, D22, others={"ST002": ["✅"]}, counter=1)
    env.tap(H.stu_transfer_keep_confirmed, "transfer_keep:no")
    env.tap(H.cb_transfer_start_selected, "transfer_start:today")
    env.sm._verify_and_format_range = lambda *_a, **_k: None
    before = env.sm._fake_state["counter"]
    for _ in range(2):  # the second save is an edit: counted once
        env.sm.save_attendance_for_date(env.group, "22.12", {"ST002": "✅", "ST024": "✅"})
    assert env.sm._fake_state["counter"] == before + 1


def test_add_student_and_transfer_share_labels_and_text():
    info = {"cycle_title": TITLE, "past_dates_count": 1, "held_dates_count": 2}
    add = [b.text for r in enroll_choice_kb("a", "b", "latn").inline_keyboard for b in r]
    move = [b.text for r in group_start.transfer_start_kb("latn").inline_keyboard for b in r]
    assert move[:2] == add
    assert group_start.needs_start_choice(info) and not group_start.needs_start_choice({})


def test_ai_transfer_asks_the_same_question(monkeypatch):
    from app import ai_assistant as ai

    env = Env(monkeypatch, D23)
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: env.sm)
    monkeypatch.setattr(ai, "_match_student", AsyncMock(return_value=(env.students["ST024"], None)))
    monkeypatch.setattr(ai, "_match_group", AsyncMock(return_value=({"Guruh_Nomi": env.group}, None)))
    ctx = ai.ToolContext(1, "admin", "latn", "Admin")
    assert run(ai.tool_prepare_student_transfer(ctx, "a", "b"))["error"] == "enroll_mode_required"
    made = AsyncMock(return_value={"draft_created": True})
    monkeypatch.setattr(ai, "_make_draft", made)
    run(ai.tool_prepare_student_transfer(ctx, "a", "b", enroll_mode="full"))
    assert made.await_args.args[2]["enroll_mode"] == "full"


def test_parent_join_asks_first(monkeypatch):
    from app.handlers import parent_join as P

    env = Env(monkeypatch, D23)
    req = {"id": 5, "group_name": env.group, "status": "pending", "children": ["Bola"],
           "parent_telegram_id": 77, "parent_name": "Ota", "lang": "latn"}
    monkeypatch.setattr(P, "get_sheets_manager", lambda: env.sm)
    monkeypatch.setattr(P, "get_user_lang", AsyncMock(return_value="latn"))
    monkeypatch.setattr(P, "get_parent_join_request", AsyncMock(return_value=req))
    monkeypatch.setattr(P, "_can_process", AsyncMock(return_value=True))
    claim = AsyncMock(return_value=req)
    monkeypatch.setattr(P, "claim_parent_join_request", claim)
    approve = AsyncMock(return_value=[{"Talaba_ID": "X", "F.I.O.": "Bola"}])
    monkeypatch.setattr(P, "approve_parent_join", approve)
    cb = SimpleNamespace(data="pjoin_ok:5", from_user=SimpleNamespace(id=1, full_name="A"),
                         message=env.message, answer=AsyncMock(), bot=SimpleNamespace(send_message=AsyncMock()))
    run(P.cb_pjoin_decision(cb))
    claim.assert_not_awaited()
    data = [b.callback_data for r in env.shown[-1][1].inline_keyboard for b in r]
    assert data == ["pjoin_ok:5:full", "pjoin_ok:5:new", "pjoin_no:5"]
    cb.data = "pjoin_ok:5:new"
    run(P.cb_pjoin_decision(cb))
    assert approve.await_args.args[3] == "new"
