"""
↩️ Cancelling partial / full / receipt / manual payments, the 3-row
👤 Talaba kartasi and the Admin-only "qolgan qarzini yopib yubor" command.

Real SheetsManager over the SQLite mirror, real routers, fake Telegram + Google.
"""

import asyncio
import sys
from datetime import timedelta

import pytest
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.types import CallbackQuery, Chat, Message, User

from app import ai_assistant as ai
from app import config, database
from app import sheets as S
from app.db_conn import connect as db_connect
from app.handlers import ai as ai_handlers
from app.handlers import family_history, hubs, students
from app.handlers import payments as P
from app.keyboards import student_actions_kb, student_links_menu_kb
from app.services import debt_queue, payment_ops, payment_receipts, sheet_sync
from app.services.sheet_sync import SheetSync
from app.sheet_mirror import MirrorSpreadsheet, MirrorStore
from app.teacher_scope import is_teacher_blocked_callback
from app.debt_view import MONTHS_UZ
from app.utils import now_tashkent
from tests.conftest import date_legacy_rows
from tests.fake_google import FakeGoogle
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_receipt_direct_and_cheklar_errors import NOW, ApiBot

ADMIN, TEACHER, KID, OWNER = 9_660_001, 9_660_002, 9_660_003, 9_660_004
GROUP = "Фарух фонетика гурухи"
SID, NAME = "ST025", "Baxtiyorov Muxammad Yusuf"
FEE = 425_000

_FIRST = now_tashkent().date() - timedelta(days=14)
YEAR = _FIRST.year
TITLE = f"{MONTHS_UZ['latn'][_FIRST.month].upper()} {YEAR} (Sikl #1)"
LESSONS = [_FIRST.strftime("%d.%m"), (_FIRST + timedelta(days=7)).strftime("%d.%m")]


def run(coro):
    return asyncio.run(coro)


def _row(headers, values):
    return [values.get(h, "") for h in headers]


def _google():
    student = {
        "Talaba_ID": SID, "F.I.O.": NAME, "Guruh": GROUP, "Status": "O'qiyapti",
        "Talaba_Chat_ID": str(KID), "Qarzdor_Oylar": TITLE,
    }
    group = {"Guruh_Nomi": GROUP, "Dars_Kunlari": "Du, Chor", "Dars_Vaqti": "14:00", "Oylik_Dars_Soni": "8",
             "Oylik_Tolov_Summa": "425,000 so'm", "Ustoz_Chat_ID": str(TEACHER)}
    return FakeGoogle({
        "Baza_Talabalar": [S.STUDENT_HEADERS, _row(S.STUDENT_HEADERS, student)],
        "Guruhlar": [S.GROUP_HEADERS, _row(S.GROUP_HEADERS, group)],
        "Ustozlar": [S.TEACHER_HEADERS],
        "Qiziquvchilar_Lidlar": [S.LEAD_HEADERS],
        "Audit_Log": [S.AUDIT_HEADERS],
        f"{GROUP}_{YEAR}": [
            [TITLE],
            ["Talaba_ID", "F.I.O.", *LESSONS, "To'lov"],
            [SID, NAME, "✅", "✅", "To'lanmagan"],
        ],
    })


@pytest.fixture
def env(tmp_path, monkeypatch):
    run(database.init_db())
    run(database.get_advance_balance(SID))  # creates the receipt tables
    run(database.has_cycle_fee_charge(GROUP, TITLE, SID))

    async def wipe():
        async with db_connect(database.DB_PATH) as db:
            await database._migrate_period_span_schema(db)
            for table in ("payment_history", "partial_payments", "legacy_debts", "payment_receipts",
                          "student_advance", "cycle_fee_charges", "student_cycle_overrides"):
                await db.execute(f"DELETE FROM {table} WHERE student_id = ?;", (SID,))
            await db.commit()

    run(wipe())
    ai._last_student.clear()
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

    async def is_admin(uid):
        return int(uid) == ADMIN

    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    monkeypatch.setattr(config, "CARD_OWNER_ID", OWNER)
    for name, module in list(sys.modules.items()):
        if name.startswith("app."):
            for attr, value in (("get_sheets_manager", lambda: sm), ("_is_admin", is_admin),
                                ("ADMIN_IDS", [ADMIN])):
                if hasattr(module, attr):
                    monkeypatch.setattr(module, attr, value)
    monkeypatch.setattr(ai_handlers, "AI_ENABLED", True)
    for uid, role in ((ADMIN, "admin"), (TEACHER, "teacher"), (KID, "student")):
        run(database.upsert_user(uid, role=role, roles=[role], full_name=role, lang="latn"))
    sm.google = google
    sm.db = tmp_path / "bot.db"
    return sm


