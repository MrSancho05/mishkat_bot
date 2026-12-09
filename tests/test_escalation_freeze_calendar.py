"""
v10: (1) the group calendar (taqvim) survives every edit except a lesson-day
change, (2) admin-only group freeze / unfreeze suspends and restores every
automatic action, (3) 3-stage attendance escalation (+90 / +120 / +150 min)
with admin notices for manual and automatic attendance.
"""

import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import TZ
from tests.conftest import FakeWS, cycle_rows, make_manager


def run(coro):
    return asyncio.run(coro)


def _init_db():
    from app.database import init_db

    run(init_db())


# ----------------------------------------------------------------------
# 1. Taqvim is preserved unless the lesson days change
# ----------------------------------------------------------------------

DEC_DATES = ["02.12", "04.12", "07.12", "09.12", "11.12", "14.12", "16.12", "18.12"]


def _calendar_manager():
    group = {
        "Guruh_Nomi": "Kids 2",
        "Dars_Kunlari": "Du, Chor, Ju",
        "Dars_Vaqti": "14:00",
        "Oylik_Dars_Soni": "8",
        "Otilgan_Dars_Hisoblagich": "3",
        "Oylik_Tolov_Summa": "400000",
    }
    ws = FakeWS(
        "Kids 2_2026",
        cycle_rows(
            "DEKABR 2026 (Sikl #4)",
            DEC_DATES,
            [("S1", "Ali", ["✅", "✅", "❌"]), ("S2", "Vali", ["✅", "❌", "✅"])],
        ),
    )
    sm = make_manager([ws], group)
    rebuilds: list[tuple] = []

    def fake_rebuild(name, count, days, time_value):
        rebuilds.append((name, int(count), days, time_value))
        sm._fake_state["group"].update({"Dars_Kunlari": days, "Dars_Vaqti": time_value})
        return ["01.12", "03.12", "05.12"]

    sm.rebuild_active_cycle_sheet = fake_rebuild
    return sm, ws, rebuilds


def test_calendar_rebuild_rule():
    from app.sheets import calendar_rebuild_needed

    old = {"Dars_Kunlari": "Du, Chor, Ju", "Oylik_Dars_Soni": "12", "Kunlik_Dars_Soni": "1"}
    assert not calendar_rebuild_needed(old)  # time / name / fee / chat edits
    assert not calendar_rebuild_needed(old, "Dushanba, Chorshanba, Juma")  # same days
    assert not calendar_rebuild_needed(old, "Ду, Чор, Жу")  # Cyrillic, same days
    assert not calendar_rebuild_needed(old, None, "12")
    assert calendar_rebuild_needed(old, "Se/Pay/Sha")
    assert calendar_rebuild_needed(old, [1, 3, 5])


def test_editing_lesson_time_keeps_taqvim_dates():
    sm, ws, rebuilds = _calendar_manager()
    before = [list(r) for r in ws.rows]
    dates, rebuilt = sm.apply_schedule_change("Kids 2", 8, "Du, Chor, Ju", "16:30")
    assert rebuilt is False and rebuilds == []
    assert dates == DEC_DATES  # existing cycle dates returned untouched
    assert ws.rows == before  # not a single cell of the cycle sheet changed
    assert sm._fake_state["group"]["Dars_Vaqti"] == "16:30"
    assert sm._fake_state["group"]["Otilgan_Dars_Hisoblagich"] == "3"  # progress kept


def test_editing_lesson_days_rebuilds_taqvim():
    sm, _ws, rebuilds = _calendar_manager()
    dates, rebuilt = sm.apply_schedule_change("Kids 2", 8, "Se, Pay, Shan", "14:00")
    assert rebuilt is True and rebuilds == [("Kids 2", 8, "Se, Pay, Shan", "14:00")]
    assert dates == ["01.12", "03.12", "05.12"]
    # Explicit "Taqvimni qayta tuzish" still works with force=True.
    _dates, forced = sm.apply_schedule_change("Kids 2", 8, "Se, Pay, Shan", "14:00", force=True)
    assert forced is True and len(rebuilds) == 2


