"""
v8: AI parity for all 4 roles, 3-stage teacher attendance escalation (no admin
alerts), automatic Jan 1 year rollover + startup check, anti-double-click.
"""

import asyncio
from datetime import date, datetime
from types import SimpleNamespace

from aiogram.types import CallbackQuery, Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, User

from app.config import TZ
from tests.conftest import FakeSS, FakeWS, cycle_rows, make_manager


def run(coro):
    return asyncio.run(coro)


def _init_db():
    from app.database import init_db

    run(init_db())


# ----------------------------------------------------------------------
# 1. AI parity
# ----------------------------------------------------------------------


def test_sheets_only_teacher_is_recognized(monkeypatch):
    from app import ai_assistant as ai

    async def fake_user(_uid):
        return None

    async def no_db_teacher(_uid):
        return None

    async def not_admin(_uid):
        return False

    sheets = SimpleNamespace(is_teacher=lambda cid: int(cid) == 5005)
    monkeypatch.setattr(ai, "get_user", fake_user, raising=False)
    monkeypatch.setattr(ai, "get_teacher_by_telegram_id", no_db_teacher, raising=False)
    monkeypatch.setattr(ai, "is_dynamic_admin", not_admin, raising=False)
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: sheets)
    assert run(ai.resolve_ai_role(5005)) == "teacher"
    assert run(ai.resolve_ai_role(6006)) is None


def test_role_tool_matrix():
    from app import ai_assistant as ai

    def tools_for(role):
        return {name for name, spec in ai.TOOLS.items() if role in spec[0]}

    teacher = tools_for("teacher")
    assert "prepare_attendance" in teacher and "prepare_payment_confirmation" in teacher
    assert "publish_group_announcement" not in teacher
    assert ai._ACTION_ROLES["announcement"] == {"admin"}
    assert ai._ACTION_ROLES["attendance"] >= {"teacher"}
    assert tools_for("parent") == {
        "open_menu_section",
        "switch_language",
        "prepare_edit_own_profile",
        "get_courses_info",
        "prepare_role_toggle",
        "decide_pending_drafts",
        # 📜 To'lov tarixi: own / children / linked relatives only (Python-gated).
        "get_student_payment_history",
    }
    assert ai.AI_ROLES == {"admin", "teacher", "student", "parent"}


def test_open_menu_section_is_role_scoped(monkeypatch):
    from app import ai_assistant as ai

    async def single_role(_uid):
        return False

    monkeypatch.setattr(ai.database, "has_dual_student_parent_role", single_role)
    ctx = ai.ToolContext(7, "parent", "latn", "Ota")
    assert run(ai.tool_open_menu_section(ctx, "payments")) == {
        "opened": "payments",
        "note": "The bot shows this section to the user right now.",
    }
    assert run(ai.tool_open_menu_section(ctx, "my_group"))["error"] == "section_not_available_for_role"
    assert run(ai.tool_open_menu_section(ctx, "switch_role"))["error"] == "user_has_only_one_role"
    assert ctx.menu_sections == ["payments"]
    student = ai.ToolContext(8, "student", "latn", "Ali")
    run(ai.tool_open_menu_section(student, "my_group"))
    run(ai.tool_open_menu_section(student, "my_group"))
    assert student.menu_sections == ["my_group"]


def test_ai_menu_sections_run_the_button_handlers(monkeypatch):
    import app.handlers.groups_info as groups_info
    import app.handlers.payments as payments
    import app.handlers.schedule as schedule
    from app.handlers import ai as ai_handlers

    calls: list[str] = []

    async def fake_group(message):
        calls.append("group")

    async def fake_parent_schedule(message):
        calls.append("parent_schedule")

    async def fake_schedule(message):
        calls.append("schedule")

    async def fake_payments(message):
        calls.append("payments")

    monkeypatch.setattr(groups_info, "handle_student_my_group", fake_group)
    monkeypatch.setattr(schedule, "parent_schedule_view", fake_parent_schedule)
    monkeypatch.setattr(schedule, "entry_schedule_view", fake_schedule)
    monkeypatch.setattr(payments, "cmd_student_parent_payments", fake_payments)
    msg = object()
    run(ai_handlers.open_menu_section(msg, None, "student", "my_group"))
    run(ai_handlers.open_menu_section(msg, None, "parent", "schedule"))
    run(ai_handlers.open_menu_section(msg, None, "student", "schedule"))
    run(ai_handlers.open_menu_section(msg, None, "parent", "payments"))
    assert calls == ["group", "parent_schedule", "schedule", "payments"]


