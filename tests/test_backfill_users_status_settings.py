"""
1. Held lessons (<= today) are never left blank — existing ✅ / ❌ untouched.
2. "📚 Oy boshidan" marks today's lesson too (15.12, 19.12 AND 22.12).
3. 👥 Foydalanuvchilar holati: ✅ / 😴 / ❌ for students AND parents.
4. ⚙️ Umumiy sozlamalar replaces Ma'lumotlarim + 🌐 Til (Talaba / Ota-ona).
"""

import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import database
from app.locales import t
from app.services import lesson_backfill as LB
from app.services import user_status as U
from tests.conftest import FakeWS, cycle_rows, make_manager

TODAY = date(2026, 12, 22)
GROUP = "Backfill Kids"
TAB = f"{GROUP}_2026"
GROUP_ROW = {
    "Guruh_Nomi": GROUP,
    "Dars_Kunlari": "Du, Chor, Shan",
    "Dars_Vaqti": "14:00",
    "Otilgan_Dars_Hisoblagich": "3",
    "Oylik_Dars_Soni": "12",
}


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _db():
    run(database.init_db())


def _sheet(title, headers, students, active=None):
    ws = FakeWS(TAB, cycle_rows(title, headers, students))
    sm = make_manager([ws], GROUP_ROW)
    ids = active if active is not None else [s[0] for s in students]
    sm.get_all_students = lambda group_name=None, active_only=False: [
        {"Talaba_ID": sid, "F.I.O.": name, "Guruh": GROUP, "Status": "O'qiyapti"}
        for sid, name, _m in students if sid in ids
    ]
    return ws, sm


def _col(ws, header):
    return ws.rows[1].index(header)


def _row(ws, sid):
    return next(i for i, r in enumerate(ws.rows) if r and r[0] == sid)


def _mark(ws, sid, header):
    return ws.rows[_row(ws, sid)][_col(ws, header)]


# ----------------------------------------------------------------------
# 1. Auto-mark held lessons
# ----------------------------------------------------------------------


def test_blank_past_lesson_is_filled_without_touching_marks():
    headers = ["15.12", "19.12", "20.12", "22.12", "26.12"]
    ws, sm = _sheet("DEKABR 2026 (Sikl #1)", headers, [
        ("ST001", "Ali", ["✅", "❌", "", "✅"]),
        ("ST002", "Vali", ["❌", "✅", "", "❌"]),
        ("ST003", "Ketgan", ["✅", "✅", "", ""]),
    ], active=["ST001", "ST002"])
    res = run(LB.reconcile_group_lessons(None, sm, GROUP, include_today=False, today=TODAY))
    assert [i["date"] for i in res["filled"]] == [date(2026, 12, 20)]
    assert _mark(ws, "ST001", "20.12") == "✅" and _mark(ws, "ST002", "20.12") == "✅"
    assert _mark(ws, "ST003", "20.12") == ""  # no longer studying
    # Explicit marks never overwritten; future date untouched.
    assert [_mark(ws, "ST001", h) for h in ("15.12", "19.12", "22.12")] == ["✅", "❌", "✅"]
    assert [_mark(ws, "ST002", h) for h in ("15.12", "19.12", "22.12")] == ["❌", "✅", "❌"]
    assert _mark(ws, "ST001", "26.12") == ""
    # Counter = lessons holding attendance (4), never double counted.
    assert sm._fake_state["group"]["Otilgan_Dars_Hisoblagich"] == "4"
    # A second pass finds nothing left to do.
    again = run(LB.reconcile_group_lessons(None, sm, GROUP, include_today=False, today=TODAY))
    assert again["filled"] == []


def test_same_day_lesson_counts_when_today_included():
    headers = ["22.12", "24.12", "26.12"]
    ws, sm = _sheet("DEKABR 2026 (Sikl #1)", headers, [("ST010", "Nodir", []), ("ST011", "Aziz", [])])
    past_only = run(LB.reconcile_group_lessons(None, sm, GROUP, include_today=False, today=TODAY))
    assert past_only["filled"] == [] and _mark(ws, "ST010", "22.12") == ""
    res = run(LB.reconcile_group_lessons(None, sm, GROUP, include_today=True, today=TODAY))
    assert [i["date"] for i in res["filled"]] == [TODAY]
    assert _mark(ws, "ST010", "22.12") == "✅" and _mark(ws, "ST011", "22.12") == "✅"
    assert _mark(ws, "ST010", "24.12") == ""


