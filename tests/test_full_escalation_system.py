"""
End-to-end tests of the 3-stage teacher attendance escalation, driven through
the REAL pipeline: scheduler.process_attendance_escalations ->
SheetsManager.get_group_lesson_dates_categorized (in-memory cycle sheet with
"9-dekabr" style headers) -> teacher lookup (Ustozlar) -> submit_attendance ->
SheetsManager.save_attendance_for_date -> group chat / student / parent /
admin messages through a fake Telegram bot. Only the network is faked.

Scenario 1: "Chor 13:30, Shan 13:30" (lesson end 15:00, Asia/Tashkent):
            16:29 nothing, 16:30 stage 1, 17:00 stage 2, 17:30 stage 3.
Scenario 2: Dars_Vaqti 13:30 -> 16:00 moves the stages to 19:00 / 19:30 / 20:00
            without losing a reminder (button / AI edit and direct Sheets edit).
Scenario 3: a manual attendance after stage 1 cancels stages 2 and 3.
Stage 3 sends only the neutral "{N} / {Total}-dars o'tildi" progress to the
group chat, students and parents; a manual attendance keeps 🟢 / 🔴 notices.
"""

import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import TZ
from tests.conftest import FakeWS, cycle_rows, make_manager

TEACHER_CID = 920
GROUP_CHAT = -1009990001
ADMIN = 1  # ADMIN_IDS in conftest
LESSON_DAY = date(2026, 12, 9)  # Wednesday = "Chor"


def run(coro):
    return asyncio.run(coro)


class FakeBot:
    """Records every Telegram message the pipeline sends."""

    def __init__(self):
        self.sent: list[SimpleNamespace] = []

    async def send_message(self, chat_id, text, reply_markup=None, **_kw):
        self.sent.append(SimpleNamespace(chat_id=int(chat_id), text=str(text), markup=reply_markup))
        return SimpleNamespace(message_id=len(self.sent), chat=SimpleNamespace(id=int(chat_id)))

    def to(self, chat_id):
        return [m for m in self.sent if m.chat_id == chat_id]


def _button_callbacks(markup):
    if markup is None:
        return []
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def _env(monkeypatch, group_name, dars_vaqti="Chor 13:30, Shan 13:30", headers=None,
         marks=None):
    import app.handlers.attendance as attendance
    import app.sheets as sheets_mod
    from app import database, scheduler
    from app.services import group_freeze
    from app.sheets import TEACHER_HEADERS, make_safe_sheet_title

    run(database.init_db())

    group = {
        "Guruh_Nomi": group_name,
        "Dars_Kunlari": "Chor, Shan",
        "Dars_Vaqti": dars_vaqti,
        "Ustoz_ID": "U-77",
        "Ustoz_Chat_ID": "",  # resolved through Ustozlar.Chat_ID
        "Guruh_TG_Chat_ID": str(GROUP_CHAT),
        "Otilgan_Dars_Hisoblagich": "2",
        "Oylik_Dars_Soni": "8",
        "Holat": "Faol",
    }
    headers = headers or ["2-dekabr", "5-dekabr", "9-dekabr", "12-декабрь",
                          "2026-12-16", "19.12.2026", "23.12", "26.12"]
    marks = marks or (["✅", "✅"], ["✅", "❌"])
    cycle = FakeWS(
        make_safe_sheet_title(group_name, "2026"),
        cycle_rows(
            "DEKABR 2026 (Sikl #1)",
            headers,
            [("S1", "Ali Valiyev", list(marks[0])), ("S2", "Vali Aliyev", list(marks[1]))],
        ),
    )
    teacher_row = {h: "" for h in TEACHER_HEADERS}
    teacher_row.update({"Ustoz_ID": "U-77", "F.I.O.": "Aziza Karimova",
                        "Chat_ID": str(TEACHER_CID), "Status": "Faol"})
    ustozlar = FakeWS("Ustozlar", [list(TEACHER_HEADERS),
                                   [teacher_row[h] for h in TEACHER_HEADERS]])
    sm = make_manager([cycle, ustozlar], group)
    students = [
        {"Talaba_ID": "S1", "F.I.O.": "Ali Valiyev", "Guruh": group_name,
         "Status": "O'qiyapti", "Talaba_Chat_ID": "7001", "Otasi_Chat_ID": "7101"},
        {"Talaba_ID": "S2", "F.I.O.": "Vali Aliyev", "Guruh": group_name,
         "Status": "O'qiyapti", "Talaba_Chat_ID": "7002", "Otasi_Chat_ID": ""},
    ]
    sm.get_all_groups = lambda: [dict(sm._fake_state["group"])]
    sm.get_all_students = lambda group_name=None, active_only=False: [dict(s) for s in students]
    sm.get_debtors = lambda group_name=None: []

    for module in (scheduler, attendance, group_freeze):
        if hasattr(module, "get_sheets_manager"):
            monkeypatch.setattr(module, "get_sheets_manager", lambda: sm)
    monkeypatch.setattr(attendance, "compute_debt_details_map", AsyncMock(return_value={}))
    monkeypatch.setattr(attendance, "_save_attendance_report", AsyncMock(return_value=1))
    monkeypatch.setattr(attendance, "today_tashkent", lambda: LESSON_DAY)
    monkeypatch.setattr(sheets_mod, "now_tashkent", lambda: datetime(2026, 12, 9, 12, 0, tzinfo=TZ))
    monkeypatch.setattr(sheets_mod, "today_tashkent", lambda: LESSON_DAY, raising=False)

    bot = FakeBot()

    def at(h, m):
        monkeypatch.setattr(
            scheduler, "now_tashkent", lambda: datetime(2026, 12, 9, h, m, tzinfo=TZ)
        )
        run(scheduler.process_attendance_escalations(bot))

    return SimpleNamespace(sm=sm, bot=bot, at=at, cycle=cycle, group=group)


