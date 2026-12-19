"""
1. Identical lesson reminders: every student still gets a DM, the Kuzatuvchi
   gets ONE digest copy per group payload ("… (5 ta talabaga yuborildi)").
2. A fully paid approval sends only the clean "✅ To'lovingiz tasdiqlandi!"
   (no "Eski qarz bo‘yicha…", "0 oy, 0 so'm" or "Sana kiritilmagan").
3. "⚠️ Qolgan to'lovlar": exact DD.MM.YYYY – DD.MM.YYYY ranges for the
   finished and the newly started month, per student and per family.
4. The new month is announced only after its 1st lesson attendance: nothing
   on the scheduled start day before it, then exactly one announcement with
   exact dates and one observer copy.

The real ObserverMirrorRequestMiddleware runs on a fake bot session; nothing
talks to Telegram, Google Sheets or Gemini.
"""

import asyncio
import re
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram.methods import SendMessage

from app import database
from app.config import TZ
from app.handlers import payments as P
from app.middlewares import ObserverMirrorRequestMiddleware
from app.services import (
    cycle_start_notice,
    debt_queue,
    observers as obs,
    payment_notice,
    remaining_payments,
)
from tests.test_payment_date_spans_and_revert_notify import (  # noqa: F401  (fixture)
    ADMIN,
    GROUP,
    SpanSheets,
    _student,
    penv,
)

OBSERVER = 9_300_900
ADMIN_IDS_TEST = 1


def run(coro):
    async def _wrapped():
        result = await coro
        await obs.drain_mirror_tasks()
        return result

    return asyncio.run(_wrapped())


class MirrorBot:
    """Every request goes through the real observer mirror middleware."""

    def __init__(self):
        self.mw = ObserverMirrorRequestMiddleware()
        self.default = SimpleNamespace(parse_mode="HTML")
        self.requests: list = []
        self._next_id = 100

    async def _make_request(self, _bot, method):
        self._next_id += 1
        self.requests.append(method)
        return SimpleNamespace(message_id=self._next_id, chat=SimpleNamespace(id=method.chat_id))

    async def __call__(self, method):
        return await self.mw(self._make_request, self, method)

    async def send_message(self, chat_id, text, **kw):
        kw = {k: v for k, v in kw.items() if k in {"parse_mode", "reply_markup", "disable_web_page_preview"}}
        return await self(SendMessage(chat_id=chat_id, text=text, **kw))

    def to(self, chat_id):
        return [str(m.text) for m in self.requests if str(m.chat_id) == str(chat_id)]

    def copies(self):
        return [t for t in self.to(OBSERVER) if "Kuzatuvchi nusxasi" in t or "Кузатувчи нусхаси" in t]


@pytest.fixture
def observer_world():
    asyncio.run(database.init_db())

    async def _seed():
        for row in await database.list_observers():
            await database.remove_observer(int(row["telegram_id"]))
        await database.upsert_user(OBSERVER, full_name="Nazorat", lang="latn")
        await database.set_user_lang(OBSERVER, "latn")
        await database.add_observer(OBSERVER, "Nazorat", added_by=ADMIN_IDS_TEST)

    asyncio.run(_seed())
    obs.clear_caches()
    obs._OBSERVER_LOCKS.clear()
    yield

    async def _cleanup():
        for row in await database.list_observers():
            await database.remove_observer(int(row["telegram_id"]))

    asyncio.run(_cleanup())
    obs.clear_caches()


# ----------------------------------------------------------------------
# 1. Lesson reminders: 5 student DMs, ONE observer copy
# ----------------------------------------------------------------------


class ReminderSheets:
    def __init__(self, groups, students):
        self.groups = groups
        self.students = students

    def get_all_groups(self):
        return [dict(g) for g in self.groups]

    def get_all_students(self, group_name=None, active_only=True):
        return [dict(s) for s in self.students]


