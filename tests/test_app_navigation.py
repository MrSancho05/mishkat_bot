"""
📱 Bottom tab bars, inline hubs, 📋 Bugun and the zero-menu search, driven
through the real routers with an in-memory Google Sheets stub.
"""

import asyncio
import re
import sys
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, User

import main  # noqa: F401  (every router is wired once here)
from app import config, database
from app.handlers import hubs, payments
from app.keyboards import get_main_menu_kb
from app.locales import t
from app.services import hub_nav, quick_search
from app.services.hub_nav import HubBackRequestMiddleware, HubMessage
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_receipt_direct_and_cheklar_errors import NOW, ApiBot, media

ADMIN, TEACHER, STUDENT, PARENT, OBSERVER = 9_770_001, 9_770_002, 9_770_003, 9_770_004, 9_770_005
TODAY = date(2026, 12, 23)

GROUPS = [
    {"Guruh_Nomi": name, "Dars_Kunlari": "Du, Se, Chor, Pay, Ju, Shan, Yak", "Dars_Vaqti": "15:00",
     "Oylik_Dars_Soni": "8", "Oylik_Narx": "425000", "Ustoz_Chat_ID": str(TEACHER), "Holat": "Faol"}
    for name in ("Kids mishkat", "Arab tili 1")
]


def _stu(sid, name, group, tel="", chat=""):
    return {"Talaba_ID": sid, "F.I.O.": name, "Guruh": group, "Status": "O'qiyapti", "Talaba_Tel": tel,
            "Talaba_Chat_ID": chat, "Qarzdor_Oylar": "0", "Otasi_Chat_ID": str(PARENT) if chat else ""}


STUDENTS = [
    _stu("ST026", "Мухаммад Зохид", "Kids mishkat", "+998901234567", str(STUDENT)),
    _stu("ST025", "Ali Valiyev", "Kids mishkat", "+998907654321"),
    _stu("ST030", "Ali Karimov", "Arab tili 1", "+998935550011"),
]


def run(coro):
    return asyncio.run(coro)


class StubSheets:
    """Real answers for groups / students; every other call is a harmless mock."""

    marked = False

    def get_all_groups(self, *_a, **_k):
        return [dict(g) for g in GROUPS]

    def get_all_students(self, group_name=None, active_only=False, **_k):
        return [dict(s) for s in STUDENTS if group_name in (None, s["Guruh"])]

    async def a_get_all_students(self, *a, **k):
        return self.get_all_students(*a, **k)

    def get_teacher_groups(self, uid):
        return self.get_all_groups() if int(uid) == TEACHER else []

    def get_groups_for_role(self, uid, is_admin=False):
        return self.get_all_groups() if is_admin else self.get_teacher_groups(uid)

    async def a_get_groups_for_role(self, uid, is_admin=False):
        return self.get_groups_for_role(uid, is_admin)

    async def a_get_group(self, name):
        return next((dict(g) for g in GROUPS if g["Guruh_Nomi"] == name), None)

    async def a_get_student_by_id(self, sid):
        return next((dict(s) for s in STUDENTS if s["Talaba_ID"] == sid), None)

    async def a_get_students_by_chat_id(self, uid):
        return [dict(s) for s in STUDENTS if s["Talaba_Chat_ID"] == str(uid)]

    async def a_get_children_by_parent_chat_id(self, uid):
        return [dict(s) for s in STUDENTS if s["Otasi_Chat_ID"] == str(uid)]

    async def a_is_teacher(self, uid):
        return int(uid) == TEACHER

    def get_group_lesson_dates_categorized(self, name, **_k):
        entry = {"date_str": "23.12", "session": 1, "is_marked": self.marked, "is_cancelled": False,
                 "full_date": TODAY.isoformat(), "label": "23.12"}
        return {"today_lessons": [entry], "past_lessons": [], "cycle_title": "DEKABR 2026 (Sikl #1)"}

    async def a_get_group_lesson_dates_categorized(self, name, **k):
        return self.get_group_lesson_dates_categorized(name, **k)

    def get_active_cycle_start_view(self, group, sid):
        return {"found": True, "marks": {date(2026, 12, 20): "✅", date(2026, 12, 22): "❌", TODAY: ""}}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        value = AsyncMock(return_value=None) if name.startswith("a_") else MagicMock(return_value=[])
        setattr(self, name, value)
        return value