def _column_marks(cycle: FakeWS, col: int) -> list[str]:
    return [str(r[col]).strip() for r in cycle.rows[2:4]]


# ----------------------------------------------------------------------
# Parsing: days, times, cycle dates
# ----------------------------------------------------------------------

def test_day_time_and_cycle_date_parsing():
    from app import scheduler
    from app.sheets import normalize_date_header, parse_weekdays

    assert parse_weekdays("Du/Chor/Ju") == [0, 2, 4]
    assert parse_weekdays("Ду, Чор, Жу") == [0, 2, 4]
    assert parse_weekdays("Se/Pay/Sha") == [1, 3, 5]
    assert parse_weekdays("Се, Пай, Ша") == [1, 3, 5]
    assert parse_weekdays("Har kuni") == list(range(7))
    assert parse_weekdays("Ҳар куни") == list(range(7))

    for header in ("9-dekabr", "9-декабрь", "2026-12-09", "09.12.2026", "9.12", "09 dek 2026"):
        assert normalize_date_header(header)[0] == "09.12", header
    assert normalize_date_header("9-dekabr (2)")[:2] == ("09.12", 2)

    def end(dars_kunlari, dars_vaqti):
        lessons = scheduler.escalation_lessons_for_day(
            {"Dars_Kunlari": dars_kunlari, "Dars_Vaqti": dars_vaqti}, LESSON_DAY
        )
        return [e.strftime("%H:%M") for _k, _l, e in lessons]

    assert end("Chor, Shan", "Chor 13:30, Shan 13:30") == ["15:00"]
    assert end("Chor, Shan", "13:30 - 15:00") == ["15:00"]
    assert end("Chor, Shan", "13:30") == ["15:00"]  # start only: 90 min default
    assert end("Har kuni", "13:30") == ["15:00"]
    assert end("Ду, Чор, Жу", "Чор 13:30, Жу 10:00") == ["15:00"]
    assert end("Du, Ju", "13:30") == []  # no lesson on Wednesday
    lessons = scheduler.escalation_lessons_for_day(
        {"Dars_Kunlari": "Chor", "Dars_Vaqti": "13:30"}, LESSON_DAY
    )
    assert lessons[0][2].utcoffset().total_seconds() == 5 * 3600  # Asia/Tashkent


