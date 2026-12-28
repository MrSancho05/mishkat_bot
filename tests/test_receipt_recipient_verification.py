"""A receipt goes on only when it is a successful so'm bank transfer to the
card of .env. All cards and names here are invented."""

from datetime import timedelta

import pytest

from app import config, database
from app.services import receipt_gate as G
from app.services import receipt_ocr as O
from app.services import receipt_verify as V
from app.utils import today_tashkent
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import ADMIN, penv  # noqa: F401
from tests.test_payment_receipts_cheklar import LOG_CHAT, renv  # noqa: F401
from tests.test_receipt_auto_forward_and_family import FEE, PARENT, SENT, fam, posts  # noqa: F401
from tests.test_receipt_direct_and_cheklar_errors import ApiBot, media, push, run, tap

CARD = "8600 0000 0000 4321"
OWNER = "Shablonov Murod"
NOT_A_RECEIPT = "⚠️ Bu to'lov cheki emas (oddiy rasm yoki do'kon cheki)."
UNPAID = "⚠️ Bu to'lov muvaffaqiyatli yakunlanmagan."
CURRENCY = "⚠️ Chekdagi valyuta so'm (UZS) emas."
WRONG_CARD = "⚠️ Bu chek boshqa kartaga o'tkazilgan."
WRONG_NAME = "⚠️ Bu chek boshqa qabul qiluvchiga o'tkazilgan."
NO_RECIPIENT = "⚠️ Chekda qabul qiluvchining kartasi yoki ismi ko'rinmadi."
TOO_OLD = "⚠️ Bu chek 45 kundan eski"
RETAKE = "📸 Chek rasmi xira yoki kesilgan"


@pytest.fixture(autouse=True)
def _card(monkeypatch):
    G.reset()
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    monkeypatch.setenv("PAYMENT_CARD_NUMBER", CARD)
    monkeypatch.setenv("PAYMENT_CARD_OWNER", OWNER)
    monkeypatch.setattr(config, "MAX_RECEIPT_AGE_DAYS", 45)
    run(_no_earlier_receipts())  # or the same payment counts as a duplicate


async def _no_earlier_receipts():
    await database.init_db()  # the file also runs on its own
    async with database.db_connect(database.DB_PATH) as db:
        await database._ensure_receipt_tables(db)
        await db.execute("DELETE FROM payment_receipts;")
        await db.commit()


def read(**extra):
    base = {
        "document_type": O.RECEIPT, "confidence": 0.97, "detected_amount": FEE,
        "detected_date": today_tashkent().strftime("%d.%m.%Y"), "payment_code": None, "is_old_date": False,
        "payment_status": "success", "currency": "UZS",
        "recipient_card_last4": "4321", "recipient_name": "SHABLONOV MUROD",
    }
    return {**base, **extra}


def said(bot, uid):
    return next(m.text for m in reversed(bot.calls)
                if type(m).__name__ in {"EditMessageText", "SendMessage"} and m.chat_id == uid)


def send(fam, detected, pdf="F1", uid=PARENT, children=1):  # noqa: F811
    fam.install(children)
    fam.read = detected
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, uid, pdf=pdf))
    return bot, state


def assert_blocked(bot, uid, message):
    assert said(bot, uid).startswith(message), said(bot, uid)
    assert not posts(bot) and not [m for m in bot.calls if getattr(m, "chat_id", None) == LOG_CHAT]
    everything = " ".join(str(getattr(m, "text", "") or "") for m in bot.calls)
    assert "Qaysi talaba" not in everything and "Kim uchun" not in everything
    assert CARD not in everything and CARD.replace(" ", "") not in everything and "4321" not in everything
    assert not [m for m in bot.calls if getattr(m, "reply_markup", None)]


STORE = read(document_type=O.STORE, currency="USD", detected_amount=None, recipient_card_last4=None,
             recipient_name=None, reason="furnimax_invoice")


@pytest.mark.parametrize("uid,children", [(PARENT, 1), (PARENT, 3), (ADMIN, 1)])
def test_a_hardware_store_receipt_is_blocked_at_once(fam, uid, children):  # noqa: F811
    bot, state = send(fam, STORE, uid=uid, children=children)
    assert_blocked(bot, uid, NOT_A_RECEIPT)
    assert state.state is None


