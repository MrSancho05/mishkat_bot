"""
1. Saving the LAST lesson of a cycle sends "🔔 O‘quv oyi yakunlandi!" once
   (idempotent, with the ended cycle's exact DD.MM.YYYY – DD.MM.YYYY range)
   and the Kuzatuvchi gets ONE copy for the whole group.
2. Saving the 1ST lesson of the NEW cycle sends only the new-month start
   messages — never "O‘quv oyi yakunlandi!" (also via the date rollover path).
3. Genuinely different student-specific messages keep one observer copy each.

Driven through the real submit_attendance pipeline on in-memory sheets and the
real ObserverMirrorRequestMiddleware on a fake bot session.
"""

import asyncio
from datetime import date

from app import database
from app.services import observers as obs
from tests.test_cycle_first_lesson_debt_and_auto_att_msg import FIRST_LESSON, _env, _new_cycle
from tests.test_observer_dedup_clean_receipts_cycle_notice import (  # noqa: F401  (fixture)
    OBSERVER,
    MirrorBot,
    observer_world,
)

TEACHER = 930
DEC_LESSONS = [date(2026, 12, 14), date(2026, 12, 16), date(2026, 12, 21), date(2026, 12, 23)]
NEXT_FIRST = date(2026, 12, 28)  # Monday after the 4th lesson
ENDED = ("O‘quv oyi yakunlandi", "Ўқув ойи якунланди")
STUDENT_PARENT_CHATS = (8001, 8002, 8101, 8102)


def run(coro):
    async def _wrapped():
        result = await coro
        await obs.drain_mirror_tasks()
        return result

    return asyncio.run(_wrapped())


def _submit(env, name, day, marks):
    env.attendance.today_tashkent = lambda: day
    return run(env.attendance.submit_attendance(
        env.bot, TEACHER, "Aziza Rahimova", "latn", name, day, marks, notify_admins=False,
    ))


def _ended_msgs(bot, chat_id):
    return [m for m in bot.to(chat_id) if any(e in m for e in ENDED)]


def _setup(monkeypatch, name):
    from tests.conftest import FakeWS

    # Cell colouring of the closed cycle row is a no-op on the in-memory sheet.
    monkeypatch.setattr(FakeWS, "format", lambda self, *_a, **_k: None, raising=False)
    env = _env(monkeypatch, name)
    env.bot = MirrorBot()
    monkeypatch.setattr(env.attendance, "today_tashkent", lambda: FIRST_LESSON)
    return env


