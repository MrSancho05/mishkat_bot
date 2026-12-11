"""
👁 Kuzatuvchi (observer) role.

1. Private messages to Ustoz / Talaba / Ota-ona -> exactly 1 mirrored copy with
   the "👁 Kuzatuvchi nusxasi | {Rol}: {Ism} ({chat_id})" header.
2. Admin messages are never mirrored.
3. Group chats (chat_id < 0) are never mirrored.
4. No recursion: messages sent to observers (and the copies themselves) are
   never mirrored again.
5. Admins invite / assign / remove observers via the buttons and the Voice AI.

The real ObserverMirrorRequestMiddleware runs on a fake bot session; nothing
talks to Telegram, Google Sheets or Gemini.
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from aiogram.methods import EditMessageText, SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Chat, Message, User

from app import ai_assistant as ai
from app import database
from app.handlers import observers as observer_handlers
from app.handlers import start as start_handlers
from app.keyboards import admin_more_menu_kb, get_main_menu_kb
from app.locales import t
from app.middlewares import ObserverMirrorRequestMiddleware, ObserverReadOnlyMiddleware
from app.services import observers as obs

ADMIN = 1  # conftest: ADMIN_IDS=1
TEACHER, STUDENT, PARENT, GUEST = 201, 202, 203, 204
OBSERVER = 300
CANDIDATE = 305


# ----------------------------------------------------------------------
# Fake bot session: every request goes through the real mirror middleware
# ----------------------------------------------------------------------


class MirrorBot:
    def __init__(self):
        self.mw = ObserverMirrorRequestMiddleware()
        self.default = SimpleNamespace(parse_mode="HTML")
        self.requests: list = []
        self._next_id = 100

    async def _make_request(self, _bot, method):
        self._next_id += 1
        self.requests.append(method)
        if type(method).__name__ == "AnswerCallbackQuery":
            return True
        chat = SimpleNamespace(id=getattr(method, "chat_id", None))
        if type(method).__name__ == "EditMessageText":
            return SimpleNamespace(message_id=method.message_id, chat=chat)
        return SimpleNamespace(message_id=self._next_id, chat=chat)

    async def __call__(self, method):
        return await self.mw(self._make_request, self, method)

    async def send_message(self, chat_id, text, **kw):
        return await self(SendMessage(chat_id=chat_id, text=text, **kw))

    async def edit_message_text(self, text, chat_id, message_id, **kw):
        return await self(EditMessageText(text=text, chat_id=chat_id, message_id=message_id, **kw))

    async def copy_message(self, **kw):
        self.requests.append(SimpleNamespace(kind="CopyMessage", **kw))
        return SimpleNamespace(message_id=1)

    async def copy_messages(self, **kw):
        self.requests.append(SimpleNamespace(kind="CopyMessages", **kw))
        return []

    async def get_me(self):
        return SimpleNamespace(username="mishkat_test_bot")

    # helpers
    def texts_to(self, chat_id):
        return [
            str(m.text)
            for m in self.requests
            if type(m).__name__ in {"SendMessage", "EditMessageText"} and str(m.chat_id) == str(chat_id)
        ]

    def copies_to(self, chat_id):
        return [x for x in self.texts_to(chat_id) if "Kuzatuvchi nusxasi" in x or "Кузатувчи нусхаси" in x]


class FakeState:
    def __init__(self):
        self.state = None

    async def clear(self):
        self.state = None

    async def set_state(self, value):
        self.state = value

    async def get_state(self):
        return self.state


def _msg(bot, user_id, text, chat_id=None):
    chat_id = user_id if chat_id is None else chat_id
    message = Message(
        message_id=7,
        date=datetime.now(),
        chat=Chat(id=chat_id, type="private" if chat_id > 0 else "supergroup"),
        from_user=User(id=user_id, is_bot=False, first_name="Test", last_name="User"),
        text=text,
    )
    return message.as_(bot)


def _cb(bot, user_id, data):
    message = _msg(bot, user_id, "panel")
    cb = CallbackQuery(
        id="cb1",
        from_user=User(id=user_id, is_bot=False, first_name="Admin"),
        chat_instance="ci",
        data=data,
        message=message,
    )
    return cb.as_(bot)


def arun(coro):
    async def _wrapped():
        result = await coro
        await obs.drain_mirror_tasks()
        return result

    return asyncio.run(_wrapped())


@pytest.fixture
def world():
    asyncio.run(database.init_db())

    async def _seed():
        for tid in (OBSERVER, CANDIDATE, 301):
            await database.remove_observer(tid)
        await database.upsert_user(TEACHER, role="teacher", full_name="Karim Ustoz", lang="latn")
        await database.upsert_user(STUDENT, role="student", full_name="Ali Valiyev", lang="latn")
        await database.upsert_user(PARENT, role="parent", full_name="Vali Ota", lang="latn")
        await database.upsert_user(GUEST, role="guest", full_name="Mehmon", lang="latn")
        await database.upsert_user(ADMIN, role="admin", full_name="Bosh Admin", lang="latn")
        await database.upsert_user(OBSERVER, full_name="Nazorat Kuzatuvchi", lang="latn")
        await database.set_user_lang(OBSERVER, "latn")
        await database.add_observer(OBSERVER, "Nazorat Kuzatuvchi", added_by=ADMIN)

    asyncio.run(_seed())
    obs.clear_caches()
    obs._OBSERVER_LOCKS.clear()
    obs._DEFERRED.clear()
    yield

    async def _cleanup():
        for row in await database.list_observers():
            await database.remove_observer(int(row["telegram_id"]))

    asyncio.run(_cleanup())
    obs.clear_caches()
    obs._OBSERVER_LOCKS.clear()


# ----------------------------------------------------------------------
# 1. Ustoz / Talaba / Ota-ona -> exactly one mirrored copy with the header
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "chat_id,role_label,name",
    [(TEACHER, "Ustoz", "Karim Ustoz"), (STUDENT, "Talaba", "Ali Valiyev"), (PARENT, "Ota-ona", "Vali Ota")],
)
def test_private_messages_of_non_admin_roles_are_mirrored_once(world, chat_id, role_label, name):
    bot = MirrorBot()
    body = "📚 Bugungi dars mavzusi: <b>Present Simple</b>"
    arun(bot.send_message(chat_id, body))
    assert bot.texts_to(chat_id) == [body]  # primary delivery untouched
    copies = bot.copies_to(OBSERVER)
    assert len(copies) == 1
    header = f"👁 Kuzatuvchi nusxasi | {role_label}: {name} ({chat_id})"
    assert header in copies[0]
    assert copies[0].endswith(body)  # exact message text follows the header


def test_copy_is_localized_into_observer_script(world):
    asyncio.run(database.set_user_lang(OBSERVER, "cyrl"))
    bot = MirrorBot()
    arun(bot.send_message(STUDENT, "Bugun dars bor."))
    copies = bot.copies_to(OBSERVER)
    assert len(copies) == 1
    assert "👁 Кузатувчи нусхаси | Талаба: " in copies[0]
    assert f"({STUDENT})" in copies[0]
    assert "Бугун дарс бор." in copies[0]


def test_two_observers_each_get_one_copy(world):
    asyncio.run(database.add_observer(301, "Ikkinchi Kuzatuvchi", added_by=ADMIN))
    obs.clear_caches()
    bot = MirrorBot()
    arun(bot.send_message(TEACHER, "Yo‘qlama eslatmasi"))
    assert len(bot.copies_to(OBSERVER)) == 1
    assert len(bot.copies_to(301)) == 1


def test_thinking_bubble_is_not_mirrored_only_the_final_answer(world):
    bot = MirrorBot()

    async def flow():
        bubble = await bot.send_message(TEACHER, ai.tr("think_1", "latn"), parse_mode=None)
        await obs.drain_mirror_tasks()
        await bot.edit_message_text("Kids 2: 5 ta talaba keldi.", chat_id=TEACHER, message_id=bubble.message_id)

    arun(flow())
    copies = bot.copies_to(OBSERVER)
    assert len(copies) == 1
    assert "Kids 2: 5 ta talaba keldi." in copies[0]
    assert ai.tr("think_1", "latn") not in copies[0]


def test_media_with_caption_is_copied_with_header(world):
    bot = MirrorBot()
    arun(bot(SendPhoto(chat_id=PARENT, photo="file-id", caption="Chek")))
    copies = [r for r in bot.requests if getattr(r, "kind", "") == "CopyMessage"]
    assert len(copies) == 1
    assert copies[0].chat_id == OBSERVER and copies[0].from_chat_id == PARENT
    assert "Kuzatuvchi nusxasi | Ota-ona: Vali Ota" in copies[0].caption


# ----------------------------------------------------------------------
# 2. Admin messages are never mirrored
# ----------------------------------------------------------------------


def test_admin_messages_are_not_mirrored(world):
    bot = MirrorBot()
    arun(bot.send_message(ADMIN, "🔔 Admin hisobot"))
    asyncio.run(database.upsert_user(206, role="teacher", roles=["teacher", "admin"], active_role="teacher", full_name="Ustoz-Admin"))
    obs.clear_caches()
    arun(bot.send_message(206, "Admin roli ham bor ustoz"))
    assert bot.copies_to(OBSERVER) == []


def test_dynamic_admin_messages_are_not_mirrored(world):
    asyncio.run(database.add_dynamic_admin(207, "Yordamchi Admin"))
    asyncio.run(database.upsert_user(207, role="teacher", full_name="Yordamchi Admin"))
    obs.clear_caches()
    bot = MirrorBot()
    try:
        arun(bot.send_message(207, "Dinamik admin xabari"))
        assert bot.copies_to(OBSERVER) == []
    finally:
        asyncio.run(database.remove_dynamic_admin(207))


def test_guest_messages_are_not_mirrored(world):
    bot = MirrorBot()
    arun(bot.send_message(GUEST, "Kurslar ro‘yxati"))
    assert bot.copies_to(OBSERVER) == []


# ----------------------------------------------------------------------
# 3. Group chats are never mirrored
# ----------------------------------------------------------------------


def test_group_messages_are_not_mirrored(world):
    bot = MirrorBot()
    arun(bot.send_message(-1001234567890, "📢 Guruhga e'lon"))
    arun(bot.send_message("@mishkat_channel", "Kanal xabari"))
    assert bot.copies_to(OBSERVER) == []
    assert len(bot.requests) == 2


# ----------------------------------------------------------------------
# 4. No recursion
# ----------------------------------------------------------------------


def test_messages_to_observer_are_not_mirrored_and_copies_do_not_loop(world):
    asyncio.run(database.add_observer(301, "Ikkinchi Kuzatuvchi", added_by=ADMIN))
    obs.clear_caches()
    bot = MirrorBot()
    arun(bot.send_message(OBSERVER, "Kuzatuvchiga to‘g‘ridan-to‘g‘ri xabar"))
    assert bot.copies_to(301) == []
    assert len(bot.requests) == 1
    arun(bot.send_message(STUDENT, "Talabaga xabar"))
    # 1 primary + 1 copy per observer, and the copies themselves are never re-mirrored.
    assert len(bot.requests) == 1 + 1 + 2
    assert len(bot.copies_to(OBSERVER)) == 1 and len(bot.copies_to(301)) == 1


def test_mirror_failure_never_breaks_primary_delivery(world, monkeypatch):
    bot = MirrorBot()

    async def boom(*_a, **_kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(obs, "mirror_target", boom)
    result = arun(bot.send_message(TEACHER, "Muhim xabar"))
    assert result.message_id > 0
    assert bot.texts_to(TEACHER) == ["Muhim xabar"]


# ----------------------------------------------------------------------
# Observer role: menu + read-only
# ----------------------------------------------------------------------


def test_observer_menu_and_role_label():
    assert t("role_observer", "latn") == "👁 Kuzatuvchi"
    assert t("role_observer", "cyrl") == "👁 Кузатувчи"
    labels = [b.text for row in get_main_menu_kb("observer", "latn").keyboard for b in row]
    assert labels == ["📊 Kuzatuv holati", "🌐 Til"]
    more = [b.text for row in admin_more_menu_kb("latn").keyboard for b in row]
    assert "👁 Kuzatuvchilar" in more


def test_observer_is_read_only_and_has_no_ai(world):
    bot = MirrorBot()
    guard = ObserverReadOnlyMiddleware()
    handled = []

    async def handler(event, data):
        handled.append(getattr(event, "text", None) or getattr(event, "data", None))
        return True

    arun(guard(handler, _msg(bot, OBSERVER, "Kids 2 hamma keldi"), {}))
    arun(guard(handler, _msg(bot, OBSERVER, "📊 Kuzatuv holati"), {}))
    arun(guard(handler, _msg(bot, OBSERVER, "/start"), {}))
    arun(guard(handler, _msg(bot, TEACHER, "Kids 2 hamma keldi"), {}))
    assert handled == ["📊 Kuzatuv holati", "/start", "Kids 2 hamma keldi"]
    assert any("faqat o‘qish uchun" in x for x in bot.texts_to(OBSERVER))
    assert asyncio.run(ai.resolve_ai_role(OBSERVER)) is None


def test_observer_status_screen(world):
    bot = MirrorBot()
    before = asyncio.run(database.get_observer_stats(OBSERVER))["today"]
    arun(bot.send_message(STUDENT, "Dars jadvali"))
    arun(observer_handlers.cmd_observer_status(_msg(bot, OBSERVER, "📊 Kuzatuv holati"), FakeState()))
    status = bot.texts_to(OBSERVER)[-1]
    assert "Kuzatuv holati" in status and f"Bugun olingan nusxalar: <b>{before + 1}</b>" in status
    assert "Mishkat NTM Ma'muriyati" in status


def test_resolve_user_role_returns_observer(world):
    resolved = asyncio.run(start_handlers._resolve_user_role(OBSERVER, "X", "latn", None))
    assert resolved == {"role": "observer", "full_name": "Nazorat Kuzatuvchi"}


# ----------------------------------------------------------------------
# 5. Admin: invite / assign / remove via buttons and via Voice AI
# ----------------------------------------------------------------------


def test_admin_buttons_invite_assign_remove(world):
    bot = MirrorBot()
    # Panel opens from «➕ Boshqa» → «👁 Kuzatuvchilar».
    arun(observer_handlers.cmd_observers_panel(_msg(bot, ADMIN, "👁 Kuzatuvchilar"), FakeState()))
    assert "Nazorat Kuzatuvchi" in bot.texts_to(ADMIN)[-1]

    # 🔗 Invite link -> the invitee opens /start obs_<code> and becomes an observer.
    arun(observer_handlers.cb_observers_invite(_cb(bot, ADMIN, "obs_adm:invite")))
    invite_text = bot.texts_to(ADMIN)[-1]
    assert "?start=obs_" in invite_text
    code = invite_text.split("?start=obs_")[1].split("<")[0].strip()
    asyncio.run(database.upsert_user(CANDIDATE, full_name="Yangi Kuzatuvchi", lang="latn"))
    handled = arun(
        start_handlers._handle_deep_link(
            _msg(bot, CANDIDATE, f"/start obs_{code}"), CANDIDATE, "latn", f"obs_{code}", FakeState(), None,
            tg_username="yangi", tg_full_name="Yangi Kuzatuvchi",
        )
    )
    assert handled is True
    assert asyncio.run(database.is_observer(CANDIDATE))
    assert "👁 Kuzatuvchi" in bot.texts_to(CANDIDATE)[-1]
    # The one-time code cannot be reused.
    arun(start_handlers._handle_deep_link(_msg(bot, 306, "x"), 306, "latn", f"obs_{code}", FakeState(), None))
    assert not asyncio.run(database.is_observer(306))
    assert "yaroqsiz" in bot.texts_to(306)[-1]

    # 🗑 Remove.
    arun(observer_handlers.cb_observers_delete(_cb(bot, ADMIN, f"obs_adm:del:{CANDIDATE}")))
    assert not asyncio.run(database.is_observer(CANDIDATE))
    assert "olib tashlandi" in bot.texts_to(ADMIN)[-1]

    # ➕ Assign by Telegram ID (FSM step).
    state = FakeState()
    arun(observer_handlers.cb_observers_assign(_cb(bot, ADMIN, "obs_adm:assign"), state))
    assert state.state is not None
    arun(observer_handlers.msg_observer_assign_id(_msg(bot, ADMIN, str(CANDIDATE)), state))
    assert asyncio.run(database.is_observer(CANDIDATE))
    assert "kuzatuvchi etib tayinlandi" in bot.texts_to(ADMIN)[-1]
    # Admin accounts can never become observers.
    state = FakeState()
    arun(observer_handlers.msg_observer_assign_id(_msg(bot, ADMIN, str(ADMIN)), state))
    assert not asyncio.run(database.is_observer(ADMIN))


def test_non_admin_cannot_use_observer_panel(world):
    bot = MirrorBot()
    arun(observer_handlers.cmd_observers_panel(_msg(bot, TEACHER, "👁 Kuzatuvchilar"), FakeState()))
    assert "faqat adminlar uchun" in bot.texts_to(TEACHER)[-1]


def _run_tool(bot, tool, args):
    async def flow():
        ctx = ai.ToolContext(ADMIN, "admin", "latn", "Bosh Admin", bot)
        result = await ai.dispatch_tool(ctx, tool, args)
        outcome = None
        if ctx.drafts:
            outcome = await ai._execute_draft_inner(bot, ADMIN, "Bosh Admin", ctx.drafts[-1], "latn")
        return result, ctx.drafts, outcome

    return arun(flow())


def test_voice_ai_invite_assign_remove(world):
    bot = MirrorBot()
    for tool in ("list_observers", "prepare_observer_invite", "prepare_observer_assign", "prepare_observer_remove"):
        assert tool in ai.TOOLS and ai.TOOLS[tool][0] == ai._ADMIN
        assert "teacher" not in ai.TOOLS[tool][0]
    assert not ai.looks_off_topic("Alini kuzatuvchi qil")
    assert not ai.looks_off_topic("Kuzatuvchi havolasi")

    # "Kuzatuvchi havolasi"
    _res, drafts, outcome = _run_tool(bot, "prepare_observer_invite", {})
    assert drafts[-1]["action"] == "observer_invite"
    assert "?start=obs_" in outcome
    card = ai.render_draft_card("observer_invite", drafts[-1]["payload"], "latn")
    assert "Kuzatuvchi taklif havolasi" in card

    # "Alini kuzatuvchi qil" (Ali = an existing bot user)
    asyncio.run(database.upsert_user(310, role="guest", full_name="Ali Karimov", lang="latn"))
    _res, drafts, outcome = _run_tool(bot, "prepare_observer_assign", {"person": "Ali Karimov"})
    assert drafts[-1]["action"] == "observer_assign"
    assert drafts[-1]["payload"]["telegram_id"] == 310
    assert "kuzatuvchi etib tayinlandi" in outcome
    assert asyncio.run(database.is_observer(310))
    assert any("Kuzatuvchi" in x for x in bot.texts_to(310))  # the new observer is told

    # list + remove
    listed, _d, _o = _run_tool(bot, "list_observers", {})
    assert 310 in [o["telegram_id"] for o in listed["observers"]]
    _res, drafts, outcome = _run_tool(bot, "prepare_observer_remove", {"observer": "Ali Karimov"})
    assert drafts[-1]["action"] == "observer_remove"
    assert "olib tashlandi" in outcome
    assert not asyncio.run(database.is_observer(310))

    # Admins can never be assigned as observers.
    res, drafts, _o = _run_tool(bot, "prepare_observer_assign", {"person": str(ADMIN)})
    assert res.get("error") == "admin_cannot_be_observer" and not drafts


def test_non_admin_ai_cannot_manage_observers(world):
    async def flow():
        ctx = ai.ToolContext(TEACHER, "teacher", "latn", "Karim Ustoz")
        return await ai.dispatch_tool(ctx, "prepare_observer_invite", {})

    result = asyncio.run(flow())
    assert "error" in result
    outcome = asyncio.run(
        ai._execute_draft_inner(None, TEACHER, "Karim", {"action": "observer_invite", "payload": {"group": ""}}, "latn")
    )
    assert outcome == ai.tr("no_permission", "latn")