def test_planner_respects_enrollment_overrides_and_cancellations():
    headers = ["15.12", "19.12", "20.12", "22.12"]
    rows = cycle_rows("DEKABR 2026 (Sikl #1)", headers, [
        ("A", "Eski", []), ("B", "Yangi", []), ("C", "Prorata", []), ("D", "Oy boshidan", []),
    ])
    ws = FakeWS(TAB, rows)
    sm = make_manager([ws], GROUP_ROW)
    _ws, cycle, dated = sm._locate_active_cycle_with_dates(GROUP)
    col_19 = _col(ws, "19.12")
    plan = LB.plan_lesson_backfill(
        cycle, dated, {col_19}, TODAY,
        active_ids={"A", "B", "C", "D"},
        enrollments={
            "B": {"joined_from": date(2026, 12, 20), "from_cycle_start": False},
            "D": {"joined_from": TODAY, "from_cycle_start": True},
        },
        overrides={"C": 1},
        cancelled_lessons={("2026-12-15", 0)},
    )
    by_date = {i["date"].strftime("%d.%m"): set(i["student_ids"]) for i in plan}
    # 15.12 cancelled in SQLite, 19.12 cancelled (red column) -> skipped.
    assert set(by_date) == {"20.12", "22.12"}
    assert by_date["20.12"] == {"A", "B", "D"}  # C pays only its last 1 lesson
    assert by_date["22.12"] == {"A", "B", "C", "D"}


def test_marked_column_only_fills_explicitly_enrolled_students():
    headers = ["20.12"]
    rows = cycle_rows("DEKABR 2026 (Sikl #1)", headers, [
        ("A", "Bor", ["❌"]), ("B", "Yozuvsiz", []), ("N", "Yangi", []),
    ])
    sm = make_manager([FakeWS(TAB, rows)], GROUP_ROW)
    _ws, cycle, dated = sm._locate_active_cycle_with_dates(GROUP)
    plan = LB.plan_lesson_backfill(
        cycle, dated, set(), TODAY, active_ids={"A", "B", "N"},
        enrollments={"N": {"joined_from": date(2026, 12, 20), "from_cycle_start": False}},
        overrides={},
    )
    assert len(plan) == 1 and plan[0]["student_ids"] == ["N"] and not plan[0]["full_column"]


def test_frozen_group_is_never_backfilled(monkeypatch):
    ws, sm = _sheet("DEKABR 2026 (Sikl #1)", ["20.12"], [("ST020", "Muz", [])])
    monkeypatch.setattr("app.services.group_freeze.is_group_frozen", AsyncMock(return_value=True))
    res = run(LB.reconcile_group_lessons(None, sm, GROUP, include_today=True, today=TODAY))
    assert res["reason"] == "frozen" and _mark(ws, "ST020", "20.12") == ""


def test_backfill_hooks_are_wired():
    import inspect

    from app import scheduler
    from app.handlers import groups_info
    from app.services import ai_extra_actions

    assert "reconcile_held_lessons" in inspect.getsource(scheduler.setup_scheduler)
    assert inspect.getsource(groups_info).count("schedule_group_backfill(") >= 2
    assert "schedule_group_backfill(" in inspect.getsource(ai_extra_actions)


# ----------------------------------------------------------------------
# 2. "📚 Oy boshidan" includes today's lesson
# ----------------------------------------------------------------------


def _sikl2():
    headers = ["15.12", "19.12", "22.12", "26.12", "29.12"]
    return _sheet("DEKABR 2026 (Sikl #2)", headers, [
        ("ST022", "A", ["✅", "✅", "✅"]),
        ("ST005", "B", ["✅", "❌", "✅"]),
        ("ST006", "C", ["❌", "✅", "✅"]),
        ("ST027", "Джураев Шокиржон", []),
    ])


