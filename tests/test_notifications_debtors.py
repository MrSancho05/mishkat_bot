"""
Outbound notification audit + Qarzdorlar redesign:

- "✅ Yakunlash" reliably posts the lesson summary to the linked Telegram
  group AND notifies students / parents (even when the Sheets row has no chat
  id, when names contain '<' / '&', or when optional lookups fail);
- unchanged re-clicks are not re-sent, changed content is;
- homework / topic / announcement / payment reminder senders deliver and log;
- the shared safety middleware: flood retry, HTML fallback, long-text split;
- 💳 QARZDOR TALABALAR RO‘YXATI cards, totals, blank lines and pagination.
"""

import asyncio
import logging
import re
from datetime import date
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import SendMessage


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(scope="module", autouse=True)
def _db():
    from app.database import init_db

    run(init_db())


class RecBot:
    """Fake bot: records sends; can reject HTML like Telegram does."""

    def __init__(self, reject_html_with=None):
        self.sent: list[dict] = []
        self.reject_html_with = reject_html_with

    async def send_message(self, chat_id=None, text="", reply_markup=None, parse_mode=None, **kw):
        if self.reject_html_with and parse_mode == "HTML" and self.reject_html_with in text:
            raise TelegramBadRequest(
                method=SendMessage(chat_id=chat_id, text=text),
                message="Bad Request: can't parse entities: unsupported start tag",
            )
        self.sent.append({"chat_id": chat_id, "text": text, "parse_mode": parse_mode})
        return SimpleNamespace(message_id=len(self.sent))

    def to(self, chat_id):
        return [m for m in self.sent if m["chat_id"] == chat_id]


# ----------------------------------------------------------------------
# Attendance -> group chat + students + parents
# ----------------------------------------------------------------------

GROUP_CHAT = -1001234567890


class AttendanceSheets:
    def __init__(self, group_name, chat_in_sheet=True):
        self.group = {
            "Guruh_Nomi": group_name,
            "Guruh_TG_Chat_ID": str(GROUP_CHAT) if chat_in_sheet else "",
            "Ustoz_Chat_ID": "",
            "Oylik_Dars_Soni": "8",
            "Otilgan_Dars_Hisoblagich": "4",
        }
        self.students = [
            {"Talaba_ID": "S1", "F.I.O.": "Ali <Valiyev>", "Guruh": group_name,
             "Talaba_Chat_ID": "501", "Otasi_Chat_ID": "601", "Otasi_FIO": "Vali",
             "Status": "O'qiyapti"},
            {"Talaba_ID": "S2", "F.I.O.": "Bobur & Co", "Guruh": group_name,
             "Talaba_Chat_ID": "502", "Status": "O'qiyapti"},
        ]

    async def a_save_attendance_for_date(self, *a, **k):
        return {"cycle_title": "12.11 - 10.12 (Sikl #3)", "was_unmarked": True,
                "lesson_count": 5, "lessons_limit": 8, "lesson_number": 5}

    async def a_get_group(self, _name):
        return dict(self.group)

    def get_group(self, _name):
        return dict(self.group)

    def get_all_students(self, *a, **k):
        return [dict(s) for s in self.students]

    def get_debtors(self, *_a):
        return []


@pytest.fixture
def attendance_env(monkeypatch):
    from app.handlers import attendance

    def setup(group_name, chat_in_sheet=True, topic="Kasrlar <1/2>", fail_debts=False):
        sheets = AttendanceSheets(group_name, chat_in_sheet)
        monkeypatch.setattr(attendance, "get_sheets_manager", lambda: sheets)
        monkeypatch.setattr(attendance, "_get_existing_attendance_for_date_sync", lambda *a: {})

        async def topic_lookup(*_a):
            return {"topic": topic} if topic else None

        async def teacher_name(*_a, **_k):
            return "Aziza Opa"

        async def debts(*_a, **_k):
            if fail_debts:
                raise RuntimeError("Sheets 503")
            return {}

        async def admins():
            return [999]

        async def save_report(_payload):
            return 1

        monkeypatch.setattr(attendance, "_get_silent_lesson_topic", topic_lookup)
        monkeypatch.setattr(attendance, "_resolve_teacher_name", teacher_name)
        monkeypatch.setattr(attendance, "compute_debt_details_map", debts)
        monkeypatch.setattr(attendance, "_get_all_admin_ids", admins)
        monkeypatch.setattr(attendance, "_save_attendance_report", save_report)
        return sheets

    return setup


