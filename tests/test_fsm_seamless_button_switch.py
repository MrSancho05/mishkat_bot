"""
No more "unfinished form" dead-end: a menu button / command pressed during a
half-finished FSM flow clears it and runs the new operation in the same
update; ❌ Bekor qilish still cancels cleanly; in-flow inline buttons
(calendar ◀️ / ▶️, day picks, confirmations) keep the active state.

Updates go through a real aiogram Dispatcher (MemoryStorage + the same outer
middleware wiring as main.py), so StateFilter sees exactly what production
sees.
"""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app import locales
from app.locales import button_texts, t
from app.middlewares import MAIN_MENU_BUTTONS, StateGuardMiddleware
from app.middlewares import fsm_switch as FS
from app.middlewares.fsm_switch import FsmSwitchMiddleware
from app.states import GroupAddStates, PaymentStates, StudentAddStates, TopicStates

USER = 9_300_001
BOT_ID = 42

ATTENDANCE = t("menu_teacher_attendance", "latn")
TOPIC = t("menu_teacher_topic", "latn")
PAYMENTS = t("menu_teacher_payments", "latn")
HOME = t("btn_home", "latn")
ADD_STUDENT_CYRL = t("menu_admin_students", "cyrl")
CANCEL = t("btn_cancel", "latn")


def run(coro):
    return asyncio.run(coro)


class RecordingBot(Bot):
    """No network: every API call is recorded."""

    def __init__(self):
        super().__init__(token=f"{BOT_ID}:TEST-TOKEN")
        self.calls = []

    async def __call__(self, method, request_timeout=None):
        self.calls.append(method)
        if isinstance(method, AnswerCallbackQuery):
            return True
        return True

    def texts(self):
        return [m.text for m in self.calls if isinstance(m, SendMessage)]


class World:
    """Dispatcher with stub flows that mirror the real router layout: the
    form routers come FIRST and swallow any text in their state, the menu
    handlers live in later routers (exactly why the old lock existed)."""

    def __init__(self):
        self.bot = RecordingBot()
        self.dp = Dispatcher(storage=MemoryStorage())
        mw = FsmSwitchMiddleware()
        self.dp.message.outer_middleware(mw)
        self.dp.callback_query.outer_middleware(mw)
        self.seen = []
        starts = Router(name="start")  # included first, like start_router
        forms = Router(name="forms")
        menus = Router(name="menus")
        seen = self.seen

        # Same order as schedule.py: the flow's cancel handler, then its step.
        @forms.message(StateFilter(TopicStates), F.text.in_(FS.CANCEL_TEXTS))
        async def topic_cancel(message: Message, state: FSMContext):
            await state.clear()
            seen.append(("topic_own_cancel", message.text))

        @forms.message(TopicStates.entering_topic, F.text)
        async def topic_text(message: Message, state: FSMContext):
            seen.append(("topic_input", message.text))

        @forms.message(PaymentStates.entering_partial_amount, F.text)
        async def pay_amount(message: Message, state: FSMContext):
            seen.append(("payment_amount", message.text))

        @forms.message(StudentAddStates.entering_full_name, F.text)
        async def student_name(message: Message, state: FSMContext):
            seen.append(("student_name", message.text))

        @forms.callback_query(GroupAddStates.picking_start_date, F.data.startswith("grp_cal:"))
        async def calendar(callback: CallbackQuery, state: FSMContext):
            seen.append(("calendar", callback.data, await state.get_state()))

        @starts.message(CommandStart())
        async def start(message: Message, state: FSMContext):
            seen.append(("start", await state.get_state()))

        @menus.message(Command("menu"))
        @menus.message(F.text.in_(button_texts("btn_home")))
        async def home(message: Message, state: FSMContext):
            seen.append(("home", await state.get_state()))

        @menus.message(F.text.in_(button_texts("menu_teacher_attendance", "menu_admin_attendance")))
        async def attendance(message: Message, state: FSMContext):
            seen.append(("attendance_opened", await state.get_state()))
            await state.set_state(PaymentStates.selecting_group)

        @menus.message(F.text.in_(button_texts("menu_teacher_topic", "menu_lesson_topic")))
        async def topic(message: Message, state: FSMContext):
            seen.append(("topic_opened", await state.get_state()))
            await state.set_state(TopicStates.entering_topic)

        @menus.message(F.text.in_(button_texts("menu_admin_students")))
        async def students(message: Message, state: FSMContext):
            seen.append(("students_opened", await state.get_state()))

        @menus.callback_query(F.data.startswith("groups_info:"))
        async def groups_info(callback: CallbackQuery, state: FSMContext):
            seen.append(("groups_info", callback.data, await state.get_state()))

        self.dp.include_router(starts)
        self.dp.include_router(forms)
        self.dp.include_router(menus)
        self._uid = 0

    def _ctx(self):
        return FSMContext(
            storage=self.dp.storage,
            key=StorageKey(bot_id=BOT_ID, chat_id=USER, user_id=USER),
        )

    async def set_state(self, value):
        await self._ctx().set_state(value)

    async def state(self):
        return await self._ctx().get_state()

    def _next(self):
        self._uid += 1
        return self._uid

    async def send(self, text):
        now = datetime.now(timezone.utc)
        msg = Message(
            message_id=self._next(), date=now, text=text,
            chat=Chat(id=USER, type="private"),
            from_user=User(id=USER, is_bot=False, first_name="Ustoz"),
        )
        await self.dp.feed_update(self.bot, Update(update_id=self._next(), message=msg))

    async def click(self, data):
        now = datetime.now(timezone.utc)
        holder = Message(
            message_id=self._next(), date=now, text="📅",
            chat=Chat(id=USER, type="private"),
            from_user=User(id=BOT_ID, is_bot=True, first_name="Bot"),
        )
        cb = CallbackQuery(
            id=str(self._next()), chat_instance="ci", data=data, message=holder,
            from_user=User(id=USER, is_bot=False, first_name="Ustoz"),
        )
        await self.dp.feed_update(self.bot, Update(update_id=self._next(), callback_query=cb))