def test_full_group_edit_without_day_change_keeps_taqvim():
    sm, ws, rebuilds = _calendar_manager()
    before = [list(r) for r in ws.rows]
    ok = sm.update_group_full_info(
        "Kids 2",
        {
            "Dars_Vaqti": "15:00 - 16:30",
            "Tolov_Summasi": "450000",
            "Guruh_TG_Chat_ID": "-100123",
            "Dars_Kunlari": "Du, Chor, Ju",  # re-saved unchanged by the full edit flow
            "Oylik_Dars_Soni": "8",
        },
    )
    assert ok and rebuilds == [] and ws.rows == before
    assert sm._fake_state["group"]["Oylik_Tolov_Summa"] == "450000"
    ok = sm.update_group_full_info("Kids 2", {"Dars_Kunlari": "Se, Pay, Shan"})
    assert ok and len(rebuilds) == 1 and rebuilds[0][2] == "Se, Pay, Shan"


def test_button_and_ai_schedule_flows_use_the_preserving_path():
    import inspect

    from app import ai_assistant
    from app.handlers import groups_info

    assert "apply_schedule_change" in inspect.getsource(ai_assistant._run_schedule_change)
    assert "sheets.rebuild_active_cycle_sheet," not in inspect.getsource(groups_info)


# ----------------------------------------------------------------------
# 2. Admin-only freeze / unfreeze
# ----------------------------------------------------------------------


class _FreezeSheets:
    def __init__(self, groups, students=None, debtors=None, marked=False):
        self.groups = {g["Guruh_Nomi"]: g for g in groups}
        self.students = students or []
        self.debtors = debtors or []
        self.marked = marked
        self.status_writes: list[tuple] = []
        self.fail_status = False

    def get_all_groups(self):
        return [dict(g) for g in self.groups.values()]

    def get_group(self, name):
        g = self.groups.get(name)
        return dict(g) if g else None

    async def a_get_group(self, name):
        return self.get_group(name)

    def set_group_status(self, name, frozen, frozen_at=""):
        if self.fail_status:
            return False
        self.status_writes.append((name, frozen, frozen_at))
        self.groups[name]["Holat"] = "Muzlatilgan" if frozen else "Faol"
        self.groups[name]["Muzlatilgan_Sana"] = frozen_at if frozen else ""
        return True

    def get_all_students(self, group_name=None, active_only=False):
        return [s for s in self.students if group_name is None or s.get("Guruh") == group_name]

    def get_debtors(self, group_name=None):
        return list(self.debtors)

    def get_teacher_by_id(self, _tid):
        return None

    def get_teacher_by_chat_id(self, _cid):
        return None

    def get_group_lesson_dates_categorized(self, name, today_str, lang):
        entry = {"session": None, "is_marked": self.marked, "is_cancelled": False,
                 "full_date": "2026-12-09"}
        return {"today_lessons": [entry], "past_lessons": []}


def _patch_sheets(monkeypatch, fake):
    import app.sheets as sheets_mod
    from app import scheduler

    monkeypatch.setattr(sheets_mod, "get_sheets_manager", lambda: fake)
    monkeypatch.setattr(scheduler, "get_sheets_manager", lambda: fake)


def _sender(monkeypatch):
    from app import scheduler

    sent: list[tuple[int, str]] = []

    async def fake_send(bot, chat_id, text, reply_markup=None, dedupe=None, **_kw):
        sent.append((int(chat_id), text))
        return True

    monkeypatch.setattr(scheduler, "_safe_send_message", fake_send)
    return sent


