"""Ustoz adds students to own groups; join requests reach Admin + that Ustoz only."""

import asyncio
import sys

import pytest
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.types import CallbackQuery, Chat, Contact, Message, User

from app import config, database
from app import sheets as S
from app.db_conn import connect as db_connect
from app.handlers import hubs, parent_join, start, students
from app.middlewares import TOAST_ONLY_PREFIXES, is_slow_callback
from app.services import join_requests as J
from app.services import sheet_sync
from app.services import teacher_contacts as C
from app.services.sheet_sync import SheetSync
from app.sheet_mirror import MirrorSpreadsheet, MirrorStore
from app.teacher_scope import is_teacher_blocked_callback, is_teacher_blocked_state
from app.utils import now_tashkent
from tests.fake_google import FakeGoogle
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_receipt_direct_and_cheklar_errors import NOW, ApiBot, media

ADMIN, TEACHER_A, TEACHER_B, KID, MOM = 9_880_001, 9_880_002, 9_880_003, 9_880_004, 9_880_005
A, B, C_GROUP = "Kids A", "Arab B", "Yangi C"
YEAR = now_tashkent().year


def run(coro):
    return asyncio.run(coro)


def _group(name, teacher=""):
    row = {"Guruh_Nomi": name, "Dars_Kunlari": "Du, Chor", "Dars_Vaqti": "14:00", "Oylik_Dars_Soni": "8",
           "Oylik_Tolov_Summa": "425,000 so'm", "Ustoz_Chat_ID": str(teacher or "")}
    return [row.get(h, "") for h in S.GROUP_HEADERS]


def _google():
    tabs = {
        "Baza_Talabalar": [S.STUDENT_HEADERS],
        "Guruhlar": [S.GROUP_HEADERS, _group(A, TEACHER_A), _group(B, TEACHER_B), _group(C_GROUP)],
        "Ustozlar": [S.TEACHER_HEADERS],
        "Qiziquvchilar_Lidlar": [S.LEAD_HEADERS],
        "Audit_Log": [S.AUDIT_HEADERS],
    }
    for name in (A, B, C_GROUP):
        tabs[f"{name}_{YEAR}"] = [[f"DEKABR {YEAR} (Sikl #1)"], ["Talaba_ID", "F.I.O.", "01.12", "To'lov"]]
    return FakeGoogle(tabs)


class Bot(ApiBot):
    async def __call__(self, method, request_timeout=None):
        if type(method).__name__ == "GetMe":
            return User(id=42, is_bot=True, first_name="Bot", username="mishkat_bot")
        return await super().__call__(method, request_timeout)


@pytest.fixture
def env(tmp_path, monkeypatch):
    run(database.init_db())
    run(parent_join.ensure_table())

    async def wipe():
        async with db_connect(database.DB_PATH) as db:
            for table in ("join_requests", "parent_join_requests", "join_request_messages",
                          "join_request_decisions"):
                await db.execute(f"DELETE FROM {table};")
            await db.commit()

    run(wipe())
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(sheet_sync, "MIN_CALL_GAP", 0)
    google = _google()
    sm = S.SheetsManager("x", "y")
    sm._get_remote_spreadsheet = lambda: google
    store = MirrorStore(tmp_path / "bot.db")
    sm.sync = SheetSync(store, sm._get_remote_spreadsheet, sm._lock, min_gap=0)
    sm.sync.on_change = sm.invalidate_all_caches
    sm._mirror = MirrorSpreadsheet(store, "x")
    sm._get_spreadsheet()
    admins = [ADMIN]

    async def is_admin(uid):
        return int(uid) in admins

    monkeypatch.setattr(config, "ADMIN_IDS", admins)
    for name, module in list(sys.modules.items()):
        if name.startswith("app."):
            for attr, value in (("get_sheets_manager", lambda: sm), ("_is_admin", is_admin),
                                ("ADMIN_IDS", admins)):
                if hasattr(module, attr):
                    monkeypatch.setattr(module, attr, value)
    for uid, role in ((ADMIN, "admin"), (TEACHER_A, "teacher"), (TEACHER_B, "teacher")):
        run(database.upsert_user(uid, role=role, roles=[role], full_name=role, lang="latn"))
    sm.admins = admins
    return sm