@pytest.fixture
def world():
    return World()


# ----------------------------------------------------------------------
# The old lock is gone
# ----------------------------------------------------------------------


def test_lock_warning_text_is_removed_everywhere():
    for lang in ("latn", "cyrl"):
        assert "fsm_lock_warning" not in locales.TEXTS[lang]
        joined = "\n".join(str(v) for v in locales.TEXTS[lang].values())
        assert "tugallanmagan jarayon" not in joined and "тугалланмаган жараён" not in joined
    # Old import name keeps working, now the non-blocking switch.
    assert StateGuardMiddleware is FsmSwitchMiddleware


def test_menu_labels_of_every_role_in_both_scripts():
    keys = [
        "btn_home", "menu_teacher_attendance", "menu_teacher_topic", "menu_homework",
        "menu_teacher_payments", "menu_admin_students", "menu_admin_money", "menu_admin_groups",
        "menu_admin_reports", "menu_more", "menu_student_payments", "menu_parent_payments",
        "menu_observer_status", "menu_guest_courses", "menu_guest_enroll", "menu_profile",
        "btn_change_lang", "menu_year_rollover", "btn_admin_observers",
    ]
    for key in keys:
        for lang in ("latn", "cyrl"):
            assert t(key, lang) in MAIN_MENU_BUTTONS, (key, lang)
    assert CANCEL not in MAIN_MENU_BUTTONS and t("btn_back", "latn") not in MAIN_MENU_BUTTONS


# ----------------------------------------------------------------------
# 1. Starting a flow, then another button / command: switch at once
# ----------------------------------------------------------------------


def test_topic_flow_then_attendance_button_opens_attendance(world):
    async def scenario():
        await world.send(TOPIC)
        assert await world.state() == TopicStates.entering_topic.state
        await world.send(ATTENDANCE)
        assert world.seen[-1] == ("attendance_opened", None)
        assert await world.state() == PaymentStates.selecting_group.state

    run(scenario())
    assert not any("tugallanmagan" in (x or "") for x in world.bot.texts())
    assert ("topic_input", ATTENDANCE) not in world.seen


def test_payment_amount_step_then_home_and_start_and_menu(world):
    async def scenario():
        for trigger, expected in ((HOME, "home"), ("/start", "start"), ("/menu", "home")):
            await world.set_state(PaymentStates.entering_partial_amount)
            await world.send(trigger)
            assert world.seen[-1] == (expected, None), trigger
            assert await world.state() is None

    run(scenario())
    assert world.bot.texts() == []


def test_add_student_flow_then_cyrillic_menu_button(world):
    async def scenario():
        await world.set_state(StudentAddStates.entering_full_name)
        await world.send(ADD_STUDENT_CYRL)
        assert world.seen[-1] == ("students_opened", None)
        # Free text inside a step still reaches the step itself.
        await world.set_state(StudentAddStates.entering_full_name)
        await world.send("Aliyev Vali")
        assert world.seen[-1] == ("student_name", "Aliyev Vali")
        assert await world.state() == StudentAddStates.entering_full_name.state
        await world.set_state(PaymentStates.entering_partial_amount)
        await world.send("300 ming")
        assert world.seen[-1] == ("payment_amount", "300 ming")

    run(scenario())


def test_deep_link_start_is_left_to_the_start_handler(world):
    async def scenario():
        await world.set_state(TopicStates.entering_topic)
        await world.send("/start join_ABC123")
        # The /start handler itself decides (it clears the form on its own).
        assert world.seen[-1] == ("start", TopicStates.entering_topic.state)

    run(scenario())


# ----------------------------------------------------------------------
# 2. ❌ Bekor qilish still cancels cleanly to the main menu
# ----------------------------------------------------------------------