def test_real_cycle_sheet_with_month_name_headers_finds_today():
    env_group = "Esc Parse"
    from app.sheets import make_safe_sheet_title

    cycle = FakeWS(
        make_safe_sheet_title(env_group, "2026"),
        cycle_rows("DEKABR 2026 (Sikl #1)", ["5-dekabr", "9-dekabr", "12-декабрь"],
                   [("S1", "Ali", ["✅"])]),
    )
    sm = make_manager([cycle], {"Guruh_Nomi": env_group})
    data = sm.get_group_lesson_dates_categorized(env_group, "09.12.2026", "latn")
    assert [e["full_date"] for e in data["today_lessons"]] == ["2026-12-09"]
    assert data["today_lessons"][0]["is_marked"] is False
    assert [e["full_date"] for e in data["past_lessons"]] == ["2026-12-05"]


# ----------------------------------------------------------------------
# Scenario 1: 16:29 nothing / 16:30 stage 1 / 17:00 stage 2 / 17:30 stage 3
# ----------------------------------------------------------------------

def test_scenario1_three_stages_end_to_end(monkeypatch):
    from app import database

    env = _env(monkeypatch, "Esc Full 1")
    bot = env.bot

    env.at(16, 29)  # +89 min after the 15:00 lesson end
    assert bot.sent == []

    env.at(16, 30)  # +90 min -> stage 1 to the teacher, with the button
    assert [m.chat_id for m in bot.sent] == [TEACHER_CID]
    stage1 = bot.sent[0]
    assert "yo‘qlama hali kiritilmagan" in stage1.text and "Esc Full 1" in stage1.text
    assert _button_callbacks(stage1.markup) == ["att_now:0:2026-12-09:Esc Full 1"]
    assert stage1.markup.inline_keyboard[0][0].text == "📋 Yo‘qlamani o‘tkazish"
    env.at(16, 45)
    assert len(bot.sent) == 1  # sent exactly once

    env.at(17, 0)  # +120 min -> stage 2 warning, same button
    assert [m.chat_id for m in bot.sent] == [TEACHER_CID, TEACHER_CID]
    stage2 = bot.sent[1]
    assert (
        "Diqqat! Agar yana 30 daqiqa ichida yo‘qlama qilmasangiz, tizim avtomatik "
        "ravishda barcha talabalarni «Keldi» deb belgilaydi" in stage2.text
    )
    assert _button_callbacks(stage2.markup) == ["att_now:0:2026-12-09:Esc Full 1"]
    assert _column_marks(env.cycle, 4) == ["", ""]  # nothing marked yet

    env.at(17, 30)  # +150 min -> stage 3
    # 1. Sheets: the "9-dekabr" column (index 4) = ✅ for every active student.
    assert _column_marks(env.cycle, 4) == ["✅", "✅"]
    assert _column_marks(env.cycle, 2) == ["✅", "✅"]  # older lessons untouched
    assert _column_marks(env.cycle, 3) == ["✅", "❌"]
    # SQLite: stage flags + lesson counter mirror.
    flags = run(database.get_attendance_escalation("Esc Full 1", "2026-12-09", 0))
    assert flags == {"stage1_sent": 1, "stage2_sent": 1, "stage3_completed": 1,
                     "marked_manually": 0}
    counter = run(database.get_group_counter("Esc Full 1"))
    assert int((counter or {}).get("lesson_count") or 0) == 3
    # 2. Teacher told the window expired.
    teacher_msgs = bot.to(TEACHER_CID)
    assert len(teacher_msgs) == 3 and "30 daqiqalik muhlat tugadi" in teacher_msgs[2].text
    # 3. Group chat: neutral cycle progress signed with the REAL teacher name.
    group_msgs = bot.to(GROUP_CHAT)
    assert len(group_msgs) == 1
    assert "📘 <b>Dars yakunlandi</b> | <b>Esc Full 1</b>" in group_msgs[0].text
    assert "📅 Sana: <b>09.12.2026</b>" in group_msgs[0].text
    assert "📊 Sikl holati: 3 / 8-dars o'tildi" in group_msgs[0].text
    assert "👨‍🏫 Guruh ustozi: Aziza Karimova" in group_msgs[0].text
    assert "Hurmat bilan" not in group_msgs[0].text
    assert "Mishkat tizimi" not in group_msgs[0].text
    #    ... and students / parents got the SAME neutral progress (no Keldi /
    #    Kelmadi claim: the timer cannot know who really came).
    for cid in (7001, 7002, 7101):
        msgs = bot.to(cid)
        assert len(msgs) == 1, cid
        assert "3 / 8-dars o'tildi" in msgs[0].text
    for m in group_msgs + bot.to(7001) + bot.to(7002) + bot.to(7101):
        for word in ("Keldi", "Kelmadi", "keldi", "kelmadi", "qatnashdi", "qatnashmadi"):
            assert word not in m.text, m.text
    # 4. Admin: "Avtomatik yo‘qlama".
    admin_msgs = bot.to(ADMIN)
    assert len(admin_msgs) == 1
    assert "Avtomatik yo‘qlama bajarildi" in admin_msgs[0].text
    assert "Aziza Karimova" in admin_msgs[0].text and "<b>2</b> ta talaba" in admin_msgs[0].text

    total = len(bot.sent)
    env.at(17, 45)
    env.at(18, 30)
    assert len(bot.sent) == total  # idempotent: nothing is ever repeated


