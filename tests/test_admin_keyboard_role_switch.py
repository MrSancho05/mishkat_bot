"""
"🔄 Rolni almashtirish" lives inside the hubs: never an extra row of the tab bar,
offered to admins and multi-role users only.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import config, database
from app.handlers import hubs
from app.keyboards import general_settings_kb, get_main_menu_kb
from app.locales import button_texts
from app.services import keyboard_refresh, role_switch

ADMIN = 9_440_001
SECOND_ADMIN = 9_440_002
STUDENT = 9_440_003
PARENT = 9_440_004
DUAL = 9_440_005
ROLES = ("admin", "teacher", "student", "parent", "observer")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _users(monkeypatch):
    run(database.init_db())
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    real = database.is_dynamic_admin

    async def dynamic(uid):
        return int(uid) == SECOND_ADMIN or await real(uid)

    monkeypatch.setattr(database, "is_dynamic_admin", dynamic)
    run(database.upsert_user(STUDENT, role="student", roles=["student"], full_name="S"))
    run(database.upsert_user(PARENT, role="parent", roles=["parent"], full_name="P"))
    run(database.upsert_user(DUAL, role="student", roles=["student", "parent"], full_name="D"))


def _rows(markup):
    return [[b.text for b in row] for row in markup.keyboard]


SWITCH = "🔄 Rolni almashtirish"


def _hub(uid, screen):
    _text, kb = run(hubs.render(uid, screen, "latn"))
    return {b.text: b.callback_data for row in kb.inline_keyboard for b in row}


def test_general_settings_card_is_unchanged():
    assert [b.text for r in general_settings_kb("latn").inline_keyboard for b in r] == [
        "👤 Ma'lumotlarim / o'zgartirish", "🌐 Til",
    ]


def test_old_labels_still_match():
    for key, old in (
        ("menu_admin_money", "💳 To‘lovlar & Qarzdorlar"),
        ("menu_admin_users_status", "👥 Foydalanuvchilar holati"),
        ("menu_admin_courses", "📚 Kurslarni boshqarish"),
        ("menu_year_rollover", "🔁 Yil almashuvi"),
    ):
        assert old in button_texts(key)


@pytest.mark.parametrize("admin", [ADMIN, SECOND_ADMIN])
def test_admin_previewing_any_role_can_switch_back(admin):
    for screen in ("settings", "teach", "profile"):
        if screen != "teach":  # reads Google Sheets: covered in test_app_navigation
            assert _hub(admin, screen)[SWITCH] == "hub:go:role"
    _text, kb = run(hubs.render_observer(admin, "obs", "latn"))
    assert SWITCH in [b.text for row in kb.inline_keyboard for b in row]


@pytest.mark.parametrize("uid", [STUDENT, PARENT])
def test_single_role_users_have_no_switch(uid):
    assert SWITCH not in _hub(uid, "profile")


def test_the_switch_is_never_on_the_reply_keyboard():
    for role in ROLES:
        for lang in ("latn", "cyrl"):
            flat = {x for row in _rows(get_main_menu_kb(role, lang, has_dual_role=True)) for x in row}
            assert not flat & button_texts("btn_role_switch", "btn_change_lang", "menu_more")


def test_multi_role_user_switches_only_between_own_roles():
    from app.handlers import start as S

    assert _hub(DUAL, "profile")[SWITCH] == "hub:go:role"
    assert run(role_switch.switchable_roles(DUAL)) == ("student", "parent")

    cb = SimpleNamespace(data="main_role:admin", from_user=SimpleNamespace(id=DUAL, full_name="D"),
                         message=None, answer=AsyncMock())
    run(S.cb_main_admin_role_switch(cb))
    assert run(database.get_user(DUAL))["active_role"] == "student"  # admin refused
    cb.data = "main_role:parent"
    run(S.cb_main_admin_role_switch(cb, sheets=SimpleNamespace()))
    assert run(database.get_user(DUAL))["active_role"] == "parent"
    cb.data, cb.from_user = "main_role:admin", SimpleNamespace(id=STUDENT, full_name="S")
    run(S.cb_main_admin_role_switch(cb))
    assert cb.answer.await_args.kwargs.get("show_alert") is True


def test_refreshed_keyboard_is_the_plain_tab_bar():
    run(database.upsert_user(SECOND_ADMIN, role="admin", full_name="A2"))
    _role, markup, _sig = run(keyboard_refresh.expected_keyboard(SECOND_ADMIN))
    assert _rows(markup) == _rows(get_main_menu_kb("admin", "latn"))
