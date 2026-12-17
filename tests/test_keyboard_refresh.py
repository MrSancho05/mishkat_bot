"""
🔄 Zero-/start reply keyboard refresh:
(a) unchanged stored signature -> zero sends on restart;
(b) changed button label / layout -> exactly 1 silent send per active user and
    last_kb_sig updated;
(c) a blocked user never stops the loop;
plus the interaction path (next plain reply carries the fresh keyboard).
"""

import asyncio
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

import app.config as config
import app.keyboards as keyboards
from app import database
from app.services import keyboard_refresh as kr

USERS = {9_400_001: "student", 9_400_002: "teacher", 9_400_003: "parent", 9_400_004: "admin"}
BLOCKED = 9_400_002


def run(coro):
    return asyncio.run(coro)


class FakeBot:
    def __init__(self, blocked=()):
        self.sent: list[dict] = []
        self.blocked = set(blocked)

    async def send_message(self, chat_id, text, **kw):
        if int(chat_id) in self.blocked:
            raise TelegramForbiddenError(
                method=SendMessage(chat_id=chat_id, text=text), message="Forbidden: bot was blocked by the user"
            )
        self.sent.append({"chat_id": int(chat_id), "text": text, **kw})
        return SimpleNamespace(message_id=len(self.sent))


@pytest.fixture
def kb_env(monkeypatch):
    run(database.init_db())

    async def _seed():
        for uid, role in USERS.items():
            await database.upsert_user(uid, role=role, full_name=f"User {uid}", lang="latn")
            await database.set_keyboard_sig(uid, "", "")

    run(_seed())
    kr.clear_cache()
    monkeypatch.setattr(config, "ADMIN_IDS", [])
    monkeypatch.setattr(database, "list_keyboard_user_ids", lambda: _ids())
    yield
    kr.clear_cache()


async def _ids():
    return list(USERS)


def test_signature_depends_on_role_labels_and_layout():
    one_row = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="A"), KeyboardButton(text="B")]])
    two_rows = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="A")], [KeyboardButton(text="B")]])
    renamed = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="A"), KeyboardButton(text="C")]])
    sig = kr.compute_keyboard_signature("student", one_row)
    assert len(sig) == 16 and sig == kr.compute_keyboard_signature("student", one_row)
    assert sig != kr.compute_keyboard_signature("parent", one_row)
    assert sig != kr.compute_keyboard_signature("student", two_rows)
    assert sig != kr.compute_keyboard_signature("student", renamed)


def test_startup_refresh_sends_once_then_never_again(kb_env):
    bot = FakeBot()
    stats = run(kr.refresh_all_keyboards(bot, delay=0))
    assert stats["sent"] == 4 and sorted(m["chat_id"] for m in bot.sent) == sorted(USERS)
    for msg in bot.sent:
        assert msg["disable_notification"] is True
        assert isinstance(msg["reply_markup"], ReplyKeyboardMarkup)
        assert msg["text"] == "🔄 Bot yangilandi — pastki tugmalar yangi holatga moslashtirildi."
    for uid in USERS:
        _role, _m, sig = run(kr.expected_keyboard(uid))
        assert run(database.get_keyboard_sig(uid)) == sig

    # (a) A normal restart with unchanged keyboards: zero sends.
    kr.clear_cache()
    bot2 = FakeBot()
    stats2 = run(kr.refresh_all_keyboards(bot2, delay=0))
    assert bot2.sent == [] and stats2["unchanged"] == 4 and stats2["sent"] == 0