def test_oy_boshidan_marks_today_too():
    ws, sm = _sikl2()
    marked = sm.mark_elapsed_lessons_for_student(GROUP, "ST027", TODAY)
    assert marked == 3
    assert [_mark(ws, "ST027", h) for h in ("15.12", "19.12", "22.12", "26.12")] == ["✅", "✅", "✅", ""]
    assert [_mark(ws, "ST005", h) for h in ("15.12", "19.12", "22.12")] == ["✅", "❌", "✅"]
    assert [_mark(ws, "ST006", h) for h in ("15.12", "19.12", "22.12")] == ["❌", "✅", "✅"]


def test_oy_boshidan_keeps_the_new_students_own_marks():
    ws, sm = _sikl2()
    ws.rows[_row(ws, "ST027")][_col(ws, "19.12")] = "❌"
    assert sm.mark_elapsed_lessons_for_student(GROUP, "ST027", TODAY) == 2
    assert [_mark(ws, "ST027", h) for h in ("15.12", "19.12", "22.12")] == ["✅", "❌", "✅"]


def test_enroll_full_mode_marks_today_and_records_enrollment(monkeypatch):
    ws, sm = _sikl2()
    monkeypatch.setattr("app.sheets.today_tashkent", lambda: TODAY)
    sm.a_get_active_cycle_elapsed_info = AsyncMock(return_value={
        "cycle_title": "DEKABR 2026 (Sikl #2)", "past_dates_count": 2,
        "total_lessons": 12, "remaining_lessons": 10,
    })
    sm.a_add_student_to_active_cycle = AsyncMock(return_value=True)

    async def mark(group_name, student_id, today=None):
        return sm.mark_elapsed_lessons_for_student(group_name, student_id, TODAY)

    sm.a_mark_elapsed_lessons_for_student = mark
    res = run(sm.a_enroll_student_in_active_cycle(GROUP, "ST027", "Джураев Шокиржон", "full"))
    assert res["marked"] == 3
    assert [_mark(ws, "ST027", h) for h in ("15.12", "19.12", "22.12")] == ["✅", "✅", "✅"]
    rec = run(database.get_group_enrollments(GROUP))["ST027"]
    assert rec["from_cycle_start"] and rec["joined_from"] == TODAY
    # 🆕 Bugundan qo‘shildi -> counts from today only.
    run(sm.a_enroll_student_in_active_cycle(GROUP, "ST028", "Yangi", "new"))
    rec = run(database.get_group_enrollments(GROUP))["ST028"]
    assert not rec["from_cycle_start"] and rec["joined_from"] == TODAY


# ----------------------------------------------------------------------
# 3. 👥 Foydalanuvchilar holati
# ----------------------------------------------------------------------

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=U.now_tashkent().tzinfo)


def _people():
    students = [
        {"Talaba_ID": "S1", "F.I.O.": "Faol Talaba", "Guruh": "G1", "Talaba_Tel": "+998901111111",
         "Talaba_Chat_ID": "101", "Otasi_FIO": "Faol Ota", "Otasi_Tel": "+998902222222", "Otasi_Chat_ID": "201"},
        {"Talaba_ID": "S2", "F.I.O.": "Nofaol Talaba", "Guruh": "G1", "Talaba_Tel": "+998903333333",
         "Talaba_Chat_ID": "102", "Onasi_FIO": "Ulanmagan Ona", "Onasi_Tel": "+998904444444"},
        {"Talaba_ID": "S3", "F.I.O.": "Ulanmagan Talaba", "Guruh": "G2", "Talaba_Tel": "Yo'q",
         "Talaba_Chat_ID": "", "Otasi_FIO": "Nofaol Ota", "Otasi_Tel": "+998905555555", "Otasi_Chat_ID": "202"},
        # Sibling of S1: same father -> one parent entry with two children.
        {"Talaba_ID": "S4", "F.I.O.": "Uka", "Guruh": "G2", "Talaba_Chat_ID": "999",
         "Otasi_FIO": "Faol Ota", "Otasi_Tel": "+998902222222", "Otasi_Chat_ID": "201"},
    ]
    teachers = [{"Ustoz_ID": "T1", "F.I.O.": "Ustoz Bir", "Telefon": "+998906666666", "Chat_ID": "301"}]
    users = {
        101: {"last_active_at": (NOW - timedelta(days=1)).isoformat()},
        102: {"last_active_at": (NOW - timedelta(days=10)).isoformat()},
        201: {"last_active_at": (NOW - timedelta(hours=3)).isoformat()},
        202: {"last_active_at": None},
        301: {"last_active_at": (NOW - timedelta(days=2)).isoformat()},
    }
    return U.build_people(students, teachers, users, now=NOW)