def test_identical_reminders_one_observer_copy_for_five_students(observer_world, monkeypatch):
    from app import scheduler

    group_name = "Digest Kids 9301"
    students = []
    for i in range(5):
        cid = 9_301_001 + i
        run(database.upsert_user(cid, role="student", full_name=f"Talaba {i}", lang="latn"))
        students.append({
            "Talaba_ID": f"DG-{i}", "F.I.O.": f"Talaba {i}", "Guruh": group_name,
            "Talaba_Chat_ID": str(cid), "Status": "O'qiyapti",
        })
    group = {"Guruh_Nomi": group_name, "Dars_Kunlari": "Chor", "Dars_Vaqti": "14:00"}
    fake = ReminderSheets([group], students)
    monkeypatch.setattr(scheduler, "get_sheets_manager", lambda: fake)
    monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: fake)
    # Wednesday 16.12.2026, 08:05 -> "Bugungi dars eslatmasi" (lesson at 14:00).
    monkeypatch.setattr(scheduler, "now_tashkent", lambda: datetime(2026, 12, 16, 8, 5, tzinfo=TZ))
    run(database.upsert_group_counter(group_name, last_reminded_date="", last_1h_reminded_date=""))
    bot = MirrorBot()
    run(scheduler.process_lesson_reminders(bot))

    for i in range(5):
        dms = bot.to(9_301_001 + i)
        assert len(dms) == 1 and "Bugungi dars eslatmasi" in dms[0]
        assert "⏰ Bugun soat <b>14:00</b> da darsingiz bor." in dms[0]
    copies = bot.copies()
    assert len(copies) == 1
    assert copies[0].startswith(
        f"<b>👁 Kuzatuvchi nusxasi | Guruh: {group_name} (5 ta talabaga yuborildi)</b>\n\n"
    )
    assert "Bugungi dars eslatmasi" in copies[0] and f"📚 Guruh: <b>{group_name}</b>" in copies[0]
    assert "⏰ Bugun soat <b>14:00</b> da darsingiz bor." in copies[0]
    stats = run(database.get_observer_stats(OBSERVER))
    assert stats["total"] >= 1


def test_digest_scope_keeps_student_specific_mirrors_outside(observer_world):
    student = 9_301_100
    run(database.upsert_user(student, role="student", full_name="Shaxsiy Talaba", lang="latn"))
    bot = MirrorBot()
    # A payment confirmation (student-specific) outside any digest: individual copy.
    run(bot.send_message(student, "✅ <b>To'lovingiz tasdiqlandi!</b>", parse_mode="HTML"))
    copies = bot.copies()
    assert len(copies) == 1 and "Talaba: Shaxsiy Talaba" in copies[0]

    async def _scoped():
        async with obs.digest_scope(bot) as digest:
            await bot.send_message(student, "reminder body", parse_mode="HTML")
            digest.add(group="G", kind="k", when="d", bodies={"latn": "reminder body"}, recipient="S1")
            digest.add(group="G", kind="k", when="d", bodies={"latn": "reminder  BODY"}, recipient="S2")

    run(_scoped())
    copies = bot.copies()
    assert len(copies) == 2  # the suppressed DM + exactly one digest copy
    assert "Guruh: G (2 ta talabaga yuborildi)" in copies[1]


def test_digest_header_is_cyrillic_for_cyrillic_observer():
    text = obs.compose_digest_copy("Kids 1", 3, "☀️ <b>Bugungi dars eslatmasi</b>", "cyrl")
    assert text == "<b>👁 Кузатувчи нусхаси | Гуруҳ: Кидс 1 (3 та талабага юборилди)</b>\n\n☀️ <b>Бугунги дарс эслатмаси</b>"


# ----------------------------------------------------------------------
# 2. Fully paid approval -> only the clean confirmation
# ----------------------------------------------------------------------

NOISE = ("Eski qarz bo‘yicha", "Eski qarz bo'yicha", "0 oy, 0 so'm", "Sana kiritilmagan", "Сана киритилмаган")


