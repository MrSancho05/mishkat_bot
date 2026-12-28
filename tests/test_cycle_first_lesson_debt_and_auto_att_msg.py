"""
1. New-month fee only after the 1st lesson of the new cycle is marked.
2. Stage 3 auto-attendance: neutral "{N} / {Total}-dars o'tildi" progress to
   the group chat, students and parents (no Keldi / Kelmadi claims), while a
   manual attendance keeps the personal 🟢 / 🔴 notices.

Driven through the REAL SheetsManager.create_cycle_table /
save_attendance_for_date / submit_attendance pipeline on in-memory sheets and
a fake Telegram bot (no network).
"""

import asyncio
import re
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import TZ
from tests.conftest import FakeWS, cycle_rows, make_manager

TEACHER = 930
OLD = "NOYABR 2026 (Sikl #1)"
FIRST_LESSON = date(2026, 12, 14)  # Monday ("Du")
SECOND_LESSON = date(2026, 12, 16)  # Wednesday ("Chor")
GROUP_CHAT = -1009990077


def run(coro):
    return asyncio.run(coro)


class FakeBot:
    def __init__(self):
        self.sent: list[SimpleNamespace] = []

    async def send_message(self, chat_id, text, reply_markup=None, **_kw):
        self.sent.append(SimpleNamespace(chat_id=int(chat_id), text=str(text)))
        return SimpleNamespace(message_id=len(self.sent), chat=SimpleNamespace(id=int(chat_id)))

    def to(self, chat_id):
        return [m.text for m in self.sent if m.chat_id == chat_id]

    def fee_notices(self, chat_id=None):
        return [
            m.text
            for m in self.sent
            if ("Yangi o‘quv oyi boshlandi" in m.text or "Янги ўқув ойи бошланди" in m.text)
            # 📅 = the separate new-cycle announcement (not a fee notice).
            and not m.text.startswith(("📢", "📅"))
            and (chat_id is None or m.chat_id == chat_id)
        ]


def _env(monkeypatch, group_name, fee=""):
    """S1 paid the previous cycle, S2 did not. S1's parent reads Cyrillic."""
    import app.handlers.attendance as attendance
    import app.sheets as sheets_mod
    from app import database
    from app.sheets import make_safe_sheet_title

    run(database.init_db())
    rows = cycle_rows(OLD, ["02.11", "04.11", "09.11", "11.11"],
                      [("S1", "Alisher Karimov", ["✅"] * 4), ("S2", "Vali Aliyev", ["✅", "❌", "✅", "✅"])])
    rows[2][-1] = "To'langan"
    rows[3][-1] = "To'lanmagan"
    ws = FakeWS(make_safe_sheet_title(group_name, "2026"), rows)
    group = {
        "Guruh_Nomi": group_name,
        "Dars_Kunlari": "Du, Chor",
        "Dars_Vaqti": "13:30",
        "Oylik_Dars_Soni": "4",
        "Otilgan_Dars_Hisoblagich": "0",
        "Oylik_Tolov_Summa": fee,
        "Guruh_TG_Chat_ID": str(GROUP_CHAT),
        "Holat": "Faol",
    }
    sm = make_manager([ws], group)
    sm._created_titles = set()
    store = {
        "S1": {"Talaba_ID": "S1", "F.I.O.": "Alisher Karimov", "Guruh": group_name,
               "Status": "O'qiyapti", "Qarzdor_Oylar": "", "Talaba_Chat_ID": "8001",
               "Onasi_Chat_ID": "8101", "Onasi_FIO": "Malika Karimova"},
        "S2": {"Talaba_ID": "S2", "F.I.O.": "Vali Aliyev", "Guruh": group_name,
               "Status": "O'qiyapti", "Qarzdor_Oylar": OLD, "Talaba_Chat_ID": "8002",
               "Otasi_Chat_ID": "8102", "Otasi_FIO": "Karim Aliyev"},
    }

    def update_student(sid, updates):
        store[sid].update(updates)
        return True

    sm.get_all_students = lambda group_name=None, active_only=False: [dict(s) for s in store.values()]
    sm.get_student_by_id = lambda sid: dict(store[sid]) if sid in store else None
    sm.update_student = update_student
    sm.get_all_groups = lambda: [dict(sm._fake_state["group"])]
    sm.get_debtors = lambda group_name=None: []

    monkeypatch.setattr(attendance, "get_sheets_manager", lambda: sm)
    monkeypatch.setattr(attendance, "_save_attendance_report", AsyncMock(return_value=1))
    monkeypatch.setattr(attendance, "today_tashkent", lambda: FIRST_LESSON)
    monkeypatch.setattr(sheets_mod, "now_tashkent", lambda: datetime(2026, 12, 14, 12, 0, tzinfo=TZ))
    monkeypatch.setattr(sheets_mod, "today_tashkent", lambda: FIRST_LESSON, raising=False)
    run(database.upsert_user(8101, role="parent", full_name="8101", lang="cyrl"))
    for cid, role in ((8001, "student"), (8002, "student"), (8102, "parent")):
        run(database.upsert_user(cid, role=role, full_name=str(cid), lang="latn"))
    return SimpleNamespace(sm=sm, ws=ws, store=store, bot=FakeBot(), attendance=attendance)