@pytest.fixture
def app_env(monkeypatch):
    run(database.init_db())
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    monkeypatch.setattr("app.handlers.attendance.is_main_admin", lambda uid: int(uid) == ADMIN)

    async def is_admin(uid):
        return int(uid) == ADMIN

    async def is_observer(uid):
        return int(uid) == OBSERVER

    monkeypatch.setattr(database, "is_observer", is_observer)
    for uid, role in ((ADMIN, "admin"), (TEACHER, "teacher"), (STUDENT, "student"), (PARENT, "parent")):
        run(database.upsert_user(uid, role=role, roles=[role], full_name=role, lang="latn"))
    sheets = StubSheets()
    for name, module in list(sys.modules.items()):
        if not name.startswith("app."):
            continue
        for attr, value in (("get_sheets_manager", lambda: sheets), ("_is_admin", is_admin),
                            ("today_tashkent", lambda: TODAY), ("ADMIN_IDS", [ADMIN])):
            if hasattr(module, attr):
                monkeypatch.setattr(module, attr, value)
    monkeypatch.setattr("app.services.observers.is_admin_account", is_admin)
    monkeypatch.setattr(hubs.group_freeze, "is_group_frozen", AsyncMock(return_value=False))
    monkeypatch.setattr(payments, "count_debtors", AsyncMock(return_value=3))
    monkeypatch.setattr(payments, "_get_debtor_views", AsyncMock(return_value={"empty": True}))
    monkeypatch.setattr(database, "list_pending_receipts", AsyncMock(return_value=[]))
    monkeypatch.setattr(hubs, "pending_requests", AsyncMock(return_value=[]))
    hub_nav._CARDS.clear()
    return sheets


def _routers():
    """The routers of main.py that own hub sections, in the same order."""
    from app.handlers import (
        announcements, attendance, blocked_users, groups_info, guest, menus, observers, receipt_announce,
        schedule, start, students, users_status,
    )

    return [
        receipt_announce.router, blocked_users.router, hubs.router, start.router, observers.router, menus.router,
        users_status.router, guest.router, schedule.router, students.router, attendance.router, payments.router,
        announcements.router, groups_info.router, hubs.search_router,
    ]


async def _dispatch(kind, bot, state, event):
    raw = await state.get_state()
    for router in _routers():
        result = await router.propagate_event(
            kind, event, state=state, raw_state=raw, bot=bot, sheets=None, dispatcher=None
        )
        if result is not UNHANDLED:
            return True
    return False


def say(bot, state, uid, text):
    return run(_dispatch("message", bot, state, media(bot, uid, text=text)))


def tap(bot, state, uid, data, mid=50):
    msg = Message(message_id=mid, date=NOW, chat=Chat(id=uid, type="private"), text="karta").as_(bot)
    return run(_dispatch("callback_query", bot, state, CallbackQuery(
        id="1", from_user=User(id=uid, is_bot=False, first_name="Ali"), chat_instance="1", data=data, message=msg,
    ).as_(bot)))


def cards(bot):
    """Every card shown: new messages and in-place edits."""
    return [m for m in bot.calls if type(m).__name__ in {"SendMessage", "EditMessageText"}]


def buttons(markup):
    return {b.text: b.callback_data for row in markup.inline_keyboard for b in row}


def _labels(markup):
    return [[b.text for b in row] for row in markup.keyboard]


# ------------------------------------------------------------ 4. tab bars


@pytest.mark.parametrize("role,latn,cyrl", [
    ("admin", [["📋 Bugun", "💳 To'lovlar"], ["📚 O'quv", "⚙️ Boshqaruv"]],
     [["📋 Бугун", "💳 Тўловлар"], ["📚 Ўқув", "⚙️ Бошқарув"]]),
    ("parent", [["💳 To'lov & Chek", "📊 Davomat & Dars"], ["👤 Profil"]],
     [["💳 Тўлов & Чек", "📊 Давомат & Дарс"], ["👤 Профил"]]),
    ("student", [["💳 To'lov & Chek", "📊 Davomat & Dars"], ["👤 Profil"]],
     [["💳 Тўлов & Чек", "📊 Давомат & Дарс"], ["👤 Профил"]]),
    ("teacher", [["📋 Yo'qlama", "📚 Vazifa"], ["👥 Guruhlarim"]],
     [["📋 Йўқлама", "📚 Вазифа"], ["👥 Гуруҳларим"]]),
    ("observer", [["📊 Bugun", "📈 Hisobotlar"]], [["📊 Бугун", "📈 Ҳисоботлар"]]),
])
def test_tab_bars_are_exactly_the_agreed_buttons(role, latn, cyrl):
    for dual in (False, True):
        assert _labels(get_main_menu_kb(role, "latn", has_dual_role=dual)) == latn
        assert _labels(get_main_menu_kb(role, "cyrl", has_dual_role=dual)) == cyrl