# ---------------------------------------------------------------- helpers


async def _dispatch(kind, bot, state, event):
    raw = await state.get_state()
    for router in (family_history.router, hubs.router, students.router, P.router, ai_handlers.router):
        result = await router.propagate_event(
            kind, event, state=state, raw_state=raw, bot=bot, sheets=None, dispatcher=None
        )
        if result is not UNHANDLED:
            return True
    return False


def say(bot, uid, text):
    message = Message(
        message_id=10, date=NOW, chat=Chat(id=uid, type="private"), text=text,
        from_user=User(id=uid, is_bot=False, first_name="Admin"),
    ).as_(bot)
    assert run(_dispatch("message", bot, FakeState(), message)), text
    return bot.of("SendMessage", uid)[-1]


def tap(bot, uid, data, state=None):
    message = Message(message_id=50, date=NOW, chat=Chat(id=uid, type="private"), text="karta").as_(bot)
    query = CallbackQuery(id="1", from_user=User(id=uid, is_bot=False, first_name="Admin"),
                          chat_instance="1", data=data, message=message).as_(bot)
    assert run(_dispatch("callback_query", bot, state or FakeState(), query)), data


def buttons(markup):
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


def datas(markup):
    return [data for _, data in buttons(markup)]


def confirm(bot, card):
    data = next(d for d in datas(card.reply_markup) if d.startswith("ai_mk_confirm:"))
    tap(bot, ADMIN, data)
    return bot.of("EditMessageText")[-1].text


def debt(env):
    env.invalidate_all_caches()
    return run(payment_ops.total_debt(SID, env))


def cell(env):
    env.invalidate_all_caches()
    return env._get_spreadsheet().worksheet(f"{GROUP}_{YEAR}").get_all_values()[2][-1]


def partial(env):
    row = run(database.get_partial_payment(SID, TITLE))
    return int(row["paid_amount"]) if row else 0


def history():
    return sorted(run(database.list_payment_history(SID)), key=lambda r: r["id"])


def queued(env):
    async def count():
        async with db_connect(env.db) as db:
            async with db.execute("SELECT COUNT(*) FROM sync_queue;") as cur:
                return (await cur.fetchone())[0]

    return run(count())


def audit(action):
    async def count():
        async with db_connect(database.DB_PATH) as db:
            async with db.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE action = ? AND target LIKE ?;", (action, f"%({SID})%")
            ) as cur:
                return (await cur.fetchone())[0]

    return run(count())


def pay_part(bot, amount):
    result = run(P.execute_partial_payment(bot, ADMIN, "Admin", GROUP, SID, TITLE, amount))
    assert result["ok"], result


# ---------------------------------------------------------------- 1. partial payment


def test_partial_payment_is_found_confirmed_and_reverted(env):
    bot = ApiBot()
    pay_part(bot, 150_000)
    assert debt(env) == 275_000 and cell(env).startswith("Qisman")
    before_queue, before_audit = queued(env), audit(database.AUDIT_PAYMENT_REVERTED)

    card = say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    assert "topilmadi" not in card.text
    assert "150,000" in card.text and history()[0]["confirmed_at"] in card.text
    assert [t for t, _ in buttons(card.reply_markup)] == ["✅ Ha, bekor qilish", "❌ Yo‘q"]
    assert partial(env) == 150_000  # nothing changes before the confirmation

    done = confirm(bot, card)
    assert "To‘lov bekor qilindi" in done and "150,000" in done and "425,000" in done and NAME in done
    assert "Sikl" not in done.split("bekor qilindi", 1)[1]
    assert partial(env) == 0 and debt(env) == 425_000 and cell(env) == "To'lanmagan"
    assert queued(env) > before_queue
    original, reversal = history()
    assert original["amount"] == 150_000 and original["reverted_at"] and original["reverted_by"]
    assert reversal["amount"] == -150_000 and reversal["kind"] == "revert"
    assert audit(database.AUDIT_PAYMENT_REVERTED) == before_audit + 1

    while env.sync.flush_once():
        pass
    assert env.google.rows(f"{GROUP}_{YEAR}")[2][-1] == "To'lanmagan"

    again = say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    assert "bekor qilinadigan to‘lov yo‘q" in again.text and again.reply_markup is None


