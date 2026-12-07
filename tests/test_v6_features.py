"""
Tests for the six v6 upgrades, across every role (Ustoz / Admin):

1. Parent + student invite links (parent links one or several children)
2. Idempotent notifications (notification_hashes) + teacher confirmation
3. Weekly payment reminder text and card from config
4. Attendance save never ends in a false "amal bajarilmadi" + instant callbacks
5. Year-end rollover (_2026 -> _2027, previous year hidden)
6. Interactive single-file backup HTML
"""

import asyncio
import importlib.util
import os
import sqlite3
from datetime import date
from types import SimpleNamespace

import pytest

from tests.conftest import FakeWS, cycle_rows, make_manager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def _db():
    from app.database import init_db

    run(init_db())


class FakeBot:
    """Records every outgoing message; can be told to fail."""

    def __init__(self):
        self.sent: list[tuple] = []
        self.answers: list[str] = []
        self.fail = False

    async def send_message(self, chat_id=None, text="", **kw):
        if self.fail:
            raise RuntimeError("network down")
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=len(self.sent))

    async def answer_callback_query(self, query_id, **kw):
        from app.middlewares import mark_callback_answered

        mark_callback_answered(str(query_id))
        self.answers.append(str(query_id))
        return True


# ----------------------------------------------------------------------
# 1. Invite links (students + parents)
# ----------------------------------------------------------------------


def test_invite_links_for_student_and_parent():
    from app.handlers.parent_join import (
        PARENT_JOIN_PREFIX,
        parent_invite_link,
        student_invite_link,
    )
    from app.utils import make_group_join_slug

    slug = make_group_join_slug("Kids 2")
    assert student_invite_link("MishkatBot", "Kids 2") == f"https://t.me/MishkatBot?start=join_{slug}"
    assert parent_invite_link("MishkatBot", "Kids 2") == (
        f"https://t.me/MishkatBot?start={PARENT_JOIN_PREFIX}{slug}"
    )
    # Unrestricted (Cyrillic / punctuation) group names still give valid deep links.
    link = parent_invite_link("MishkatBot", "Мишкат 8:00 даги гурух")
    payload = link.split("?start=")[1]
    assert payload.startswith("pjoin_") and len(payload) <= 64 and " " not in payload


def test_teacher_invite_keyboard_offers_both_links():
    from app.handlers.students import invite_kind_kb

    for lang in ("latn", "cyrl"):
        kb = invite_kind_kb("Kids 2", lang)
        data = [b.callback_data for row in kb.inline_keyboard for b in row]
        texts = [b.text for row in kb.inline_keyboard for b in row]
        assert data == ["stu_inv:stu:Kids 2", "stu_inv:par:Kids 2"]
        assert texts[0].startswith("🎓") and texts[1].startswith("👨‍👩‍👧")


def test_valid_full_name():
    from app.handlers.parent_join import valid_full_name

    assert valid_full_name("  Aliyev   Vali ") == "Aliyev Vali"
    assert valid_full_name("Ali") is None
    assert valid_full_name("/start") is None


def test_parent_join_request_lifecycle():
    from app.handlers.parent_join import (
        claim_parent_join_request,
        create_parent_join_request,
        get_parent_join_request,
    )

    async def scenario():
        req_id = await create_parent_join_request(
            777, "dad", "Karimov Anvar", "father", "+998901112233", "Kids 2",
            ["Karimov Ali", "Karimova Laylo"], "latn",
        )
        req = await get_parent_join_request(req_id)
        assert req["children"] == ["Karimov Ali", "Karimova Laylo"]
        assert req["status"] == "pending"
        claimed = await claim_parent_join_request(req_id, "approved")
        assert claimed and claimed["status"] == "approved"
        # A second admin pressing the button cannot approve it twice.
        assert await claim_parent_join_request(req_id, "approved") is None
        assert await claim_parent_join_request(req_id, "rejected") is None

    run(scenario())