def _submit(bot, group_name, marks, day=date(2026, 12, 2)):
    from app.handlers import attendance

    return run(attendance.submit_attendance(bot, 42, "Aziza Opa", "latn", group_name, day, marks))


def test_yakunlash_sends_group_summary_students_and_parents(attendance_env):
    attendance_env("Notif A")
    bot = RecBot()
    result = _submit(bot, "Notif A", {"S1": "✅", "S2": "❌"})

    assert result["ok"] is True and result["group_chat_sent"] is True
    group_msgs = bot.to(GROUP_CHAT)
    assert len(group_msgs) == 1
    summary = group_msgs[0]["text"]
    assert "Dars yakunlandi" in summary and "<b>Notif A</b>" in summary
    assert "5-dars" in summary and "02.12.2026" in summary
    assert "Kasrlar &lt;1/2&gt;" in summary  # dynamic values escaped
    assert summary.rstrip().endswith("Guruh ustozi: Aziza Opa")
    assert "Ali" not in summary  # never student names in the group
    assert len(bot.to(501)) == 1 and len(bot.to(502)) == 1  # students
    assert len(bot.to(601)) == 1  # parent
    assert "Ali &lt;Valiyev&gt;" in bot.to(501)[0]["text"]
    assert result["students_sent"] == 2 and result["parents_sent"] == 1
    assert len(bot.to(999)) == 1  # admin report


def test_unchanged_reclick_not_resent_but_changed_marks_are(attendance_env):
    attendance_env("Notif B")
    bot = RecBot()
    _submit(bot, "Notif B", {"S1": "✅", "S2": "❌"})
    n = len(bot.sent)
    _submit(bot, "Notif B", {"S1": "✅", "S2": "❌"})  # same "✅ Yakunlash" again
    assert len(bot.sent) == n
    _submit(bot, "Notif B", {"S1": "✅", "S2": "✅"})  # S2 corrected to present
    new = bot.sent[n:]
    targets = {m["chat_id"] for m in new}
    assert 502 in targets  # the changed student is notified
    assert 501 not in targets and GROUP_CHAT not in targets  # unchanged ones are not


def test_group_summary_uses_sqlite_link_when_sheet_has_no_chat_id(attendance_env):
    from app.database import set_group_tg_chat_id

    attendance_env("Notif C", chat_in_sheet=False)
    run(set_group_tg_chat_id("Notif C", str(GROUP_CHAT)))
    bot = RecBot()
    result = _submit(bot, "Notif C", {"S1": "✅"})
    assert result["group_chat_sent"] is True
    assert len(bot.to(GROUP_CHAT)) == 1


def test_group_link_found_despite_name_spelling_drift(attendance_env):
    from app.database import set_group_tg_chat_id

    attendance_env("Notif  D", chat_in_sheet=False)  # double space in Sheets
    run(set_group_tg_chat_id("notif d", "-100777"))
    bot = RecBot()
    _submit(bot, "Notif  D", {"S1": "✅"})
    assert len(bot.to(-100777)) == 1


def test_group_summary_sent_even_if_debt_lookup_fails(attendance_env):
    attendance_env("Notif E", fail_debts=True)
    bot = RecBot()
    result = _submit(bot, "Notif E", {"S1": "✅", "S2": "❌"})
    assert result["ok"] and result["group_chat_sent"]
    assert len(bot.to(GROUP_CHAT)) == 1 and len(bot.to(501)) == 1


def test_missing_group_link_is_logged_not_silent(attendance_env, caplog):
    attendance_env("Notif F", chat_in_sheet=False)
    bot = RecBot()
    with caplog.at_level(logging.WARNING):
        result = _submit(bot, "Notif F", {"S1": "✅"})
    assert result["ok"] and result["group_chat_sent"] is False
    assert any("no Telegram group linked" in r.getMessage() for r in caplog.records)
    assert len(bot.to(501)) == 1  # students still notified


# ----------------------------------------------------------------------
# Shared sender: HTML fallback, flood retry, logging
# ----------------------------------------------------------------------


def test_deliver_message_falls_back_to_plain_text_on_bad_html():
    from app.scheduler import deliver_message

    bot = RecBot(reject_html_with="<x>")
    ok = run(deliver_message(bot, 5, "<b>Salom</b> <x> &amp; do‘stlar"))
    assert ok
    assert bot.sent == [{"chat_id": 5, "text": "Salom <x> & do‘stlar", "parse_mode": None}]