def test_only_admin_can_freeze_and_state_is_stored_in_sheets_and_sqlite(monkeypatch):
    from app import database
    from app.services import group_freeze

    _init_db()
    fake = _FreezeSheets([{"Guruh_Nomi": "Frz A", "Ustoz_Chat_ID": "700"}])
    _patch_sheets(monkeypatch, fake)
    sent = _sender(monkeypatch)

    denied = run(group_freeze.set_group_frozen(None, 555, "Teacher", "Frz A", True))
    assert denied == {"ok": False, "reason": "not_admin"} and fake.status_writes == []

    res = run(group_freeze.set_group_frozen(SimpleNamespace(), 1, "Admin", "Frz A", True))
    assert res["ok"] and res["frozen"] and res["frozen_at"]
    assert fake.groups["Frz A"]["Holat"] == "Muzlatilgan"
    assert run(database.get_group_status_db("Frz A"))["status"] == "Muzlatilgan"
    assert run(group_freeze.is_group_frozen("Frz A"))
    assert sent and sent[0][0] == 700 and "muzlatildi" in sent[0][1]  # teacher told
    again = run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz A", True))
    assert again["reason"] == "already_frozen"

    res = run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz A", False))
    assert res["ok"] and fake.groups["Frz A"]["Holat"] == "Faol"
    assert run(database.get_group_status_db("Frz A"))["status"] == "Faol"
    assert not run(group_freeze.is_group_frozen("Frz A"))


def test_freeze_is_atomic_and_survives_restart(monkeypatch):
    from app import database
    from app.services import group_freeze

    _init_db()
    fake = _FreezeSheets([{"Guruh_Nomi": "Frz B"}])
    _patch_sheets(monkeypatch, fake)
    monkeypatch.setattr(database, "set_group_status_db", AsyncMock(side_effect=RuntimeError("locked")))
    res = run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz B", True))
    assert not res["ok"] and res["reason"] == "save_failed"
    assert fake.status_writes[-1][1] is False  # Sheets restored to Faol
    monkeypatch.undo()

    # Restart: Holat written in Sheets (e.g. by hand) is synced into SQLite.
    fake2 = _FreezeSheets([{"Guruh_Nomi": "Frz C", "Holat": "Muzlatilgan"}])
    _patch_sheets(monkeypatch, fake2)
    assert run(group_freeze.sync_group_status_from_sheets()) == 1
    assert run(database.get_group_status_db("Frz C"))["status"] == "Muzlatilgan"


def test_frozen_group_gets_no_lesson_reminders_until_unfrozen(monkeypatch):
    from app import scheduler
    from app.services import group_freeze

    _init_db()
    group = {"Guruh_Nomi": "Frz Rem", "Dars_Kunlari": "Chor", "Dars_Vaqti": "14:00"}
    student = {"Talaba_ID": "R1", "F.I.O.": "Ali", "Guruh": "Frz Rem", "Talaba_Chat_ID": "5001"}
    fake = _FreezeSheets([group], students=[student])
    _patch_sheets(monkeypatch, fake)
    sent = _sender(monkeypatch)
    monkeypatch.setattr(scheduler, "now_tashkent", lambda: datetime(2026, 12, 9, 13, 0, tzinfo=TZ))

    run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz Rem", True))
    sent.clear()
    run(scheduler.process_lesson_reminders(None))
    assert sent == []  # 1h-before reminder suppressed

    run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz Rem", False))
    sent.clear()
    run(scheduler.process_lesson_reminders(None))
    assert [chat for chat, _ in sent] == [5001]  # resumed immediately


def test_frozen_group_gets_no_debt_reminders_or_fee_accrual(monkeypatch):
    from app import scheduler
    from app.services import group_freeze

    _init_db()
    group = {"Guruh_Nomi": "Frz Debt", "Oylik_Tolov_Summa": "400000",
             "Otilgan_Dars_Hisoblagich": "12", "Oylik_Dars_Soni": "12"}
    debtor = {"Talaba_ID": "D1", "F.I.O.": "Vali", "Guruh": "Frz Debt",
              "Qarzdor_Oylar": "DEKABR 2026", "Talaba_Chat_ID": "6001"}
    fake = _FreezeSheets([group], students=[debtor], debtors=[debtor])
    _patch_sheets(monkeypatch, fake)
    sent = _sender(monkeypatch)
    monkeypatch.setattr(scheduler, "get_unpaid_legacy_debts_map", AsyncMock(return_value={}))
    monkeypatch.setattr(scheduler, "compute_children_debts", AsyncMock(return_value=[
        {"student_id": "D1", "total_months": 1, "total_sum": 400000, "paid_sum": 0,
         "gross_sum": 400000}]))
    completions: list[str] = []

    async def fake_completion(**kw):
        completions.append(kw["group"]["Guruh_Nomi"])

    monkeypatch.setattr(scheduler, "handle_cycle_completion", fake_completion)
    monkeypatch.setattr(scheduler, "_extract_latest_cycle_completion_data",
                        lambda s, g, d: ("DEKABR 2026 (Sikl #4)", d, ["D1"]))

    run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz Debt", True))
    sent.clear()
    run(scheduler.weekly_debt_reminder(None))
    run(scheduler.process_completed_cycles(None))
    assert sent == [] and completions == []
    assert run(scheduler.maybe_send_group_weekly_reminder(None, "Frz Debt", group=group)) is False

    run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz Debt", False))
    sent.clear()
    run(scheduler.weekly_debt_reminder(None))
    run(scheduler.process_completed_cycles(None))
    assert [chat for chat, _ in sent] == [6001]
    assert completions == ["Frz Debt"]