class FakeEnrollSheets:
    def __init__(self):
        self.added: list[dict] = []
        self.links: list[tuple] = []
        self.cycle: list[tuple] = []
        self._n = 0

    def add_student(self, **kw):
        self._n += 1
        self.added.append(kw)
        return {"Talaba_ID": f"S{self._n:03d}", "F.I.O.": kw["full_name"]}

    def link_student_chat_id(self, *args):
        self.links.append(args)
        return True

    async def a_enroll_student_in_active_cycle(self, group, sid, name, _start):
        self.cycle.append((group, sid, name))

    def invalidate_all_caches(self):
        return None


def test_parent_links_multiple_children_to_own_chat():
    from app.database import get_user
    from app.handlers.parent_join import (
        approve_parent_join,
        create_parent_join_request,
        get_parent_join_request,
    )

    sheets = FakeEnrollSheets()

    async def scenario():
        req_id = await create_parent_join_request(
            9001, None, "Rahimova Dilnoza", "mother", "+998935556677", "Kids 2",
            ["Rahimov Sardor", "Rahimova Madina"], "latn",
        )
        req = await get_parent_join_request(req_id)
        created = await approve_parent_join(None, req, sheets)
        stored = await get_parent_join_request(req_id)
        user = await get_user(9001)
        return created, stored, user

    created, stored, user = run(scenario())
    assert [c["F.I.O."] for c in created] == ["Rahimov Sardor", "Rahimova Madina"]
    # Every child is an active student of the group, with the mother's data.
    for kw in sheets.added:
        assert kw["group_name"] == "Kids 2" and kw["status"] == "O'qiyapti"
        assert kw["mother_name"] == "Rahimova Dilnoza"
        assert kw["mother_phone"] == "+998935556677"
    # ...and every child is linked to the PARENT's chat id (is_parent=True).
    assert [(a[0], a[1], a[2], a[4]) for a in sheets.links] == [
        ("S001", 9001, True, "mother"),
        ("S002", 9001, True, "mother"),
    ]
    assert [c[1] for c in sheets.cycle] == ["S001", "S002"]
    assert stored["student_ids"] == "S001,S002"
    assert user["role"] == "parent"


def test_pjoin_deep_link_opens_parent_flow(monkeypatch):
    from app.handlers import parent_join, start

    seen: list[tuple] = []

    async def fake_start(message, user_id, lang, slug, state, sheets):
        seen.append((user_id, lang, slug))

    monkeypatch.setattr(parent_join, "start_parent_join", fake_start)
    handled = run(start._handle_deep_link(object(), 77, "latn", "pjoin_kids2", None, None))
    assert handled is True
    assert seen == [(77, "latn", "kids2")]


# ----------------------------------------------------------------------
# 2. Idempotent notifications
# ----------------------------------------------------------------------


def test_send_once_skips_unchanged_and_resends_changed():
    from app.notify_dedupe import send_once

    calls: list[str] = []

    def sender(label):
        async def _send():
            calls.append(label)
            return True

        return _send

    key = ("attendance", "Kids 2", "S1", "2026-12-02")

    async def scenario():
        assert await send_once(key, 55, "Bugun keldi ✅", sender("a"))
        assert await send_once(key, 55, "Bugun   keldi ✅", sender("b"))  # whitespace only
        assert await send_once(key, 55, "Bugun kelmadi ❌", sender("c"))  # content changed
        assert await send_once(key, 56, "Bugun kelmadi ❌", sender("d"))  # other chat
        assert await send_once(None, 55, "Bugun kelmadi ❌", sender("e"))  # dedupe off

    run(scenario())
    assert calls == ["a", "c", "d", "e"]


def test_failed_send_is_not_remembered():
    from app.notify_dedupe import send_once

    attempts: list[int] = []

    async def failing():
        attempts.append(1)
        return False

    async def ok():
        attempts.append(2)
        return True

    key = ("homework", "Kids 2", "", "2026-12-03")

    async def scenario():
        assert not await send_once(key, 77, "Uyga vazifa", failing)
        assert await send_once(key, 77, "Uyga vazifa", ok)
        assert await send_once(key, 77, "Uyga vazifa", ok)

    run(scenario())
    assert attempts == [1, 2]