def _new_cycle(env, group_name):
    return env.sm.create_cycle_table(group_name, FIRST_LESSON)["cycle_title"]


def _submit(env, group_name, day, marks, auto=False):
    return run(env.attendance.submit_attendance(
        env.bot, TEACHER, "Aziza Rahimova", "latn", group_name, day, marks,
        notify_admins=not auto, auto_marked=auto,
    ))


def _debt_months(env, sid):
    from app.debt_view import count_debt_months

    return count_debt_months(env.store[sid]["Qarzdor_Oylar"])


# ----------------------------------------------------------------------
# 1. No charge / reminder before the 1st lesson of the new cycle
# ----------------------------------------------------------------------

def test_new_cycle_charges_nobody_before_first_lesson(monkeypatch):
    from app import database
    from app.debt_view import build_child_debt

    name = "Fee Before"
    env = _env(monkeypatch, name)
    title = _new_cycle(env, name)
    assert title == "DEKABR 2026 (Sikl #2)"
    # Paid (S1) and unpaid (S2) students: Qarzdor_Oylar untouched.
    assert env.store["S1"]["Qarzdor_Oylar"] == ""
    assert env.store["S2"]["Qarzdor_Oylar"] == OLD
    assert _debt_months(env, "S1") == 0 and _debt_months(env, "S2") == 1
    state = run(database.get_cycle_fee_state(name, title))
    assert state["pending"] is True and state["activated_at"] is None
    # Debt views: the not-started cycle is never listed as owed.
    unpaid = env.sm.get_unpaid_cycles_for_students(list(env.store.values()))
    assert unpaid["S1"] == []
    assert [c["title"] for c in unpaid["S2"]] == [OLD]
    s1 = build_child_debt(env.store["S1"], 425000, unpaid["S1"], [])
    s2 = build_child_debt(env.store["S2"], 425000, unpaid["S2"], [])
    assert s1["total_sum"] == 0 and s2["total_sum"] == 425000
    assert env.bot.sent == []


def test_cycle_started_needs_an_explicit_mark():
    from app.sheets import cycle_has_started

    assert not cycle_has_started({"student_rows": [{"marks": {2: "", 3: ""}}]})
    assert cycle_has_started({"student_rows": [{"marks": {2: "", 3: "❌"}}]})
    assert cycle_has_started({"student_rows": [{"marks": {2: "✅"}}]})


# ----------------------------------------------------------------------
# 2. 1st lesson marked -> charged once + notice to student & parent
# ----------------------------------------------------------------------