def test_deliver_message_retries_flood_limit(monkeypatch):
    from app import scheduler

    calls = []

    class FloodBot:
        async def send_message(self, **kw):
            calls.append(kw["chat_id"])
            if len(calls) == 1:
                raise TelegramRetryAfter(
                    method=SendMessage(chat_id=1, text="x"), message="flood", retry_after=0
                )
            return True

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(scheduler.asyncio, "sleep", no_sleep)
    assert run(scheduler.deliver_message(FloodBot(), 7, "hi")) is True
    assert calls == [7, 7]


def test_deliver_message_logs_blocked_user(caplog):
    from aiogram.exceptions import TelegramForbiddenError

    from app.scheduler import deliver_message

    class BlockedBot:
        async def send_message(self, **kw):
            raise TelegramForbiddenError(method=SendMessage(chat_id=1, text="x"),
                                         message="bot was blocked by the user")

    with caplog.at_level(logging.WARNING):
        assert run(deliver_message(BlockedBot(), 88, "hi", tag="[TEST]")) is False
    assert any("88" in r.getMessage() and "[TEST]" in r.getMessage() for r in caplog.records)


def test_safety_middleware_html_fallback_and_long_split():
    from app.middlewares import OutboundMessageSafetyRequestMiddleware, split_message_text

    mw = OutboundMessageSafetyRequestMiddleware()
    seen: list[SendMessage] = []

    async def make_request(_bot, method):
        if method.parse_mode == "HTML" and "<broken" in method.text:
            raise TelegramBadRequest(method=method, message="Bad Request: can't parse entities")
        seen.append(method)
        return True

    run(mw(make_request, None, SendMessage(chat_id=1, text="<b>Ali</b> <broken", parse_mode="HTML")))
    assert seen[-1].parse_mode is None and seen[-1].text == "Ali <broken"

    seen.clear()
    long_text = "\n\n".join(f"<b>{i}.</b> " + "x" * 300 for i in range(40))
    run(mw(make_request, None, SendMessage(chat_id=2, text=long_text, parse_mode="HTML")))
    assert len(seen) >= 3 and all(len(m.text) <= 4096 for m in seen)
    assert "".join(m.text for m in seen).count("<b>") == 40  # nothing lost
    assert split_message_text("short") == ["short"]


# ----------------------------------------------------------------------
# Homework / topic / announcement / payment reminder senders
# ----------------------------------------------------------------------


class BroadcastSheets:
    def __init__(self, group):
        self.group = group

    def get_all_students(self, group_name=None, active_only=False):
        return [{"Talaba_ID": "H1", "F.I.O.": "Ali", "Talaba_Chat_ID": "701",
                 "Otasi_Chat_ID": "801", "Guruh": self.group["Guruh_Nomi"], "Status": "O'qiyapti"}]

    async def a_get_group(self, _name):
        return dict(self.group)

    def get_group(self, _name):
        return dict(self.group)

    def get_all_groups(self):
        return [dict(self.group)]


@pytest.mark.parametrize("mode,entity", [("homework", "homework"), ("general", "announcement")])
def test_homework_and_announcement_reach_group_students_parents(monkeypatch, mode, entity):
    from app import announcements

    group = {"Guruh_Nomi": f"Bc {mode}", "Guruh_TG_Chat_ID": "-100900", "Ustoz_Chat_ID": ""}
    monkeypatch.setattr(announcements, "get_sheets_manager", lambda: BroadcastSheets(group))
    bot = RecBot()

    async def scenario(text):
        return await announcements.broadcast_to_group(
            bot, group, lambda _l: text, dedupe=(entity, "2026-12-04"))

    counts = run(scenario("📚 Uyga vazifa: 12-mashq <a&b>"))
    assert counts["group_chat"] == 1 and counts["students"] == 1 and counts["parents"] == 1
    assert {m["chat_id"] for m in bot.sent} == {-100900, 701, 801}
    run(scenario("📚 Uyga vazifa: 12-mashq <a&b>"))  # AI / button repeat
    assert len(bot.sent) == 3