def test_attendance_safe_send_repeated_yakunlash_sends_once():
    from app.handlers.attendance import _safe_send

    bot = FakeBot()
    key = ("attendance", "Kids 2", "S9", "2026-12-04")

    async def scenario():
        for _ in range(3):  # "✅ Yakunlash" pressed three times
            assert await _safe_send(bot, 1234, "Ali — ✅ keldi", dedupe=key)
        assert await _safe_send(bot, 1234, "Ali — ❌ kelmadi", dedupe=key)

    run(scenario())
    assert bot.sent == [(1234, "Ali — ✅ keldi"), (1234, "Ali — ❌ kelmadi")]


class FakeBroadcastSheets:
    def get_all_students(self, group_name=None, active_only=False):
        return [
            {"Talaba_ID": "S1", "F.I.O.": "Ali", "Talaba_Chat_ID": "501", "Guruh": "Kids 2",
             "Otasi_Chat_ID": "601"},
            {"Talaba_ID": "S2", "F.I.O.": "Vali", "Talaba_Chat_ID": "502", "Guruh": "Kids 2"},
        ]


def test_repeated_announcement_is_not_spammed(monkeypatch):
    from app import announcements

    monkeypatch.setattr(announcements, "get_sheets_manager", lambda: FakeBroadcastSheets())
    bot = FakeBot()
    group = {"Guruh_Nomi": "Kids 2", "Guruh_TG_Chat_ID": "-100555", "Ustoz_Chat_ID": "900"}

    async def scenario(text, day="2026-12-04"):
        return await announcements.broadcast_to_group(
            bot, group, lambda _lang: text, include_teacher=True, actor_id=1,
            dedupe=("announcement", day),
        )

    first = run(scenario("📢 Ertaga dars yo‘q"))
    n_first = len(bot.sent)
    assert n_first >= 4  # group chat + 2 students + parent + teacher
    assert first["group_chat"] == 1
    run(scenario("📢 Ertaga dars yo‘q"))  # same AI / admin announcement again
    assert len(bot.sent) == n_first
    run(scenario("📢 Ertaga dars soat 15:00 da"))  # edited -> delivered again
    assert len(bot.sent) == 2 * n_first


def test_teacher_confirmation_text_has_counts():
    from app.locales import t

    text = t("attendance_saved_instant", "latn", group="Kids 2", date="04.12.2026",
             present_count=7, absent_count=2)
    assert "✅" in text and "Yo‘qlama saqlandi" in text
    assert "📚 Guruh: <b>Kids 2</b>" in text and "📅 Sana: <b>04.12.2026</b>" in text
    assert "🟢 Kelgan: <b>7</b>" in text and "🔴 Kelmagan: <b>2</b>" in text
    cyr = t("attendance_saved_instant", "cyrl", group="Kids 2", date="04.12.2026",
            present_count=7, absent_count=2)
    assert "7" in cyr and "2" in cyr and "Kids 2" in cyr


# ----------------------------------------------------------------------
# 3. Weekly payment reminder text + card from config
# ----------------------------------------------------------------------


def test_reminder_text_no_first_lesson_phrase():
    import inspect

    from app import locales

    src = inspect.getsource(locales)
    assert "1-darsdan" not in src and "1-дарсдан" not in src
    text = locales.t("group_weekly_reminder", "latn", month="Dekabr", unpaid_count=3)
    assert text == (
        "Hurmatli talabalar! Dekabr oyi uchun to‘lovni hali amalga oshirmagan talabalar "
        "soni: <b>3 nafar</b>.\n\nTo‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi."
        "\n\nMishkat NTM Ma'muriyati"
    )
    assert "Iltimos" not in text and "Hurmat bilan" not in text


def test_card_lines_omitted_when_not_configured(monkeypatch):
    from app.config import get_payment_card
    from app.handlers import payments
    from app.locales import t

    for var in ("PAYMENT_CARD_NUMBER", "CARD_NUMBER", "PAYMENT_CARD_OWNER", "CARD_OWNER"):
        monkeypatch.delenv(var, raising=False)
    assert get_payment_card() == ("", "")
    number, owner = payments._get_payment_card_info()
    text = t("weekly_debt_student_dm", "latn", student_name="Ali", group_name="Kids 2",
             debts="Noyabr", amount="300,000", total_fee="400,000", paid="100,000",
             card_number=number, card_owner=owner)
    assert "💳" not in text and "👤" not in text and "—" not in text
    assert "\n\n\n" not in text
    assert text.rstrip().endswith(
        "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi.\n\nMishkat NTM Ma'muriyati"
    )
    assert "Umumiy oylik to‘lov: <b>400,000 so'm</b>" in text
    assert "To‘langan summa: <b>100,000 so'm</b>" in text
    assert "Qolgan qarz: <b>300,000 so'm</b>" in text