def test_users_status_classifies_students_and_parents():
    people = _people()
    st = {p["name"]: p["status"] for p in people}
    assert st["Faol Talaba"] == U.ACTIVE
    assert st["Nofaol Talaba"] == U.INACTIVE
    assert st["Ulanmagan Talaba"] == U.MISSING
    assert st["Uka"] == U.MISSING  # chat id of someone who never started the bot
    assert st["Faol Ota"] == U.ACTIVE
    assert st["Nofaol Ota"] == U.INACTIVE  # connected, no activity recorded
    assert st["Ulanmagan Ona"] == U.MISSING
    assert st["Ustoz Bir"] == U.ACTIVE
    father = next(p for p in people if p["name"] == "Faol Ota")
    assert father["detail"] == "Faol Talaba, Uka"
    s = U.summary(people)
    assert s["student"] == {"total": 4, "connected": 2, "missing": 2}
    assert s["parent"] == {"total": 3, "connected": 2, "missing": 1}
    assert s["teacher"] == {"total": 1, "connected": 1, "missing": 0}
    text = U.summary_text(people)
    assert "Talabalar: <b>2/4</b> ulangan (<b>2</b> ulanmagan)" in text
    assert "Ota-onalar: <b>2/3</b> ulangan (<b>1</b> ulanmagan)" in text
    assert "Ustozlar: <b>1/1</b> ulangan" in text


def test_users_status_filters_and_lines():
    people = _people()
    names = lambda flt: [p["name"] for p in U.filter_people(people, flt)]  # noqa: E731
    # Sorted: students, parents, teachers; then group; then name.
    assert names("missing") == ["Uka", "Ulanmagan Talaba", "Ulanmagan Ona"]
    assert names("missing_students") == ["Uka", "Ulanmagan Talaba"]
    assert names("missing_parents") == ["Ulanmagan Ona"]
    assert names("active") == ["Faol Talaba", "Faol Ota", "Ustoz Bir"]
    assert names("inactive") == ["Nofaol Talaba", "Nofaol Ota"]
    text, page, pages = U.page_text(people, "missing", 0)
    assert page == 0 and pages == 1
    assert "❌ <b>Ulanmagan Ona</b> — Ota-ona · 👶 Nofaol Talaba" in text
    assert "📞 <code>+998904444444</code>" in text
    assert "telefon yo‘q" in text  # S3 has "Yo'q"
    active_text, _p, _n = U.page_text(people, "active", 0)
    assert "✅ <b>Faol Talaba</b> — Talaba · 📚 G1" in active_text and "21.12.2026" in active_text
    labels = [b.text for row in U.tabs_kb("latn").inline_keyboard for b in row]
    assert labels == ["❌ Ulanmaganlar (barchasi)", "❌ Ulanmagan talabalar", "❌ Ulanmagan ota-onalar",
                      "✅ Ulangan & faol", "😴 Nofaol (7+ kun)"]


def test_users_status_paginates():
    students = [{"Talaba_ID": f"S{i:02d}", "F.I.O.": f"Talaba {i:02d}", "Guruh": "G"} for i in range(40)]
    people = U.build_people(students, [], {}, now=NOW)
    text, page, pages = U.page_text(people, "missing_students", 2)
    assert (page, pages) == (2, 3) and "31. ❌" in text and "Talaba 39" in text
    nav = U.tabs_kb("latn", "missing_students", page, pages).inline_keyboard[0]
    assert [b.callback_data for b in nav] == ["ustat:missing_students:1", "ustat:noop"]