def test_first_lesson_manual_attendance_charges_and_notifies_once(monkeypatch):
    from app import database

    name = "Fee Manual"
    env = _env(monkeypatch, name)
    title = _new_cycle(env, name)
    result = _submit(env, name, FIRST_LESSON, {"S1": "✅", "S2": "❌"})
    assert result["lesson_number"] == 1 and result["is_resubmit"] is False

    # Sheets: both (previously paid AND unpaid) now owe the new month.
    assert env.store["S1"]["Qarzdor_Oylar"] == title
    assert env.store["S2"]["Qarzdor_Oylar"] == f"{OLD}; {title}"
    assert _debt_months(env, "S1") == 1 and _debt_months(env, "S2") == 2
    # SQLite ledger: default fee 425 000 so'm (group fee not configured).
    charges = run(database.list_cycle_fee_charges(name, title))
    assert [(c["student_id"], c["amount"]) for c in charges] == [("S1", 425000), ("S2", 425000)]
    assert run(database.get_cycle_fee_state(name, title))["activated_at"]

    # Notices: student (latn) + parents (S1's mother reads Cyrillic).
    s1 = env.bot.fee_notices(8001)
    assert len(s1) == 1
    assert "Hurmatli <b>Alisher Karimov</b>" in s1[0] and "425,000 so'm" in s1[0]
    assert "Mishkat NTM Ma'muriyati" in s1[0] and "Dekabr 2026" in s1[0] and "sikl" not in s1[0].casefold()
    mother = env.bot.fee_notices(8101)
    assert len(mother) == 1
    # Names are shown exactly as stored in the sheet; everything else is Cyrillic.
    assert "ҳурматли <b>Malika Karimova</b>" in mother[0] and "425,000 сўм" in mother[0]
    assert "Мишкат НТМ Маъмурияти" in mother[0]
    plain = re.sub(r"<[^>]+>", "", mother[0])
    for proper in ("Alisher Karimov", "Malika Karimova", name):
        plain = plain.replace(proper, "")
    assert not re.search(r"[A-Za-z]", plain), plain
    assert len(env.bot.fee_notices(8002)) == 1 and len(env.bot.fee_notices(8102)) == 1

    # Manual attendance keeps the personal Keldi / Kelmadi notices.
    assert any("🟢" in m and "qatnashdingiz" in m for m in env.bot.to(8001))
    assert any("🔴" in m and "qatnashmadingiz" in m for m in env.bot.to(8002))
    assert not any("dars o'tildi" in m for m in env.bot.to(8001))
    # ... and the attendance debt note already shows the new month.
    assert any("425,000 so'm" in m and "qatnashdingiz" in m for m in env.bot.to(8001))
    # Debt views now list the started cycle.
    unpaid = env.sm.get_unpaid_cycles_for_students(list(env.store.values()))
    assert [c["title"] for c in unpaid["S1"]] == [title]

    # Re-save (same marks) and an edit of the 1st lesson: no second charge / notice.
    total_fee_notices = len(env.bot.fee_notices())
    _submit(env, name, FIRST_LESSON, {"S1": "✅", "S2": "❌"})
    _submit(env, name, FIRST_LESSON, {"S1": "✅", "S2": "✅"})
    assert len(env.bot.fee_notices()) == total_fee_notices == 4
    assert env.store["S1"]["Qarzdor_Oylar"] == title
    assert env.store["S2"]["Qarzdor_Oylar"] == f"{OLD}; {title}"
    assert len(run(database.list_cycle_fee_charges(name, title))) == 2

    # The 2nd lesson never charges again.
    _submit(env, name, SECOND_LESSON, {"S1": "✅", "S2": "✅"})
    assert len(env.bot.fee_notices()) == 4
    assert _debt_months(env, "S1") == 1 and _debt_months(env, "S2") == 2


def test_configured_group_fee_and_already_paid_new_month(monkeypatch):
    from app import database

    name = "Fee Custom"
    env = _env(monkeypatch, name, fee="500000")
    title = _new_cycle(env, name)
    # S1 prepaid the new month before its 1st lesson.
    env.ws.rows[-2][-1] = "To'langan"
    _submit(env, name, FIRST_LESSON, {"S1": "✅", "S2": "✅"})
    assert env.store["S1"]["Qarzdor_Oylar"] == ""
    assert env.bot.fee_notices(8001) == [] and env.bot.fee_notices(8101) == []
    charges = run(database.list_cycle_fee_charges(name, title))
    assert [(c["student_id"], c["amount"]) for c in charges] == [("S2", 500000)]
    assert "500,000 so'm" in env.bot.fee_notices(8002)[0]


