"""One debt reminder per chat, the group's monthly fee in its payment notice,
month names instead of cycle numbers, and the Batafsil / Qisqacha toggle."""

import asyncio
import re
import sys

import pytest
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.methods import SendMessage
from aiogram.types import CallbackQuery, Chat, Message, User

from app import announcements, config, database, scheduler
from app import sheets as S
from app.db_conn import connect as db_connect
from app.handlers import groups_info, payments
from app.middlewares import (
    TOAST_ONLY_PREFIXES,
    LearnerLabelsRequestMiddleware,
    ObserverReadOnlyMiddleware,
)
from app.services import debt_reminders, observers, sheet_sync
from app.services.learner_text import clean_cycle_labels
from app.services.sheet_sync import SheetSync
from app.sheet_mirror import MirrorSpreadsheet, MirrorStore
from app.utils import now_tashkent
from tests.fake_google import FakeGoogle
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_receipt_direct_and_cheklar_errors import NOW, ApiBot

ADMIN, ZAFAR, MOM, OBSERVER, STRANGER = 9_870_001, 323_498_858, 9_870_003, 9_870_004, 9_870_005
SELF_GROUP, SON_GROUP = "Mishkat Zafar aka gurux", "30+ (2) mishkat gurux"
YEAR = now_tashkent().year
TITLE = f"NOYABR {YEAR} (Sikl #2)"
DATES = ["14.11", "21.11", "28.11", "05.12", "15.12"]
RANGE = f"Noyabr – Dekabr {YEAR} (14.11.{YEAR} - 15.12.{YEAR})"
CYCLE_WORDS = re.compile(r"sikl|tsikl|цикл|сикл", re.IGNORECASE)


def run(coro):
    return asyncio.run(coro)


class Bot(ApiBot):
    async def __call__(self, method, request_timeout=None):
        if type(method).__name__ == "GetMe":
            return User(id=42, is_bot=True, first_name="Bot", username="mishkat_bot")
        return await super().__call__(method, request_timeout)


def _group(name, fee):
    row = {"Guruh_Nomi": name, "Dars_Kunlari": "Shan", "Dars_Vaqti": "14:00",
           "Oylik_Dars_Soni": "8", "Oylik_Tolov_Summa": fee}
    return [row.get(h, "") for h in S.GROUP_HEADERS]


def _student(sid, name, group, **extra):
    row = {"Talaba_ID": sid, "F.I.O.": name, "Guruh": group, "Status": "O'qiyapti",
           "Qarzdor_Oylar": TITLE, **extra}
    return [row.get(h, "") for h in S.STUDENT_HEADERS]


def _cycle(sid, name):
    return [[TITLE], ["Talaba_ID", "F.I.O.", *DATES, "To'lov"],
            [sid, name, "✅", "✅", "✅", "✅", "✅", "To'lanmagan"]]


@pytest.fixture
def env(tmp_path, monkeypatch):
    run(database.init_db())

    async def wipe():
        async with db_connect(database.DB_PATH) as db:
            for table in ("student_family_links", "debt_reminders", "cycle_periods", "legacy_debts",
                          "observers", "group_reminder_state", "sent_notifications"):
                try:
                    await db.execute(f"DELETE FROM {table};")
                except Exception:
                    pass
            await db.commit()

    run(wipe())
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(sheet_sync, "MIN_CALL_GAP", 0)

    def build(son_extra=None, link=True):
        google = FakeGoogle({
            "Baza_Talabalar": [
                S.STUDENT_HEADERS,
                _student("ST901", "Yusupov Zafar", SELF_GROUP, Talaba_Chat_ID=str(ZAFAR)),
                _student("ST902", "Axmadjon", SON_GROUP, **(son_extra or {})),
            ],
            "Guruhlar": [S.GROUP_HEADERS, _group(SELF_GROUP, "850000"), _group(SON_GROUP, "850000")],
            "Ustozlar": [S.TEACHER_HEADERS],
            "Qiziquvchilar_Lidlar": [S.LEAD_HEADERS],
            "Audit_Log": [S.AUDIT_HEADERS],
            f"{SELF_GROUP}_{YEAR}": _cycle("ST901", "Yusupov Zafar"),
            f"{SON_GROUP}_{YEAR}": _cycle("ST902", "Axmadjon"),
        })
        sm = S.SheetsManager("x", "y")
        sm._get_remote_spreadsheet = lambda: google
        store = MirrorStore(tmp_path / "bot.db")
        sm.sync = SheetSync(store, sm._get_remote_spreadsheet, sm._lock, min_gap=0)
        sm.sync.on_change = sm.invalidate_all_caches
        sm._mirror = MirrorSpreadsheet(store, "x")
        sm._get_spreadsheet()

        async def is_admin(uid):
            return int(uid) == ADMIN

        monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
        monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sm)
        for name, module in list(sys.modules.items()):
            if name.startswith("app."):
                for attr, value in (("get_sheets_manager", lambda: sm), ("_is_admin", is_admin),
                                    ("ADMIN_IDS", [ADMIN])):
                    if hasattr(module, attr):
                        monkeypatch.setattr(module, attr, value)
        for uid, role in ((ADMIN, "admin"), (ZAFAR, "student"), (MOM, "parent"), (STRANGER, "student")):
            run(database.upsert_user(uid, role=role, roles=[role], full_name=f"user {uid}", lang="latn"))
        run(database.set_user_lang(ZAFAR, "latn"))
        if link:
            run(database.add_family_link("ST902", ZAFAR, "other", "O'g'li", student_name="Axmadjon",
                                         group_name=SON_GROUP))
        observers.clear_caches()
        return sm, google

    return build


