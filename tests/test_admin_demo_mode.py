"""An Admin switched to Talaba / Ota-ona sees sample data only: no writes, no
real person, and always a way back."""

import asyncio
import re
import sqlite3
from pathlib import Path

import pytest
from aiogram.types import CallbackQuery, Chat, Message, User

from app import config, database
from app.handlers import demo as H
from app.handlers import start
from app.services import demo_mode as D
from app.services import keyboard_refresh
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_receipt_direct_and_cheklar_errors import NOW, ApiBot, media

ADMIN, PARENT, STUDENT = 9_660_001, 9_660_002, 9_660_003
FORBIDDEN = re.compile(r"sikl|tsikl|цикл|сикл|hali tizimga|ҳали тизимга", re.I)
BANNER = {"student": "🧪 <b>Demo rejim: Talaba</b>", "parent": "🧪 <b>Demo rejim: Ota-ona</b>"}


def run(coro):
    return asyncio.run(coro)


class Sheets:
    """Only the lookups: any other call (every write included) fails the test."""

    students = [{"Talaba_ID": "R-1", "F.I.O.": "Haqiqiy Bola", "Guruh": "G",
                 "Talaba_Chat_ID": str(STUDENT), "Otasi_Chat_ID": str(PARENT)}]

    def get_all_students(self, *_a, **_k):
        return [dict(s) for s in self.students]

    def get_student_by_id(self, sid):
        return next((dict(s) for s in self.students if s["Talaba_ID"] == sid), None)

    async def a_get_student_by_chat_id(self, uid):
        return next((dict(s) for s in self.students if s["Talaba_Chat_ID"] == str(uid)), None)


@pytest.fixture
def env(monkeypatch):
    run(database.init_db())
    sheets = Sheets()
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    for path in ("app.sheets.get_sheets_manager", "app.handlers.payments.get_sheets_manager",
                 "app.handlers.start.get_sheets_manager"):
        monkeypatch.setattr(path, lambda: sheets)
    for uid, role in ((ADMIN, "admin"), (PARENT, "parent"), (STUDENT, "student")):
        run(database.upsert_user(uid, role=role, roles=[role], full_name=role, lang="latn"))
    set_active(ADMIN, "admin")
    D.forget(ADMIN)
    yield sheets
    set_active(ADMIN, "admin")


def set_active(uid, role):
    with sqlite3.connect(database.DB_PATH) as db:
        db.execute("UPDATE users SET active_role = ? WHERE telegram_id = ?;", (role, uid))


def dump():
    with sqlite3.connect(database.DB_PATH) as db:
        return list(db.iterdump())


class Gate:
    def __init__(self):
        self.bot, self.state, self.passed = ApiBot(), FakeState(), []

    def _run(self, event):
        async def handler(e, _data):
            self.passed.append(e)

        run(H.DemoModeMiddleware()(handler, event, {"state": self.state}))

    def say(self, uid, text=None, **kw):
        self._run(media(self.bot, uid, text=text, **kw) if text else media(self.bot, uid, **kw))
        return self.last()

    def tap(self, uid, data, chat_type="private"):
        msg = Message(message_id=50, date=NOW, chat=Chat(id=uid, type=chat_type), text="x").as_(self.bot)
        self._run(CallbackQuery(id="1", from_user=User(id=uid, is_bot=False, first_name="A"),
                                chat_instance="1", data=data, message=msg).as_(self.bot))
        return self.last()

    def last(self):
        return next((m for m in reversed(self.bot.calls)
                     if type(m).__name__ in {"SendMessage", "EditMessageText"}), None)


def labels(markup):
    rows = getattr(markup, "inline_keyboard", None) or markup.keyboard
    return [b.text for row in rows for b in row]


def switch(gate, role):
    msg = Message(message_id=50, date=NOW, chat=Chat(id=ADMIN, type="private"), text="x").as_(gate.bot)
    run(start.cb_main_admin_role_switch(
        CallbackQuery(id="1", from_user=User(id=ADMIN, is_bot=False, first_name="A"), chat_instance="1",
                      data=f"main_role:{role}", message=msg).as_(gate.bot), sheets=Sheets()))