async def _dispatch(kind, bot, state, event):
    raw = await state.get_state()
    for router in (hubs.router, start.router, parent_join.router, students.router):
        result = await router.propagate_event(
            kind, event, state=state, raw_state=raw, bot=bot, sheets=None, dispatcher=None
        )
        if result is not UNHANDLED:
            return True
    return False


def say(bot, state, uid, text=None, **extra):
    message = media(bot, uid, text=text, **extra) if text else Message(
        message_id=10, date=NOW, chat=Chat(id=uid, type="private"),
        from_user=User(id=uid, is_bot=False, first_name="Ali"), **extra,
    ).as_(bot)
    assert run(_dispatch("message", bot, state, message)), (text, extra)


def tap(bot, state, uid, data, mid=50, name="Ali"):
    message = Message(message_id=mid, date=NOW, chat=Chat(id=uid, type="private"), text="karta").as_(bot)
    query = CallbackQuery(id="1", from_user=User(id=uid, is_bot=False, first_name=name),
                          chat_instance="1", data=data, message=message).as_(bot)
    assert run(_dispatch("callback_query", bot, state, query)), data


def edits(bot):
    return bot.of("EditMessageText")


def datas(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def alerts(bot):
    return [m.text for m in bot.of("AnswerCallbackQuery") if m.show_alert]


def students_in(sm, group=None):
    return [s for s in sm.get_all_students() if group in (None, s["Guruh"])]


def add_key(group):
    return f"tch_add:{C.group_key(group)}"


# ---------------------------------------------------------------- buttons and the add flow


def test_teacher_sees_add_buttons_and_only_own_groups(env):
    bot = Bot()
    tap(bot, FakeState(), TEACHER_A, "hub:teach")
    assert "tch_add" in datas(edits(bot)[-1].reply_markup)
    tap(bot, FakeState(), TEACHER_A, f"tch_grp:{C.group_key(A)}")
    assert add_key(A) in datas(edits(bot)[-1].reply_markup)
    state = FakeState()
    tap(bot, state, TEACHER_A, "tch_add")
    offered = [d for d in datas(edits(bot)[-1].reply_markup) if d.startswith("stu_add_grp:")]
    assert set(offered) == {f"stu_add_grp:{A}", "stu_add_grp:__back__", "stu_add_grp:__cancel__"}
    tap(bot, state, TEACHER_A, f"stu_add_grp:{A}")
    methods = datas(edits(bot)[-1].reply_markup)
    assert "stu_add_method:invite" in methods and "stu_add_method:parent_batch" in methods
    tap(bot, state, TEACHER_A, "stu_add_method:back")
    tap(bot, state, TEACHER_A, "stu_add_grp:__back__")
    assert "tch_add" in datas(edits(bot)[-1].reply_markup)


def test_teacher_invite_links_for_own_group(env):
    bot, state = Bot(), FakeState()
    tap(bot, state, TEACHER_A, add_key(A))
    tap(bot, state, TEACHER_A, "stu_add_method:invite")
    offered = datas(edits(bot)[-1].reply_markup)
    assert f"stu_inv:stu:{A}" in offered and f"stu_inv:par:{A}" in offered
    tap(bot, state, TEACHER_A, f"stu_inv:stu:{A}")
    tap(bot, state, TEACHER_A, f"stu_inv:par:{A}")
    links = [m.text for m in bot.of("SendMessage")]
    assert "?start=join_" in links[0] and "?start=pjoin_" in links[1]


def _batch(bot, state, uid, group):
    tap(bot, state, uid, add_key(group))
    tap(bot, state, uid, "stu_add_method:parent_batch")
    tap(bot, state, uid, "pb_type:mother")
    say(bot, state, uid, "Onasi Opa")
    say(bot, state, uid, "+998901112233")
    say(bot, state, uid, "Kichik Bola")
    tap(bot, state, uid, f"pb_grp:{group}")
    tap(bot, state, uid, "parent_batch:more")
    say(bot, state, uid, "Katta Bola")
    tap(bot, state, uid, f"pb_grp:{group}")


def _finish(bot, state, uid):
    tap(bot, state, uid, "parent_batch:finish")
    while state.state and state.state.endswith("parent_batch_enroll_choice"):
        tap(bot, state, uid, "pb_enroll:new")


def test_teacher_adds_phone_less_siblings_through_the_queue(env):
    bot, state = Bot(), FakeState()
    _batch(bot, state, TEACHER_A, A)
    _finish(bot, state, TEACHER_A)
    added = students_in(env, A)
    assert {s["F.I.O."] for s in added} == {"Kichik Bola", "Katta Bola"}
    assert all(s["Onasi_FIO"] == "Onasi Opa" and not s["Otasi_FIO"] for s in added)
    assert env._mirror.store.counts()["pending"] > 0
    done = edits(bot)[-1]
    assert "?start=parbatch_" in done.text
    # Family links and old debts stay Admin tools.
    assert datas(done.reply_markup) == [C.BACK]


def test_admin_keeps_the_family_and_debt_buttons(env):
    bot, state = Bot(), FakeState()
    _batch(bot, state, ADMIN, B)
    _finish(bot, state, ADMIN)
    offered = datas(edits(bot)[-1].reply_markup)
    assert any(d.startswith("fam:start:") for d in offered) and any(d.startswith("legacy:add:") for d in offered)


@pytest.mark.parametrize("data", [add_key(B), f"stu_add_grp:{B}", f"stu_inv:par:{B}",
                                  f"stu_add_invite_back:admin_menu:{B}"])
def test_forged_callbacks_for_another_group_are_refused(env, data):
    bot, state = Bot(), FakeState()
    tap(bot, state, TEACHER_A, "tch_add")
    before = len(edits(bot))
    tap(bot, state, TEACHER_A, data)
    refused = alerts(bot) + [m.text for m in bot.of("SendMessage")]
    assert any("huquqi yo" in (text or "") for text in refused), refused
    assert len(edits(bot)) == before and not students_in(env)


def test_forged_child_group_and_reassigned_group_save_nothing(env):
    bot, state = Bot(), FakeState()
    tap(bot, state, TEACHER_A, add_key(A))
    tap(bot, state, TEACHER_A, "stu_add_method:parent_batch")
    tap(bot, state, TEACHER_A, "pb_type:father")
    say(bot, state, TEACHER_A, "Otasi Aka")
    say(bot, state, TEACHER_A, "+998901112233")
    say(bot, state, TEACHER_A, "Kichik Bola")
    tap(bot, state, TEACHER_A, f"pb_grp:{B}")
    assert state.state is None and not students_in(env)

    bot, state = Bot(), FakeState()
    _batch(bot, state, TEACHER_A, A)
    env.update_group(A, {"Ustoz_Chat_ID": str(TEACHER_B)})
    env.invalidate_all_caches()
    tap(bot, state, TEACHER_A, "parent_batch:finish")
    assert not students_in(env)


def test_teacher_gains_no_admin_controls(env):
    for data in ("stu_menu:manage", "stu_menu:reserve", "stu_del_confirm:1", "stu_mng_grp:x", "res_restore:1",
                 "legacy:add:1", "fam:start:1", "req_role_change:teacher:x", "debt_remind_all"):
        assert is_teacher_blocked_callback(data), data
    assert is_teacher_blocked_state("StudentManageStates:selecting_group")
    for data in ("tch_add", "tch_req", f"stu_add_grp:{A}", "stu_inv:par:x", "pb_type:father",
                 "parent_batch:finish", "pb_enroll:new", "join_approve:1", "pjoin_no:1"):
        assert not is_teacher_blocked_callback(data), data
    for data in ("hub:requests", "hub:manage", "hub:people", "hub:req:role:1"):
        bot = Bot()
        tap(bot, FakeState(), TEACHER_A, data)
        assert alerts(bot) and not edits(bot), data
    req_id = run(database.create_role_change_request(KID, "Kim", "student", "teacher"))
    bot = Bot()
    tap(bot, FakeState(), TEACHER_A, f"approve_role_change:{req_id}")
    assert alerts(bot) and run(database.get_role_change_request(req_id))["status"] == "pending"


# ---------------------------------------------------------------- delivery


def _join(bot, group, uid=KID, name="Yangi Talaba"):
    state = FakeState({"join_group_name": group, "join_full_name": name},
                      start.GroupJoinStates.sharing_phone.state)
    say(bot, state, uid, contact=Contact(phone_number="+998935551122", first_name="K", user_id=uid))


def cards_to(bot):
    return {m.chat_id: m for m in bot.of("SendMessage") if m.reply_markup and hasattr(m.reply_markup, "inline_keyboard")}


def test_card_goes_to_admin_and_that_groups_teacher_only(env):
    bot = Bot()
    _join(bot, A)
    sent = cards_to(bot)
    assert set(sent) == {ADMIN, TEACHER_A}
    assert datas(sent[ADMIN].reply_markup) == datas(sent[TEACHER_A].reply_markup)
    bot = Bot()
    _join(bot, B)
    assert set(cards_to(bot)) == {ADMIN, TEACHER_B}
    bot = Bot()
    _join(bot, C_GROUP)
    assert set(cards_to(bot)) == {ADMIN}


def test_teacher_who_is_also_admin_gets_one_card(env):
    env.admins.append(TEACHER_A)
    bot = Bot()
    _join(bot, A)
    chats = [m.chat_id for m in bot.of("SendMessage") if m.chat_id != KID]
    assert sorted(chats) == [ADMIN, TEACHER_A]


def test_parent_request_is_routed_the_same_way(env):
    bot = Bot()
    state = FakeState({"pj_group": A, "pj_children": ["Kichik Bola"], "pj_parent_name": "Onasi Opa",
                       "pj_type": "mother"}, parent_join.ParentJoinStates.sharing_phone.state)
    say(bot, state, MOM, contact=Contact(phone_number="998935551122", first_name="M", user_id=MOM))
    assert set(cards_to(bot)) == {ADMIN, TEACHER_A}


def test_other_teacher_cannot_decide(env):
    bot = Bot()
    _join(bot, A)
    req = run(database.list_pending_join_requests())[0]
    for data in (f"join_approve:{req['id']}:new", f"join_reject:{req['id']}"):
        bot = Bot()
        tap(bot, FakeState(), TEACHER_B, data)
        assert alerts(bot) and not edits(bot)
    assert run(database.get_join_request(req["id"]))["status"] == "pending" and not students_in(env)


@pytest.mark.parametrize("first,second,role", [(TEACHER_A, ADMIN, "Ustoz"), (ADMIN, TEACHER_A, "Admin")])
def test_first_decision_wins_and_every_copy_is_updated(env, first, second, role):
    bot = Bot()
    _join(bot, A)
    sent = {m.chat_id: 1001 + i for i, m in enumerate(bot.of("SendMessage"))}
    req = run(database.list_pending_join_requests())[0]
    bot = Bot()
    tap(bot, FakeState(), first, f"join_approve:{req['id']}:new", mid=sent[first], name="Vali")
    assert len(students_in(env, A)) == 1 and env._mirror.store.counts()["pending"] > 0
    (copy,) = [m for m in edits(bot) if m.chat_id == second]
    assert copy.message_id == sent[second] and copy.reply_markup is None
    assert f"✅ Tasdiqlandi — Vali ({role})" in copy.text and "Yangi Talaba" in copy.text
    assert len(bot.of("SendMessage", KID)) == 1

    for data in (f"join_approve:{req['id']}:new", f"join_reject:{req['id']}"):
        late = Bot()
        tap(late, FakeState(), second, data, mid=sent[second])
        assert alerts(late) == [f"Bu so'rov allaqachon Vali ({role}) tomonidan ko'rib chiqilgan!"]
        assert not late.of("SendMessage")
    assert len(students_in(env, A)) == 1


def test_reject_syncs_and_blocks_the_late_approval(env):
    bot = Bot()
    _join(bot, A)
    req = run(database.list_pending_join_requests())[0]
    bot = Bot()
    tap(bot, FakeState(), ADMIN, f"join_reject:{req['id']}", mid=1001, name="Boss")
    assert any("❌ Rad etildi — Boss (Admin)" in m.text for m in edits(bot) if m.chat_id == TEACHER_A)
    late = Bot()
    tap(late, FakeState(), TEACHER_A, f"join_approve:{req['id']}:full")
    assert "Boss (Admin)" in alerts(late)[0] and not students_in(env)


def test_one_unreachable_copy_does_not_stop_the_approval(env):
    bot = Bot()
    _join(bot, A)
    req = run(database.list_pending_join_requests())[0]
    from aiogram.exceptions import TelegramForbiddenError

    bot = Bot(fail=lambda m: TelegramForbiddenError(m, "blocked")
              if type(m).__name__ == "EditMessageText" and m.chat_id == ADMIN else None)
    tap(bot, FakeState(), TEACHER_A, f"join_approve:{req['id']}:new", mid=1002)
    assert len(students_in(env, A)) == 1 and bot.of("SendMessage", KID)


def test_failed_save_leaves_the_request_open(env, monkeypatch):
    bot = Bot()
    _join(bot, A)
    req = run(database.list_pending_join_requests())[0]
    monkeypatch.setattr(env, "add_student", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk")))
    tap(Bot(), FakeState(), TEACHER_A, f"join_approve:{req['id']}:new")
    assert run(database.get_join_request(req["id"]))["status"] == "pending"
    assert run(J.get_decision(J.STUDENT, req["id"])) is None


def test_parent_approval_syncs_too(env):
    state = FakeState({"pj_group": A, "pj_children": ["Kichik Bola"], "pj_parent_name": "Onasi Opa",
                       "pj_type": "mother"}, parent_join.ParentJoinStates.sharing_phone.state)
    say(Bot(), state, MOM, contact=Contact(phone_number="998935551122", first_name="M", user_id=MOM))
    req = run(parent_join.list_pending_parent_join_requests())[0]
    bot = Bot()
    tap(bot, FakeState(), TEACHER_A, f"pjoin_ok:{req['id']}:new", mid=1002, name="Vali")
    assert [s["F.I.O."] for s in students_in(env, A)] == ["Kichik Bola"]
    assert any("✅ Tasdiqlandi — Vali (Ustoz)" in m.text for m in edits(bot) if m.chat_id == ADMIN)
    late = Bot()
    tap(late, FakeState(), ADMIN, f"pjoin_no:{req['id']}")
    assert alerts(late) == ["Bu so'rov allaqachon Vali (Ustoz) tomonidan ko'rib chiqilgan!"]


# ---------------------------------------------------------------- the teacher's request list


def test_teacher_request_list_holds_own_groups_only(env):
    _join(Bot(), A, name="Meniki Talaba")
    _join(Bot(), B, uid=MOM, name="Begona Talaba")
    bot = Bot()
    tap(bot, FakeState(), TEACHER_A, "hub:teach")
    button = next(b for row in edits(bot)[-1].reply_markup.inline_keyboard for b in row if b.callback_data == "tch_req")
    assert button.text == "🆕 So'rovlar (1)"
    tap(bot, FakeState(), TEACHER_A, "tch_req")
    listed = " ".join(b.text for row in edits(bot)[-1].reply_markup.inline_keyboard for b in row)
    assert "Meniki" in listed and "Begona" not in listed
    mine, other = sorted(run(database.list_pending_join_requests()), key=lambda r: r["group_name"], reverse=True)
    tap(bot, FakeState(), TEACHER_A, f"tch_req:join:{mine['id']}")
    assert f"join_approve:{mine['id']}" in datas(edits(bot)[-1].reply_markup)
    late = Bot()
    tap(late, FakeState(), TEACHER_A, f"tch_req:join:{other['id']}")
    assert alerts(late) and not any("Begona" in m.text for m in edits(late))


def test_refusals_stay_alerts_behind_the_middlewares():
    for data in ("join_approve:1", "join_reject:1", "pjoin_ok:1", "pjoin_no:1"):
        assert data.startswith(TOAST_ONLY_PREFIXES) and not is_slow_callback(data)


def test_cyrillic_texts_have_no_latin_letters():
    for key, text in J.TEXTS["cyrl"].items():
        assert not any("a" <= ch.lower() <= "z" for ch in text.replace("{who}", "")), key
