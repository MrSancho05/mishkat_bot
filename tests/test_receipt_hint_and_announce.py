"""«📎 Chek yuborish» under reminders and the payments screen, and the Admin announcement."""

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, User

from app import config, database, debt_view
from app.handlers import payments as P
from app.handlers import receipt_announce as A
from app.services import receipt_hint
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import ADMIN, GROUP, TEACHER, penv  # noqa: F401
from tests.test_payment_receipts_cheklar import STRANGER, _db, renv  # noqa: F401
from tests.test_receipt_auto_forward_and_family import PARENT, STUDENT, fam, posts  # noqa: F401
from tests.test_receipt_direct_and_cheklar_errors import NOW, ApiBot, datas, last_kb, media, push, run, tap

HINT_LATN = receipt_hint.text("hint", "latn")
PROMPT = "skrepka belgisini bosib"


def texts(bot, uid):
    return [m.text for m in bot.of("SendMessage", uid)]


def test_note_goes_above_the_signature_once_and_respects_the_limit():
    out = receipt_hint.with_hint("Qarz bor.\n\nMishkat NTM Ma'muriyati", "latn")
    assert out == f"Qarz bor.\n\n{HINT_LATN}\n\nMishkat NTM Ma'muriyati"
    assert receipt_hint.with_hint(out, "latn") == out
    assert receipt_hint.with_hint("Qarz bor.", "latn") == f"Qarz bor.\n\n{HINT_LATN}"
    assert receipt_hint.with_hint("x" * 4090, "latn") == "x" * 4090


def test_debt_reminder_has_note_and_button_and_keeps_them_after_toggle(fam):  # noqa: F811
    bot = ApiBot()
    assert run(debt_view.send_expandable_notice(bot, STUDENT, "Qisqa", "Batafsil matn", "latn"))
    (sent,) = bot.of("SendMessage")
    assert HINT_LATN in sent.text and datas(sent.reply_markup)[-1] == "rcpt:hint"
    assert sent.reply_markup.inline_keyboard[-1][0].text == "📎 Chek yuborish"

    from app.handlers import groups_info as G

    msg = Message(message_id=7, date=NOW, chat=Chat(id=STUDENT, type="private"), text="x",
                  reply_markup=sent.reply_markup).as_(bot)
    cb = CallbackQuery(id="1", from_user=User(id=STUDENT, is_bot=False, first_name="A"), chat_instance="1",
                       data=sent.reply_markup.inline_keyboard[0][0].callback_data, message=msg).as_(bot)
    run(G.cb_notif_toggle(cb))
    edit = bot.of("EditMessageText")[-1]
    assert HINT_LATN in edit.text and "Batafsil matn" in edit.text and datas(edit.reply_markup)[-1] == "rcpt:hint"


def test_scheduled_reminders_carry_note_and_button(fam):  # noqa: F811
    from app import scheduler

    bot = ApiBot()
    run(scheduler._send_fee_reminder(bot, PARENT, "To‘lov eslatmasi", "latn"))
    (sent,) = bot.of("SendMessage")
    assert HINT_LATN in sent.text and datas(sent.reply_markup) == ["rcpt:hint"]


def test_button_explains_and_the_file_is_routed_as_usual(fam):  # noqa: F811
    fam.install(1)
    bot, state = ApiBot(), FakeState()
    state.state = "ReceiptStates:waiting_file"
    state.data["rcpt_auto_sids"] = ["SOMEONE-ELSE"]
    tap(bot, state, STUDENT, "rcpt:hint")
    assert PROMPT in texts(bot, STUDENT)[-1] and state.state is None and not state.data
    push(bot, state, media(bot, STUDENT))
    assert len(posts(bot)) == 1 and "Bola 1" in posts(bot)[0].caption


def test_button_of_a_two_child_parent_still_asks_who(fam):  # noqa: F811
    fam.install(2)
    bot, state = ApiBot(), FakeState()
    tap(bot, state, PARENT, "rcpt:hint")
    push(bot, state, media(bot, PARENT))
    assert not posts(bot) and "rcpt:fam:all" in datas(last_kb(bot))