def test_execute_announcement_escapes_and_reports(monkeypatch):
    from app import announcements

    group = {"Guruh_Nomi": "Bc exec", "Guruh_TG_Chat_ID": "-100901", "Ustoz_Chat_ID": ""}
    monkeypatch.setattr(announcements, "get_sheets_manager", lambda: BroadcastSheets(group))

    async def resolve(_names):
        return [dict(group)]

    monkeypatch.setattr(announcements, "_resolve_groups", resolve)
    bot = RecBot()
    result = run(announcements.execute_announcement(
        bot, 1, "Admin", "", ["Bc exec"], "Ertaga <b>dars</b> & imtihon", mode="general"))
    assert result["delivered"] >= 3
    group_text = bot.to(-100901)[0]["text"]
    assert "&lt;b&gt;dars&lt;/b&gt; &amp; imtihon" in group_text


def test_topic_publish_reaches_group_and_students(monkeypatch):
    from app.database import save_lesson_topic
    from app.handlers import schedule

    group = {"Guruh_Nomi": "Topic G", "Guruh_TG_Chat_ID": "", "Ustoz_Chat_ID": ""}
    monkeypatch.setattr(schedule, "get_sheets_manager", lambda: BroadcastSheets(group))

    async def link():
        from app.database import set_group_tg_chat_id

        await set_group_tg_chat_id("Topic G", "-100902")
        import inspect

        params = inspect.signature(save_lesson_topic).parameters
        kwargs = {k: v for k, v in {
            "group_name": "Topic G", "lesson_date": "02.12.2026", "topic": "Kasrlar <1>",
            "teacher_id": 42, "teacher_name": "Aziza Opa"}.items() if k in params}
        await save_lesson_topic(**kwargs)

    run(link())
    bot = RecBot()
    published, sent = run(schedule.publish_group_topics(bot, "Topic G", actor_user_id=42))
    assert published >= 1 and sent >= 2
    assert len(bot.to(-100902)) == 1 and "Kasrlar &lt;1&gt;" in bot.to(-100902)[0]["text"]
    assert len(bot.to(701)) == 1


def test_weekly_group_payment_reminder_sends(monkeypatch):
    from app import scheduler

    sent = []

    async def fake_send(bot, group, text, **kw):
        sent.append((group["Guruh_Nomi"], text, kw.get("tag")))
        return True

    async def state(_g):
        return {"initial_sent": 1, "last_weekly_iso_week": ""}

    async def unpaid(*_a):
        return 3

    async def mark(*_a, **_k):
        return None

    async def claim(_g, _w):
        return True, ""

    monkeypatch.setattr(scheduler, "claim_group_weekly_reminder", claim)

    group = {"Guruh_Nomi": "Pay G", "Guruh_TG_Chat_ID": "-100903"}
    monkeypatch.setattr(scheduler, "send_group_chat_message", fake_send)
    monkeypatch.setattr(scheduler, "get_group_reminder_state", state)
    monkeypatch.setattr(scheduler, "_count_unpaid_active_students", unpaid)
    for name in ("mark_group_weekly_sent", "set_group_weekly_sent", "update_group_reminder_state"):
        if hasattr(scheduler, name):
            monkeypatch.setattr(scheduler, name, mark)
    monkeypatch.setattr(scheduler, "get_sheets_manager", lambda: SimpleNamespace(get_group=lambda _n: group))
    ok = run(scheduler.maybe_send_group_weekly_reminder(RecBot(), "Pay G", group=group))
    assert ok is True and len(sent) == 1
    text = sent[0][1]
    assert "<b>3 nafar</b>" in text and "o‘z vaqtida" in text and "1-darsdan" not in text


# ----------------------------------------------------------------------
# 💳 Qarzdorlar
# ----------------------------------------------------------------------


def _entries(n, amount=300000):
    return [
        {"name": f"Talaba {i} <x>", "group": "Kids & 2", "period": "12.11 - 10.12 (Sikl #3)",
         "amount": amount, "phone": "+998901112233" if i % 2 else ""}
        for i in range(1, n + 1)
    ]