def test_changed_layout_sends_one_silent_message_per_user(kb_env, monkeypatch):
    run(kr.refresh_all_keyboards(FakeBot(), delay=0))
    old_sigs = {uid: run(database.get_keyboard_sig(uid)) for uid in USERS}

    # (b) A deploy renames / adds a button.
    original = keyboards.get_main_menu_kb

    def new_layout(role, lang="latn", has_dual_role=False):
        markup = original(role, lang, has_dual_role=has_dual_role)
        rows = [list(r) for r in markup.keyboard] + [[KeyboardButton(text="🆕 Yangi bo'lim")]]
        return markup.model_copy(update={"keyboard": rows})

    monkeypatch.setattr(keyboards, "get_main_menu_kb", new_layout)
    kr.clear_cache()
    bot = FakeBot()
    stats = run(kr.refresh_all_keyboards(bot, delay=0))
    assert stats["sent"] == 4
    assert sorted(m["chat_id"] for m in bot.sent) == sorted(USERS)  # exactly 1 per user
    assert all(m["disable_notification"] is True for m in bot.sent)
    assert all(m["reply_markup"].keyboard[-1][0].text == "🆕 Yangi bo'lim" for m in bot.sent)
    for uid in USERS:
        new_sig = run(database.get_keyboard_sig(uid))
        assert new_sig != old_sigs[uid] and new_sig == run(kr.expected_keyboard(uid))[2]


def test_blocked_user_does_not_stop_the_loop(kb_env):
    bot = FakeBot(blocked={BLOCKED})
    stats = run(kr.refresh_all_keyboards(bot, delay=0))
    assert stats["failed"] == 1 and stats["sent"] == 3
    assert sorted(m["chat_id"] for m in bot.sent) == sorted(u for u in USERS if u != BLOCKED)
    assert run(database.get_keyboard_sig(BLOCKED)) == ""  # retried on a later refresh


def test_next_plain_reply_carries_fresh_keyboard_and_records_it(kb_env):
    uid = 9_400_001
    calls: list = []

    async def make_request(_bot, method):
        calls.append(method)
        return SimpleNamespace(message_id=len(calls))

    mw = kr.KeyboardRefreshRequestMiddleware()
    update_mw = kr.KeyboardRefreshMiddleware()
    event = SimpleNamespace(from_user=SimpleNamespace(id=uid), chat=SimpleNamespace(type="private"))

    async def handler(_event, _data):
        await mw(make_request, None, SendMessage(chat_id=uid, text="javob 1"))
        await mw(make_request, None, SendMessage(chat_id=uid, text="javob 2"))

    run(update_mw(handler, event, {"raw_state": None}))
    assert isinstance(calls[0].reply_markup, ReplyKeyboardMarkup)  # fresh keyboard attached once
    assert calls[1].reply_markup is None
    assert run(database.get_keyboard_sig(uid)) == run(kr.expected_keyboard(uid))[2]

    # Now in sync: the next interaction attaches nothing.
    calls.clear()
    run(update_mw(handler, event, {"raw_state": None}))
    assert all(c.reply_markup is None for c in calls)


def test_form_in_progress_is_never_disturbed(kb_env):
    uid = 9_400_003
    calls: list = []

    async def make_request(_bot, method):
        calls.append(method)
        return SimpleNamespace(message_id=1)

    mw = kr.KeyboardRefreshRequestMiddleware()
    event = SimpleNamespace(from_user=SimpleNamespace(id=uid), chat=SimpleNamespace(type="private"))

    async def handler(_event, _data):
        await mw(make_request, None, SendMessage(chat_id=uid, text="Summani kiriting"))

    run(kr.KeyboardRefreshMiddleware()(handler, event, {"raw_state": "PaymentStates:amount"}))
    assert calls[0].reply_markup is None
    assert run(database.get_keyboard_sig(uid)) == ""


def test_handler_sent_main_keyboard_is_recorded(kb_env):
    uid = 9_400_004
    role, markup, sig = run(kr.expected_keyboard(uid))
    assert role == "admin"

    async def make_request(_bot, method):
        return SimpleNamespace(message_id=1)

    run(kr.KeyboardRefreshRequestMiddleware()(make_request, None,
                                              SendMessage(chat_id=uid, text="🏠", reply_markup=markup)))
    assert run(database.get_keyboard_sig(uid)) == sig