@pytest.mark.parametrize("extra,message", [
    ({"payment_status": "failed"}, UNPAID),
    ({"payment_status": "pending"}, UNPAID),
    ({"currency": "USD", "detected_amount": None}, CURRENCY),
    ({"currency": "RUB"}, CURRENCY),
    ({"recipient_card_last4": "9999"}, WRONG_CARD),
    ({"recipient_card_last4": "9999", "recipient_name": None}, WRONG_CARD),
    ({"recipient_name": "KARIMOV ANVAR"}, WRONG_NAME),  # the right card does not excuse it
    ({"recipient_card_last4": None, "recipient_name": "SHABLONOV ANVAR"}, WRONG_NAME),
    ({"recipient_card_last4": None, "recipient_name": None}, NO_RECIPIENT),
    ({"recipient_card_last4": None, "recipient_name": "M."}, NO_RECIPIENT),
])
def test_bad_transfers_are_blocked(fam, extra, message):  # noqa: F811
    bot, _state = send(fam, read(**extra))
    assert_blocked(bot, PARENT, message)
    assert G.pause_minutes(PARENT) == 0


@pytest.mark.parametrize("extra", [
    {"recipient_name": None},  # the card alone
    {"recipient_card_last4": None},  # the name alone
    {"recipient_card_last4": None, "recipient_name": "Шаблонов Мурод"},
    {"recipient_card_last4": None, "recipient_name": "Sh. M."},
    {"recipient_card_last4": None, "recipient_name": "S. M."},
    {"recipient_card_last4": None, "recipient_name": "MUROD SH."},
    {"recipient_card_last4": None, "recipient_name": "M*** SHABLONOV"},
    {"currency": None, "payment_status": "unknown"},
])
def test_a_matching_transfer_goes_on_as_before(fam, extra):  # noqa: F811
    bot, _state = send(fam, read(**extra))
    assert said(bot, PARENT).startswith(SENT) and len(posts(bot)) == 1
    assert "kodi" not in posts(bot)[0].caption


def test_a_matching_transfer_still_asks_for_whom(fam):  # noqa: F811
    bot, _state = send(fam, read(), children=3)
    assert "Kim uchun" in said(bot, PARENT)


@pytest.mark.parametrize("days,passes", [(0, True), (45, True), (46, False), (400, False)])
def test_old_receipts_are_blocked(fam, days, passes):  # noqa: F811
    when = (today_tashkent() - timedelta(days=days)).strftime("%d.%m.%Y")
    bot, _state = send(fam, read(detected_date=when))
    if passes:
        assert len(posts(bot)) == 1
    else:
        assert_blocked(bot, PARENT, TOO_OLD)
        assert when in said(bot, PARENT) and "administratorga" in said(bot, PARENT)


@pytest.mark.parametrize("uid", [PARENT, ADMIN])
def test_the_picker_buttons_check_the_file_too(fam, uid):  # noqa: F811
    fam.install(3)
    fam.read = STORE
    bot, state = ApiBot(), FakeState()
    data = "rcpt:fam:all" if uid == PARENT else "rcpt:stu:FM-2"
    tap(bot, state, uid, data, source=media(bot, uid, pdf="Z"))
    assert said(bot, uid).startswith(NOT_A_RECEIPT) and not posts(bot)


def test_chosen_people_stay_after_a_wrong_recipient(fam):  # noqa: F811
    fam.install(2)
    bot, state = ApiBot(), FakeState()
    tap(bot, state, PARENT, "rcpt:start:FM-2")
    fam.read = read(recipient_card_last4="9999")
    push(bot, state, media(bot, PARENT, pdf="X"))
    assert said(bot, PARENT).startswith(WRONG_CARD) and state.state == "ReceiptStates:waiting_file"
    fam.read = read()
    push(bot, state, media(bot, PARENT, pdf="OK"))
    assert said(bot, PARENT).startswith(SENT) and len(posts(bot)) == 1


@pytest.mark.parametrize("seen,typed", [
    ({"recipient_card_last4": None, "recipient_name": None}, False),  # nothing proven
    ({"recipient_card_last4": "9999", "recipient_name": None}, False),
    ({"recipient_name": None}, True),  # the card is readable: the sum may be typed
])
def test_a_blurry_retake_needs_a_verified_recipient(fam, seen, typed):  # noqa: F811
    fam.install(1)
    fam.read = read(document_type=O.BLURRY, detected_amount=None, **seen)
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, PARENT, pdf="B1"))
    assert said(bot, PARENT).startswith(RETAKE)
    push(bot, state, media(bot, PARENT, pdf="B2"))
    if typed:
        assert state.state == "ReceiptStates:waiting_amount"
    else:
        assert said(bot, PARENT).startswith(RETAKE) and state.state is None and not posts(bot)


def test_an_ai_outage_is_not_called_a_fake_receipt(fam):  # noqa: F811
    bot, _state = send(fam, {"document_type": O.ERROR, "confidence": 0.0, "reason": "ai_unavailable"})
    assert said(bot, PARENT).startswith("⏳ Chekni avtomatik tekshirishda")