def test_fully_paid_old_debt_sends_only_clean_confirmation(penv):
    sid = "CL-FULL-1"
    stu = _student(sid, "Madina 9302", 9_302_000)
    penv.install([stu], [], teacher_cid=None)
    run(database.add_legacy_debts_split(sid, "Sentyabr 2026", 425_000, months=1,
                                        student_name=stu["F.I.O."], group_name=GROUP, monthly_fee=425_000))
    from tests.conftest import date_legacy_rows

    date_legacy_rows(sid, start=date(2026, 9, 22))  # -> 22.09.2026 – 17.10.2026
    bot = MirrorBot()
    res = run(debt_queue.settle_fifo(bot, ADMIN, "Admin", GROUP, sid, 425_000))
    assert res["ok"] and res["old_after_count"] == 0 and res["old_after_sum"] == 0
    for cid in (9_302_001, 9_302_002):
        msgs = bot.to(cid)
        assert len(msgs) == 1, cid
        text = msgs[0]
        assert text == (
            "✅ <b>To'lovingiz tasdiqlandi!</b>\n\n"
            "👤 Talaba: <b>Madina 9302</b>\n"
            f"📚 Guruh: <b>{GROUP}</b>\n"
            "📅 O'quv oyi: <b>Avvalgi qarz — Sentabr – Oktabr 2026 (22.09.2026 sanadan "
            "17.10.2026 sanagacha bo'lib o'tgan darslar uchun)</b>\n\n"
            "Rahmat! O'qishlaringizda omad tilaymiz.\n"
            "Mishkat NTM Ma'muriyati"
        )
        assert not any(n in text for n in NOISE)


def test_fully_paid_old_cycle_month_has_no_second_receipt(penv):
    sid = "CL-FULL-2"
    stu = _student(sid, "Jasur 9303", 9_303_000)
    old = {
        "cycle_title": "NOYABR 2026 (Sikl #4)", "cycle_number": 4, "cycle_year": 2026, "is_paid": False,
        "lessons": [{"date": d, "mark": "✅"} for d in ("16.11", "18.11", "20.11")], "lesson_count": 12,
    }
    cur = {
        "cycle_title": "DEKABR 2026 (Sikl #5)", "cycle_number": 5, "cycle_year": 2026, "is_paid": True,
        "lessons": [{"date": "14.12", "mark": "✅"}], "lesson_count": 12,
    }
    sheets = penv.install([stu], [old, cur])
    bot = MirrorBot()
    res = run(debt_queue.settle_fifo(bot, ADMIN, "Admin", GROUP, sid, 425_000))
    assert res["ok"] and res["settlements"][0]["closed"]
    assert sheets.cycles[0]["is_paid"]
    msgs = bot.to(9_303_001)
    assert len(msgs) == 1
    assert msgs[0].startswith("✅ <b>To'lovingiz tasdiqlandi!</b>\n\n👤 Talaba: <b>Jasur 9303</b>")
    assert "🗓 Davr: <b>Noyabr 2026</b> (16.11.2026 sanadan 20.11.2026 sanagacha" in msgs[0]
    assert msgs[0].rstrip().endswith("Mishkat NTM Ma'muriyati")
    assert not any(n in m for m in bot.to(9_303_001) + bot.to(9_303_002) for n in NOISE)


def test_clean_confirmation_text_exact_layout():
    text = payment_notice.confirmation_text(
        "latn", "Ali", "Kids 1", "Dekabr 2026",
        span={"start": date(2026, 12, 15), "end": date(2027, 1, 9)},
    )
    assert text == (
        "✅ <b>To'lovingiz tasdiqlandi!</b>\n\n"
        "👤 Talaba: <b>Ali</b>\n"
        "📚 Guruh: <b>Kids 1</b>\n"
        "📅 O'quv oyi: <b>Dekabr 2026</b>\n"
        "🗓 Davr: <b>Dekabr 2026 – Yanvar 2027</b> (15.12.2026 sanadan 09.01.2027 sanagacha "
        "bo'lib o'tgan darslar uchun)\n\n"
        "Rahmat! O'qishlaringizda omad tilaymiz.\n"
        "Mishkat NTM Ma'muriyati"
    )
    assert debt_queue.old_debt_period_lines({}, "latn") == ""


# ----------------------------------------------------------------------
# 3. "⚠️ Qolgan to'lovlar" with exact ranges + family totals
# ----------------------------------------------------------------------

TUE_THU_SAT = {"Guruh_Nomi": GROUP, "Dars_Kunlari": "Se,Pa,Sh", "Oylik_Dars_Soni": "12",
               "Oylik_Tolov_Summa": "425000"}