def test_frozen_group_blocks_manual_and_automatic_attendance(monkeypatch):
    import app.handlers.attendance as attendance
    from app import scheduler
    from app.services import group_freeze

    _init_db()
    group = {"Guruh_Nomi": "Frz Att", "Dars_Kunlari": "Chor", "Dars_Vaqti": "14:00",
             "Ustoz_Chat_ID": "910"}
    fake = _FreezeSheets([group], students=[{"Talaba_ID": "A1", "Guruh": "Frz Att"}])
    _patch_sheets(monkeypatch, fake)
    monkeypatch.setattr(attendance, "get_sheets_manager", lambda: fake)
    sent = _sender(monkeypatch)
    run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz Att", True))
    sent.clear()

    res = run(attendance.submit_attendance(None, 910, "Ustoz", "latn", "Frz Att",
                                           date(2026, 12, 9), {"A1": "✅"}))
    assert res["ok"] is False and res["reason"] == "group_frozen"
    assert "Ushbu guruh hozirda muzlatilgan" in res["text"]

    monkeypatch.setattr(scheduler, "now_tashkent", lambda: datetime(2026, 12, 9, 18, 5, tzinfo=TZ))
    run(scheduler.process_attendance_escalations(None))
    assert sent == []  # no stage at all, no auto-attendance

    run(group_freeze.set_group_frozen(None, 1, "Admin", "Frz Att", False))
    sent.clear()
    submitted: list[dict] = []

    async def fake_submit(bot, user_id, actor_name, lang, group_name, lesson_date, marks, **kw):
        submitted.append(kw)
        return {"ok": True}

    monkeypatch.setattr(attendance, "submit_attendance", fake_submit)
    run(scheduler.process_attendance_escalations(None))
    assert submitted and submitted[0]["auto_marked"] is True  # escalation resumed


def test_frozen_badge_in_group_lists():
    from app.handlers.groups_info import _group_detail_kb, _groups_list_keyboard
    from app.keyboards import groups_inline_kb

    groups = [{"Guruh_Nomi": "Kids 2", "Holat": "Muzlatilgan", "Dars_Vaqti": "14:00"},
              {"Guruh_Nomi": "Kids 3", "Holat": "Faol", "Dars_Vaqti": "15:00"}]
    texts = [b.text for row in groups_inline_kb(groups, "att_grp").inline_keyboard for b in row]
    assert "📚 Kids 2 · ❄️ Muzlatilgan" in texts and "📚 Kids 3" in texts
    list_texts = [b.text for row in _groups_list_keyboard(groups, "all", "latn").inline_keyboard
                  for b in row]
    assert any("❄️ Muzlatilgan" in x and "Kids 2" in x for x in list_texts)
    assert not any("Muzlatilgan" in x and "Kids 3" in x for x in list_texts)
    admin_kb = _group_detail_kb("Kids 2", "all", "latn", is_admin=True, frozen=True)
    datas = [b.callback_data for row in admin_kb.inline_keyboard for b in row]
    assert "grp_frz:ask:0:Kids 2" in datas
    teacher_kb = _group_detail_kb("Kids 2", "all", "latn", is_admin=False, frozen=True)
    assert not any("grp_frz" in (b.callback_data or "") for row in teacher_kb.inline_keyboard
                   for b in row)