def test_legacy_cycle_is_not_charged_twice(monkeypatch):
    """A cycle created by the old upfront-charge code: notice only, no 2nd charge."""
    from app import database
    from app.services.cycle_fee import activate_cycle_fee_on_first_lesson

    name = "Fee Legacy"
    env = _env(monkeypatch, name)
    legacy = "DEKABR 2026 (Sikl #2)"
    env.ws.rows += cycle_rows(legacy, ["14.12", "16.12"],
                              [("S1", "Alisher Karimov", ["✅"]), ("S2", "Vali Aliyev", ["✅"])])
    env.store["S2"]["Qarzdor_Oylar"] = "2"  # numeric legacy: already includes the new month
    students = {k: dict(v) for k, v in env.store.items()}
    items = run(activate_cycle_fee_on_first_lesson(env.sm, name, legacy, 1, False, students))
    assert [i["student"]["Talaba_ID"] for i in items] == ["S1", "S2"]
    assert all(i["charged"] is False for i in items)
    assert env.store["S2"]["Qarzdor_Oylar"] == "2"
    assert run(database.get_cycle_fee_state(name, legacy))["pending"] is False
    assert run(activate_cycle_fee_on_first_lesson(env.sm, name, legacy, 1, False, students)) == []


def test_cancelled_first_lesson_charges_on_first_held_lesson(monkeypatch):
    """1-dars cancelled: the first lesson that really got attendance charges."""
    from app import database
    from app.services.cycle_fee import activate_cycle_fee_on_first_lesson

    name = "Fee Cancelled"
    env = _env(monkeypatch, name)
    title = _new_cycle(env, name)
    env.ws.rows[-2][3] = "✅"  # 16.12 = 2-dars marked, 14.12 stays empty
    env.ws.rows[-1][3] = "❌"
    items = run(activate_cycle_fee_on_first_lesson(env.sm, name, title, 2, False, env.store))
    assert {i["student"]["Talaba_ID"] for i in items} == {"S1", "S2"}
    assert env.store["S1"]["Qarzdor_Oylar"] == title
    assert len(run(database.list_cycle_fee_charges(name, title))) == 2
    # A later lesson (two marked columns now) never re-triggers.
    env.ws.rows[-2][4] = "✅"
    assert run(activate_cycle_fee_on_first_lesson(env.sm, name, title, 3, False, env.store)) == []


@pytest.mark.parametrize("lesson,resubmit", [(1, True), (0, False)])
def test_activation_only_on_a_fresh_first_lesson(monkeypatch, lesson, resubmit):
    from app.services.cycle_fee import activate_cycle_fee_on_first_lesson

    name = f"Fee Guard {lesson}{resubmit}"
    env = _env(monkeypatch, name)
    title = _new_cycle(env, name)
    items = run(activate_cycle_fee_on_first_lesson(env.sm, name, title, lesson, resubmit, dict(env.store)))
    assert items == [] and env.store["S1"]["Qarzdor_Oylar"] == ""


# ----------------------------------------------------------------------
# 3. Stage 3 auto-attendance: neutral progress, still charges on 1-dars
# ----------------------------------------------------------------------