def test_parent_greeting_says_ota_ona():
    assert "Siz Ota-ona sifatida tizimga kirdingiz!" in re.sub(r"<[^>]+>", "", t("welcome_menu_parent", "latn", name="A"))
    assert "Сиз Ота-она сифатида" in re.sub(r"<[^>]+>", "", t("welcome_menu_parent", "cyrl", name="A"))


def test_hub_texts_are_pure_script():
    for key, value in hubs.TEXTS["cyrl"].items():
        plain = re.sub(r"<[^>]+>|\{[a-z]+\}", "", value)
        assert not re.search(r"[A-Za-z]", plain), key
    for key, value in hubs.TEXTS["latn"].items():
        assert not re.search(r"[Ѐ-ӿ]", value), key
    assert hubs.TEXTS["latn"].keys() == hubs.TEXTS["cyrl"].keys()


# ------------------------------------------------------------ 5. hubs


def test_every_consolidated_section_opens_inside_the_card(app_env, monkeypatch):
    """Walks every hub button from the 4 tabs: each one edits the same card,
    keeps a way back and never swaps the reply keyboard."""
    seen: set[str] = set()
    queue = []
    for tab in ("📋 Bugun", "💳 To'lovlar", "📚 O'quv", "⚙️ Boshqaruv"):
        bot = ApiBot()
        assert say(bot, FakeState(), ADMIN, tab)
        queue += [d for d in buttons(cards(bot)[-1].reply_markup).values() if d.startswith("hub:")]
    while queue:
        data = queue.pop(0)
        if data in seen:
            continue
        seen.add(data)
        bot = ApiBot()
        assert tap(bot, FakeState(), ADMIN, data), data
        shown = cards(bot)
        assert shown and type(shown[0]).__name__ == "EditMessageText", (data, bot.calls)
        assert all(m.reply_markup is None or isinstance(m.reply_markup, InlineKeyboardMarkup) for m in shown), data
        kb = next(m.reply_markup for m in reversed(shown) if m.message_id == 50)
        exits = [b for row in kb.inline_keyboard for b in row if b.text.startswith("⬅️")]
        if data not in {"hub:today", "hub:pay", "hub:study", "hub:manage"}:
            assert len(exits) == 1, (data, buttons(kb))
        if data.startswith("hub:go:"):  # its "❌ Bekor" became the one "⬅️ Orqaga"
            # (a real yes / no confirmation keeps its "no")
            assert not any(b.text.startswith("❌ Bekor") and not b.callback_data.endswith(":no")
                           for row in kb.inline_keyboard for b in row), data
        queue += [d for d in buttons(kb).values() if d and d.startswith("hub:")]
    assert {
        "hub:receipts", "hub:go:debtors", "hub:go:payment", "hub:history",
        "hub:go:attendance", "hub:go:students", "hub:go:reserve", "hub:go:groups", "hub:go:courses",
        "hub:go:teachers", "hub:go:homework",
        "hub:ann", "hub:go:announce", "hub:go:receipt_announce", "hub:go:report",
        "hub:go:users", "hub:go:admins", "hub:go:observers", "hub:go:blocked",
        "hub:settings", "hub:go:lang", "hub:go:me", "hub:go:role", "hub:go:year",
    } <= seen


@pytest.mark.parametrize("data,expected", [
    ("hub:go:receipt_announce", "rcpt_ann:yes"),
    ("hub:go:students", "stu_menu:add"),
    ("hub:go:courses", "crs_adm:"),
    ("hub:go:year", "yr_roll:go:2027"),
    ("hub:go:admins", "adm_mgr:"),
    ("hub:go:observers", "obs_adm:invite"),
    ("hub:go:users", "ustat:"),
    ("hub:go:homework", "ann:grp:0"),
    ("hub:go:role", "main_role:teacher"),
    ("hub:go:lang", "set_lang:"),
    ("hub:go:groups", "grp_add:start"),
])
def test_sections_show_their_real_buttons(app_env, monkeypatch, data, expected):
    monkeypatch.setattr("app.handlers.receipt_announce.recipients", AsyncMock(return_value=[STUDENT]))
    bot = ApiBot()
    tap(bot, FakeState(), ADMIN, data)
    shown = [d or "" for d in buttons(cards(bot)[-1].reply_markup).values()]
    assert any(d.startswith(expected) for d in shown), shown