# ----------------------------------------------------------------------
# Scenario 2: Dars_Vaqti 13:30 -> 16:00 shifts the stages to 19:00/19:30/20:00
# ----------------------------------------------------------------------

def test_scenario2_time_edit_shifts_stages_without_losing_reminders(monkeypatch):
    from app import database, scheduler

    env = _env(monkeypatch, "Esc Full 2")
    bot = env.bot
    env.at(16, 30)  # stage 1 for the OLD 13:30 lesson
    assert len(bot.to(TEACHER_CID)) == 1

    # Admin edits the lesson time (button / AI path: apply_schedule_change +
    # the escalation resync hook). Taqvim dates stay untouched.
    headers_before = list(env.cycle.rows[1])
    old_group = dict(env.sm._fake_state["group"])
    _dates, rebuilt = env.sm.apply_schedule_change(
        "Esc Full 2", 8, "Chor, Shan", "Chor 16:00, Shan 16:00"
    )
    assert rebuilt is False and env.cycle.rows[1] == headers_before
    monkeypatch.setattr(
        scheduler, "now_tashkent", lambda: datetime(2026, 12, 9, 16, 31, tzinfo=TZ)
    )
    reset = run(scheduler.resync_escalations_after_schedule_change("Esc Full 2", old_group))
    assert reset == 1
    flags = run(database.get_attendance_escalation("Esc Full 2", "2026-12-09", 0))
    assert flags["stage1_sent"] == 0  # re-counted from the new 17:30 end

    for h, m in ((16, 45), (17, 0), (17, 30), (18, 59)):
        env.at(h, m)
    assert len(bot.to(TEACHER_CID)) == 1  # old 17:00 / 17:30 stages are gone

    env.at(19, 0)  # new end 17:30 + 90 -> stage 1 again (not lost)
    assert len(bot.to(TEACHER_CID)) == 2
    assert "yo‘qlama hali kiritilmagan" in bot.to(TEACHER_CID)[1].text
    assert "16:00" in bot.to(TEACHER_CID)[1].text
    env.at(19, 29)
    assert len(bot.to(TEACHER_CID)) == 2
    env.at(19, 30)  # stage 2
    assert "Diqqat! Agar yana 30 daqiqa" in bot.to(TEACHER_CID)[2].text
    env.at(19, 59)
    assert _column_marks(env.cycle, 4) == ["", ""]
    env.at(20, 0)  # stage 3
    assert _column_marks(env.cycle, 4) == ["✅", "✅"]
    assert len(bot.to(GROUP_CHAT)) == 1 and len(bot.to(ADMIN)) == 1
    assert run(database.get_attendance_escalation("Esc Full 2", "2026-12-09", 0))[
        "stage3_completed"
    ] == 1


def test_scenario2b_time_typed_directly_in_sheets_self_heals(monkeypatch):
    """No bot edit hook at all: the scheduler notices the later lesson end itself."""
    env = _env(monkeypatch, "Esc Full 2b")
    bot = env.bot
    env.at(17, 0)  # stage 1 at +120 (catch-up straight to stage 2 is fine too)
    first = len(bot.to(TEACHER_CID))
    assert first == 1
    env.sm._fake_state["group"]["Dars_Vaqti"] = "16:00 - 17:30"
    env.at(17, 30)  # old stage 3 time: nothing (new end 17:30)
    assert len(bot.to(TEACHER_CID)) == first and _column_marks(env.cycle, 4) == ["", ""]
    env.at(19, 0)
    env.at(19, 30)
    env.at(20, 0)
    assert len(bot.to(TEACHER_CID)) == first + 3  # stage 1, 2, auto-marked notice
    assert _column_marks(env.cycle, 4) == ["✅", "✅"]