def test_card_lines_present_when_configured(monkeypatch):
    from app.handlers import payments
    from app.locales import t

    monkeypatch.setenv("PAYMENT_CARD_NUMBER", "8600 1111 2222 3333")
    monkeypatch.setenv("PAYMENT_CARD_OWNER", "Mishkat NTM")
    number, owner = payments._get_payment_card_info()
    text = t("weekly_debt_student_dm", "latn", student_name="Ali", group_name="Kids 2",
             debts="Noyabr", amount="300,000", card_number=number, card_owner=owner)
    assert "<code>8600 1111 2222 3333</code>" in text
    assert "<b>Mishkat NTM</b>" in text


# ----------------------------------------------------------------------
# 4. Attendance save never shows a false error + instant callbacks
# ----------------------------------------------------------------------


class SideEffectsExplodeSheets:
    async def a_save_attendance_for_date(self, *a, **k):
        return {"cycle_title": "12.11 - 10.12 (Sikl #3)", "was_unmarked": True,
                "lesson_count": 5, "lessons_limit": 8, "lesson_number": 5}

    async def a_get_group(self, *_a):
        raise RuntimeError("Sheets quota exceeded after write")

    def get_group(self, *_a):
        raise RuntimeError("Sheets quota exceeded after write")


def test_attendance_success_even_when_side_effects_fail(monkeypatch):
    from app.handlers import attendance

    monkeypatch.setattr(attendance, "get_sheets_manager", lambda: SideEffectsExplodeSheets())
    monkeypatch.setattr(attendance, "_get_existing_attendance_for_date_sync", lambda *a: {})
    shown: list[str] = []

    async def on_saved(text):
        shown.append(text)

    result = run(attendance.submit_attendance(
        FakeBot(), 42, "Ustoz", "latn", "Kids 2", date(2026, 12, 2),
        {"S1": "✅", "S2": "✅", "S3": "❌"}, on_saved=on_saved,
    ))
    assert result["ok"] is True
    assert len(shown) == 1 and "Yo‘qlama saqlandi" in shown[0]
    assert "🟢 Kelgan: <b>2</b>" in shown[0] and "🔴 Kelmagan: <b>1</b>" in shown[0]
    assert "Kechirasiz" not in shown[0]


def test_attendance_on_saved_failure_does_not_fail_save(monkeypatch):
    from app.handlers import attendance

    monkeypatch.setattr(attendance, "get_sheets_manager", lambda: SideEffectsExplodeSheets())
    monkeypatch.setattr(attendance, "_get_existing_attendance_for_date_sync", lambda *a: {})

    async def broken_on_saved(_text):
        raise RuntimeError("message is not modified")

    result = run(attendance.submit_attendance(
        FakeBot(), 42, "Ustoz", "latn", "Kids 2", date(2026, 12, 2), {"S1": "✅"},
        on_saved=broken_on_saved,
    ))
    assert result["ok"] is True


def _fake_callback(qid="q1"):
    from aiogram.types import CallbackQuery, Chat, Message, User

    user = User(id=5, is_bot=False, first_name="T")
    msg = Message(message_id=1, date=0, chat=Chat(id=5, type="private"), text="x")
    return CallbackQuery(id=qid, from_user=user, chat_instance="ci", message=msg, data="noop")


def test_callback_auto_answered_while_slow_handler_runs():
    from app import middlewares

    mw = middlewares.CallbackAutoAnswerMiddleware()
    bot = FakeBot()
    seen_during: list[int] = []

    async def slow_handler(_event, _data):
        await asyncio.sleep(middlewares.AUTO_ANSWER_DELAY + 0.3)
        seen_during.append(len(bot.answers))
        return "done"

    out = run(mw(slow_handler, _fake_callback("q-slow"), {"bot": bot}))
    assert out == "done"
    assert seen_during == [1]  # spinner stopped BEFORE the handler finished
    assert bot.answers == ["q-slow"]  # and never answered twice