@pytest.mark.parametrize("role", ["student", "parent"])
def test_switching_opens_demo_with_every_screen_and_writes_nothing(env, role):
    gate = Gate()
    switch(gate, role)
    welcome = gate.last()
    assert welcome.text.startswith(BANNER[role])
    assert "🔙 Adminga qaytish" in labels(welcome.reply_markup)
    assert not [d for m in gate.bot.calls if getattr(m, "reply_markup", None)
                for d in str(m.reply_markup).split() if "rcpt:" in d]

    before, start_at = dump(), len(gate.bot.calls)
    pay = gate.say(ADMIN, "💳 To'lov & Chek")
    study = gate.say(ADMIN, "📊 Davomat & Dars")
    profile = gate.say(ADMIN, "👤 Profil")
    for screen in (pay, study, profile):
        assert screen.text.startswith(BANNER[role])
    assert "to‘langan" in pay.text and "to‘lanmagan" in pay.text
    assert re.search(r"\(\d\d\.\d\d\.\d{4} – \d\d\.\d\d\.\d{4}\)", pay.text)
    assert "✅ Keldi" in study.text and "❌ Kelmadi" in study.text and "Sababli" in study.text
    children = ["Sinov Farzand 1", "Sinov Farzand 2"] if role == "parent" else ["Sinov Talaba"]
    assert all(name in pay.text and name in study.text for name in children)

    full = gate.tap(ADMIN, "demo:pay:full")
    assert "Darslar:" in full.text and "🔼 Qisqacha" in labels(full.reply_markup)
    short = gate.tap(ADMIN, "demo:pay:short")
    assert "Darslar:" not in short.text and "📄 Batafsil" in labels(short.reply_markup)
    for data in ("demo:schedule", "demo:group", "demo:study", "demo:me", "demo:profile", "demo:roles"):
        assert gate.tap(ADMIN, data).text.startswith(BANNER[role])

    # Writes are only simulated: buttons, real callbacks, files, forms, deep links.
    for data in ("demo:write", "rcpt:start:R-1", "rcpt:fam:all", "profile_edit:name", "pay_ok:1"):
        gate.tap(ADMIN, data)
        alert = gate.bot.of("AnswerCallbackQuery")[-1]
        assert alert.show_alert and "Google Sheets'ga yozilmadi" in alert.text
    for reply in (gate.say(ADMIN, pdf="CHEK"), gate.say(ADMIN, "📎 Chek biriktirish"),
                  gate.say(ADMIN, "Ali to'ladi")):
        assert reply.text.startswith(BANNER[role]) and "yozilmadi" in reply.text
    assert gate.say(ADMIN, "/start parent_R-1").text.startswith(BANNER[role])

    assert dump() == before and not gate.passed
    sent = gate.bot.calls[start_at:]
    assert {getattr(m, "chat_id", ADMIN) for m in sent} == {ADMIN}  # nothing to Cheklar
    assert not [m for m in sent if type(m).__name__ in {"SendPhoto", "SendDocument"}]
    assert not FORBIDDEN.search(" ".join(str(getattr(m, "text", "") or "") for m in sent))


def test_demo_in_cyrillic_stays_in_memory(env):
    set_active(ADMIN, "parent")
    before, gate = dump(), Gate()
    gate.tap(ADMIN, "demo:lang")
    for screen in (gate.say(ADMIN, "💳 Тўлов & Чек"), gate.say(ADMIN, "📊 Давомат & Дарс"),
                   gate.say(ADMIN, "👤 Профил"), gate.tap(ADMIN, "demo:pay:full"),
                   gate.tap(ADMIN, "demo:schedule")):
        assert screen.text.startswith("🧪 <b>Демо режим: Ота-она</b>")
        assert not re.search("[A-Za-z]", re.sub(r"<[^>]+>", "", screen.text)), screen.text
        assert not FORBIDDEN.search(screen.text)
    assert dump() == before


@pytest.mark.parametrize("uid", [PARENT, STUDENT])
def test_others_never_get_demo(env, uid):
    gate = Gate()
    assert not run(D.get_effective_viewer_context(uid)).demo
    for text in ("💳 To'lov & Chek", "👤 Profil", "/admin", "🔙 Adminga qaytish"):
        gate.say(uid, text)
    assert len(gate.passed) == 4 and not gate.bot.calls
    gate.tap(uid, "demo:pay:full")
    gate.tap(uid, "demo:exit")
    assert len(gate.passed) == 4 and not [m for m in gate.bot.calls if type(m).__name__ != "AnswerCallbackQuery"]
    assert run(database.get_user(uid))["role"] != "admin"


def test_a_linked_admin_and_group_chats_keep_the_real_handlers(env):
    set_active(ADMIN, "parent")
    env.students = [{**Sheets.students[0], "Otasi_Chat_ID": str(ADMIN)}]
    gate = Gate()
    assert not run(D.get_effective_viewer_context(ADMIN)).demo
    gate.say(ADMIN, "💳 To'lov & Chek")
    env.students = Sheets.students
    gate.tap(ADMIN, "pay_ok:1", chat_type="supergroup")  # «Cheklar» still works in demo
    gate.tap(ADMIN, "main_role:teacher")
    assert len(gate.passed) == 3


@pytest.mark.parametrize("how", ["/admin", "🔙 Adminga qaytish", "🔙 Админга қайтиш", "demo:exit"])
def test_exit_restores_the_admin_menu(env, how):
    set_active(ADMIN, "student")
    D.set_lang(ADMIN, "cyrl")
    gate = Gate()
    gate.state.state = "ProfileEditStates:viewing_profile"
    reply = gate.tap(ADMIN, how) if how.startswith("demo:") else gate.say(ADMIN, how)
    assert "📋 Bugun" in labels(reply.reply_markup) and "Demo" not in reply.text
    assert run(database.get_user(ADMIN))["active_role"] == "admin" and gate.state.state is None
    assert not run(D.get_effective_viewer_context(ADMIN)).demo and ADMIN not in D._LANG
    gate.tap(ADMIN, "demo:pay:full")  # an old demo button
    assert gate.bot.of("AnswerCallbackQuery")[-1].text == "Demo rejim yakunlangan."


def test_keyboard_refresh_keeps_the_way_back(env):
    set_active(ADMIN, "parent")
    _role, markup, _sig = run(keyboard_refresh.expected_keyboard(ADMIN))
    assert "🔙 Adminga qaytish" in labels(markup)


def test_the_gate_is_registered_before_everything_that_writes():
    source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    for kind in ("dp.message.outer_middleware(", "dp.callback_query.outer_middleware("):
        assert source[source.index(kind):].startswith(kind + "demo_mode)")