def test_nothing_configured_checks_no_recipient(monkeypatch):
    monkeypatch.setenv("PAYMENT_CARD_NUMBER", "")
    monkeypatch.setenv("PAYMENT_CARD_OWNER", "")
    assert V.problem(read(recipient_card_last4=None, recipient_name=None)) is None
    assert V.problem(read(recipient_card_last4="9999", recipient_name="KARIMOV ANVAR")) is None
    assert V.problem(read(payment_status="failed")) == "unpaid"
    monkeypatch.setenv("CARD_NUMBER", CARD)  # the other .env spelling, card only
    assert V.problem(read(recipient_name="KARIMOV ANVAR")) is None
    assert V.problem(read(recipient_card_last4=None)) == "no_recipient"


def test_the_card_owner_name_setting(monkeypatch):
    monkeypatch.setattr(config, "CARD_OWNER_NAME", "Namunaev Sardor")
    by_name = read(recipient_card_last4=None, recipient_name="NAMUNAEV SARDOR")
    assert V.problem(by_name) is None  # another accepted spelling
    # A nickname of the approver never refuses a transfer to the configured card ...
    monkeypatch.setenv("PAYMENT_CARD_OWNER", "")
    assert V.problem(read()) is None
    assert V.problem(read(recipient_card_last4=None)) == "no_recipient"
    # ... and is the required name only when nothing else is configured.
    monkeypatch.setenv("PAYMENT_CARD_NUMBER", "")
    assert V.problem(by_name) is None
    assert V.problem(read()) == "wrong_name"
    monkeypatch.setattr(config, "CARD_OWNER_NAME", "Karta Egasi")
    assert V.problem(read()) is None


@pytest.mark.parametrize("shown,owner,state", [
    ("SHABLONOV MUROD", "Shablonov Murod", V.MATCH),
    ("Murod Shablonov", "Shablonov Murod", V.MATCH),
    ("ШАБЛОНОВ МУРОД АКМАЛОВИЧ", "Shablonov Murod", V.MATCH),
    ("SHABLONOV MUROD AKMAL O‘G‘LI", "Shablonov Murod", V.MATCH),
    ("Shablonov M.", "Shablonov Murod", V.MATCH),
    ("SH****V M***D", "Shablonov Murod", V.MATCH),
    ("MUKHAMMAD KHAMIDOV", "Muhammad Hamidov", V.MATCH),
    ("Мухаммад Хамидов", "Muhammad Hamidov", V.MATCH),
    ("UKTAM NABIYEV", "O‘ktam Nabiev", V.MATCH),
    ("NAMUNAE SARDOR", "Namunaev Sardor", V.MATCH),  # cut by the bank
    ("ALIEV SARDOR", "Valiev Sardor", V.MISMATCH),
    ("SHABLONOV SARVAR", "Shablonov Sardor", V.MISMATCH),
    ("KARIMOV MUROD", "Shablonov Murod", V.MISMATCH),
    ("K. A.", "Shablonov Murod", V.MISMATCH),
    ("M.", "Shablonov Murod", V.UNKNOWN),
    ("", "Shablonov Murod", V.UNKNOWN),
])
def test_names(shown, owner, state):
    assert V.compare_names(shown, owner) == state


def test_the_model_answer_gives_the_new_fields():
    found = O.parse_model_text(
        '{"document_type":"bank_transfer","confidence":0.9,"payment_status":"SUCCESS","currency":"so\'m",'
        '"amount_uzs":425000,"recipient_card_last4":"8600 **** **** 4321","recipient_name":" Shablonov  M. "}'
    )
    assert (found["payment_status"], found["currency"]) == ("success", "UZS")
    assert (found["recipient_card_last4"], found["recipient_name"]) == ("4321", "Shablonov M.")
    hidden = O.parse_model_text('{"document_type":"bank_transfer","recipient_card_last4":"8600 12** **** ****"}')
    assert hidden["recipient_card_last4"] is None and hidden["payment_status"] == "unknown"
    assert O.parse_model_text('{"document_type":"bank_transfer","currency":"$"}')["currency"] == "USD"
    store = O.parse_model_text('{"document_type":"store_receipt","confidence":0.99,"currency":"USD"}')
    assert O.verdict(store) == O.NOT_RECEIPT
    assert O.verdict(O.parse_model_text('{"document_type":"receipt","confidence":1}')) == O.ERROR


def test_no_card_or_owner_is_written_into_the_prompt():
    assert CARD not in O.PROMPT and OWNER not in O.PROMPT
    assert "Jo'natuvchi" in O.PROMPT and "Qabul qiluvchi" in O.PROMPT