def test_callback_answered_when_handler_raises():
    from app import middlewares

    mw = middlewares.CallbackAutoAnswerMiddleware()
    bot = FakeBot()

    async def boom(_event, _data):
        raise ValueError("handler bug")

    with pytest.raises(ValueError):
        run(mw(boom, _fake_callback("q-boom"), {"bot": bot}))
    assert bot.answers == ["q-boom"]


def test_second_callback_answer_becomes_message():
    from aiogram.methods import AnswerCallbackQuery

    from app import middlewares

    guard = middlewares.CallbackAnswerGuardRequestMiddleware()
    bot = FakeBot()
    forwarded: list[str] = []
    middlewares._CALLBACK_REGISTRY["q-late"] = [None, 321, 10**9]

    async def make_request(_bot, method):
        forwarded.append(method.callback_query_id)
        return True

    async def scenario():
        assert await guard(make_request, bot, AnswerCallbackQuery(callback_query_id="q-late"))
        assert await guard(make_request, bot, AnswerCallbackQuery(
            callback_query_id="q-late", text="Guruh topilmadi", show_alert=True))
        assert await guard(make_request, bot, AnswerCallbackQuery(
            callback_query_id="q-late", text="⏳"))

    run(scenario())
    assert forwarded == ["q-late"]  # Telegram only sees the first answer
    assert bot.sent == [(321, "Guruh topilmadi")]


def test_ai_function_declarations_are_cached():
    from app import ai_assistant

    if not hasattr(ai_assistant, "_function_declarations"):
        pytest.skip("AI tools not available")
    try:
        first = ai_assistant._function_declarations("admin")
    except Exception as exc:  # google-genai missing in a minimal env
        pytest.skip(f"genai unavailable: {exc}")
    assert ai_assistant._function_declarations("admin") is first


# ----------------------------------------------------------------------
# 5. Year-end rollover
# ----------------------------------------------------------------------


def _rollover_manager(kids_group):
    group_tab = FakeWS(
        "Кидс 2_2026",
        cycle_rows("12.11 - 10.12 (Sikl #3)", ["12.11", "15.11"],
                   [("S1", "Ali", ["✅", "❌"]), ("S2", "Vali", ["✅", "✅"])]),
    )
    group_tab.id = 11
    kassa = FakeWS("Kassa_2026", [["Sana", "Talaba", "Summa"], ["01.12.2026", "Ali", "300000"]])
    kassa.id = 12
    base = FakeWS("Baza_Talabalar", [["Talaba_ID"]])
    base.id = 13
    sm = make_manager([group_tab, kassa, base], kids_group)
    sm._created_titles = set()
    sm._tab_list_cache = None
    sm.archived = []
    sm._schedule_annual_archive = lambda g, y: sm.archived.append((g, y))
    reserve = {"Guruh_Nomi": "Zahira guruhi"}
    sm.get_all_groups = lambda: [dict(kids_group, Ustoz_ID="T1", Kunlik_Dars_Soni="1"), reserve]
    sm.get_all_students = lambda group_name=None, active_only=False: [
        {"Talaba_ID": "S1", "F.I.O.": "Ali", "Status": "O'qiyapti", "Qarzdor_Oylar": "12.10 - 08.11 (Sikl #2)"},
        {"Talaba_ID": "S2", "F.I.O.": "Vali", "Status": "O'qiyapti", "Qarzdor_Oylar": ""},
    ]
    return sm