def test_only_the_latest_of_two_partial_payments_is_reverted(env):
    bot = ApiBot()
    pay_part(bot, 100_000)
    pay_part(bot, 50_000)
    card = say(bot, ADMIN, f"{NAME}ning oxirgi to'lovini qaytar")
    assert "50,000" in card.text
    confirm(bot, card)
    assert partial(env) == 100_000 and debt(env) == 325_000


def test_a_card_confirmed_twice_reverts_once(env):
    bot = ApiBot()
    pay_part(bot, 100_000)
    pay_part(bot, 100_000)
    first = say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    second = say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    confirm(bot, first)
    stale = confirm(bot, second)
    assert "allaqachon bekor qilingan" in stale
    assert partial(env) == 100_000 and debt(env) == 325_000


def test_money_recorded_without_a_history_row_is_still_reverted(env):
    bot = ApiBot()
    env.record_partial_payment(SID, GROUP, TITLE, 150_000, 275_000)
    run(database.set_partial_payment(SID, GROUP, TITLE, 150_000, FEE))
    card = say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    assert "150,000" in card.text
    confirm(bot, card)
    assert partial(env) == 0 and debt(env) == 425_000


def test_partly_paid_old_month_is_reverted(env):
    bot = ApiBot()
    run(database.add_legacy_debt(SID, "Oktabr", FEE, group_name=GROUP, student_name=NAME))
    date_legacy_rows(SID)
    paid = run(debt_queue.settle_fifo(bot, ADMIN, "Admin", GROUP, SID, 150_000))
    assert paid["ok"], paid
    owed = debt(env)
    card = say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    assert "150,000" in card.text
    confirm(bot, card)
    row = run(database.get_legacy_debts(SID, include_paid=True))[0]
    assert row["amount"] == FEE and not row["paid_amount"] and not row["is_paid"]
    assert debt(env) == owed + 150_000


# ---------------------------------------------------------------- 2. full receipt + manual


def test_confirmed_receipt_and_its_advance_are_reverted(env):
    bot = ApiBot()
    target = {"key": f"C:{TITLE}", "due": FEE}
    receipt = run(database.create_payment_receipt(
        SID, 500_000, student_name=NAME, group_name=GROUP, target_items=[target], surplus=75_000, submitted_by=KID,
    ))
    result = run(payment_receipts.confirm_receipt(bot, receipt["id"], OWNER, "Owner"))
    assert result["ok"], result
    assert debt(env) == 0 and run(database.get_advance_balance(SID)) == 75_000

    card = say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    assert "500,000" in card.text
    confirm(bot, card)
    assert debt(env) == 425_000 and cell(env) == "To'lanmagan"
    assert run(database.get_advance_balance(SID)) == 0
    stored = run(database.get_payment_receipt(receipt["id"]))
    assert stored["status"] == "confirmed"  # the same cheque can never pay twice
    assert payment_receipts.receipt_children(stored)[0]["reverted"]
    assert run(payment_ops.active_payments(SID)) == []


def test_manual_full_payment_is_reverted_from_the_history_screen(env):
    bot = ApiBot()
    result = run(P.execute_payment_confirmation(bot, ADMIN, "Admin", GROUP, SID, TITLE))
    assert result["ok"], result
    assert debt(env) == 0

    tap(bot, ADMIN, f"phist:{SID}:0:c")
    listing = bot.of("EditMessageText")[-1]
    button = next((t, d) for t, d in buttons(listing.reply_markup) if d.startswith("prev:ask:"))
    assert button[0].startswith("↩️ Bekor qilish: 425,000")
    tap(bot, ADMIN, button[1])
    ask = bot.of("EditMessageText")[-1]
    assert "425,000" in ask.text
    assert [t for t, _ in buttons(ask.reply_markup)] == ["✅ Ha, bekor qilish", "❌ Yo‘q"]
    assert debt(env) == 0
    tap(bot, ADMIN, datas(ask.reply_markup)[0])
    assert "To‘lov bekor qilindi" in bot.of("EditMessageText")[-1].text
    assert debt(env) == 425_000 and cell(env) == "To'lanmagan"
    assert history()[0]["reverted_at"]

    tap(bot, ADMIN, f"phist:{SID}:0:c")
    assert not [d for d in datas(bot.of("EditMessageText")[-1].reply_markup) if d.startswith("prev:")]