NOV_DATES = ["17.11", "19.11", "21.11", "24.11", "26.11", "28.11",
             "01.12", "03.12", "05.12", "08.12", "10.12", "12.12"]
DEC_DATES = ["15.12", "17.12", "19.12", "22.12", "24.12", "26.12",
             "29.12", "31.12", "02.01", "05.01", "07.01", "09.01"]


def _finished_and_started_cycles(first_paid=False):
    finished = {
        "cycle_title": "NOYABR 2026 (Sikl #6)", "cycle_number": 6, "cycle_year": 2026, "is_paid": first_paid,
        "lessons": [{"date": d, "mark": "✅"} for d in NOV_DATES], "lesson_count": 12,
    }
    started = {
        "cycle_title": "DEKABR 2026 (Sikl #7)", "cycle_number": 7, "cycle_year": 2026, "is_paid": False,
        "lessons": [{"date": d, "mark": "✅" if i == 0 else "⏳"} for i, d in enumerate(DEC_DATES)],
        "lesson_count": 12,
    }
    return [finished, started]


BLOCK_ONE = (
    "—\n"
    "⚠️ <b>Qolgan to'lovlar:</b>\n"
    "* Tugagan oy (qarz): 17.11.2026 – 12.12.2026 (425,000 so'm)\n"
    "* Yangi boshlangan oy (1-dars boshlangan): 15.12.2026 – 09.01.2027 (425,000 so'm)\n"
    "💰 Jami to'lanishi kerak: <b>850,000 so'm</b>"
)


def test_remaining_block_exact_ranges_for_finished_and_new_month():
    queue = debt_queue.build_queue(_finished_and_started_cycles(), [], 425_000, 425_000)
    entries = remaining_payments.classify_queue(queue, TUE_THU_SAT)
    assert [(e["kind"], e["start"], e["end"], e["amount"]) for e in entries] == [
        ("done", date(2026, 11, 17), date(2026, 12, 12), 425_000),
        ("new", date(2026, 12, 15), date(2027, 1, 9), 425_000),
    ]
    assert remaining_payments.render_block([("Ali", entries)], "latn") == BLOCK_ONE
    cyr = remaining_payments.render_block([("Ali", entries)], "cyrl")
    assert "* Тугаган ой (қарз): 17.11.2026 – 12.12.2026 (425,000 сўм)" in cyr
    assert "💰 Жами тўланиши керак: <b>850,000 сўм</b>" in cyr


def test_remaining_block_omits_zero_lines_and_empty_block():
    # Finished month paid -> only the new month line.
    queue = debt_queue.build_queue(_finished_and_started_cycles(first_paid=True), [], 425_000, 425_000)
    entries = remaining_payments.classify_queue(queue, TUE_THU_SAT)
    block = remaining_payments.render_block([("Ali", entries)], "latn")
    assert "Tugagan oy" not in block
    assert "* Yangi boshlangan oy (1-dars boshlangan): 15.12.2026 – 09.01.2027 (425,000 so'm)" in block
    assert "💰 Jami to'lanishi kerak: <b>425,000 so'm</b>" in block
    # New month whose 1st lesson is NOT held yet -> not owed, nothing listed.
    cycles = _finished_and_started_cycles(first_paid=True)
    cycles[1]["lessons"][0]["mark"] = "⏳"
    queue = debt_queue.build_queue(cycles, [], 425_000, 425_000)
    assert remaining_payments.classify_queue(queue, TUE_THU_SAT) == []
    assert remaining_payments.render_block([("Ali", [])], "latn") == ""


class TueThuSatSheets(SpanSheets):
    def _group(self):
        grp = super()._group()
        grp.update({"Dars_Kunlari": "Se,Pa,Sh", "Oylik_Dars_Soni": "12"})
        return grp