def test_year_rollover_creates_new_tabs_and_hides_old(kids_group):
    sm = _rollover_manager(kids_group)
    ss = sm._fake_ss
    result = sm.rollover_year(2027)

    assert result["errors"] == []
    assert result["created"] == ["Кидс 2_2027"]
    assert "Zahira guruhi_2027" not in ss.sheets
    new_ws = ss.sheets["Кидс 2_2027"]
    values = new_ws.get_all_values()
    assert values[0][0] == "🔁 2026 → 2027 o'tkazma"
    flat = [c for r in values for c in r]
    assert "Chor, Shan" in flat and "Chor 16:30, Shan 13:30" in flat  # schedule
    assert ["S1", "Ali", "O'qiyapti", "12.10 - 08.11 (Sikl #2)"] in values  # open balance
    assert ["S2", "Vali", "O'qiyapti", "0"] in values
    assert "Кидс 2_2026" in flat  # where the running cycle lives
    assert result["students"] == 2
    # Carry-forward block is invisible to the cycle parser.
    assert sm.parse_cycles_from_sheet(new_ws) == []
    # Annual sheet counterpart with the same header row.
    assert result["annual_created"] == ["Kassa_2027"]
    assert ss.sheets["Kassa_2027"].rows[0] == ["Sana", "Talaba", "Summa"]
    # Every _2026 tab hidden via updateSheetProperties.
    hide = [r["updateSheetProperties"] for r in ss.requests if "updateSheetProperties" in r]
    assert {h["properties"]["sheetId"] for h in hide} == {11, 12}
    assert all(h["properties"]["hidden"] is True and h["fields"] == "hidden" for h in hide)
    assert ss.sheets["Кидс 2_2026"].isSheetHidden and ss.sheets["Kassa_2026"].isSheetHidden
    assert not getattr(ss.sheets["Кидс 2_2027"], "isSheetHidden", False)
    # Old data is untouched and still readable (hidden != deleted).
    assert sm.parse_cycles_from_sheet(ss.sheets["Кидс 2_2026"])[0]["cycle_number"] == 3
    assert sm.archived == [("Кидс 2", 2027)]


def test_year_rollover_is_idempotent(kids_group):
    sm = _rollover_manager(kids_group)
    ss = sm._fake_ss
    sm.rollover_year(2027)
    rows_before = [list(r) for r in ss.sheets["Кидс 2_2027"].rows]
    n_requests = len(ss.requests)
    again = sm.rollover_year(2027)
    assert again["created"] == [] and again["existing"] == ["Кидс 2_2027"]
    assert again["annual_created"] == [] and again["hidden"] == []
    assert again["students"] == 0
    assert ss.sheets["Кидс 2_2027"].rows == rows_before
    assert len(ss.requests) == n_requests


def test_year_rollover_job_scheduled_jan_1_0005_tashkent():
    from app import scheduler

    sched = scheduler.setup_scheduler(FakeBot())
    job = sched.get_job("year_end_rollover")
    assert job is not None
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert (fields["month"], fields["day"], fields["hour"], fields["minute"]) == ("1", "1", "0", "5")
    assert str(job.trigger.timezone) == "Asia/Tashkent"


def test_rollover_report_and_target_year():
    from app.handlers.menus import rollover_target_year
    from app.scheduler import format_rollover_report

    assert rollover_target_year(date(2026, 12, 4)) == 2027
    assert rollover_target_year(date(2027, 1, 1)) == 2027
    text = format_rollover_report({"old_year": 2026, "new_year": 2027, "created": ["a"],
                                   "existing": [], "annual_created": ["k"], "hidden": ["x", "y"],
                                   "students": 9, "errors": []})
    assert "2026 → 2027" in text and "<b>9</b>" in text and "✅" in text
    bad = format_rollover_report({"old_year": 2026, "new_year": 2027, "errors": ["<boom>"]})
    assert "&lt;boom&gt;" in bad


def test_admin_rollover_button_runs_and_reports(monkeypatch):
    from app import scheduler
    from app.handlers import menus

    calls: list[tuple] = []

    async def fake_run(bot, new_year, notify=True):
        calls.append((new_year, notify))
        return {"old_year": new_year - 1, "new_year": new_year, "created": ["G_2027"],
                "existing": [], "annual_created": [], "hidden": ["G_2026"], "students": 4,
                "errors": []}

    async def is_admin(_uid):
        return True

    monkeypatch.setattr(scheduler, "run_year_rollover", fake_run)
    monkeypatch.setattr(menus, "_is_admin", is_admin)
    answers: list[str] = []

    async def cb_answer(text=None, **_kw):
        answers.append(text or "")

    async def msg_answer(text, **_kw):
        answers.append(text)

    async def edit_text(text, **_kw):
        answers.append(text)

    message = SimpleNamespace(answer=msg_answer, edit_text=edit_text)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=1), data="yr_roll:go:2027", message=message, answer=cb_answer
    )
    run(menus.cb_year_rollover(callback))
    assert calls == [(2027, False)]
    assert any("2026 → 2027" in a for a in answers)