# ----------------------------------------------------------------------
# Scenario 3: manual attendance after stage 1 cancels stages 2 and 3
# ----------------------------------------------------------------------

def test_scenario3_manual_attendance_cancels_remaining_stages(monkeypatch):
    import app.handlers.attendance as attendance
    from app import database

    env = _env(monkeypatch, "Esc Full 3")
    bot = env.bot
    env.at(16, 30)
    assert len(bot.to(TEACHER_CID)) == 1

    # The teacher taps "📋 Yo‘qlamani o‘tkazish" and submits (real pipeline).
    res = run(attendance.submit_attendance(
        bot, TEACHER_CID, "Aziza Karimova", "latn", "Esc Full 3", LESSON_DAY,
        {"S1": "✅", "S2": "❌"},
    ))
    assert res.get("ok", True)
    assert _column_marks(env.cycle, 4) == ["✅", "❌"]
    # Manual attendance keeps the personal Keldi / Kelmadi notices.
    assert any("🟢" in m.text and "qatnashdingiz" in m.text for m in bot.to(7001))
    assert any("🔴" in m.text and "qatnashmadingiz" in m.text for m in bot.to(7002))
    assert any("qatnashdi" in m.text for m in bot.to(7101))
    assert not [m for m in bot.sent if "dars o'tildi" in m.text]
    group_msgs = bot.to(GROUP_CHAT)
    assert len(group_msgs) == 1 and "📋 <b>Dars yakunlandi</b>" in group_msgs[0].text
    flags = run(database.get_attendance_escalation("Esc Full 3", "2026-12-09", 0))
    assert flags["marked_manually"] == 1
    teacher_before = len(bot.to(TEACHER_CID))

    env.at(17, 0)
    env.at(17, 30)
    env.at(18, 0)
    assert len(bot.to(TEACHER_CID)) == teacher_before  # no stage 2 / "auto-marked"
    assert _column_marks(env.cycle, 4) == ["✅", "❌"]  # never overwritten to all ✅
    assert not [m for m in bot.to(ADMIN) if "Avtomatik" in m.text]
    flags = run(database.get_attendance_escalation("Esc Full 3", "2026-12-09", 0))
    assert flags["stage2_sent"] == 0 and flags["stage3_completed"] == 0


def test_attendance_already_in_sheets_is_skipped(monkeypatch):
    env = _env(monkeypatch, "Esc Full 4")
    env.cycle.rows[2][4] = "✅"
    env.cycle.rows[3][4] = "❌"
    for h, m in ((16, 30), (17, 0), (17, 30)):
        env.at(h, m)
    assert env.bot.sent == []


# ----------------------------------------------------------------------
# Teacher lookup, scheduler timing, /test_escalation
# ----------------------------------------------------------------------

def test_teacher_lookup_by_phone_and_cyrillic_name():
    import aiosqlite

    from app import database, scheduler
    from app.config import DB_PATH

    run(database.init_db())

    async def seed():
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT OR REPLACE INTO users (telegram_id, role, full_name, lang, phone) "
                "VALUES (5151, 'teacher', 'Boshqa ism', 'latn', '+998 90 111-22-33');"
            )
            await db.execute(
                "INSERT OR REPLACE INTO teachers (invite_code, full_name, telegram_id, status) "
                "VALUES ('inv-cyr', 'Нодира Тошева', 6262, 'active');"
            )
            await db.commit()

    run(seed())

    class S:
        def __init__(self, rows):
            self.rows = rows

        def get_teacher_by_id(self, tid):
            return next((r for r in self.rows if r["Ustoz_ID"] == tid), None)

        def get_all_teachers(self):
            return self.rows

        def get_teacher_by_chat_id(self, _cid):
            return None

    by_phone = S([{"Ustoz_ID": "P1", "F.I.O.": "Kamola Rasulova", "Telefon": "901112233",
                   "Chat_ID": ""}])
    assert run(scheduler._group_teacher_info(by_phone, {"Ustoz_ID": "P1"})) == (
        5151, "Kamola Rasulova")

    by_name = S([])
    cid, name = run(scheduler._group_teacher_info(by_name, {"Ustoz": "Nodira  Tosheva"}))
    assert cid == 6262 and name == "Nodira  Tosheva"
    assert scheduler.teacher_name_key("Нодира Тошева") == scheduler.teacher_name_key(
        "NODIRA tosheva")