def test_family_block_and_payment_confirmation_carry_exact_ranges(penv, monkeypatch):
    sid1, sid2 = "RM-FAM-1", "RM-FAM-2"
    parent = 9_304_500
    s1 = _student(sid1, "Aziza 9304", 9_304_000, Otasi_Chat_ID=str(parent))
    s2 = _student(sid2, "Botir 9304", 9_304_100, Otasi_Chat_ID=str(parent))
    penv.install([s1, s2], _finished_and_started_cycles())
    sheets = TueThuSatSheets([s1, s2], _finished_and_started_cycles())
    for mod in (P, penv.S):
        monkeypatch.setattr(mod, "get_sheets_manager", lambda: sheets)
    monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sheets)
    monkeypatch.setattr(P, "_fetch_full_cycle_history_sync", lambda g, s: [dict(c) for c in sheets.cycles])

    # Student total.
    assert run(remaining_payments.block_for_student(s1, "latn", sheets=sheets)) == BLOCK_ONE
    # Family total: both children, 4 lines, 1,700,000 so'm.
    fam = run(remaining_payments.block_for_family([s1, s2], "latn", sheets=sheets))
    assert fam.count("* Tugagan oy (qarz): 17.11.2026 – 12.12.2026 (425,000 so'm)") == 2
    assert fam.count("15.12.2026 – 09.01.2027") == 2
    assert "👦 <b>Aziza 9304</b>" in fam and "👦 <b>Botir 9304</b>" in fam
    assert fam.endswith("💰 Oila bo'yicha jami to'lanishi kerak: <b>1,700,000 so'm</b>")

    # Approving the finished month: the confirmation lists only the new month.
    bot = MirrorBot()
    res = run(P.execute_payment_confirmation(bot, ADMIN, "Admin", GROUP, sid1, "NOYABR 2026 (Sikl #6)"))
    assert res["ok"]
    stu_msg = bot.to(9_304_001)[-1]
    assert stu_msg.startswith("✅ <b>To'lovingiz tasdiqlandi!</b>\n\n👤 Talaba: <b>Aziza 9304</b>")
    assert "🗓 Davr: <b>Noyabr – Dekabr 2026</b> (17.11.2026 sanadan 12.12.2026 sanagacha" in stu_msg
    assert "* Yangi boshlangan oy (1-dars boshlangan): 15.12.2026 – 09.01.2027 (425,000 so'm)" in stu_msg
    assert "Tugagan oy" not in stu_msg
    assert stu_msg.endswith("Rahmat! O'qishlaringizda omad tilaymiz.\nMishkat NTM Ma'muriyati")
    # Parent of both children: accurate combined family total.
    par_msg = bot.to(parent)[-1]
    assert "💰 Oila bo'yicha jami to'lanishi kerak:" in par_msg


# ----------------------------------------------------------------------
# 4. New month announced only after the 1st lesson attendance
# ----------------------------------------------------------------------


ANNOUNCE_RE = re.compile(r"Yangi o'quv oyi boshlandi|Янги ўқув ойи бошланди|Yangi o‘quv oyi")


def test_no_announcement_before_attendance_even_on_start_day(observer_world, monkeypatch):
    from app import scheduler

    group_name = "Start Day 9305"
    cid = 9_305_001
    run(database.upsert_user(cid, role="student", full_name="Kamola", lang="latn"))
    group = {"Guruh_Nomi": group_name, "Dars_Kunlari": "Se,Pa,Sh", "Dars_Vaqti": "15:00",
             "Boshlanish_Sanasi": "15.12.2026", "Oylik_Dars_Soni": "12"}
    student = {"Talaba_ID": "SD-1", "F.I.O.": "Kamola", "Guruh": group_name,
               "Talaba_Chat_ID": str(cid), "Status": "O'qiyapti"}
    fake = ReminderSheets([group], [student])
    monkeypatch.setattr(scheduler, "get_sheets_manager", lambda: fake)
    monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: fake)
    bot = MirrorBot()
    # The scheduled start day (Tuesday 15.12.2026): morning + 1h-before runs.
    for hh, mm in ((8, 5), (14, 0)):
        monkeypatch.setattr(scheduler, "now_tashkent", lambda h=hh, m=mm: datetime(2026, 12, 15, h, m, tzinfo=TZ))
        run(scheduler.process_lesson_reminders(bot))
    texts = [str(m.text) for m in bot.requests]
    assert texts, "the lesson reminders themselves still go out"
    assert not any(ANNOUNCE_RE.search(t) for t in texts)
    assert run(database.get_cycle_period(group_name, "DEKABR 2026 (Sikl #1)")) is None