def test_teacher_prompt_mentions_attendance_and_no_announcements():
    from app import ai_assistant as ai

    prompt = ai._system_prompt(ai.ToolContext(1, "teacher", "latn", "Ustoz"))
    assert "prepare_attendance" in prompt and "announcements are NOT available" in prompt
    student_prompt = ai._system_prompt(ai.ToolContext(2, "student", "latn", "Ali"))
    assert "STUDENT" in student_prompt and "open_menu_section" in student_prompt


# ----------------------------------------------------------------------
# 2. 3-stage teacher attendance escalation
# ----------------------------------------------------------------------


def test_escalation_stage_timing():
    from app import scheduler

    end = datetime(2026, 12, 9, 15, 30, tzinfo=TZ)
    at = lambda h, m: datetime(2026, 12, 9, h, m, tzinfo=TZ)  # noqa: E731
    # v10 thresholds: +90 / +120 / +150 minutes after the lesson end.
    assert scheduler.due_escalation_stage(at(16, 59), end) == 0
    assert scheduler.due_escalation_stage(at(17, 0), end) == 1
    assert scheduler.due_escalation_stage(at(17, 29), end) == 1
    assert scheduler.due_escalation_stage(at(17, 30), end) == 2
    assert scheduler.due_escalation_stage(at(17, 59), end) == 2
    assert scheduler.due_escalation_stage(at(18, 0), end) == 3
    # Far too late (bot was offline / feature just deployed): skipped.
    assert scheduler.due_escalation_stage(datetime(2026, 12, 10, 9, 0, tzinfo=TZ), end) == 0


def test_escalation_lessons_skip_agreed_time_and_handle_double_lessons():
    from app import scheduler

    wed = date(2026, 12, 9)
    assert scheduler.escalation_lessons_for_day(
        {"Dars_Kunlari": "Chor", "Dars_Vaqti": "Kelishilgan vaqtda"}, wed
    ) == []
    assert scheduler.escalation_lessons_for_day(
        {"Dars_Kunlari": "Du", "Dars_Vaqti": "14:00"}, wed
    ) == []
    double = scheduler.escalation_lessons_for_day(
        {"Dars_Kunlari": "Chor", "Dars_Vaqti": "10:00 / 11:30"}, wed
    )
    assert [(k, label) for k, label, _end in double] == [(1, "10:00"), (2, "11:30")]
    assert double[0][2] == datetime(2026, 12, 9, 11, 30, tzinfo=TZ)  # 10:00 + 90 min


class _EscalationSheets:
    def __init__(self, group, marked=False):
        self.group = group
        self.marked = marked

    def get_all_groups(self):
        return [self.group]

    def get_group_lesson_dates_categorized(self, name, today_str, lang):
        entry = {"session": None, "is_marked": self.marked, "is_cancelled": False,
                 "full_date": "2026-12-09"}
        return {"today_lessons": [entry], "past_lessons": []}

    def get_teacher_by_id(self, _tid):
        return None

    def get_teacher_by_chat_id(self, _cid):
        return None

    def get_all_students(self, group_name=None, active_only=False):
        return [{"Talaba_ID": "S1"}, {"Talaba_ID": "S2"}]


def _setup_escalation(monkeypatch, group, now, marked=False):
    import app.handlers.attendance as attendance
    from app import scheduler

    sent: list[tuple[int, str, object]] = []
    submitted: list[dict] = []

    async def fake_send(bot, chat_id, text, reply_markup=None, dedupe=None):
        sent.append((int(chat_id), text, reply_markup))
        return True

    async def fake_submit(bot, user_id, actor_name, lang, group_name, lesson_date, marks, **kw):
        submitted.append({"user_id": user_id, "group": group_name, "date": lesson_date,
                          "marks": marks, **kw})
        return {"ok": True}

    monkeypatch.setattr(scheduler, "_safe_send_message", fake_send)
    monkeypatch.setattr(scheduler, "now_tashkent", lambda: now)
    monkeypatch.setattr(scheduler, "get_sheets_manager", lambda: _EscalationSheets(group, marked))
    monkeypatch.setattr(attendance, "submit_attendance", fake_submit)
    return sent, submitted


