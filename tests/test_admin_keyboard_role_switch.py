"""
Compact admin home, deduplicated ➕ Boshqa, and "🔄 Rolni almashtirish" on
every role menu of admins / multi-role users only.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import SendMessage

from app import config, database
from app.keyboards import admin_menu_kb, admin_more_menu_kb, general_settings_kb, get_main_menu_kb
from app.locales import button_texts, t
from app.middlewares import MainAdminRoleSwitchMenuMiddleware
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


def _sent(chat_id, markup):
    seen = []

    async def make_request(_bot, method):
        seen.append(method)
        return True

    run(MainAdminRoleSwitchMenuMiddleware()(make_request, None, SendMessage(chat_id=chat_id, text="x", reply_markup=markup)))
    return _rows(seen[0].reply_markup)


SWITCH = ["🔄 Rolni almashtirish"]


def test_admin_home_is_a_compact_two_column_grid():
    assert _rows(admin_menu_kb("latn")) == [
        ["📋 Yo‘qlama", "💳 To‘lovlar & Qarz"],
        ["👥 Talabalar & Zaxira", "📚 Guruhlar"],
        ["👨‍🏫 Ustozlar", "📊 Hisobotlar"],
        ["👥 Foydalanuvchilar", "➕ Boshqa"],
    ]
    assert _sent(ADMIN, admin_menu_kb("latn"))[-1] == SWITCH
    for lang in ("latn", "cyrl"):
        flat = [x for row in _rows(admin_menu_kb(lang)) for x in row]
        assert t("btn_change_lang", lang) not in flat


def test_boshqa_is_deduplicated_and_uses_general_settings():
    for lang in ("latn", "cyrl"):
        rows = _rows(admin_more_menu_kb(lang))
        keys = [
            ["menu_announcement", "menu_homework"],
            ["menu_admin_manage_admins", "btn_admin_observers"],
            ["menu_admin_courses", "btn_archive_group"],
            ["menu_year_rollover", "menu_general_settings"],
            ["menu_receipt_announce", "menu_blocked_users"],
            ["btn_home"],
        ]
        assert rows == [[t(k, lang) for k in row] for row in keys]
        flat = [x for row in rows for x in row]
        assert not set(flat) & button_texts("menu_admin_users_status", "menu_profile", "btn_change_lang")
    assert [b.text for r in general_settings_kb("latn").inline_keyboard for b in r] == [
        "👤 Ma'lumotlarim / o'zgartirish", "🌐 Til",
    ]
    # Sub-menus never get the switch row.
    assert SWITCH not in _sent(ADMIN, admin_more_menu_kb("latn"))


def test_old_labels_still_match():
    for key, old in (
        ("menu_admin_money", "💳 To‘lovlar & Qarzdorlar"),
        ("menu_admin_users_status", "👥 Foydalanuvchilar holati"),
        ("menu_admin_courses", "📚 Kurslarni boshqarish"),
        ("menu_year_rollover", "🔁 Yil almashuvi"),
    ):
        assert old in button_texts(key)


@pytest.mark.parametrize("admin", [ADMIN, SECOND_ADMIN])
@pytest.mark.parametrize("role", ROLES)
def test_admin_previewing_any_role_can_switch_back(admin, role):
    for lang in ("latn", "cyrl"):
        rows = _sent(admin, get_main_menu_kb(role, lang))
        assert rows[-1][0] in button_texts("btn_role_switch") and len(rows[-1]) == 1
        assert rows[:-1] == _rows(get_main_menu_kb(role, lang))


@pytest.mark.parametrize("uid,role", [(STUDENT, "student"), (PARENT, "parent"), (STUDENT, "teacher"), (PARENT, "observer")])
def test_single_role_users_keyboards_are_unchanged(uid, role):
    assert _sent(uid, get_main_menu_kb(role, "latn")) == _rows(get_main_menu_kb(role, "latn"))


def test_multi_role_user_switches_only_between_own_roles():
    from app.handlers import start as S

    rows = _sent(DUAL, get_main_menu_kb("student", "latn", has_dual_role=True))
    assert rows[-1] == SWITCH and rows[:-1] == _rows(get_main_menu_kb("student", "latn"))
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


def test_refresh_signature_includes_the_switch_row():
    run(database.upsert_user(SECOND_ADMIN, role="admin", full_name="A2"))
    role, markup, sig = run(keyboard_refresh.expected_keyboard(SECOND_ADMIN))
    assert _rows(markup)[-1] == SWITCH
    assert sig != keyboard_refresh.compute_keyboard_signature(role, admin_menu_kb("latn"))
    _role, plain, _sig = run(keyboard_refresh.expected_keyboard(STUDENT))
    assert SWITCH not in _rows(plain)