# ----------------------------------------------------------------------
# 6. Interactive backup HTML
# ----------------------------------------------------------------------


def _load_backup():
    spec = importlib.util.spec_from_file_location("backup_mod", os.path.join(ROOT, "backup.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SHEETS_DATA = {
    "Baza_Talabalar": (
        ["Talaba_ID", "F.I.O.", "Guruh", "Talaba_Tel", "Otasi_FIO", "Otasi_Tel", "Status", "Qarzdor_Oylar"],
        [
            ["S1", "Ali <b>Valiyev</b>", "Kids 1", "+998901", "Vali", "+998902", "O'qiyapti", "1"],
            ["S2", "Bobur Karimov", "Kids 2", "+998903", "", "", "O'qiyapti", "0"],
            ["S3", "Old Student", "Kids 2", "", "", "", "Zaxirada", "0"],
        ],
    ),
    "Guruhlar": (
        ["Guruh_Nomi", "Ustoz_ID", "Oylik_Tolov_Summa", "Oylik_Dars_Soni", "Otilgan_Dars_Hisoblagich"],
        [["Kids 1", "T1", "300000", "12", "4"], ["Kids 2", "T1", "300000", "12", "6"]],
    ),
    "Ustozlar": (["Ustoz_ID", "F.I.O.", "Telefon", "TG_Username"], [["T1", "Aziza Opa", "+99890", "@aziza"]]),
}


def test_backup_html_has_five_clickable_cards_and_search():
    backup = _load_backup()
    payments = [{"date": "01.12.2026", "who": "Admin", "action": "✅ To'lov tasdiqlandi",
                 "target": "Bobur Karimov", "amount": 300000, "details": ""}]
    page = backup.build_html_report(SHEETS_DATA, "04.12.2026 21:00", payments=payments)

    for sec, label in (("students", "👥 Faol talabalar"), ("debtors", "⚠️ Qarzdorlar"),
                       ("groups", "📚 Guruhlar"), ("teachers", "👨‍🏫 Ustozlar"),
                       ("payments", "💳 To‘lovlar")):
        assert f"data-target='{sec}'" in page  # clickable card
        assert f"id='sec-{sec}'" in page  # the section it opens
        assert label in page
    assert "<script>" in page and "addEventListener('click'" in page
    assert 'id="q"' in page and "addEventListener('input'" in page  # instant search
    assert "data-search=" in page
    assert "http://" not in page and "https://" not in page  # fully offline, single file
    assert "Mishkat Nodavlat Ta'lim Muassasasi!" in page
    # Escaping: sheet content can never inject markup.
    assert "Ali <b>Valiyev</b>" not in page and "Ali &lt;b&gt;Valiyev&lt;/b&gt;" in page


def test_backup_view_counts():
    backup = _load_backup()
    report = backup.compute_report_from_raw(SHEETS_DATA)
    view = backup.build_backup_view(SHEETS_DATA, report, payments=[
        {"date": "1", "who": "A", "action": "✅ To'lov tasdiqlandi", "target": "x", "amount": 300000, "details": ""},
        {"date": "2", "who": "A", "action": "↩️ To'lov qaytarildi", "target": "x", "amount": 100000, "details": ""},
    ])
    assert len(view["students"]) == 2  # only active ones
    assert len(view["debtors"]) == 1 and view["total_debt"] == 300000
    assert len(view["groups"]) == 2
    assert view["teachers"][0]["groups"] == ["Kids 1", "Kids 2"]
    assert view["payments_total"] == 200000


def test_backup_reads_payments_from_bot_db(tmp_path):
    backup = _load_backup()
    db = tmp_path / "bot.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, created_at TEXT, actor_id INTEGER,"
                 " actor_name TEXT, actor_role TEXT, action TEXT, target TEXT, amount INTEGER, details TEXT)")
    conn.execute("INSERT INTO audit_logs (created_at, actor_name, action, target, amount, details) VALUES"
                 " ('01.12.2026 10:00', 'Admin', '✅ To''lov tasdiqlandi', 'Ali', 300000, '')")
    conn.execute("INSERT INTO audit_logs (created_at, actor_name, action, target, amount, details) VALUES"
                 " ('01.12.2026 11:00', 'Admin', '🗑 Talaba o''chirildi', 'Vali', NULL, '')")
    conn.commit()
    conn.close()
    rows = backup.load_payments_from_db(str(db))
    assert [r["target"] for r in rows] == ["Ali"] and rows[0]["amount"] == 300000
    assert backup.load_payments_from_db(str(tmp_path / "missing.db")) == []