def test_tabs_people_students_and_breadcrumbs(app_env, monkeypatch):
    monkeypatch.setattr(database, "count_unreachable_users", AsyncMock(return_value=2))
    bot = ApiBot()
    tap(bot, FakeState(), ADMIN, "hub:go:users")
    card = cards(bot)[-1]
    assert card.text.startswith("<b>⚙️ Boshqaruv › 👥 Odamlar &amp; Ruxsatlar</b>")
    assert [b.text for row in card.reply_markup.inline_keyboard[:2] for b in row] == [
        "✅ Foydalanuvchilar", "Adminlar", "Kuzatuvchilar", "🚫 Bloklaganlar (2)",
    ]
    bot = ApiBot()
    tap(bot, FakeState(), ADMIN, "hub:go:reserve")
    assert [b.text for b in cards(bot)[-1].reply_markup.inline_keyboard[0]] == ["Faol", "✅ ⏳ Zaxira"]


def test_old_buttons_open_the_same_hubs(app_env):
    for old, data in (("➕ Boshqa", "hub:settings"), ("💳 To‘lovlar & Qarz", "hub:history")):
        bot = ApiBot()
        assert say(bot, FakeState(), ADMIN, old)
        assert data in buttons(cards(bot)[-1].reply_markup).values()


def test_admin_hubs_are_closed_to_everyone_else(app_env):
    for uid in (STUDENT, PARENT, TEACHER):
        for data in ("hub:manage", "hub:today", "hub:go:users", "hub:go:debtors", "hub:receipts", "hub:rcpt:1",
                     "hub:req:join:1", "hub:hgrp:Kids mishkat", "qs:stu:ST026", "qs:remind:ST026"):
            bot = ApiBot()
            tap(bot, FakeState(), uid, data)
            assert not cards(bot), (uid, data)
            assert any("yopiq" in str(getattr(m, "text", "")) for m in bot.calls), (uid, data)


def test_family_teacher_and_observer_tabs(app_env, monkeypatch):
    for uid in (STUDENT, PARENT):
        bot = ApiBot()
        assert say(bot, FakeState(), uid, "📊 Davomat & Dars")
        card = cards(bot)[-1]
        assert "Keldi: <b>1</b>" in card.text and "Kelmadi: <b>1</b>" in card.text and "20.12 ✅" in card.text
        assert buttons(card.reply_markup)["📅 Dars jadvali"] == "hub:go:schedule"
        bot = ApiBot()
        assert say(bot, FakeState(), uid, "👤 Profil")
        assert set(buttons(cards(bot)[-1].reply_markup).values()) == {"hub:go:me", "hub:go:lang"}
    bot = ApiBot()
    say(bot, FakeState(), TEACHER, "👥 Guruhlarim")
    card = cards(bot)[-1]
    found = buttons(card.reply_markup)
    assert "Kids mishkat" in card.text and found.pop("💳 To‘lovni tasdiqlash") == "hub:go:payment"
    assert found.pop("➕ Talaba qo'shish") == "tch_add"
    assert len(found) == 2 and all(d.startswith("tch_grp:") for d in found.values())  # one per group
    bot = ApiBot()
    say(bot, FakeState(), TEACHER, "📚 Vazifa")
    assert list(buttons(cards(bot)[-1].reply_markup).values()) == ["hub:go:homework", "hub:go:topic"]
    for data in ("hub:go:homework", "hub:go:topic", "hub:go:payment"):
        bot = ApiBot()
        tap(bot, FakeState(), TEACHER, data)
        assert type(cards(bot)[0]).__name__ == "EditMessageText"
    for tab in ("📊 Bugun", "📈 Hisobotlar"):
        bot = ApiBot()
        assert say(bot, FakeState(), OBSERVER, tab)
        assert len(cards(bot)) == 2  # "⏳" and its in-place result


# ------------------------------------------------------------ 📋 Bugun