def test_escalation_stage1_and_2_notify_only_the_teacher(monkeypatch):
    from app import scheduler

    _init_db()
    group = {"Guruh_Nomi": "Esc A", "Dars_Kunlari": "Chor", "Dars_Vaqti": "14:00",
             "Ustoz_Chat_ID": "900"}
    sent, submitted = _setup_escalation(monkeypatch, group, datetime(2026, 12, 9, 17, 5, tzinfo=TZ))
    run(scheduler.process_attendance_escalations(None))
    assert len(sent) == 1 and sent[0][0] == 900
    assert "yo‘qlama hali kiritilmagan" in sent[0][1]
    button = sent[0][2].inline_keyboard[0][0]
    assert button.text == "📋 Yo‘qlamani o‘tkazish"
    assert button.callback_data == "att_now:0:2026-12-09:Esc A"
    run(scheduler.process_attendance_escalations(None))
    assert len(sent) == 1  # stage 1 only once

    sent2, _ = _setup_escalation(monkeypatch, group, datetime(2026, 12, 9, 17, 32, tzinfo=TZ))
    run(scheduler.process_attendance_escalations(None))
    assert len(sent2) == 1 and sent2[0][0] == 900
    assert "30 daqiqa ichida" in sent2[0][1] and "«Keldi»" in sent2[0][1]
    assert submitted == []
    assert all(chat != 1 for chat, _t, _m in sent + sent2)  # ADMIN_IDS=1 never notified


def test_escalation_stage3_auto_marks_everyone_and_notifies_admin(monkeypatch):
    from app import scheduler

    _init_db()
    group = {"Guruh_Nomi": "Esc B", "Dars_Kunlari": "Chor", "Dars_Vaqti": "14:00",
             "Ustoz_Chat_ID": "901"}
    sent, submitted = _setup_escalation(monkeypatch, group, datetime(2026, 12, 9, 18, 35, tzinfo=TZ))
    run(scheduler.process_attendance_escalations(None))
    assert len(submitted) == 1
    call = submitted[0]
    assert call["marks"] == {"S1": "✅", "S2": "✅"}
    assert call["notify_admins"] is False and call["user_id"] == 901
    assert call["date"] == date(2026, 12, 9)
    assert call["auto_marked"] is True
    assert [chat for chat, _t, _m in sent] == [901, 1]  # teacher, then ADMIN_IDS=1
    assert "avtomatik belgilandi" in sent[0][1]
    assert "Avtomatik yo‘qlama bajarildi" in sent[1][1]
    run(scheduler.process_attendance_escalations(None))
    assert len(submitted) == 1  # idempotent


def test_escalation_skips_marked_lessons(monkeypatch):
    from app import scheduler

    _init_db()
    group = {"Guruh_Nomi": "Esc C", "Dars_Kunlari": "Chor", "Dars_Vaqti": "14:00",
             "Ustoz_Chat_ID": "902"}
    sent, submitted = _setup_escalation(
        monkeypatch, group, datetime(2026, 12, 9, 18, 35, tzinfo=TZ), marked=True
    )
    run(scheduler.process_attendance_escalations(None))
    assert sent == [] and submitted == []


def test_no_admin_missing_attendance_alert_left():
    import inspect

    from app import locales, scheduler

    assert not hasattr(scheduler, "process_missing_attendance_alerts")
    assert "attendance_missing_admin_alert" not in inspect.getsource(locales)
    job_ids = {j.id for j in scheduler.setup_scheduler(SimpleNamespace()).get_jobs()}
    assert "process_attendance_escalations" in job_ids
    assert "process_missing_attendance_alerts" not in job_ids


def test_submit_attendance_has_admin_switch():
    import inspect

    from app.handlers.attendance import submit_attendance

    sig = inspect.signature(submit_attendance)
    assert sig.parameters["notify_admins"].default is True
    assert "notify_admins" in inspect.getsource(submit_attendance)


# ----------------------------------------------------------------------
# 3. Year rollover: startup check + annual tabs keep formulas/formatting
# ----------------------------------------------------------------------


def _year_manager(kids_group, tabs):
    sm = make_manager(tabs, kids_group)
    sm._created_titles = set()
    sm._tab_list_cache = None
    sm.get_all_groups = lambda: [dict(kids_group), {"Guruh_Nomi": "Zahira guruhi"}]
    return sm


