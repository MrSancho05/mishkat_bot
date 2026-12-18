"""
1) Tense-aware lesson period phrase (Asia/Tashkent "today"):
   finished -> "bo'lib o'tgan darslar uchun";
   ongoing / upcoming -> "bo'lib o'tadigan darslar uchun".
2) Admin-only deploy notice: one message per new commit, none for the same
   commit; non-admin roles get nothing when their keyboard signature is
   unchanged.
"""

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

import app.config as config
from app import database
from app.services import deploy_notice, keyboard_refresh, payment_notice, period_span

START, END = date(2026, 12, 15), date(2027, 1, 9)


def run(coro):
    return asyncio.run(coro)


def _today(monkeypatch, d):
    monkeypatch.setattr(period_span, "today_tashkent_date", lambda: d)


# ---------------------------------------------------------------- tense


def test_finished_period_says_otgan(monkeypatch):
    _today(monkeypatch, date(2027, 1, 10))  # end < today
    assert period_span.period_phrase(START, END) == (
        "15.12.2026 sanadan 09.01.2027 sanagacha bo'lib o'tgan darslar uchun"
    )
    assert period_span.period_phrase(START, END, "cyrl").endswith("бўлиб ўтган дарслар учун")
    text = payment_notice.confirmation_text("latn", "Ali", "Kids 1", "Dekabr 2026", span={"start": START, "end": END})
    assert "bo'lib o'tgan darslar uchun" in text and "o'tadigan" not in text


@pytest.mark.parametrize("today", [START, date(2026, 12, 18), END, date(2026, 12, 1)])
def test_ongoing_or_upcoming_period_says_otadigan(monkeypatch, today):
    _today(monkeypatch, today)  # start <= today <= end, and today < start
    assert period_span.period_phrase(START, END) == (
        "15.12.2026 sanadan 09.01.2027 sanagacha bo'lib o'tadigan darslar uchun"
    )
    assert period_span.period_phrase(START, END, "cyrl").endswith("бўлиб ўтадиган дарслар учун")
    full = period_span.period_full(START, END)
    assert full == "Dekabr 2026 – Yanvar 2027 (15.12.2026 sanadan 09.01.2027 sanagacha bo'lib o'tadigan darslar uchun)"
    text = payment_notice.confirmation_text("latn", "Ali", "Kids 1", "Dekabr 2026", span={"start": START, "end": END})
    assert "bo'lib o'tadigan darslar uchun" in text


def test_completed_flag_forces_past_tense(monkeypatch):
    _today(monkeypatch, date(2026, 12, 18))
    assert period_span.period_phrase(START, END, completed=True).endswith("bo'lib o'tgan darslar uchun")
    assert period_span.period_phrase(START, END, today=date(2027, 2, 1)).endswith("bo'lib o'tgan darslar uchun")


# ---------------------------------------------------------------- deploy notice

ADMINS = [9_500_001, 9_500_002]


class FakeBot:
    def __init__(self, fail=()):
        self.sent = []
        self.fail = set(fail)

    async def send_message(self, chat_id, text, **kw):
        if int(chat_id) in self.fail:
            raise RuntimeError("blocked")
        self.sent.append({"chat_id": int(chat_id), "text": text, **kw})
        return SimpleNamespace(message_id=len(self.sent))


@pytest.fixture
def deploy_env(monkeypatch):
    run(database.init_db())
    run(database.set_bot_state(deploy_notice.STATE_KEY, "oldsha1"))
    monkeypatch.setattr(config, "ADMIN_IDS", list(ADMINS))
    yield


def test_new_sha_notifies_each_admin_once_and_stores_it(deploy_env):
    bot = FakeBot()
    sent = run(deploy_notice.notify_admins_on_deploy(bot, version=("abc1234", "Fix <period> phrasing")))
    assert sent == 2
    assert sorted(m["chat_id"] for m in bot.sent) == ADMINS
    text = bot.sent[0]["text"]
    assert text.startswith("✅ <b>Bot muvaffaqiyatli yangilandi!</b>\n🔖 Versiya: <code>abc1234</code>\n")
    assert "📝 O'zgarish: Fix &lt;period&gt; phrasing\n🕒 Vaqt: " in text
    assert run(database.get_bot_state(deploy_notice.STATE_KEY)) == "abc1234"


def test_same_sha_sends_nothing(deploy_env):
    run(database.set_bot_state(deploy_notice.STATE_KEY, "abc1234"))
    bot = FakeBot()
    assert run(deploy_notice.notify_admins_on_deploy(bot, version=("abc1234", "x"))) == 0
    assert bot.sent == []


def test_failed_admin_send_does_not_stop_others(deploy_env):
    bot = FakeBot(fail={ADMINS[0]})
    assert run(deploy_notice.notify_admins_on_deploy(bot, version=("def5678", "y"))) == 1
    assert [m["chat_id"] for m in bot.sent] == [ADMINS[1]]
    assert run(database.get_bot_state(deploy_notice.STATE_KEY)) == "def5678"


def test_version_falls_back_to_env(monkeypatch):
    monkeypatch.setattr(deploy_notice, "_git", lambda *a: "")
    monkeypatch.setenv("BOT_VERSION", "envsha9")
    monkeypatch.setenv("BOT_COMMIT_SUBJECT", "From env")
    assert deploy_notice.current_version() == ("envsha9", "From env")


def test_unchanged_keyboard_signature_sends_nothing_to_other_roles(monkeypatch):
    run(database.init_db())
    users = {9_500_101: "student", 9_500_102: "teacher", 9_500_103: "parent"}

    async def _seed():
        for uid, role in users.items():
            await database.upsert_user(uid, role=role, full_name=f"User {uid}", lang="latn")
            _r, _m, sig = await keyboard_refresh.expected_keyboard(uid)
            await database.set_keyboard_sig(uid, sig, role)

    async def _ids():
        return list(users)

    monkeypatch.setattr(config, "ADMIN_IDS", [])
    monkeypatch.setattr(database, "list_keyboard_user_ids", _ids)
    keyboard_refresh.clear_cache()
    run(_seed())
    keyboard_refresh.clear_cache()
    bot = FakeBot()
    stats = run(keyboard_refresh.refresh_all_keyboards(bot, delay=0))
    keyboard_refresh.clear_cache()
    assert stats["sent"] == 0 and bot.sent == []