def test_cancel_uses_the_flows_own_handler_when_it_has_one(world):
    async def scenario():
        await world.set_state(TopicStates.entering_topic)
        await world.send(CANCEL)
        assert world.seen[-1] == ("topic_own_cancel", CANCEL)
        assert await world.state() is None

    run(scenario())


def test_cancel_without_own_handler_clears_and_shows_role_menu(world, monkeypatch):
    import app.handlers.start as start

    welcome = AsyncMock()
    monkeypatch.setattr(start, "_send_welcome_or_unregistered", welcome)
    monkeypatch.setattr("app.database.get_user_lang", AsyncMock(return_value="latn"))

    async def scenario():
        for text in (CANCEL, t("btn_cancel", "cyrl"), "/cancel"):
            await world.set_state(PaymentStates.entering_partial_amount)
            await world.send(text)
            assert await world.state() is None, text

    run(scenario())
    assert ("payment_amount", CANCEL) not in world.seen
    assert world.bot.texts() == [t("fsm_cancelled", "latn")] * 3
    assert welcome.await_count == 3 and welcome.await_args.args[1] == USER


# ----------------------------------------------------------------------
# 3. Inline buttons: calendar keeps the state, other features clear it
# ----------------------------------------------------------------------


def test_calendar_navigation_keeps_the_date_picker_state(world):
    picker = GroupAddStates.picking_start_date.state

    async def scenario():
        await world.set_state(GroupAddStates.picking_start_date)
        for data in ("grp_cal:nav:2027-01", "grp_cal:nav:2026-11", "grp_cal:noop", "grp_cal:day:2026-12-21"):
            await world.click(data)
            assert world.seen[-1] == ("calendar", data, picker)
            assert await world.state() == picker

    run(scenario())


def test_top_level_inline_navigation_clears_the_stale_form(world):
    async def scenario():
        await world.set_state(GroupAddStates.picking_start_date)
        await world.click("groups_info:list")
        assert world.seen[-1] == ("groups_info", "groups_info:list", None)
        assert await world.state() is None
        # Any flow: a navigation button always leaves the form.
        await world.set_state(PaymentStates.confirming)
        await world.click("groups_info:open:Kids 1")
        assert world.seen[-1] == ("groups_info", "groups_info:open:Kids 1", None)

    run(scenario())


def test_in_flow_callback_rules():
    # In-flow: calendar, pagination, back, cancel, confirmations, 000 answers.
    for data in ("grp_cal:nav:2026-11", "grp_cal:day:2026-12-21", "att_date:__back__", "att_date:__cancel__",
                 "pay_back:cycle", "money:yes", "global_cancel_fsm", "stu_page:2",
                 "rev_notify:no:abc"):
        assert FS.is_in_flow_callback(data), data
        assert not FS.callback_leaves_flow("PaymentStates", data), data
    assert not FS.callback_leaves_flow("GroupAddStates", "grp_cal:nav:2026-11")
    assert FS.is_in_flow_callback("grp_cal:nav:2026-11") and FS.is_in_flow_callback("pay_back:cycle")
    # Group creation owns only its prefixes; anything else is another feature.
    assert FS.callback_leaves_flow("GroupAddStates", "stu_card:ST001")
    assert not FS.callback_leaves_flow("GroupAddStates", "grp_add:teacher:5")
    # Unknown flows keep their callbacks (no premature clearing) ...
    assert not FS.callback_leaves_flow("PaymentStates", "pay_cyc:0")
    assert not FS.callback_leaves_flow("AttendanceStates", "att_date:2026-12-14")
    # ... except top-level navigation.
    assert FS.callback_leaves_flow("PaymentStates", "set_lang:cyrl")
    assert FS.callback_leaves_flow("TopicStates", "main_role:admin")


def test_real_home_handler_answers_menu_command(monkeypatch):
    """🏠 Asosiy menyu and /menu share the real home handler."""
    from app.handlers import menus

    calls = []

    class Msg:
        from_user = type("U", (), {"id": USER})()

        async def answer(self, text, reply_markup=None, **_k):
            calls.append((text, reply_markup))

    class State:
        cleared = False

        async def clear(self):
            State.cleared = True

    monkeypatch.setattr(menus, "get_user_lang", AsyncMock(return_value="latn"))
    monkeypatch.setattr(menus, "_active_role", AsyncMock(return_value="teacher"))
    run(menus.cmd_home_menu(Msg(), State()))
    assert State.cleared and calls[0][0] == t("home_menu_title", "latn")
    labels = [b.text for row in calls[0][1].keyboard for b in row]
    assert labels == [t(k, "latn") for k in ("menu_teacher_attendance", "menu_teacher_topic",
                                              "menu_homework", "menu_teacher_payments")]
    handlers = [h for h in menus.router.message.handlers if h.callback is menus.cmd_home_menu]
    assert len(handlers) == 2  # 🏠 button + /menu command