def test_ai_freeze_tools_are_admin_only(monkeypatch):
    from app import ai_assistant as ai

    assert ai.TOOLS["prepare_group_freeze"][0] == {"admin"}
    assert ai.TOOLS["prepare_group_unfreeze"][0] == {"admin"}
    assert ai._ACTION_ROLES["group_freeze"] == {"admin"}
    teacher_ctx = ai.ToolContext(77, "teacher", "latn", "Ustoz")
    assert run(ai.tool_prepare_group_freeze(teacher_ctx, "Kids 2")) == {"error": "admin_only"}

    drafts: list[tuple] = []

    async def fake_create(draft_id, user_id, action, payload, ttl_minutes=10):
        drafts.append((action, payload))

    async def fake_match(ctx, group):
        return {"Guruh_Nomi": "Kids 2", "Holat": "Faol"}, None

    monkeypatch.setattr(ai, "create_ai_draft", fake_create)
    monkeypatch.setattr(ai, "_match_group", fake_match)
    import app.services.group_freeze as gf

    monkeypatch.setattr(gf, "frozen_group_keys", AsyncMock(return_value=set()))
    admin_ctx = ai.ToolContext(1, "admin", "latn", "Admin")
    res = run(ai.tool_prepare_group_freeze(admin_ctx, "Kids 2 guruhini muzlat"))
    assert res["draft_created"] and drafts[-1] == ("group_freeze", {"group": "Kids 2", "freeze": True})
    card = ai.render_draft_card("group_freeze", drafts[-1][1], "latn")
    assert "Muzlatilgan" in card
    res = run(ai.tool_prepare_group_unfreeze(admin_ctx, "Kids 2"))
    assert res == {"error": "already_active", "group": "Kids 2"}


# ----------------------------------------------------------------------
# 3. Escalation: parsing + time travel + admin notices
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "dars_vaqti,end",
    [
        ("14:00 - 15:30", (15, 30)),
        ("14:00-15:30", (15, 30)),
        ("14:00", (15, 30)),  # 90 min default
        ("Chor 14:00-16:00, Ju 15:00", (16, 0)),
    ],
)
def test_lesson_end_parsing_in_tashkent(dars_vaqti, end):
    from app import scheduler

    lessons = scheduler.escalation_lessons_for_day(
        {"Dars_Kunlari": "Ду, Чор, Жу", "Dars_Vaqti": dars_vaqti}, date(2026, 12, 9)
    )
    assert len(lessons) == 1
    assert lessons[0][2] == datetime(2026, 12, 9, end[0], end[1], tzinfo=TZ)
    assert lessons[0][2].utcoffset().total_seconds() == 5 * 3600  # UTC+5


def test_lesson_days_latin_and_cyrillic():
    from app.sheets import parse_weekdays

    assert parse_weekdays("Du/Chor/Ju") == [0, 2, 4]
    assert parse_weekdays("Ду, Чор, Жу") == [0, 2, 4]
    assert parse_weekdays("Se, Pay, Sha") == [1, 3, 5]
    assert parse_weekdays("Сешанба Пайшанба Шанба") == [1, 3, 5]
    assert parse_weekdays("Du-Chor-Ju") == [0, 2, 4]


def test_teacher_chat_id_falls_back_to_sqlite():
    import aiosqlite

    from app import scheduler
    from app.config import DB_PATH

    _init_db()

    async def seed():
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT OR REPLACE INTO teachers (invite_code, full_name, telegram_id, status) "
                "VALUES ('inv-x', 'Aziza Karimova', 4242, 'active');"
            )
            await db.commit()

    run(seed())

    class S:
        def get_teacher_by_id(self, _tid):
            return {"Ustoz_ID": "T9", "F.I.O.": "Aziza  Karimova", "Chat_ID": ""}

        def get_teacher_by_chat_id(self, _cid):
            return None

    cid, name = run(scheduler._group_teacher_info(S(), {"Ustoz_ID": "T9", "Ustoz_Chat_ID": ""}))
    assert cid == 4242 and name == "Aziza  Karimova"