def test_scheduler_catch_up_and_misfire_settings():
    from app import scheduler
    from app.utils import now_tashkent

    before = now_tashkent()
    jobs = {j.id: j for j in scheduler.setup_scheduler(SimpleNamespace()).get_jobs()}
    job = jobs["process_attendance_escalations"]
    assert job.trigger.interval.total_seconds() == 60
    assert (job.next_run_time - before).total_seconds() <= 11  # catch-up ~10 s
    assert job.misfire_grace_time >= 50


def test_test_escalation_status_report(monkeypatch):
    import app.handlers.attendance as attendance
    from app import scheduler

    env = _env(monkeypatch, "Esc Diag")
    env.at(17, 0)  # stage 1 + 2 due -> stage 2 claimed
    now = datetime(2026, 12, 9, 17, 5, tzinfo=TZ)
    rows = run(scheduler.escalation_status_rows(now))
    row = next(r for r in rows if r["group"] == "Esc Diag")
    assert row["days"] == [2, 5]
    assert row["lesson_end"].strftime("%H:%M") == "15:00"
    assert row["elapsed_minutes"] == 125
    assert row["teacher_chat_id"] == TEACHER_CID and row["teacher_name"] == "Aziza Karimova"
    assert row["group_tg_chat_id"] == GROUP_CHAT
    assert row["already_marked"] is False and row["cycle_column"] is True
    assert row["stage_done"] == 2
    text = "\n".join(attendance.format_escalation_status(rows, now))
    for needle in ("Esc Diag", "lesson_end_time: <b>15:00</b>", "elapsed_minutes: <b>125</b>",
                   f"teacher_chat_id: <code>{TEACHER_CID}</code>",
                   f"group_tg_chat_id: <code>{GROUP_CHAT}</code>",
                   "already_marked: <b>yo‘q</b>", "SQLite escalation stage: <b>2</b>"):
        assert needle in text, needle


@pytest.mark.parametrize("user_id,allowed", [(1, True), (555, False)])
def test_test_escalation_command_is_admin_only(monkeypatch, user_id, allowed):
    import app.handlers.attendance as attendance

    monkeypatch.setattr(attendance, "escalation_status_rows", AsyncMock(return_value=[]))
    answers: list[str] = []

    async def answer(text, **_kw):
        answers.append(text)

    msg = SimpleNamespace(from_user=SimpleNamespace(id=user_id), answer=answer)
    run(attendance.cmd_test_escalation(msg))
    assert len(answers) == 1
    assert ("Yo‘qlama eskalatsiyasi" in answers[0]) is allowed


# ----------------------------------------------------------------------
# False-positive "already_marked": blank "09.12" column of PAID students
# ----------------------------------------------------------------------

def _paint_paid_rows_green(env):
    """Like Google Sheets after a payment: every lesson cell of the student rows
    (blank ones included) has the GREEN_BG background."""
    from app.sheets import GREEN_BG

    rows = env.cycle.get_all_values()
    width = len(rows[1])

    def metadata(params=None):
        row_data = [{"values": [{} for _ in range(width)]}]  # header row: no fill
        for _row in rows[2:4]:
            row_data.append({"values": [
                {"effectiveFormat": {"backgroundColor": dict(GREEN_BG)}} if 2 <= c < width - 1
                else {}
                for c in range(width)
            ]})
        return {"sheets": [{"data": [{"rowData": row_data}]}]}

    env.sm._fake_ss.fetch_sheet_metadata = metadata