def test_auto_attendance_first_lesson_is_neutral_and_still_charges(monkeypatch):
    from app import database

    name = "Fee Auto"
    env = _env(monkeypatch, name)
    title = _new_cycle(env, name)
    result = _submit(env, name, FIRST_LESSON, {"S1": "✅", "S2": "✅"}, auto=True)
    assert result["lesson_number"] == 1

    # Progress summary FIRST, then the one-time new-cycle announcement.
    all_group_msgs = env.bot.to(GROUP_CHAT)
    assert len(all_group_msgs) == 2
    assert all_group_msgs[1].startswith("📅 <b>Yangi o'quv oyi boshlandi!</b>\n📚 Guruh: <b>Fee Auto</b>")
    group_msgs = [m for m in all_group_msgs if not m.startswith("📅")]
    assert len(group_msgs) == 1
    assert "📘 <b>Dars yakunlandi</b> | <b>Fee Auto</b>" in group_msgs[0]
    assert "📅 Sana: <b>14.12.2026</b>" in group_msgs[0]
    assert "📊 Oy holati: 1 / 4-dars o'tildi" in group_msgs[0]
    assert "👨‍🏫 Guruh ustozi: Aziza Rahimova" in group_msgs[0]
    assert group_msgs[0].endswith("— Mishkat NTM Ma'muriyati")
    progress = {cid: [m for m in env.bot.to(cid) if "📘" in m] for cid in (8001, 8002, 8101, 8102)}
    assert all(len(v) == 1 for v in progress.values()), progress
    assert "1 / 4-dars o'tildi" in progress[8001][0]
    cyr = progress[8101][0]
    assert "📊 Ой ҳолати: 1 / 4-дарс ўтилди" in cyr and "— Мишкат НТМ Маъмурияти" in cyr
    assert "Гуруҳ устози: Aziza Rahimova" in cyr
    for cid in (GROUP_CHAT, 8001, 8002, 8101, 8102):
        attendance_like = [m for m in env.bot.to(cid) if "📘" in m or "qatnash" in m or "қатнаш" in m]
        for text in attendance_like:
            for word in ("Keldi", "Kelmadi", "keldi", "kelmadi", "Келди", "Келмади",
                         "qatnashdingiz", "qatnashmadi", "қатнашдингиз", "қатнашмади"):
                assert word not in text, (cid, text)
    # New month charged + noticed on the auto-marked 1st lesson too.
    assert env.store["S1"]["Qarzdor_Oylar"] == title
    assert len(run(database.list_cycle_fee_charges(name, title))) == 2
    assert len(env.bot.fee_notices(8001)) == 1 and len(env.bot.fee_notices(8101)) == 1


def test_auto_progress_text_is_pure_script():
    from app.handlers.attendance import auto_lesson_progress_text
    from app.services.uz_script import has_foreign_letters

    latn = auto_lesson_progress_text("latn", "Kids 2", SECOND_LESSON, 5, 12, "Aziza Rahimova")
    assert latn == (
        "📘 <b>Dars yakunlandi</b> | <b>Kids 2</b>\n"
        "📅 Sana: <b>16.12.2026</b>\n"
        "📊 Oy holati: 5 / 12-dars o'tildi\n"
        "👨‍🏫 Guruh ustozi: Aziza Rahimova\n"
        "— Mishkat NTM Ma'muriyati"
    )
    cyrl = auto_lesson_progress_text("cyrl", "Кидс 2", SECOND_LESSON, 5, 12, "Азиза Раҳимова")
    assert cyrl == (
        "📘 <b>Дарс якунланди</b> | <b>Кидс 2</b>\n"
        "📅 Сана: <b>16.12.2026</b>\n"
        "📊 Ой ҳолати: 5 / 12-дарс ўтилди\n"
        "👨‍🏫 Гуруҳ устози: Азиза Раҳимова\n"
        "— Мишкат НТМ Маъмурияти"
    )
    assert not has_foreign_letters(re.sub(r"<[^>]+>", "", cyrl), "cyrl")
    assert not re.search(r"[ыщьэЫЩЬЭ]", cyrl)  # zero Russian-only letters


def test_later_lesson_of_started_cycle_never_charges(monkeypatch):
    from app.services.cycle_fee import activate_cycle_fee_on_first_lesson

    name = "Fee Later"
    env = _env(monkeypatch, name)
    title = _new_cycle(env, name)
    env.ws.rows[-2][2] = env.ws.rows[-2][3] = "✅"  # 1-dars and 2-dars marked
    items = run(activate_cycle_fee_on_first_lesson(env.sm, name, title, 2, False, dict(env.store)))
    assert items == [] and env.store["S1"]["Qarzdor_Oylar"] == ""