def test_last_active_is_tracked_and_panel_is_admin_only(monkeypatch):
    from app.handlers import users_status as H
    from app.middlewares import ActivityTouchMiddleware

    uid = 9_330_001
    run(database.upsert_user(uid, role="student", full_name="Faol"))
    seen = []

    async def handler(event, data):
        seen.append(event)

    event = SimpleNamespace(from_user=SimpleNamespace(id=uid, is_bot=False))
    run(ActivityTouchMiddleware()(handler, event, {}))
    assert seen == [event]
    stamp = run(database.get_users_activity())[uid]["last_active_at"]
    assert stamp and stamp.startswith(U.now_tashkent().strftime("%Y-%m-%d"))

    monkeypatch.setattr(H, "_is_admin", AsyncMock(return_value=False))
    alerts = []
    cb = SimpleNamespace(
        data="ustat:missing:0", from_user=SimpleNamespace(id=uid), message=SimpleNamespace(),
        answer=AsyncMock(side_effect=lambda text=None, show_alert=False: alerts.append((text, show_alert))),
    )
    run(H.cb_users_status(cb))
    assert alerts == [("Bu bo‘lim faqat Adminlar uchun.", True)]


def test_admin_menu_shows_users_status():
    from app.keyboards import admin_menu_kb, admin_more_menu_kb

    for kb in (admin_menu_kb("latn"), admin_more_menu_kb("latn")):
        labels = [b.text for row in kb.keyboard for b in row]
        assert "👥 Foydalanuvchilar holati" in labels
    labels = [b.text for row in admin_menu_kb("latn").keyboard for b in row]
    assert t("btn_change_lang", "latn") in labels and t("menu_more", "latn") in labels


# ----------------------------------------------------------------------
# 4. ⚙️ Umumiy sozlamalar
# ----------------------------------------------------------------------


def _labels(kb):
    return [[b.text for b in row] for row in kb.keyboard]


def test_student_and_parent_keyboards_use_general_settings():
    from app.keyboards import parent_menu_kb, student_menu_kb

    assert _labels(student_menu_kb("latn")) == [
        ["👥 Mening guruhim", "📅 Dars jadvali"],
        ["💳 To‘lov va qarzlar", "⚙️ Umumiy sozlamalar"],
    ]
    assert _labels(parent_menu_kb("latn")) == [
        ["📅 Farzandim jadvali", "💳 To‘lov va qarzlar"],
        ["⚙️ Umumiy sozlamalar"],
    ]
    for kb in (student_menu_kb("cyrl"), parent_menu_kb("cyrl"), student_menu_kb("latn", True)):
        flat = [x for row in _labels(kb) for x in row]
        assert "🌐 Til" not in flat and "🌐 Тил" not in flat
        assert t("menu_profile", "latn") not in flat and t("menu_profile", "cyrl") not in flat
    assert "⚙️ Умумий созламалар" in [x for row in _labels(student_menu_kb("cyrl")) for x in row]
    assert _labels(student_menu_kb("latn", True))[-1] == [t("btn_switch_to_parent", "latn")]


def test_general_settings_shows_profile_and_language_buttons(monkeypatch):
    from app.handlers import start as S

    monkeypatch.setattr(S, "get_user_lang", AsyncMock(return_value="latn"))
    sent = []

    class Msg:
        from_user = SimpleNamespace(id=9_330_100, username="u")

        async def answer(self, text, reply_markup=None, **_kw):
            sent.append((text, reply_markup))

    state = SimpleNamespace(clear=AsyncMock())
    run(S.handle_general_settings(Msg(), state))
    text, kb = sent[-1]
    assert "Umumiy sozlamalar" in text
    buttons = [(b.text, b.callback_data) for row in kb.inline_keyboard for b in row]
    assert buttons == [("👤 Ma'lumotlarim / o'zgartirish", "gset:profile"), ("🌐 Til", "gset:lang")]

    cb = SimpleNamespace(from_user=Msg.from_user, message=Msg(), answer=AsyncMock())
    run(S.cb_general_settings_lang(cb))
    lang_kb = sent[-1][1]
    assert any("set_lang:" in (b.callback_data or "") for row in lang_kb.inline_keyboard for b in row)

    opened = []

    async def fake_card(message, user, st, sheets=None):
        opened.append(user.id)

    monkeypatch.setattr(S, "_send_profile_card", fake_card)
    run(S.cb_general_settings_profile(cb, state))
    assert opened == [9_330_100]


def test_general_settings_is_a_menu_button():
    from app.middlewares.fsm_switch import is_menu_button

    assert is_menu_button("⚙️ Umumiy sozlamalar") and is_menu_button("👥 Foydalanuvchilar holati")