def test_blank_0912_column_is_not_already_marked_and_stage3_fills_only_it(monkeypatch):
    from app import database, scheduler

    headers = ["02.12", "05.12", "09.12", "12.12"]
    env = _env(monkeypatch, "Esc DDMM", headers=headers,
               marks=(["✅", "✅", ""], ["✅", "✅", ""]))
    _paint_paid_rows_green(env)
    col_0512, col_0912 = 3, 4  # 0-based: Talaba_ID, F.I.O., 02.12, 05.12, 09.12
    assert env.cycle.rows[1][col_0912] == "09.12"
    assert _column_marks(env.cycle, col_0512) == ["✅", "✅"]
    assert _column_marks(env.cycle, col_0912) == ["", ""]

    # An older lesson (05.12) marked manually in SQLite must not count for today.
    run(database.mark_attendance_marked_manually("Esc DDMM", "2026-12-05", 0))

    # Sheets: the 09.12 column is today's lesson and is NOT marked.
    data = env.sm.get_group_lesson_dates_categorized("Esc DDMM", "09.12.2026", "latn")
    today = data["today_lessons"]
    assert [e["full_date"] for e in today] == ["2026-12-09"]
    assert today[0]["col_idx"] == col_0912 and today[0]["is_marked"] is False
    past = {e["full_date"]: e["is_marked"] for e in data["past_lessons"]}
    assert past == {"2026-12-05": True, "2026-12-02": True}

    # /test_escalation: sikl ustuni ✅, already_marked yo'q.
    now = datetime(2026, 12, 9, 15, 30, tzinfo=TZ)
    row = next(r for r in run(scheduler.escalation_status_rows(now)) if r["group"] == "Esc DDMM")
    assert row["cycle_column"] is True and row["already_marked"] is False
    assert row["marked_manually"] is False and row["stage_done"] == 0
    from app.handlers.attendance import format_escalation_status

    text = "\n".join(format_escalation_status([row], now))
    assert "already_marked: <b>yo‘q</b>" in text and "sikl ustuni: ✅" in text

    # The pipeline escalates and stage 3 writes ✅ ONLY into 09.12.
    env.at(16, 30)
    env.at(17, 0)
    assert len(env.bot.to(TEACHER_CID)) == 2
    env.at(17, 30)
    assert _column_marks(env.cycle, col_0912) == ["✅", "✅"]
    assert _column_marks(env.cycle, col_0512) == ["✅", "✅"]
    assert _column_marks(env.cycle, 2) == ["✅", "✅"]
    assert _column_marks(env.cycle, 5) == ["", ""]  # 12.12 untouched
    assert env.cycle.rows[1][2:6] == headers
    # A first-time save of 09.12 counts as a NEW lesson (+1 counter), not a resubmit.
    counter = run(database.get_group_counter("Esc DDMM"))
    assert int((counter or {}).get("lesson_count") or 0) == 3
    assert len(env.bot.to(ADMIN)) == 1 and "Avtomatik" in env.bot.to(ADMIN)[0].text


@pytest.mark.parametrize("header", ["09.12", "09.12.2026", "9-dekabr", "9-декабрь", "2026-12-09"])
def test_today_column_index_is_exact_for_every_header_format(header):
    from app.sheets import make_safe_sheet_title

    name = "Esc Hdr " + header
    cycle = FakeWS(
        make_safe_sheet_title(name, "2026"),
        cycle_rows("DEKABR 2026 (Sikl #1)", ["05.12", header, "12.12"],
                   [("S1", "Ali", ["✅", "", ""]), ("S2", "Vali", ["❌", "", ""])]),
    )
    sm = make_manager([cycle], {"Guruh_Nomi": name})
    data = sm.get_group_lesson_dates_categorized(name, "09.12.2026", "latn")
    assert [(e["col_idx"], e["is_marked"]) for e in data["today_lessons"]] == [(3, False)]
    for mark in ("✅", "❌", "Keldi", "Kelmadi", "+", "-", "1", "0"):
        cycle.rows[2][3] = mark
        data = sm.get_group_lesson_dates_categorized(name, "09.12.2026", "latn")
        assert data["today_lessons"][0]["is_marked"] is True, mark
    cycle.rows[2][3] = ""


def test_sqlite_marked_check_is_strict_to_the_lesson_date():
    from app import database

    run(database.init_db())
    run(database.mark_attendance_marked_manually("Esc Strict", "2026-12-05", 0))
    assert run(database.get_attendance_escalation("Esc Strict", "2026-12-05", 0))[
        "marked_manually"] == 1
    assert run(database.get_attendance_escalation("Esc Strict", "2026-12-09", 0)) == {
        "stage1_sent": 0, "stage2_sent": 0, "stage3_completed": 0, "marked_manually": 0}
    assert run(database.claim_attendance_escalation("Esc Strict", "2026-12-09", 0, 1))