def test_unlinked_account_is_not_invited_to_send(fam):  # noqa: F811
    fam.install(1)
    bot = ApiBot()
    tap(bot, FakeState(), STRANGER, "rcpt:hint")
    assert PROMPT not in texts(bot, STRANGER)[-1] and "ulanmagan" in texts(bot, STRANGER)[-1]


def test_payments_screen_tells_how_to_send(fam):  # noqa: F811
    sheets = fam.install(1)
    bot = ApiBot()
    run(P._send_receipt_entry(media(bot, STUDENT, text="x"), [sheets.students["FM-1"]], "latn"))
    sent = bot.of("SendMessage")[-1]
    assert sent.text == receipt_hint.text("screen", "latn") and datas(sent.reply_markup)[0] == "rcpt:hint"


# ---------------------------------------------------------------- announcement


@pytest.fixture
def admins(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])


def menu(bot, uid):
    run(A.menu_receipt_announce(media(bot, uid, text="📢 Chek haqida e'lon"), FakeState()))


def press(bot, uid, data):
    msg = Message(message_id=9, date=NOW, chat=Chat(id=uid, type="private"), text="x").as_(bot)
    cb = CallbackQuery(id="1", from_user=User(id=uid, is_bot=False, first_name="A"), chat_instance="1",
                       data=data, message=msg).as_(bot)
    run(A.cb_receipt_announce(cb))


@pytest.mark.parametrize("uid", [TEACHER, STUDENT, STRANGER])
def test_only_the_admin_can_announce(fam, admins, uid):  # noqa: F811
    fam.install(2)
    bot = ApiBot()
    menu(bot, uid)
    press(bot, uid, "rcpt_ann:yes")
    assert not bot.of("SendMessage", PARENT) and "huquqi yo‘q" in texts(bot, uid)[0]


def test_preview_confirm_dedupe_and_blocked_chats(fam, admins):  # noqa: F811
    sheets = fam.install(3)
    sheets.students["FM-1"]["Onasi_Chat_ID"] = str(STRANGER)
    sheets.students["FM-2"]["Talaba_Chat_ID"] = str(STUDENT)
    expected = run(A.recipients())
    assert expected.count(PARENT) == 1 and STUDENT in expected and STRANGER in expected

    bot = ApiBot(fail=lambda m: TelegramForbiddenError(method=m, message="blocked")
                 if isinstance(m, SendMessage) and m.chat_id == STRANGER else None)
    menu(bot, ADMIN)
    preview = bot.of("SendMessage", ADMIN)[-1]
    assert f"<b>{len(expected)} ta</b>" in preview.text and "Hurmat bilan, Mishkat o‘quv muassasasi" in preview.text
    assert datas(preview.reply_markup) == ["rcpt_ann:yes", "rcpt_ann:no"]
    assert not bot.of("SendMessage", PARENT)  # nothing before the confirmation

    press(bot, ADMIN, "rcpt_ann:no")
    assert not bot.of("SendMessage", PARENT)

    press(bot, ADMIN, "rcpt_ann:yes")
    (got,) = bot.of("SendMessage", PARENT)
    assert got.text == A.announcement("latn") and datas(got.reply_markup) == ["rcpt:hint"]
    report, details = texts(bot, ADMIN)[-2:]
    assert f"Yetkazildi: <b>{len(expected) - 1} ta</b>" in report
    assert "Yetkazilmadi: <b>1 ta</b>" in details and "Botni bloklagan" in details and str(STRANGER) in details
    menu(bot, ADMIN)
    assert "avval yuborilgan" in texts(bot, ADMIN)[-1]


def test_nothing_is_announced_on_startup():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    users = [p.name for p in [*root.glob("*.py"), *(root / "app").rglob("*.py")]
             if "handlers.receipt_announce" in p.read_text(encoding="utf-8")]
    assert users == ["main.py"]
    assert [line.strip() for line in (root / "main.py").read_text().splitlines() if "receipt_announce_router" in line] == [
        "from app.handlers.receipt_announce import router as receipt_announce_router",
        "dp.include_router(receipt_announce_router)",
    ]