def _reminders(bot, chat_id):
    return [m for m in bot.of("SendMessage", chat_id)
            if m.reply_markup and any(d.startswith("debt_rem_view:") for d in _datas(m.reply_markup))]


def _datas(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def _record(message):
    reminder_id = _datas(message.reply_markup)[0].split(":")[1]
    return reminder_id, run(database.get_debt_reminder(reminder_id))


def _check_consolidated(text):
    assert "Hurmatli <b>Yusupov Zafar</b>, o‘zingiz va farzandingiz <b>Axmadjon</b>" in text
    assert f"<b>Sizning to‘lovingiz</b> ({SELF_GROUP})" in text
    assert f"<b>Farzandingiz Axmadjon</b> ({SON_GROUP})" in text
    assert "O'g'li" not in text and "O‘g‘li" not in text
    assert text.count("850,000 so'm") >= 2 and "Umumiy jami: <b>1,700,000 so'm</b>" in text
    assert not CYCLE_WORDS.search(text)


@pytest.mark.parametrize("relation", ["family_link", "parent_column"])
def test_student_who_is_also_a_parent_gets_exactly_one_reminder(env, relation):
    if relation == "family_link":
        env()
    else:
        env(son_extra={"Otasi_Chat_ID": str(ZAFAR)}, link=False)
    bot = Bot()
    run(scheduler.weekly_debt_reminder(bot))
    sent = bot.of("SendMessage", ZAFAR)
    assert len(sent) == 1, [m.text for m in sent]
    short = sent[0].text
    _check_consolidated(short)
    assert short.count(RANGE) == 2
    assert "chekni (rasm yoki PDF) shu botga yuborishingiz kifoya" in short
    assert short.rstrip().endswith("Mishkat NTM Ma'muriyati")
    assert [b.text for row in sent[0].reply_markup.inline_keyboard for b in row] == [
        "📄 Batafsil", "📎 Chek yuborish"]

    _, record = _record(sent[0])
    full = record["detailed_text"]
    assert record["short_text"] == short and record["recipient_chat_id"] == ZAFAR
    assert full.count(f"14.11.{YEAR} - 15.12.{YEAR}") == 2 and f"Noyabr – Dekabr {YEAR}" in full
    assert "To‘langan: 0 so'm | ❗️ Qolgan: <b>850,000 so'm</b>" in full
    assert "Umumiy jami: <b>1,700,000 so'm</b>" in full and not CYCLE_WORDS.search(full)


def test_cyrillic_reminder_has_no_cycle_words(env):
    env()
    run(database.set_user_lang(ZAFAR, "cyrl"))
    bot = Bot()
    run(scheduler.weekly_debt_reminder(bot))
    (sent,) = bot.of("SendMessage", ZAFAR)
    _, record = _record(sent)
    for text in (record["short_text"], record["detailed_text"]):
        assert "Фарзандингиз Axmadjon" in text and "1,700,000 сўм" in text
        assert f"Ноябр – Декабр {YEAR}" in text and not CYCLE_WORDS.search(text)
    assert sent.reply_markup.inline_keyboard[0][0].text == "📄 Батафсил"


def test_manual_and_targeted_reminders_are_consolidated_too(env):
    env()
    bot = Bot()
    message = Message(message_id=50, date=NOW, chat=Chat(id=ADMIN, type="private"), text="karta").as_(bot)
    query = CallbackQuery(id="1", from_user=User(id=ADMIN, is_bot=False, first_name="A"),
                          chat_instance="1", data="debt_remind_all", message=message).as_(bot)
    run(payments.cb_remind_all_debtors(query))
    sent = bot.of("SendMessage", ZAFAR)
    assert len(sent) == 1, [m.text for m in sent]
    _check_consolidated(sent[0].text)

    bot = Bot()
    result = run(announcements.send_targeted_debt_notices(bot, ADMIN, "Admin", "", ["ST902"]))
    sent = bot.of("SendMessage", ZAFAR)
    assert len(sent) == 1 and result["students_notified"] == 1 and result["parents_notified"] == 0
    _check_consolidated(sent[0].text)


def test_child_only_and_two_children_wording(env):
    env(son_extra={"Onasi_Chat_ID": str(MOM), "Onasi_FIO": "Karimova Malika"}, link=False)
    bot = Bot()
    run(scheduler.weekly_debt_reminder(bot))
    (sent,) = bot.of("SendMessage", MOM)
    assert (f"Hurmatli <b>Karimova Malika</b>, farzandingiz <b>Axmadjon</b> ({SON_GROUP}) bo‘yicha"
            in sent.text)
    assert "Umumiy jami" not in sent.text and "Qarz: <b>850,000 so'm</b>" in sent.text

    run(database.add_family_link("ST901", MOM, "other", "Qizi", student_name="Yusupov Zafar"))
    bot = Bot()
    run(scheduler.weekly_debt_reminder(bot))
    (sent,) = bot.of("SendMessage", MOM)
    assert "farzandlaringiz bo‘yicha" in sent.text and "1,700,000 so'm" in sent.text


# ------------------------------------------------------------- the toggle


def _tap(bot, uid, data, shown, markup=None):
    async def go():
        message = Message(message_id=77, date=NOW, chat=Chat(id=uid, type="private"), text=shown,
                          reply_markup=markup).as_(bot)
        query = CallbackQuery(id="1", from_user=User(id=uid, is_bot=False, first_name="Ali"),
                              chat_instance="1", data=data, message=message).as_(bot)
        state = FakeState()
        return await payments.router.propagate_event(
            "callback_query", query, state=state, raw_state=None, bot=bot, sheets=None, dispatcher=None)

    assert run(go()) is not UNHANDLED


def test_toggle_for_recipient_admin_and_observer_only(env):
    env()
    run(database.add_observer(OBSERVER, "Nazoratchi"))
    observers.clear_caches()
    bot = Bot()
    run(scheduler.weekly_debt_reminder(bot))
    (sent,) = bot.of("SendMessage", ZAFAR)
    reminder_id, record = _record(sent)
    full, short = f"debt_rem_view:{reminder_id}:full", f"debt_rem_view:{reminder_id}:short"

    for uid in (ZAFAR, ADMIN):
        bot = Bot()
        _tap(bot, uid, full, "eslatma", sent.reply_markup)
        (edit,) = bot.of("EditMessageText")
        assert edit.text == record["detailed_text"]
        assert _datas(edit.reply_markup) == [short, "rcpt:hint"]
        assert edit.reply_markup.inline_keyboard[0][0].text == "🔼 Qisqacha"
        bot = Bot()
        _tap(bot, uid, short, "eslatma", edit.reply_markup)
        assert bot.of("EditMessageText")[0].text == record["short_text"]

    header = f"👁 Kuzatuvchi nusxasi | Talaba: Yusupov Zafar ({ZAFAR})"
    for data, body in ((full, record["detailed_text"]), (short, record["short_text"])):
        bot = Bot()
        _tap(bot, OBSERVER, data, f"{header}\n\nmatn")
        (edit,) = bot.of("EditMessageText")
        assert edit.text == f"<b>{header}</b>\n\n{body}"
        assert len(_datas(edit.reply_markup)) == 1 and not CYCLE_WORDS.search(edit.text)

    bot = Bot()
    _tap(bot, STRANGER, full, "eslatma")
    assert not bot.of("EditMessageText")
    assert [a.show_alert for a in bot.of("AnswerCallbackQuery")] == [True]
    assert "debt_rem_view:" in TOAST_ONLY_PREFIXES


def test_observer_copy_keeps_the_toggle_and_may_press_it(env):
    env()
    run(database.add_observer(OBSERVER, "Nazoratchi"))
    observers.clear_caches()
    bot = Bot()
    run(scheduler.weekly_debt_reminder(bot))
    (sent,) = bot.of("SendMessage", ZAFAR)
    reminder_id, _ = _record(sent)

    async def mirror():
        observers.schedule_mirror(bot, sent, Message(message_id=5, date=NOW,
                                                     chat=Chat(id=ZAFAR, type="private")))
        await observers.drain_mirror_tasks()
        with observers.silent():  # a toggle edit is not copied again
            observers.schedule_mirror(bot, sent, None)
        await observers.drain_mirror_tasks()

    run(mirror())
    (copy,) = bot.of("SendMessage", OBSERVER)
    assert copy.text.startswith("<b>👁 Kuzatuvchi nusxasi |")
    assert _datas(copy.reply_markup) == [f"debt_rem_view:{reminder_id}:full"]

    passed = []

    async def handler(event, data):
        passed.append(event.data)

    query = CallbackQuery(id="1", from_user=User(id=OBSERVER, is_bot=False, first_name="O"),
                          chat_instance="1", data=f"debt_rem_view:{reminder_id}:full")
    run(ObserverReadOnlyMiddleware()(handler, query, {}))
    assert passed == [query.data]


# ------------------------------------------------- stored cycle labels


def test_cycle_labels_never_reach_learners(env):
    env()
    raw = "🗓 <b>DEKABR 2026 (Sikl #2)</b> · 2-o‘quv oyi — Noyabr 2026 (1-tsikl); Sikl #3"
    assert not CYCLE_WORDS.search(clean_cycle_labels(raw))
    assert "Dekabr 2026" in clean_cycle_labels(raw)
    assert clean_cycle_labels("Дарс: ДЕКАБР 2026 (Сикл #2)") == "Дарс: Декабр 2026"
    assert clean_cycle_labels("Uyga vazifa: sikl operatori") == "Uyga vazifa: sikl operatori"

    async def through(chat_id):
        seen = []

        async def make_request(_bot, method):
            seen.append(method.text)

        await LearnerLabelsRequestMiddleware()(make_request, Bot(), SendMessage(chat_id=chat_id, text=raw))
        return seen[0]

    for chat_id in (ZAFAR, -100123):
        assert not CYCLE_WORDS.search(run(through(chat_id)))
    assert run(through(ADMIN)) == raw


# ------------------------------------------------- group monthly fee


GROUP = "Фарух фонетика гурухи"


def test_new_groups_fee_is_stored_and_shown_in_its_payment_notice(env):
    sm, google = env()
    bot = Bot()
    data = {"group_name": GROUP, "lesson_count": 8, "selected_days": [1, 3], "lesson_time": "15:00",
            "monthly_fee": 500_000, "daily_lessons": 1}
    result = run(groups_info.create_group_from_data(bot, ADMIN, "latn", data))
    assert result["ok"], result

    assert str(sm.get_group(GROUP)["Oylik_Tolov_Summa"]).replace(",", "") == "500000"  # SQLite mirror
    for _ in range(500):
        if not sm.sync.flush_once():
            break
    rows = google.rows("Guruhlar")
    row = next(r for r in rows if r and r[0] == GROUP)  # and the synced sheet
    assert row[rows[0].index("Oylik_Tolov_Summa")].replace(",", "") == "500000"

    sm.add_student("Ali Valiyev", GROUP)
    sid = next(s["Talaba_ID"] for s in sm.get_all_students(GROUP) if s["F.I.O."] == "Ali Valiyev")
    sm.update_student(sid, {"Qarzdor_Oylar": TITLE})
    sm.update_group(GROUP, {"Guruh_TG_Chat_ID": "-1009870001"})
    run(scheduler.register_group_initial_notice(GROUP))  # the 1-hour timer
    bot = Bot()
    assert run(scheduler.send_group_initial_notice(bot, GROUP))
    (notice,) = bot.of("SendMessage", -1009870001)
    assert "💳 <b>Oylik to‘lov eslatmasi</b>" in notice.text and f"Guruh: <b>{GROUP}</b>" in notice.text
    assert "💵 Oylik to‘lov: <b>500,000 so'm</b>" in notice.text
    assert not bot.of("SendMessage", ADMIN)

    # A group that really has no fee: no fee line, the Admin is told.
    sm.update_group(GROUP, {"Oylik_Tolov_Summa": "0"})

    async def reset():
        async with db_connect(database.DB_PATH) as db:
            await db.execute("DELETE FROM group_reminder_state;")
            await db.execute("DELETE FROM group_weekly_reminders;")
            await db.commit()

    run(reset())
    run(scheduler.register_group_initial_notice(GROUP))
    bot = Bot()
    assert run(scheduler.send_group_initial_notice(bot, GROUP))
    (notice,) = bot.of("SendMessage", -1009870001)
    assert "💵" not in notice.text
    (warning,) = bot.of("SendMessage", ADMIN)
    assert GROUP in warning.text and "belgilanmagan" in warning.text