def test_year_rollover_needed_detection(kids_group):
    block = cycle_rows("DEKABR 2026 (Sikl #1)", ["02.12", "05.12"], [("S1", "Ali", ["✅", "✅"])])
    old = FakeWS("Кидс 2_2026", block)
    old.id = 21
    sm = _year_manager(kids_group, [old])
    assert sm.year_rollover_needed(2027) is True  # old tab visible, no 2027 tab
    old.isSheetHidden = True
    assert sm.year_rollover_needed(2027) is True  # still no 2027 tab
    raw = FakeWS("Кидс 2_2027", [["🔄 2026 → 2027 o'tkazma"]])
    raw.id = 22
    sm._fake_ss.sheets[raw.title] = raw
    assert sm.year_rollover_needed(2027) is True  # raw 2027 tab -> repair
    new = FakeWS("Кидс 2_2027", block)
    new.id = 22
    sm._fake_ss.sheets[new.title] = new
    assert sm.year_rollover_needed(2027) is False


def test_startup_rollover_check_runs_only_when_needed(monkeypatch):
    from app import scheduler

    calls: list[int] = []

    async def fake_run(bot, new_year, notify=True):
        calls.append(new_year)
        return {}

    monkeypatch.setattr(scheduler, "run_year_rollover", fake_run)
    monkeypatch.setattr(scheduler, "now_tashkent", lambda: datetime(2027, 1, 1, 9, 0, tzinfo=TZ))
    monkeypatch.setattr(scheduler, "get_sheets_manager",
                        lambda: SimpleNamespace(year_rollover_needed=lambda y: True))
    assert run(scheduler.startup_year_rollover_check(None)) is True
    monkeypatch.setattr(scheduler, "get_sheets_manager",
                        lambda: SimpleNamespace(year_rollover_needed=lambda y: False))
    assert run(scheduler.startup_year_rollover_check(None)) is False
    assert calls == [2027]


class _DupSS(FakeSS):
    def duplicate_sheet(self, source_sheet_id, new_sheet_name=None, **_kw):
        src = next(w for w in self.sheets.values() if w.id == source_sheet_id)
        ws = FakeWS(new_sheet_name, [list(r) for r in src.rows])
        ws.id = max(w.id for w in self.sheets.values()) + 1
        ws.isSheetHidden = getattr(src, "isSheetHidden", False)
        self.sheets[new_sheet_name] = ws
        return ws


def test_annual_tab_clone_keeps_header_and_formulas(kids_group):
    kassa = FakeWS("Kassa_2026", [["Sana", "Summa", "Jami"], ["01.12", "300000", "=SUM(B2:B9)"]])
    kassa.id = 31
    sm = _year_manager(kids_group, [kassa])
    ss = _DupSS([kassa])
    sm._get_spreadsheet = lambda: ss
    assert sm._clone_annual_tab(ss, kassa, "Kassa_2027") is True
    clone = ss.sheets["Kassa_2027"]
    assert clone.rows[0] == ["Sana", "Summa", "Jami"]
    assert clone.rows[1] == ["", "", "=SUM(B2:B9)"]
    assert clone.isSheetHidden is False
    assert kassa.rows[1] == ["01.12", "300000", "=SUM(B2:B9)"]  # old data untouched


def test_year_end_job_is_automatic():
    import inspect

    from app import scheduler

    src = inspect.getsource(scheduler.year_end_rollover_job)
    assert "notify=True" in src
    main_src = open("main.py", encoding="utf-8").read()
    assert "startup_year_rollover_check(bot)" in main_src


# ----------------------------------------------------------------------
# 4. Anti-double-click
# ----------------------------------------------------------------------


def _callback(data, markup=None, user_id=42):
    user = User(id=user_id, is_bot=False, first_name="U")
    msg = Message(
        message_id=10,
        date=datetime(2026, 12, 7, tzinfo=TZ),
        chat=Chat(id=user_id, type="private"),
        from_user=user,
        text="x",
        reply_markup=markup,
    )
    return CallbackQuery(id=f"q{data}{user_id}", from_user=user, chat_instance="c", data=data, message=msg)