def test_history_cancel_is_for_admins_only(env):
    bot = ApiBot()
    pay_part(bot, 100_000)
    key = run(payment_ops.active_payments(SID))[0].key
    for uid in (TEACHER, KID):
        tap(bot, uid, f"prev:yes:{SID}:{key}")
    assert partial(env) == 100_000
    assert is_teacher_blocked_callback(f"prev:yes:{SID}:{key}")


def test_teacher_can_still_cancel_an_ordinary_payment_of_own_group(env):
    bot = ApiBot()
    pay_part(bot, 100_000)
    card = say(bot, TEACHER, f"{NAME} to'lovini bekor qil")
    tap(bot, TEACHER, datas(card.reply_markup)[0])
    assert partial(env) == 0


# ---------------------------------------------------------------- 3. student card


def test_card_has_three_rows_and_sub_menus_keep_every_action(env):
    rows = student_actions_kb(SID, "O'qiyapti", "latn").inline_keyboard
    assert [[b.text for b in row] for row in rows] == [
        ["💳 To‘lovlar", rows[0][1].text],
        ["🔗 Bog‘lash", rows[1][1].text],
        [rows[2][0].text, rows[2][1].text],
    ]
    assert [b.callback_data for row in rows for b in row] == [
        f"stu_card:pay:{SID}", f"stu_act:edit:{SID}",
        f"stu_card:link:{SID}", f"stu_act:status:{SID}",
        f"stu_act:delete:{SID}", "stu_act:back",
    ]

    bot, state = ApiBot(), FakeState()
    tap(bot, ADMIN, f"stu_card:pay:{SID}", state)
    pay = bot.of("EditMessageReplyMarkup")[-1].reply_markup
    assert datas(pay) == [
        f"phist:{SID}:0:c", f"rcpt:start:{SID}",
        f"stu_act:legacy_add:{SID}", f"stu_act:legacy_list:{SID}", f"legacy:card:{SID}",
    ]
    assert buttons(pay)[-1][0] == "⬅️ Talaba kartasi"
    assert state.state.endswith("viewing_student") and state.data["student_id"] == SID

    tap(bot, ADMIN, f"stu_card:link:{SID}", state)
    link = bot.of("EditMessageReplyMarkup")[-1].reply_markup
    assert {f"stu_act:links:{SID}", f"fam:start:{SID}"} <= set(datas(link))
    # "📱 Qurilma ulash" only until the student has a bot account, as before.
    assert f"attach_stu_device:{SID}" not in datas(link)
    assert f"attach_stu_device:{SID}" in datas(student_links_menu_kb(SID, "latn", has_family_links=True))
    assert buttons(link)[-1] == ("⬅️ Talaba kartasi", f"legacy:card:{SID}")

    tap(bot, ADMIN, f"legacy:card:{SID}", state)
    assert len(datas(bot.of("EditMessageText")[-1].reply_markup)) == 6


def test_card_debt_line_names_the_month_not_the_cycle_number(env):
    student = env.get_student_by_id(SID)
    text = run(students._format_student_card_full(student, "latn", viewer_user_id=ADMIN))
    assert "Sikl" not in text
    assert f"({LESSONS[0]} – {LESSONS[1]})" in text


# ---------------------------------------------------------------- 4. close the remaining debt


def test_admin_closes_the_remaining_debt_and_can_cancel_it(env):
    bot = ApiBot()
    pay_part(bot, 150_000)
    collected = sum(r["amount"] for r in run(database.list_recent_payments()) if r["student_id"] == SID)
    before_queue = queued(env)

    card = say(bot, ADMIN, f"{NAME}ning qolgan qarzini ham yopib yubor")
    assert "275,000" in card.text and GROUP in card.text and NAME in card.text
    assert [t for t, _ in buttons(card.reply_markup)] == ["✅ Ha, to‘liq yopish", "❌ Bekor qilish"]
    assert debt(env) == 275_000

    done = confirm(bot, card)
    assert "To‘liq to‘langan" in done and "275,000" in done
    assert debt(env) == 0 and cell(env) == "To'langan" and partial(env) == 0
    assert queued(env) > before_queue
    assert history()[-1]["kind"] == "waive" and history()[-1]["amount"] == 275_000
    now = sum(r["amount"] for r in run(database.list_recent_payments()) if r["student_id"] == SID)
    assert now == collected  # a closed debt is not money received
    assert audit(database.AUDIT_DEBT_CLOSED) >= 1
    text = run(students._format_student_card_full(env.get_student_by_id(SID), "latn", viewer_user_id=ADMIN))
    assert "To‘liq to‘langan" in text

    card = say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    assert "275,000" in card.text and "yopilgan qarz" in card.text
    confirm(bot, card)
    assert debt(env) == 275_000 and partial(env) == 150_000 and cell(env).startswith("Qisman")
    assert history()[-1]["kind"] == "waive_revert"