@pytest.mark.parametrize("lang", ["latn", "cyrl"])
def test_debtor_cards_layout(lang):
    from app.handlers.payments import build_debtor_card_pages

    pages = build_debtor_card_pages(_entries(2), lang)
    assert len(pages) == 1
    page = pages[0]
    if lang == "latn":
        assert page.startswith("💳 <b>QARZDOR TALABALAR RO‘YXATI</b>\n\n")
        assert "👥 Jami qarzdorlar: <b>2 nafar</b>" in page
        assert "💰 Umumiy qarz: <b>600,000 so'm</b>" in page
        assert "📞 Tel: Kiritilmagan" in page
    else:
        assert "ҚАРЗДОР ТАЛАБАЛАР РЎЙХАТИ" in page and "<b>2 нафар</b>" in page
        assert "Киритилмаган" in page
    assert "━━━━━━━━━━━━━━━━━━━━" in page
    cards = page.split("━━━━━━━━━━━━━━━━━━━━")[1].strip().split("\n\n")
    assert len(cards) == 3  # group header, then one blank line between students
    assert cards[0].startswith("📚 <b>Kids &amp; 2</b> · ") and "600,000 " in cards[0]
    first = cards[1].split("\n")
    assert first[0] == "<b>1.</b> 👤 <b>Talaba 1 &lt;x&gt;</b>"
    assert "12.11 - 10.12 (Sikl #3)" in first[1]
    assert "<b>300,000 " in first[2]
    assert "+998901112233" in first[3]
    assert len(first) == 4  # name, month, debt, phone: each on its own line


def test_debtor_cards_paginate_under_telegram_limit():
    from app.handlers.payments import build_debtor_card_pages

    entries = _entries(120, amount=150000)
    pages = build_debtor_card_pages(entries, "latn")
    assert len(pages) > 1
    assert all(len(p) < 4096 for p in pages)
    numbers = [int(n) for p in pages for n in re.findall(r"<b>(\d+)\.</b> 👤", p)]
    assert numbers == list(range(1, 121))  # nobody lost or duplicated
    assert "<b>120 nafar</b>" in pages[0] and "18,000,000 so'm" in pages[0]
    assert "davomi, 2-sahifa" in pages[1]
    assert not any("\n\n\n" in p for p in pages)


def test_debtors_empty_message():
    from app.handlers.payments import build_debtor_card_pages
    from app.locales import t

    assert build_debtor_card_pages([], "latn") == []
    assert t("debtors_empty", "latn") == "✅ Hozirda qarzdor talabalar yo‘q!"
    assert t("debtors_empty", "cyrl") == "✅ Ҳозирда қарздор талабалар йўқ!"


def test_debtors_button_renders_cards(monkeypatch):
    from app.handlers import payments

    debtors = [
        {"Talaba_ID": "Q1", "F.I.O.": "Ali Valiyev", "Guruh": "Kids 2", "Talaba_Tel": "+998901",
         "Qarzdor_Oylar": "12.10 - 08.11 (Sikl #2);12.11 - 10.12 (Sikl #3)"},
        {"Talaba_ID": "Q2", "F.I.O.": "Bobur", "Guruh": "Kids 2", "Talaba_Tel": "",
         "Qarzdor_Oylar": "12.11 - 10.12 (Sikl #3)"},
    ]

    async def fetch(_uid):
        return True, debtors, {"kids 2": 300000}

    async def children(_sheets, rows, *_a, **_k):
        return [{"student_id": r["Talaba_ID"], "total_months": len(r["Qarzdor_Oylar"].split(";")),
                 "total_sum": 300000 * len(r["Qarzdor_Oylar"].split(";")), "legacy": [],
                 "legacy_sum": 0} for r in rows]

    async def stats(*_a):
        return {"cycle_title": "", "total_held_lessons": 0, "attended_lessons": 0, "missed_lessons": 0}

    monkeypatch.setattr(payments, "_fetch_authorized_debtors_and_fees", fetch)
    monkeypatch.setattr(payments, "compute_children_debts", children)
    monkeypatch.setattr(payments, "_resolve_debtor_stats", stats)
    monkeypatch.setattr(payments, "_sync_collect_unpaid_cycles", lambda *_a: {})
    monkeypatch.setattr(payments, "format_admin_extra_lines", lambda *_a: "")
    monkeypatch.setattr(payments, "get_sheets_manager", lambda: None)
    views = run(payments._build_debtor_views(1, "latn"))
    page = views["compact"][0]
    assert "<b>2 nafar</b>" in page and "900,000 so'm" in page
    assert "🗓 Oy: 12.10 - 08.11 (Sikl #2), 12.11 - 10.12 (Sikl #3)" in page
    assert "💵 Jami qarz: <b>600,000 so'm</b>" in page
    assert "📞 Tel: Kiritilmagan" in page
    assert "\n\n<b>2.</b> 👤 <b>Bobur</b>" in page
    # The detailed view still exists, now with blank lines between students.
    assert "\n\n• <b>Bobur</b>" in views["detailed"][0]