def test_backup_empty_data_still_renders():
    backup = _load_backup()
    page = backup.build_html_report({}, "04.12.2026 21:00")
    assert "Hamma to‘lagan" in page and "data-target='payments'" in page


# ----------------------------------------------------------------------
# Roles: Admin / Ustoz menus (no Rahbar)
# ----------------------------------------------------------------------


def _labels(kb):
    return [b.text for row in kb.keyboard for b in row]


@pytest.mark.parametrize("lang", ["latn", "cyrl"])
def test_role_menus(lang):
    from app.keyboards import admin_more_menu_kb, get_main_menu_kb
    from app.locales import t

    teacher = _labels(get_main_menu_kb("teacher", lang))
    admin = _labels(get_main_menu_kb("admin", lang))
    assert t("menu_teacher_attendance", lang) in teacher
    assert t("menu_admin_attendance", lang) in admin
    assert t("menu_teacher_payments", lang) in teacher
    assert t("menu_announcement", lang) not in teacher
    assert t("menu_year_rollover", lang) in _labels(admin_more_menu_kb(lang))
    assert t("menu_year_rollover", lang) not in teacher


def test_rollover_button_is_a_main_menu_escape():
    from app.locales import t
    from app.middlewares import MAIN_MENU_BUTTONS

    assert t("menu_year_rollover", "latn") in MAIN_MENU_BUTTONS
    assert t("menu_year_rollover", "cyrl") in MAIN_MENU_BUTTONS


def test_teacher_cannot_run_rollover(monkeypatch):
    from app.handlers import menus

    async def not_admin(_uid):
        return False

    monkeypatch.setattr(menus, "_is_admin", not_admin)
    answers: list = []

    async def cb_answer(*a, **k):
        answers.append("answered")

    callback = SimpleNamespace(from_user=SimpleNamespace(id=42), data="yr_roll:go:2027",
                               message=None, answer=cb_answer)
    run(menus.cb_year_rollover(callback))
    assert answers == ["answered"]


# ----------------------------------------------------------------------
# Teacher signature: never "Hurmat bilan" next to "Guruh ustozi"
# ----------------------------------------------------------------------


@pytest.mark.parametrize("lang,label", [("latn", "Guruh ustozi: Aziza Opa"), ("cyrl", "Гуруҳ устози: Aziza Opa")])
def test_teacher_signature_has_no_hurmat_bilan(lang, label):
    from app.announcements import TEACHER_SIGNATURE
    from app.debt_view import teacher_signature
    from app.locales import t

    assert TEACHER_SIGNATURE[lang].format(teacher_name="Aziza Opa") == label
    assert teacher_signature("Aziza Opa", lang) == label
    progress = t("group_lesson_progress", lang, group_name="Kids 2", cycle_title="Sikl #3",
                 lesson_num=5, total_lessons=8, date_str="04.12.2026",
                 optional_topic_line="", teacher_name="Aziza Opa")
    assert progress.rstrip().endswith(label)
    for bad in ("Hurmat bilan", "Ҳурмат билан"):
        assert bad not in progress and bad not in label


def test_no_teacher_signed_template_contains_hurmat_bilan():
    import re

    for fname in ("app/locales.py", "app/announcements.py", "app/debt_view.py",
                  "app/handlers/attendance.py", "app/scheduler.py"):
        src = open(os.path.join(ROOT, fname), encoding="utf-8").read()
        assert not re.search(r"(Hurmat bilan|Ҳурмат билан),?\s*(\\n)?\s*(guruh ustozi|гуруҳ устози)", src, re.I)
        assert not re.search(r"(Hurmat bilan|Ҳурмат билан),\\n\"\s*\"(Guruh ustozi|Гуруҳ устози)", src)