def test_whole_month_cancel_button_does_not_count_a_closed_debt_as_money(env):
    bot = ApiBot()
    pay_part(bot, 150_000)
    confirm(bot, say(bot, ADMIN, f"{NAME}ning qolgan qarzini yopib yubor"))
    result = run(P.execute_payment_confirmation(bot, ADMIN, "Admin", GROUP, SID, TITLE, revert=True))
    assert result["ok"] and result["amount"] == 150_000
    money = [r["amount"] for r in run(database.list_recent_payments()) if r["student_id"] == SID]
    assert sum(money) == 0 and debt(env) == 425_000


@pytest.mark.parametrize("old_month", [False, True])
def test_family_notice_after_a_cancel_names_the_month_and_amount(env, old_month):
    bot = ApiBot()
    if old_month:
        run(database.add_legacy_debt(SID, "Oktabr", FEE, group_name=GROUP, student_name=NAME))
        date_legacy_rows(SID)
        run(debt_queue.settle_fifo(bot, ADMIN, "Admin", GROUP, SID, 150_000))
    else:
        pay_part(bot, 150_000)
    confirm(bot, say(bot, ADMIN, f"{NAME} to'lovini bekor qil"))
    prompt = next(
        m for m in reversed(bot.of("SendMessage", ADMIN))
        if m.reply_markup and datas(m.reply_markup)[0].startswith("rev_notify:")
    )
    tap(bot, ADMIN, datas(prompt.reply_markup)[0])
    notice = bot.of("SendMessage", KID)[-1].text
    assert "150,000" in notice and "Sikl" not in notice and NAME in notice
    assert "Hozirgi qolgan qarz" in notice and "To'lanmagan" not in notice
    assert bot.of("SendMessage", TEACHER)


def test_short_follow_up_closes_the_student_just_discussed(env):
    bot = ApiBot()
    pay_part(bot, 150_000)
    say(bot, ADMIN, f"{NAME} to'lovini bekor qil")
    card = say(bot, ADMIN, "qolganini yopib qo'y")
    assert NAME in card.text and "275,000" in card.text


@pytest.mark.parametrize("uid", [TEACHER, KID])
def test_closing_debt_is_blocked_for_non_admins(env, uid):
    bot = ApiBot()
    reply = say(bot, uid, f"{NAME}ning qolgan qarzini yopib yubor")
    assert "Ruxsat yo‘q" in reply.text and reply.reply_markup is None

    role = "teacher" if uid == TEACHER else "student"
    ctx = ai.ToolContext(uid, role, "latn", role)
    assert run(ai.tool_prepare_debt_close(ctx, student=NAME))["error"] == "admin_only"
    assert not ctx.drafts
    forged = {"action": "debt_close", "payload": {"student_id": SID, "group": GROUP, "amount": FEE}}
    assert "⛔️" in run(ai.execute_draft(bot, uid, role, forged, "latn"))
    assert run(payment_ops.close_debt(uid, role, SID))["reason"] == "no_permission"
    assert debt(env) == 425_000 and history() == []


def test_ai_tools_are_limited_to_the_right_roles():
    assert ai.TOOLS["prepare_debt_close"][0] == {"admin"}
    assert "prepare_debt_close" not in ai.TEACHER_TOOLS


@pytest.mark.parametrize("text, expected", [
    ("Baxtiyorov Muxammad Yusuf to'lovini bekor qil", ("revert", NAME)),
    ("Baxtiyorov Muxammad Yusufning oxirgi to‘lovini qaytar", ("revert", NAME)),
    ("Baxtiyorov Muxammad Yusufning qolgan qarzini ham yopib yubor", ("close", NAME)),
    ("Baxtiyorov Muxammad Yusuf qarzini to'liq yop", ("close", NAME)),
    ("qolganini yopib qo'y", ("close", "")),
    ("Алининг тўловини бекор қил", ("revert", "Али")),
    ("Ali qarzini yopma", None),
    ("Ali to'lov qildi", None),
    ("bekor qil", None),
])
def test_money_command_phrases(text, expected):
    assert ai.parse_money_command(text) == expected