def test_bugun_shows_badges_and_goes_straight_to_the_action(app_env, monkeypatch):
    monkeypatch.setattr(database, "list_pending_receipts", AsyncMock(return_value=[{"id": 1}, {"id": 2}]))
    monkeypatch.setattr(hubs, "pending_requests", AsyncMock(return_value=[("join", {"id": 1})]))
    bot = ApiBot()
    say(bot, FakeState(), ADMIN, "📋 Bugun")
    shown = buttons(cards(bot)[-1].reply_markup)
    assert shown == {
        "📋 Yo'qlama: Kids mishkat": "hub:att:1:2026-12-23:Kids mishkat",
        "📋 Yo'qlama: Arab tili 1": "hub:att:1:2026-12-23:Arab tili 1",
        "🧾 Cheklar (2)": "hub:receipts", "🆕 So'rovlar (1)": "hub:requests", "💸 Qarzdorlar (3)": "hub:go:debtors",
        "🔄 Yangilash": "hub:today",
    }
    opened = []

    async def fake_open(callback, _state):
        opened.append(callback.data)

    monkeypatch.setattr("app.handlers.attendance.cb_attendance_now_from_alert", fake_open)
    tap(ApiBot(), FakeState(), ADMIN, "hub:att:1:2026-12-23:Kids mishkat")
    assert opened == ["att_now:1:2026-12-23:Kids mishkat"]


def test_bugun_empty_state(app_env, monkeypatch):
    app_env.marked = True
    monkeypatch.setattr(payments, "count_debtors", AsyncMock(return_value=0))
    text, kb = run(hubs.render(ADMIN, "today", "latn"))
    assert "✅ Bugungi muhim vazifalar bajarilgan" in text and "2/2" in text
    assert buttons(kb) == {"🔄 Yangilash": "hub:today"}


def test_pending_receipt_shows_decision_buttons_only_to_the_card_owner(app_env, monkeypatch):
    receipt = {"id": 7, "status": "pending", "student_id": "ST026", "student_name": "Zohid", "group_name": "Kids",
               "amount": 425_000, "receipt_file_id": "F", "receipt_file_type": "photo", "target_items": [],
               "children": [], "surplus": 0}
    monkeypatch.setattr(database, "get_payment_receipt", AsyncMock(return_value=receipt))
    monkeypatch.setattr("app.services.payment_receipts.build_caption", lambda *_a, **_k: "CHEK")
    for owner, has_buttons in ((ADMIN, True), (1234, False)):
        monkeypatch.setattr(config, "CARD_OWNER_ID", owner)
        bot = ApiBot()
        tap(bot, FakeState(), ADMIN, "hub:rcpt:7")
        (photo,) = bot.of("SendPhoto")
        assert photo.photo == "F" and bool(photo.reply_markup) is has_buttons


# ------------------------------------------------------------ in-place mechanics


def test_edited_hub_card_never_becomes_a_dead_end(app_env):
    from aiogram.methods import EditMessageText

    base = SimpleNamespace(chat=SimpleNamespace(id=ADMIN), message_id=77, edit_text=AsyncMock(), answer=AsyncMock())
    card = HubMessage(base, SimpleNamespace(id=ADMIN), "hub:pay", "latn")
    run(card.answer("Birinchi"))
    run(card.answer("Ikkinchi"))
    base.edit_text.assert_awaited_once()
    base.answer.assert_awaited_once()  # only the first answer is in place
    sent = []

    async def make_request(_bot, method):
        sent.append(method)

    mw = HubBackRequestMiddleware()
    run(mw(make_request, None, EditMessageText(chat_id=ADMIN, message_id=77, text="❌ Bekor qilindi")))
    run(mw(make_request, None, EditMessageText(chat_id=ADMIN, message_id=78, text="boshqa xabar")))
    assert list(buttons(sent[0].reply_markup).values()) == ["hub:pay"] and sent[1].reply_markup is None


def test_going_back_to_a_tab_leaves_no_back_button_to_itself(app_env):
    tap(ApiBot(), FakeState(), ADMIN, "hub:go:payment")
    assert hub_nav.back_of(ADMIN, 50) == "hub:pay"
    tap(ApiBot(), FakeState(), ADMIN, "hub:pay")
    assert hub_nav.back_of(ADMIN, 50) is None


# ------------------------------------------------------------ 6. zero-menu search


def _find(text):
    return quick_search.resolve(text, [dict(s) for s in STUDENTS], [dict(g) for g in GROUPS])