def _escalation_env(monkeypatch, group, marked=False):
    import app.handlers.attendance as attendance
    from app import scheduler

    fake = _FreezeSheets([group], students=[{"Talaba_ID": "E1", "Guruh": group["Guruh_Nomi"]},
                                            {"Talaba_ID": "E2", "Guruh": group["Guruh_Nomi"]}],
                         marked=marked)
    _patch_sheets(monkeypatch, fake)
    sent = _sender(monkeypatch)
    submitted: list[dict] = []

    async def fake_submit(bot, user_id, actor_name, lang, group_name, lesson_date, marks, **kw):
        submitted.append({"user_id": user_id, "marks": marks, "date": lesson_date, **kw})
        return {"ok": True}

    monkeypatch.setattr(attendance, "submit_attendance", fake_submit)

    def at(h, m):
        monkeypatch.setattr(scheduler, "now_tashkent", lambda: datetime(2026, 12, 9, h, m, tzinfo=TZ))
        run(scheduler.process_attendance_escalations(None))

    return sent, submitted, at


def test_time_travel_three_stages(monkeypatch):
    from app import database

    _init_db()
    group = {"Guruh_Nomi": "Esc TT", "Dars_Kunlari": "Du, Chor, Ju",
             "Dars_Vaqti": "14:00 - 15:30", "Ustoz_Chat_ID": "920"}
    sent, submitted, at = _escalation_env(monkeypatch, group)

    at(16, 59)  # +89 min
    assert sent == []

    at(17, 0)  # +90 min -> stage 1, teacher only, with the button
    assert [c for c, _ in sent] == [920]
    assert "yo‘qlama hali kiritilmagan" in sent[0][1]
    at(17, 10)
    assert len(sent) == 1  # once

    at(17, 30)  # +120 min -> stage 2, teacher only
    assert [c for c, _ in sent] == [920, 920]
    assert "Diqqat! Agar yana 30 daqiqa ichida" in sent[1][1]
    assert submitted == []

    at(18, 0)  # +150 min -> stage 3: auto-mark everyone Keldi
    assert len(submitted) == 1
    call = submitted[0]
    assert call["marks"] == {"E1": "✅", "E2": "✅"} and call["auto_marked"] is True
    assert call["notify_admins"] is False  # dedicated admin notice instead
    assert call["date"] == date(2026, 12, 9)
    chats = [c for c, _ in sent]
    assert chats == [920, 920, 920, 1]  # teacher told window expired, then ADMIN_IDS=1
    assert "30 daqiqalik muhlat tugadi" in sent[2][1] and "<b>2</b> ta" in sent[2][1]
    admin_text = sent[3][1]
    assert "Avtomatik yo‘qlama bajarildi" in admin_text
    assert "Esc TT" in admin_text and "<b>2</b> ta talaba" in admin_text

    flags = run(database.get_attendance_escalation("Esc TT", "2026-12-09", 0))
    assert flags == {"stage1_sent": 1, "stage2_sent": 1, "stage3_completed": 1,
                     "marked_manually": 0}
    at(18, 30)
    assert len(submitted) == 1 and len(sent) == 4  # idempotent


def test_manual_attendance_stops_escalation(monkeypatch):
    from app import database

    _init_db()
    group = {"Guruh_Nomi": "Esc Man", "Dars_Kunlari": "Chor", "Dars_Vaqti": "14:00",
             "Ustoz_Chat_ID": "921"}
    sent, submitted, at = _escalation_env(monkeypatch, group)
    at(17, 1)
    assert len(sent) == 1
    run(database.mark_attendance_marked_manually("Esc Man", "2026-12-09", 0))
    at(17, 31)
    at(18, 1)
    assert len(sent) == 1 and submitted == []
    assert not run(database.claim_attendance_escalation("Esc Man", "2026-12-09", 0, 2))