def test_announcement_is_triggered_only_from_attendance():
    root = Path(__file__).resolve().parents[1] / "app"
    callers = sorted(
        str(p.relative_to(root.parent))
        for p in root.rglob("*.py")
        if "announce_cycle_start(" in p.read_text(encoding="utf-8") and p.name != "cycle_start_notice.py"
    )
    assert callers == ["app/handlers/attendance.py"]
    # Group creation no longer pre-announces the month.
    groups_src = (root / "handlers" / "groups_info.py").read_text(encoding="utf-8")
    assert "await _notify_upfront_cycle_payment(" not in groups_src


def test_after_first_lesson_exactly_one_announcement_with_one_observer_copy(observer_world):
    group_name = "Kids Announce 9306"
    students = []
    for i in range(3):
        cid = 9_306_001 + i * 10
        run(database.upsert_user(cid, role="student", full_name=f"Bola {i}", lang="latn"))
        students.append({"Talaba_ID": f"AN-{i}", "F.I.O.": f"Bola {i}", "Guruh": group_name,
                         "Talaba_Chat_ID": str(cid), "Status": "O'qiyapti"})
    students.append({"Talaba_ID": "AN-R", "F.I.O.": "Zaxira Bola", "Guruh": group_name,
                     "Talaba_Chat_ID": "9306099", "Status": "Zaxira"})
    group = dict(TUE_THU_SAT, Guruh_Nomi=group_name)
    title = "DEKABR 2026 (Sikl #7)"
    bot = MirrorBot()
    # A stale pre-computed record must not win over the real 1st lesson date.
    run(database.upsert_cycle_period(group_name, title, "12.12.2026", "30.12.2026", "Dekabr 2026", 7, 12))
    out = run(cycle_start_notice.announce_cycle_start(
        bot, group, group_name, title, students, first_lesson_date=date(2026, 12, 15),
        lesson_count=12, group_chat_id=-100_930_600))
    assert out["announced"] and out["group_chat"]
    expected = (
        "📅 <b>Yangi o'quv oyi boshlandi!</b>\n"
        f"📚 Guruh: <b>{group_name}</b>\n"
        "🗓 Davr: <b>15.12.2026 – 09.01.2027</b> (12 ta dars)\n"
        "💵 Oylik to'lov: <b>425,000 so'm</b>\n\n"
        "Mishkat NTM Ma'muriyati"
    )
    for i in range(3):
        assert bot.to(9_306_001 + i * 10) == [expected]
    assert bot.to(9_306_099) == []  # reserve student
    assert bot.to(-100_930_600) == [expected]
    copies = bot.copies()
    assert len(copies) == 1
    assert copies[0] == (
        f"<b>👁 Kuzatuvchi nusxasi | Guruh: {group_name} (3 ta talabaga yuborildi)</b>\n\n{expected}"
    )
    rec = run(database.get_cycle_period(group_name, title))
    assert (rec["period_start_date"], rec["period_end_date"]) == ("15.12.2026", "09.01.2027")

    # Re-saving / editing the attendance: idempotent, nothing new is sent.
    before = len(bot.requests)
    again = run(cycle_start_notice.announce_cycle_start(
        bot, group, group_name, title, students, first_lesson_date=date(2026, 12, 15),
        lesson_count=12, group_chat_id=-100_930_600))
    assert not again["announced"] and len(bot.requests) == before


def test_frozen_group_gets_no_announcement(observer_world, monkeypatch):
    from app.services import group_freeze

    async def frozen(*_a, **_k):
        return True

    monkeypatch.setattr(group_freeze, "is_group_frozen", frozen)
    bot = MirrorBot()
    student = {"Talaba_ID": "FZ-1", "F.I.O.": "Muz", "Guruh": "Frozen 9307",
               "Talaba_Chat_ID": "9307001", "Status": "O'qiyapti"}
    out = run(cycle_start_notice.announce_cycle_start(
        bot, dict(TUE_THU_SAT, Guruh_Nomi="Frozen 9307"), "Frozen 9307", "DEKABR 2026 (Sikl #2)",
        [student], first_lesson_date=date(2026, 12, 15), lesson_count=12, group_chat_id=-100_930_700))
    assert out["frozen"] and not out["announced"] and bot.requests == []