@pytest.mark.parametrize("text", ["Muhammad Zohid", "muhammad zoxid", "Мухаммад Зоҳид", "zohid", "ST026", "1234567",
                                  "+998 90 123-45-67"])
def test_search_finds_the_student(text):
    assert [s["Talaba_ID"] for s in _find(text)["students"]] == ["ST026"]


def test_search_keywords_groups_and_ambiguity():
    assert _find("qarz") == {"kind": "keyword", "key": "debtors"}
    assert _find("yo'qlama")["key"] == _find("Йўқлама")["key"] == _find("yo‘qlama")["key"] == "attendance"
    assert _find("yo'qlama Kids") == {"kind": "keyword", "key": "attendance", "group": "Kids mishkat"}
    assert _find("Kids") == {"kind": "group", "groups": ["Kids mishkat"]}
    assert {s["Talaba_ID"] for s in _find("Ali")["students"]} == {"ST025", "ST030"}


@pytest.mark.parametrize("text", [
    "salom", "rahmat", "ha", "Aliga 300 ming to'lov kirit", "Kids 2 hamma keldi", "Ali qachon to'laydi?", "12",
    "ertaga dars bo'lmaydi deb yoz", "/start", "Zuhriddin Bobomurodov",
])
def test_ordinary_messages_go_on_to_the_assistant(text):
    assert _find(text) is None


def test_typed_name_pops_up_the_action_card(app_env, monkeypatch):
    monkeypatch.setattr("app.handlers.students._format_student_card_full", AsyncMock(return_value="KARTA"))
    bot = ApiBot()
    assert say(bot, FakeState(), ADMIN, "Muhammad Zohid")
    assert buttons(cards(bot)[-1].reply_markup) == {
        "📋 Yo'qlama": "hub:attg:Kids mishkat", "💵 To'lov": "qs:pay:ST026", "✏️ Tahrirlash": "qs:edit:ST026",
        "🔔 Eslatma": "qs:remind:ST026", "👤 Barcha amallar": "legacy:card:ST026",
    }
    bot = ApiBot()
    assert say(bot, FakeState(), ADMIN, "Kids")
    assert "hub:attg:Kids mishkat" in buttons(cards(bot)[-1].reply_markup).values()


def test_search_never_touches_forms_other_roles_or_files(app_env, monkeypatch):
    lookup = AsyncMock(return_value=True)
    monkeypatch.setattr(hubs, "send_lookup", lookup)
    assert not say(ApiBot(), FakeState({}, "StudentAddStates:entering_name"), ADMIN, "Muhammad Zohid")
    for uid in (STUDENT, PARENT, TEACHER):
        assert not say(ApiBot(), FakeState(), uid, "Muhammad Zohid")
    for kw in ({}, {"pdf": "PDF"}):  # photo / PDF receipts keep their own route
        bot = ApiBot()
        assert run(hubs.search_router.propagate_event(
            "message", media(bot, ADMIN, **kw), state=FakeState(), raw_state=None, bot=bot)) is UNHANDLED
        assert run(hubs.router.propagate_event(
            "message", media(bot, ADMIN, **kw), state=FakeState(), raw_state=None, bot=bot)) is UNHANDLED
    lookup.assert_not_awaited()


def test_voice_uses_the_same_lookup(app_env, monkeypatch):
    from app import ai_assistant as ai
    from app.handlers import ai as ai_handlers

    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    run(ai.dispatch_tool(ctx, "open_action_card", {"query": "Muhammad Zohid"}))
    assert ctx.lookup == "Muhammad Zohid"
    assert not ai.tool_allowed(ai.ToolContext(TEACHER, "teacher", "latn", "U"), "open_action_card")
    lookup = AsyncMock(return_value=True)
    monkeypatch.setattr(hubs, "send_lookup", lookup)
    message = media(ApiBot(), ADMIN, text="x")
    run(ai_handlers.deliver_reply(message, FakeState(), "admin", ai.AiReply("", lookup=ctx.lookup)))
    assert lookup.await_args.args[2:] == (ADMIN, "Muhammad Zohid")


def test_hub_router_runs_before_older_menus_and_search_before_ai():
    source = open(main.__file__, encoding="utf-8").read()
    order = [source.index(f"dp.include_router({name})") for name in
             ("receipts_router", "hubs_router", "start_router", "groups_info_router", "search_router", "ai_router")]
    assert order == sorted(order)
