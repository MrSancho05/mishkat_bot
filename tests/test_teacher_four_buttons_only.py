"""
👨‍🏫 Ustoz role = EXACTLY 3 tabs (📋 Yo'qlama · 📚 Vazifa · 👥 Guruhlarim) over
the same 4 sections: yo‘qlama, dars mavzusi, uyga vazifa, to‘lovni tasdiqlash.
No removed features via typed labels / old inline buttons / Voice AI tools.
Admin, Talaba, Ota-ona and Kuzatuvchi are never restricted.
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from aiogram.types import (
    CallbackQuery,
    Chat,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    User,
)

from app import ai_assistant as ai
from app import database
from app.handlers import menus
from app.handlers.ai import handle_quick_command
from app.handlers.announcements import HOMEWORK_TEXTS
from app.handlers.attendance import ATTENDANCE_MENU_TEXTS
from app.handlers.payments import PAYMENT_CONFIRM_MENU_TEXTS
from app.handlers.schedule import TOPIC_MENU_TEXTS
from app.keyboards import (
    TEACHER_MENU_KEYS,
    get_main_menu_kb,
    observer_menu_kb,
    parent_menu_kb,
    student_menu_kb,
    teacher_menu_kb,
)
from app.locales import button_texts, t
from app.middlewares import TeacherScopeMiddleware
from app.teacher_scope import (
    TEACHER_BLOCKED_TEXTS,
    is_restricted_teacher,
    is_teacher_blocked_callback,
    is_teacher_blocked_state,
    is_teacher_blocked_text,
)

ADMIN = 1  # conftest: ADMIN_IDS=1 (main admin)
TEACHER, STUDENT, PARENT, GUEST = 9201, 9202, 9203, 9204
DYN_ADMIN_TEACHER = 9205
OBSERVER = 9300

TABS = {
    "latn": ["📋 Yo'qlama", "📚 Vazifa", "👥 Guruhlarim"],
    "cyrl": ["📋 Йўқлама", "📚 Вазифа", "👥 Гуруҳларим"],
}

FOUR_LATN = ["📋 Yo‘qlama qilish", "📝 Dars mavzusi", "📚 Uyga vazifa", "💳 To‘lovni tasdiqlash"]
FOUR_CYRL = ["📋 Йўқлама қилиш", "📝 Дарс мавзуси", "📚 Уйга вазифа", "💳 Тўловни тасдиқлаш"]


def _labels(kb):
    return [btn.text for row in kb.keyboard for btn in row]


class FakeBot:
    def __init__(self):
        self.default = SimpleNamespace(parse_mode="HTML")
        self.sent: list = []

    async def __call__(self, method, request_timeout=None):
        self.sent.append(method)
        if type(method).__name__ == "AnswerCallbackQuery":
            return True
        return SimpleNamespace(message_id=len(self.sent), chat=SimpleNamespace(id=getattr(method, "chat_id", 0)))

    def texts(self):
        return [getattr(m, "text", None) for m in self.sent if getattr(m, "text", None)]

    def alerts(self):
        return [m.text for m in self.sent if type(m).__name__ == "AnswerCallbackQuery"]


class FakeState:
    def __init__(self, state=None):
        self.state = state

    async def clear(self):
        self.state = None

    async def set_state(self, value):
        self.state = value

    async def get_state(self):
        return self.state

    async def get_data(self):
        return {}

    async def update_data(self, **_kw):
        return {}


def _msg(bot, user_id, text):
    message = Message(
        message_id=7,
        date=datetime.now(),
        chat=Chat(id=user_id, type="private"),
        from_user=User(id=user_id, is_bot=False, first_name="Test"),
        text=text,
    )
    return message.as_(bot)


def _cb(bot, user_id, data):
    cb = CallbackQuery(
        id="cb1",
        from_user=User(id=user_id, is_bot=False, first_name="Test"),
        chat_instance="ci",
        data=data,
        message=_msg(bot, user_id, "panel"),
    )
    return cb.as_(bot)


@pytest.fixture
def world():
    asyncio.run(database.init_db())

    async def _seed():
        await database.upsert_user(TEACHER, role="teacher", full_name="9201", lang="latn")
        await database.set_user_lang(TEACHER, "latn")
        await database.upsert_user(STUDENT, role="student", full_name="9202", lang="latn")
        await database.upsert_user(PARENT, role="parent", full_name="9203", lang="latn")
        await database.upsert_user(GUEST, role="guest", full_name="9204", lang="latn")
        await database.upsert_user(ADMIN, role="admin", full_name="Bosh Admin", lang="latn")
        await database.upsert_user(DYN_ADMIN_TEACHER, role="teacher", full_name="9205", lang="latn")
        await database.add_dynamic_admin(DYN_ADMIN_TEACHER, "9205")

    asyncio.run(_seed())
    yield

    async def _cleanup():
        await database.remove_dynamic_admin(DYN_ADMIN_TEACHER)
        await database.set_user_lang(TEACHER, "latn")
        import aiosqlite
        from app.config import DB_PATH

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET active_role = NULL WHERE telegram_id = ?;", (ADMIN,))
            await db.commit()

    asyncio.run(_cleanup())


def _run_guard(event, state=None):
    guard = TeacherScopeMiddleware()
    handled: list = []

    async def handler(ev, data):
        handled.append(getattr(ev, "text", None) or getattr(ev, "data", None))
        return True

    asyncio.run(guard(handler, event, {"state": state} if state is not None else {}))
    return handled


# ----------------------------------------------------------------------
# 1. Keyboard: exactly 3 tabs, latn + cyrl, no Boshqa
# ----------------------------------------------------------------------


@pytest.mark.parametrize("lang,expected", list(TABS.items()))
def test_teacher_keyboard_has_exactly_three_tabs(lang, expected):
    for kb in (teacher_menu_kb(lang), get_main_menu_kb("teacher", lang)):
        labels = _labels(kb)
        assert labels == expected
        assert t("menu_more", lang) not in labels
        for removed in (
            "menu_teacher_salary", "menu_teacher_add_student",
            "menu_teacher_schedule", "menu_teacher_debtors", "menu_profile", "btn_change_lang",
            "btn_home", "menu_announcement",
        ):
            assert t(removed, lang) not in labels
    assert [t(k, lang) for k in TEACHER_MENU_KEYS] == expected


def test_boshqa_and_teacher_more_menu_are_gone():
    import app.keyboards as kbs

    assert not hasattr(kbs, "teacher_more_menu_kb")
    assert "➕ Boshqa" not in _labels(teacher_menu_kb("latn"))
    assert "➕ Бошқа" not in _labels(teacher_menu_kb("cyrl"))


def test_pure_script_labels():
    for label in FOUR_LATN + TABS["latn"]:
        assert not any("Ѐ" <= ch <= "ӿ" for ch in label)
    for label in FOUR_CYRL + TABS["cyrl"]:
        assert not any("a" <= ch.lower() <= "z" for ch in label)
    blocked = t("teacher_scope_blocked", "cyrl")
    assert not any("a" <= ch.lower() <= "z" for ch in blocked)
    assert not any("Ѐ" <= ch <= "ӿ" for ch in t("teacher_scope_blocked", "latn"))


# ----------------------------------------------------------------------
# 2. The 4 core flows still route and pass the guard
# ----------------------------------------------------------------------


def test_four_buttons_route_to_their_flows():
    for lang in ("latn", "cyrl"):
        assert t("menu_teacher_attendance", lang) in ATTENDANCE_MENU_TEXTS
        assert t("menu_teacher_topic", lang) in TOPIC_MENU_TEXTS
        assert t("menu_homework", lang) in HOMEWORK_TEXTS
        assert t("menu_teacher_payments", lang) in PAYMENT_CONFIRM_MENU_TEXTS
    # Old on-screen labels still open the payment confirmation flow.
    for old in ("💳 To‘lovlar", "💳 Тўловлар", "💳 To'lovlarni tasdiqlash"):
        assert old in button_texts("menu_teacher_payments")
        assert old in PAYMENT_CONFIRM_MENU_TEXTS
    for label in FOUR_LATN + FOUR_CYRL:
        assert label not in TEACHER_BLOCKED_TEXTS


def test_guard_lets_the_four_flows_through_for_teacher(world):
    bot = FakeBot()
    for label in FOUR_LATN + FOUR_CYRL + TABS["latn"] + TABS["cyrl"] + [t("btn_home", "latn"), t("btn_cancel", "latn"), "/start", "Kids 2 hamma keldi"]:
        assert _run_guard(_msg(bot, TEACHER, label), FakeState()) == [label]
    for data in (
        "att_grp:0", "att_toggle:3", "att_date:12.12", "att_cancel_today:x", "att_extra:x",
        "enter_topic:0", "topic_save:1", "topic_cancel", "publish_topics:1",
        "ann:grp:0", "ann:send", "ann:cancel",
        "pay_grp:0", "pay_stu:1", "pay_cyc:0", "pay_confirm:1", "pay_partial:1", "pay_revert:1",
        "ai_mk_confirm:abc", "global_cancel_fsm", "notif_toggle:a:b", "set_lang:latn:init",
    ):
        assert _run_guard(_cb(bot, TEACHER, data), FakeState()) == [data], data
    for state in (
        "AttendanceStates:selecting_group", "TopicStates:entering_topic",
        "PaymentStates:confirming", "AnnouncementStates:entering_text",
    ):
        assert not is_teacher_blocked_state(state)
        assert _run_guard(_msg(bot, TEACHER, "matn"), FakeState(state)) == ["matn"]
    assert bot.sent == []


# ----------------------------------------------------------------------
# 3. Removed features are blocked for teachers
# ----------------------------------------------------------------------


REMOVED_TEXT_KEYS = (
    "menu_more", "menu_teacher_groups", "menu_teacher_salary", "menu_teacher_add_student",
    "menu_teacher_schedule", "menu_teacher_debtors", "menu_profile", "btn_change_lang",
    "menu_admin_students", "menu_admin_groups", "menu_announcement",
)


def test_removed_buttons_are_blocked_for_teacher(world):
    assert asyncio.run(is_restricted_teacher(TEACHER)) is True
    for key in REMOVED_TEXT_KEYS:
        for lang in ("latn", "cyrl"):
            bot = FakeBot()
            label = t(key, lang)
            assert is_teacher_blocked_text(label), label
            state = FakeState()
            assert _run_guard(_msg(bot, TEACHER, label), state) == [], label
            assert "Ustoz menyusida mavjud emas" in bot.texts()[-1]
            markup = bot.sent[-1].reply_markup
            assert _labels(markup) == TABS["latn"]
    # Admin tabs are not a way in either.
    for lang in ("latn", "cyrl"):
        for key in ("tab_admin_today", "tab_admin_pay", "tab_admin_study", "tab_admin_manage"):
            if t(key, lang) in button_texts("menu_teacher_payments"):
                continue  # "💳 Тўловлар" was once the teachers' own payment button
            assert _run_guard(_msg(FakeBot(), TEACHER, t(key, lang)), FakeState()) == []


@pytest.mark.parametrize(
    "data",
    [
        "groups_info:view:all:0", "groups_info:modes", "stu_menu:add", "stu_new_grp:0",
        "stu_start:0", "stu_mng_grp:0", "stu_sel:1", "stu_act:edit", "stu_field:name",
        "stu_del_confirm:1", "transfer_keep:1", "res_restore:1", "res_back:root",
        "attach_stu_device:1", "legacy:add:1", "fam:start:1", "profile_edit:close",
        "profile_role:teacher", "req_role_change:student", "debt_view:x", "debt_remind_all",
        "debt_rep_toggle:x", "stu_pay_toggle:x", "set_lang:cyrl:switch",
    ],
)
def test_removed_callbacks_are_blocked_for_teacher(world, data):
    bot = FakeBot()
    assert is_teacher_blocked_callback(data)
    assert _run_guard(_cb(bot, TEACHER, data), FakeState()) == []
    assert any("Ustoz uchun yopiq" in (a or "") for a in bot.alerts())


def test_half_finished_removed_form_is_closed(world):
    bot = FakeBot()
    state = FakeState("StudentManageStates:entering_new_value")
    assert _run_guard(_msg(bot, TEACHER, "Ali Valiyev"), state) == []
    assert state.state is None
    assert "Ustoz menyusida mavjud emas" in bot.texts()[-1]


def test_teacher_boshqa_handler_never_opens_a_submenu(world):
    bot = FakeBot()
    asyncio.run(menus.cmd_more_menu(_msg(bot, TEACHER, "➕ Boshqa"), FakeState()))
    assert "Ustoz menyusida mavjud emas" in bot.texts()[-1]
    assert _labels(bot.sent[-1].reply_markup) == TABS["latn"]


def test_teacher_cannot_switch_language_by_quick_command(world):
    bot = FakeBot()
    handled = asyncio.run(
        handle_quick_command(_msg(bot, TEACHER, "Kirill"), FakeState(), "teacher", "latn", "Kirill")
    )
    assert handled is True
    assert asyncio.run(database.get_user_lang(TEACHER)) == "latn"
    assert "Ustoz menyusida mavjud emas" in bot.texts()[-1]


# ----------------------------------------------------------------------
# 4. Voice / text AI: teacher tools = only the 4 domains
# ----------------------------------------------------------------------


EXPECTED_TEACHER_TOOLS = {
    "list_today_groups", "prepare_attendance", "prepare_attendance_clear",
    "prepare_cancel_today_lesson", "prepare_extra_lesson", "list_lesson_topics",
    "send_lesson_topic", "prepare_topic_delete", "send_homework",
    "prepare_payment_confirmation", "prepare_partial_payment_edit", "prepare_payment_revert",
    "decide_pending_drafts",
}

REMOVED_TEACHER_TOOLS = (
    "list_groups", "group_details", "group_contacts", "list_students", "list_debtors",
    "debtor_lesson_dates", "send_individual_debt_notice", "open_menu_section",
    "switch_language", "call_person", "get_student_info", "student_invite_link",
    "prepare_student_status", "prepare_student_edit", "prepare_device_link",
    "prepare_student_transfer", "prepare_add_student", "list_pending_requests",
    "prepare_request_decision", "prepare_remind_all_debtors", "prepare_role_toggle",
    "prepare_edit_own_profile", "get_courses_info", "today_report", "prepare_year_rollover",
)


def test_teacher_ai_tools_are_only_the_four_domains():
    assert set(ai.TEACHER_TOOLS) == EXPECTED_TEACHER_TOOLS
    assert set(ai._declared_tool_names("teacher")) == EXPECTED_TEACHER_TOOLS
    for name in EXPECTED_TEACHER_TOOLS:
        assert "teacher" in ai.TOOLS[name][0], name
    for name in REMOVED_TEACHER_TOOLS:
        assert "teacher" not in ai.TOOLS[name][0], name
    assert ai.MENU_SECTIONS["teacher"] == ()


@pytest.mark.parametrize("tool", REMOVED_TEACHER_TOOLS)
def test_removed_ai_tools_are_refused_for_teacher(tool):
    ctx = ai.ToolContext(TEACHER, "teacher", "latn", "Ustoz")
    result = asyncio.run(ai.dispatch_tool(ctx, tool, {}))
    assert result == {"error": "tool_not_allowed_for_role", "role": "teacher"}


def test_teacher_prompt_lists_only_four_sections():
    prompt = ai._system_prompt(ai.ToolContext(TEACHER, "teacher", "latn", "Ustoz"))
    assert "ONLY these 4" in prompt
    for tool in ("prepare_attendance", "send_lesson_topic", "send_homework", "prepare_payment_confirmation"):
        assert tool in prompt


def test_main_admin_in_teacher_mode_keeps_role_switch():
    ctx = ai.ToolContext(ADMIN, "teacher", "latn", "Bosh Admin")
    assert ai.tool_allowed(ctx, "prepare_role_toggle")
    assert "prepare_role_toggle" in ai._declared_tool_names("teacher", allow_role_switch=True)
    plain = ai.ToolContext(TEACHER, "teacher", "latn", "Ustoz")
    assert not ai.tool_allowed(plain, "prepare_role_toggle")


# ----------------------------------------------------------------------
# 5. Other roles unaffected
# ----------------------------------------------------------------------


def test_old_boshqa_button_opens_the_admin_hub(world):
    bot = FakeBot()
    asyncio.run(menus.cmd_more_menu(_msg(bot, ADMIN, "➕ Boshqa"), FakeState()))
    datas = [b.callback_data for row in bot.sent[-1].reply_markup.inline_keyboard for b in row]
    assert datas == ["hub:ann", "hub:go:report", "hub:go:users", "hub:settings"]
    # The guard never touches admins (main admin, also in Ustoz mode, and dynamic admins).
    assert asyncio.run(is_restricted_teacher(ADMIN)) is False
    assert asyncio.run(is_restricted_teacher(DYN_ADMIN_TEACHER)) is False
    for uid in (ADMIN, DYN_ADMIN_TEACHER):
        assert _run_guard(_msg(bot, uid, "➕ Boshqa"), FakeState()) == ["➕ Boshqa"]
        assert _run_guard(_cb(bot, uid, "stu_menu:add"), FakeState()) == ["stu_menu:add"]


def test_main_admin_switched_to_teacher_is_not_restricted(world):
    import aiosqlite
    from app.config import DB_PATH

    async def _switch():
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET active_role = 'teacher' WHERE telegram_id = ?;", (ADMIN,))
            await db.commit()

    asyncio.run(_switch())
    assert asyncio.run(is_restricted_teacher(ADMIN)) is False
    bot = FakeBot()
    assert _run_guard(_msg(bot, ADMIN, t("menu_profile", "latn")), FakeState()) == [t("menu_profile", "latn")]


def test_student_parent_observer_guest_unaffected(world):
    assert _labels(get_main_menu_kb("student", "latn")) == _labels(student_menu_kb("latn"))
    for kb in (student_menu_kb("latn"), parent_menu_kb("latn")):
        assert _labels(kb) == ["💳 To'lov & Chek", "📊 Davomat & Dars", "👤 Profil"]
    assert _labels(observer_menu_kb("latn")) == ["📊 Bugun", "📈 Hisobotlar"]
    bot = FakeBot()
    for uid in (STUDENT, PARENT, GUEST, OBSERVER):
        assert asyncio.run(is_restricted_teacher(uid)) is False
        for text in (t("menu_profile", "latn"), t("btn_change_lang", "latn")):
            assert _run_guard(_msg(bot, uid, text), FakeState()) == [text]
        assert _run_guard(_cb(bot, uid, "set_lang:cyrl:switch"), FakeState()) == ["set_lang:cyrl:switch"]
        assert _run_guard(_cb(bot, uid, "stu_pay_toggle:x"), FakeState()) == ["stu_pay_toggle:x"]
    assert bot.sent == []
    # Their AI tools still include language / profile / courses.
    for role in ("student", "parent"):
        names = set(ai._declared_tool_names(role))
        assert {"switch_language", "prepare_edit_own_profile", "get_courses_info", "open_menu_section"} <= names
    admin_names = set(ai._declared_tool_names("admin"))
    assert set(REMOVED_TEACHER_TOOLS) <= admin_names
    assert isinstance(teacher_menu_kb("latn"), ReplyKeyboardMarkup)
    assert isinstance(teacher_menu_kb("latn").keyboard[0][0], KeyboardButton)