def test_manual_attendance_sets_flag_and_notifies_admin(monkeypatch):
    import app.handlers.attendance as attendance
    from app import database

    _init_db()

    class S:
        async def a_get_group(self, name):
            return {"Guruh_Nomi": name, "Dars_Vaqti": "14:00", "Ustoz_Chat_ID": "930",
                    "Otilgan_Dars_Hisoblagich": "3", "Oylik_Dars_Soni": "12"}

        async def a_save_attendance_for_date(self, *a, **kw):
            return {"cycle_title": "DEKABR 2026 (Sikl #4)", "was_unmarked": True,
                    "lesson_count": 4, "lessons_limit": 12, "lesson_number": 4}

        def get_all_students(self, group_name=None, active_only=False):
            return [{"Talaba_ID": "M1", "F.I.O.": "Ali", "Guruh": group_name},
                    {"Talaba_ID": "M2", "F.I.O.": "Vali", "Guruh": group_name}]

        def get_debtors(self, group_name=None):
            return []

        def get_teacher_by_chat_id(self, _cid):
            return {"F.I.O.": "Aziza"}

    admin_msgs: list[tuple[int, str]] = []

    async def fake_safe_send(bot, chat_id, text, reply_markup=None, dedupe=None, **_kw):
        admin_msgs.append((int(chat_id), text))
        return True

    monkeypatch.setattr(attendance, "get_sheets_manager", lambda: S())
    monkeypatch.setattr(attendance, "_get_existing_attendance_for_date_sync", lambda *a: {})
    monkeypatch.setattr(attendance, "_safe_send", fake_safe_send)
    monkeypatch.setattr(attendance, "_confirm_to_group_teacher", AsyncMock())
    monkeypatch.setattr(attendance, "send_group_chat_message", AsyncMock(return_value=True))
    monkeypatch.setattr(attendance, "_save_attendance_report", AsyncMock(return_value=1))

    res = run(attendance.submit_attendance(SimpleNamespace(), 930, "Aziza", "latn", "Esc Rep",
                                           date(2026, 12, 9), {"M1": "✅", "M2": "❌"}))
    assert res["ok"] and res["present_count"] == 1 and res["absent_count"] == 1
    flags = run(database.get_attendance_escalation("Esc Rep", "2026-12-09", 0))
    assert flags["marked_manually"] == 1
    to_admin = [text for chat, text in admin_msgs if chat == 1]
    assert to_admin, admin_msgs
    assert "Esc Rep" in to_admin[0] and "<b>1</b>" in to_admin[0]


def test_scheduler_runs_every_minute_and_has_a_watchdog():
    from app import scheduler

    jobs = {j.id: j for j in scheduler.setup_scheduler(SimpleNamespace()).get_jobs()}
    trigger = jobs["process_attendance_escalations"].trigger
    assert trigger.interval.total_seconds() == 60

    class Stopped:
        running = False

        def __init__(self):
            self.started = False
            self.jobs = {}

        def start(self):
            self.started = True
            self.running = True

        def get_job(self, job_id):
            return self.jobs.get(job_id)

        def add_job(self, func, trigger=None, args=None, id=None, **_kw):
            self.jobs[id] = SimpleNamespace(id=id)

    stopped = Stopped()
    restored = scheduler.ensure_scheduler_healthy(stopped, SimpleNamespace())
    assert stopped.started and "scheduler" in restored
    assert set(scheduler.CRITICAL_JOB_IDS) <= set(stopped.jobs)


def test_escalation_table_migrates_old_rows():
    import aiosqlite

    from app import database
    from app.config import DB_PATH

    async def scenario():
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DROP TABLE IF EXISTS attendance_escalations;")
            await db.execute(
                "CREATE TABLE attendance_escalations (group_name TEXT NOT NULL, "
                "lesson_date TEXT NOT NULL, session INTEGER NOT NULL DEFAULT 0, "
                "stage INTEGER NOT NULL, sent_at TEXT NOT NULL, "
                "PRIMARY KEY (group_name, lesson_date, session, stage));"
            )
            for stage in (1, 2):
                await db.execute(
                    "INSERT INTO attendance_escalations VALUES ('old grp', '2026-12-08', 0, ?, 'x');",
                    (stage,),
                )
            await db.commit()
        await database.init_db()
        return await database.get_attendance_escalation("Old Grp", "2026-12-08", 0)

    flags = run(scenario())
    assert flags == {"stage1_sent": 1, "stage2_sent": 1, "stage3_completed": 0,
                     "marked_manually": 0}