def test_in_flight_lock_ignores_duplicate_taps(monkeypatch):
    from app import middlewares as mw

    answers: list[str] = []

    async def fake_answer(self, text=None, **_kw):
        answers.append(text or "")

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer)
    lock = mw.InFlightLockMiddleware()
    handled: list[str] = []

    async def scenario():
        gate = asyncio.Event()

        async def slow_handler(event, data):
            handled.append(event.data)
            await gate.wait()

        first = asyncio.create_task(lock(slow_handler, _callback("pay_confirm:1"), {}))
        await asyncio.sleep(0)
        await lock(slow_handler, _callback("pay_confirm:1"), {})
        gate.set()
        await first
        await lock(slow_handler, _callback("pay_confirm:2"), {})

    run(scenario())
    assert handled == ["pay_confirm:1", "pay_confirm:2"]
    assert answers == [mw.LOADING_ANSWER_TEXT]


def test_in_flight_lock_drops_identical_messages():
    from app import middlewares as mw

    lock = mw.InFlightLockMiddleware()
    user = User(id=77, is_bot=False, first_name="U")

    def msg(text):
        return Message(message_id=1, date=datetime(2026, 12, 7, tzinfo=TZ),
                       chat=Chat(id=77, type="private"), from_user=user, text=text)

    handled: list[str] = []

    async def scenario():
        gate = asyncio.Event()

        async def handler(event, data):
            handled.append(event.text)
            await gate.wait()

        first = asyncio.create_task(lock(handler, msg("Kids 2 yo'qlama"), {}))
        await asyncio.sleep(0)
        await lock(handler, msg("Kids 2 yo'qlama"), {})
        other = asyncio.create_task(lock(handler, msg("Boshqa"), {}))
        await asyncio.sleep(0)
        gate.set()
        await first
        await other

    run(scenario())
    assert handled == ["Kids 2 yo'qlama", "Boshqa"]


def test_loading_feedback_swaps_and_restores_keyboard(monkeypatch):
    from app import middlewares as mw

    answers: list[str] = []
    edits: list[object] = []

    async def fake_answer(self, text=None, **_kw):
        answers.append(text or "")

    async def fake_edit_markup(self, reply_markup=None, **_kw):
        edits.append(reply_markup)

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer)
    monkeypatch.setattr(Message, "edit_reply_markup", fake_edit_markup)
    original = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✅ Tasdiqlash", callback_data="pay_confirm:1")]]
    )
    feedback = mw.LoadingFeedbackMiddleware()

    async def alert_only(event, data):
        return "done"

    assert run(feedback(alert_only, _callback("pay_confirm:1", original), {})) == "done"
    assert answers == [mw.LOADING_ANSWER_TEXT]
    assert edits[0].inline_keyboard[0][0].text == mw.LOADING_BUTTON_TEXT
    assert edits[1] is original  # untouched by the handler -> restored

    edits.clear()

    async def toggle(event, data):
        return "fast"

    run(feedback(toggle, _callback("att_toggle:S1", original), {}))
    assert edits == []  # fast buttons are never touched


def test_touch_tracker_marks_handler_edits():
    from aiogram.methods import EditMessageText

    from app import middlewares as mw

    tracker = mw.LoadingTouchTrackerRequestMiddleware()
    target = {"chat_id": 42, "message_id": 10, "touched": False}

    async def make_request(bot, method):
        return True

    async def scenario():
        token = mw._LOADING_TARGET.set(target)
        try:
            await tracker(make_request, None, EditMessageText(chat_id=42, message_id=11, text="a"))
            assert target["touched"] is False
            await tracker(make_request, None, EditMessageText(chat_id=42, message_id=10, text="b"))
        finally:
            mw._LOADING_TARGET.reset(token)

    run(scenario())
    assert target["touched"] is True


def test_loading_texts_are_never_resent_as_messages():
    from app import middlewares as mw

    assert mw.LOADING_ANSWER_TEXT == "⏳ Ma'lumotlar yuklanmoqda..."
    assert mw.LOADING_ANSWER_TEXT in mw._SILENT_LATE_ANSWER_TEXTS
    for prefix in ("pay_confirm:", "pay_partial:", "att_finish", "ai_mk_confirm:", "att_grp:"):
        assert mw.is_slow_callback(prefix + "x")
    assert not mw.is_slow_callback("att_toggle:S1")
    main_src = open("main.py", encoding="utf-8").read()
    assert "InFlightLockMiddleware()" in main_src and "LoadingFeedbackMiddleware()" in main_src