def test_last_lesson_sends_cycle_end_once_with_one_observer_copy(observer_world, monkeypatch):
    name = "End Notice 1"
    env = _setup(monkeypatch, name)
    title = _new_cycle(env, name)
    marks = {"S1": "✅", "S2": "✅"}
    for day in DEC_LESSONS[:3]:
        _submit(env, name, day, marks)
    assert not any(_ended_msgs(env.bot, cid) for cid in STUDENT_PARENT_CHATS)  # not before the last lesson

    result = _submit(env, name, DEC_LESSONS[3], marks)
    assert result["lesson_number"] == 4
    for cid in STUDENT_PARENT_CHATS:
        msgs = _ended_msgs(env.bot, cid)
        assert len(msgs) == 1, cid
        assert title in msgs[0]
    latn = _ended_msgs(env.bot, 8001)[0]
    assert "📅 Davr: <b>14.12.2026 – 23.12.2026</b>" in latn
    assert "🆕 Navbatdagi o‘quv oyi:" in latn and "28" in latn  # next cycle starts 28.12
    assert "To‘lovlarni o‘z vaqtida amalga oshirishingiz so‘raladi." in latn  # payment reminder kept
    assert "📅 Давр: <b>14.12.2026 – 23.12.2026</b>" in _ended_msgs(env.bot, 8101)[0]

    copies = [c for c in env.bot.copies() if any(e in c for e in ENDED)]
    assert len(copies) == 1
    assert copies[0].startswith(f"<b>👁 Kuzatuvchi nusxasi | Guruh: {name} (2 ta talabaga yuborildi)</b>\n\n")
    assert "Talaba:" not in copies[0].split("\n")[0]  # no per-student header

    # Idempotent: re-saving the last lesson (or a second trigger) sends nothing new.
    before = len(env.bot.requests)
    _submit(env, name, DEC_LESSONS[3], {"S1": "✅", "S2": "❌"})
    assert all(len(_ended_msgs(env.bot, cid)) == 1 for cid in STUDENT_PARENT_CHATS)
    assert not run(database.claim_cycle_event(name, title, "cycle_ended"))
    assert len([c for c in env.bot.copies() if any(e in c for e in ENDED)]) == 1
    assert len(env.bot.requests) >= before

    # 2. The NEW cycle's 1st lesson: only the new-month start, never "yakunlandi".
    sent_before = {cid: len(_ended_msgs(env.bot, cid)) for cid in STUDENT_PARENT_CHATS}
    result = _submit(env, name, NEXT_FIRST, marks)
    assert result["lesson_number"] == 1
    assert {cid: len(_ended_msgs(env.bot, cid)) for cid in STUDENT_PARENT_CHATS} == sent_before
    starts = [p for p in env.bot.to(-1009990077) if "Yangi o'quv oyi boshlandi" in p]
    assert len(starts) == 2  # 14.12 cycle earlier + exactly one for the new 28.12 cycle
    assert "🗓 Davr: <b>28.12.2026 – " in starts[-1]
    assert any("Yangi o‘quv oyi boshlandi" in m for m in env.bot.to(8001))  # fee notice of the new month


def test_rollover_on_new_month_first_lesson_never_sends_cycle_end(observer_world, monkeypatch):
    """The old cycle ran out without its completion: the date after its end is
    the new month's 1st lesson -> the old cycle is closed silently."""
    name = "End Notice 2"
    env = _setup(monkeypatch, name)
    res = run(env.attendance.ensure_lesson_date_ready(env.bot, TEACHER, name, FIRST_LESSON))
    assert res["status"] == "rolled_over"
    result = _submit(env, name, FIRST_LESSON, {"S1": "✅", "S2": "✅"})
    assert result["lesson_number"] == 1
    every_text = [str(m.text) for m in env.bot.requests]
    assert not any(e in t for t in every_text for e in ENDED)
    assert sum("Yangi o'quv oyi boshlandi" in p for p in env.bot.to(-1009990077)) == 1


def test_student_specific_messages_keep_individual_observer_copies(observer_world):
    a, b = 9_310_001, 9_310_002
    run(database.upsert_user(a, role="student", full_name="Abduraxim", lang="latn"))
    run(database.upsert_user(b, role="student", full_name="Botir", lang="latn"))
    bot = MirrorBot()
    run(bot.send_message(a, "✅ <b>To'lovingiz tasdiqlandi!</b>\n👤 Talaba: <b>Abduraxim</b>", parse_mode="HTML"))
    run(bot.send_message(b, "⚠️ Qarz: <b>850,000 so'm</b>\n👤 Talaba: <b>Botir</b>", parse_mode="HTML"))
    copies = bot.copies()
    assert len(copies) == 2
    assert f"Talaba: Abduraxim ({a})" in copies[0] and f"Talaba: Botir ({b})" in copies[1]

    # Inside a broadcast scope, different bodies are different payloads: one copy each.
    async def _scoped():
        async with obs.digest_scope(bot) as digest:
            for cid, body in ((a, "Qarz: 425,000 so'm"), (b, "Qarz: 850,000 so'm")):
                await bot.send_message(cid, body)
                digest.add(group="G1", kind="debt", when="d", bodies={"latn": body}, recipient=str(cid))

    run(_scoped())
    digest_copies = bot.copies()[2:]
    assert len(digest_copies) == 2
    assert all("(1 ta talabaga yuborildi)" in c for c in digest_copies)
