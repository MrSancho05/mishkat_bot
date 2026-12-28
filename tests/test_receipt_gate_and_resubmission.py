"""Only payment receipts get past the gate, the Cheklar group gets no extra
messages, rejected receipts leave it and may be sent again."""

import asyncio
import re
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import CallbackQuery, Chat, Message, User

from app import config, database, middlewares
from app.services import payment_receipts as R
from app.services import receipt_gate as G
from app.services import receipt_ocr as O
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import ADMIN, penv  # noqa: F401
from tests.test_payment_receipts_cheklar import CARD_OWNER, LOG_CHAT, LOG_THREAD, _db, renv  # noqa: F401
from tests.test_receipt_auto_forward_and_family import (  # noqa: F401
    FEE, PARENT, SENT, STUDENT, fam, last_text, posts, receipt_id, send_to_picker,
)
from tests.test_receipt_direct_and_cheklar_errors import NOW, ApiBot, datas, last_kb, media, push, run, tap

JUNK = {"document_type": "not_receipt", "confidence": 0.98, "reason": "outdoor_people", "detected_amount": None}
BLURRY = {"document_type": "blurry_receipt", "confidence": 0.9, "reason": "glare", "detected_amount": None}
DOWN = {"document_type": "error", "confidence": 0.0, "reason": "ai_unavailable", "detected_amount": None}
CLEAR = {"document_type": "bank_transfer", "confidence": 0.95, "detected_amount": FEE, "detected_date": "22.12.2026",
         "payment_code": None, "is_old_date": False}

NOT_RECEIPT = "⚠️ Bu to'lov cheki emas"
RETAKE = "📸 Chek rasmi xira yoki kesilgan"
TEMPORARY = "⏳ Chekni avtomatik tekshirishda vaqtinchalik xatolik"
NOTE = "♻️ Qayta yuborilgan (avval rad etilgan)"


@pytest.fixture(autouse=True)
def _admins(monkeypatch):
    G.reset()
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])


def rows():
    async def read():
        async with database.db_connect(database.DB_PATH) as db:
            async with db.execute("SELECT id, status FROM payment_receipts ORDER BY id;") as cur:
                return [tuple(r) for r in await cur.fetchall()]
    return run(read())


def send(bot, state, pdf, uid=PARENT, mid=10):
    """What the sender is told about this file."""
    push(bot, state, media(bot, uid, pdf=pdf, mid=mid))
    return next(m.text for m in reversed(bot.calls)
                if type(m).__name__ in {"EditMessageText", "SendMessage"} and m.chat_id == uid)


def to_group(bot):
    """Every NEW message sent to the admin group."""
    return [m for m in bot.calls if type(m).__name__.startswith("Send") and m.chat_id == LOG_CHAT]


def in_topic(bot, state, uid, data, message_id):
    """A press on the message in the Cheklar topic itself."""
    msg = Message(message_id=message_id, date=NOW, chat=Chat(id=LOG_CHAT, type="supergroup"),
                  message_thread_id=LOG_THREAD).as_(bot)
    push(bot, state, CallbackQuery(id=f"q{len(bot.calls)}", from_user=User(id=uid, is_bot=False, first_name="Egasi"),
                                   chat_instance="1", data=data, message=msg).as_(bot))


def toasts(bot):
    return [m.text for m in bot.of("AnswerCallbackQuery") if m.text]


def stored(bot, index=0):
    return run(database.get_payment_receipt(receipt_id(posts(bot)[index])))


# ---------------------------------------------------------------- 1. the gate


@pytest.mark.parametrize("pdf", [None, "BROCHURE"])
@pytest.mark.parametrize("read", [
    JUNK,
    {**JUNK, "detected_amount": 500_000},  # a price list with a sum on it
    {"document_type": "bank_transfer", "confidence": 0.4, "detected_amount": None},  # unsure and no sum
    {"document_type": "blurry_receipt", "confidence": 0.3, "detected_amount": None},
])
def test_a_file_that_is_not_a_receipt_stops_at_once(fam, pdf, read):  # noqa: F811
    fam.install(1)
    fam.read = read
    bot, state = ApiBot(), FakeState()
    assert send(bot, state, pdf).startswith(NOT_RECEIPT)
    assert state.state is None and not to_group(bot) and rows() == []
    assert not [m for m in bot.calls if getattr(m, "reply_markup", None)]  # no "send anyway"


def test_the_picker_is_not_offered_for_a_random_photo(fam):  # noqa: F811
    fam.install(3)
    fam.read = JUNK
    bot, state = ApiBot(), FakeState()
    assert send(bot, state, "X").startswith(NOT_RECEIPT) and not rows()
    tap(bot, state, ADMIN, "rcpt:stu:FM-2", source=media(bot, ADMIN, pdf="Y"))
    assert last_text(bot).startswith(NOT_RECEIPT) and not rows() and not to_group(bot)
    tap(bot, state, PARENT, "rcpt:fam:all", source=media(bot, PARENT, pdf="Z"))
    assert last_text(bot).startswith(NOT_RECEIPT) and not rows() and not to_group(bot)


def test_chosen_people_are_kept_after_a_wrong_file(fam):  # noqa: F811
    fam.install(2)
    bot, state = ApiBot(), FakeState()
    tap(bot, state, PARENT, "rcpt:start:FM-2")
    fam.read = JUNK
    assert send(bot, state, "X").startswith(NOT_RECEIPT) and state.state == "ReceiptStates:waiting_file"
    fam.read = dict(CLEAR)
    assert send(bot, state, "OK").startswith(SENT)
    assert stored(bot)["student_id"] == "FM-2" and state.state is None


def test_a_second_unreadable_photo_may_be_typed_and_is_marked(fam):  # noqa: F811
    fam.install(1)
    fam.read = {**BLURRY, "payment_code": "MISREAD1"}
    bot, state = ApiBot(), FakeState()
    assert send(bot, state, "B1").startswith(RETAKE) and state.state is None
    assert send(bot, state, "B1").startswith(RETAKE)  # the same file is not a retake
    assert rows() == [] and not to_group(bot)
    send(bot, state, "B2")
    assert state.state == "ReceiptStates:waiting_amount" and datas(last_kb(bot)) == ["rcpt:cancel"]
    assert rows() == [] and not to_group(bot)
    tap(bot, state, PARENT, "rcpt:skipamt", prompt_mid=state.data["rcpt_view"])  # an old button
    assert rows() == [] and state.state == "ReceiptStates:waiting_amount"
    push(bot, state, media(bot, PARENT, text="500000"))
    (post,) = posts(bot)
    assert "⚠️ Chek xira — qo'lda tekshiring" in post.caption and "Kiritilgan summa: <b>500,000" in post.caption
    row = stored(bot)
    assert row["needs_check"] == 1 and row["payment_code"] == "" and row["detected_amount"] is None


def test_an_outage_is_not_a_receipt_and_admins_are_told_once(fam):  # noqa: F811
    fam.install(1)
    fam.read = DOWN
    bot, state = ApiBot(), FakeState()
    for n in range(5):
        assert send(bot, state, f"D{n}").startswith(TEMPORARY)
    assert state.state is None and rows() == [] and not to_group(bot)
    (alert,) = bot.of("SendMessage", ADMIN)
    assert "ai_unavailable" in alert.text
    assert G.pause_minutes(PARENT) == 0  # an outage is not the sender's fault
    fam.read = dict(CLEAR)
    assert send(bot, state, "D0").startswith(SENT)  # the failed answer was not remembered


@pytest.mark.parametrize("typed", ["8000000", "8 mln", "5 000 001", "0", "-425000"])
def test_an_impossible_typed_sum_is_not_forwarded(fam, typed):  # noqa: F811
    fam.install(1)
    fam.read = {}
    bot, state = ApiBot(), FakeState()
    send(bot, state, "NOSUM")
    assert state.state == "ReceiptStates:waiting_amount"
    push(bot, state, media(bot, PARENT, text=typed))
    assert state.state == "ReceiptStates:waiting_amount" and rows() == [] and not to_group(bot)
    push(bot, state, media(bot, PARENT, text="500 000"))
    assert len(posts(bot)) == 1 and state.state is None


def test_the_limit_follows_the_monthly_fee():
    assert G.manual_limit(425_000) == 5_000_000 and G.manual_limit(2_000_000) == 6_000_000


def test_card_owner_cannot_correct_to_an_impossible_sum(fam):  # noqa: F811
    fam.install(1)
    bot, state = ApiBot(), FakeState()
    send(bot, state, "A")
    rid = stored(bot)["id"]
    assert run(R.change_amount(bot, rid, 8_000_000, CARD_OWNER))["reason"] == "too_big"
    assert run(R.change_amount(bot, rid, 600_000, CARD_OWNER))["ok"]


def test_three_wrong_files_in_a_row_start_a_short_pause(fam, monkeypatch):  # noqa: F811
    fam.install(1)
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(G, "_now", lambda: clock.now)
    bot, state = ApiBot(), FakeState()
    fam.read = JUNK
    send(bot, state, "J1")
    send(bot, state, "J2")
    fam.read = dict(CLEAR)
    send(bot, state, "GOOD")  # a real receipt: no longer "in a row"
    fam.read = JUNK
    assert "daqiqadan keyin" not in send(bot, state, "J3")
    assert "daqiqadan keyin" not in send(bot, state, "J4")
    assert "5 daqiqadan keyin" in send(bot, state, "J5")
    assert len([m for m in bot.of("SendMessage", ADMIN) if str(PARENT) in m.text]) == 1
    reads = fam.reads
    fam.read = dict(CLEAR)
    assert send(bot, state, "J6").startswith("🕊") and fam.reads == reads
    assert len(bot.of("SendMessage", ADMIN)) == 1 and len(posts(bot)) == 1
    clock.now += G.COOLDOWN_SECONDS + 1
    fam.read["detected_date"] = "23.12.2026"
    assert send(bot, state, "J6").startswith(SENT)


def test_wrong_files_far_apart_do_not_pause(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(G, "_now", lambda: clock.now)
    for _ in range(6):
        assert not G.note_not_receipt(1)
        clock.now += 6 * 60


# ---------------------------------------------------------------- what the AI answers


@pytest.mark.parametrize("reply,verdict,amount", [
    ('{"document_type":"bank_transfer","confidence":0.97,"reason":"click","amount_uzs":425000,"receipt_date":"20.12.2026",'
     '"transaction_id":"AB123456"}', O.RECEIPT, 425_000),
    ('{"document_type":"bank_transfer","confidence":0.9,"reason":"payme","amount_uzs":null}', O.RECEIPT, None),
    ('{"document_type":"blurry_receipt","confidence":0.8,"reason":"glare","amount_uzs":null}', O.BLURRY, None),
    ('{"document_type":"not_receipt","confidence":0.99,"reason":"mosque_people","amount_uzs":null}', O.NOT_RECEIPT, None),
    ('{"document_type":"bank_transfer","confidence":0.5,"amount_uzs":null}', O.NOT_RECEIPT, None),
    ('{"document_type":"bank_transfer","confidence":"x","amount_uzs":null}', O.NOT_RECEIPT, None),
    ('{"amount_uzs":425000}', O.ERROR, 425_000),  # no type: never assumed to be a receipt
    ('{"document_type":"photo","confidence":1}', O.ERROR, None),
    ("I cannot help with that", O.ERROR, None), ("", O.ERROR, None),
])
def test_model_reply_is_read_strictly(reply, verdict, amount):
    found = O.parse_model_text(reply)
    assert O.verdict(found) == verdict and found["detected_amount"] == amount
    assert O.verdict({}) == O.ERROR


def ask_model(monkeypatch, answers):
    """extract_receipt against a scripted Gemini; returns (result, [(model, strict?)])."""
    from google.genai import errors

    calls, script = [], list(answers)

    async def generate_content(model, contents, config):
        calls.append((model, config.response_schema is not None))
        answer = script.pop(0)
        if isinstance(answer, int):
            raise (errors.ClientError if answer < 500 else errors.ServerError)(answer, {"error": {"message": "x"}})
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(text=answer)

    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    monkeypatch.setattr("app.ai_assistant._get_client", lambda: client)
    monkeypatch.setattr(config, "AI_ENABLED", True)
    monkeypatch.setattr(config, "GEMINI_PRIMARY_MODEL", "main")
    monkeypatch.setattr(config, "GEMINI_FALLBACK_MODEL", "spare")

    class Bot:
        async def download(self, _file_id, destination):
            destination.write(b"\xff\xd8photo")

    return run(O.extract_receipt(Bot(), "F", "photo")), calls


GOOD = '{"document_type":"bank_transfer","confidence":0.9,"reason":"click","amount_uzs":425000}'


def test_model_failures_are_errors_not_verdicts(monkeypatch):
    for failure in (429, 503, asyncio.TimeoutError(), ConnectionError("net")):
        found, calls = ask_model(monkeypatch, [failure, failure])
        assert O.verdict(found) == O.ERROR and [m for m, _s in calls] == ["main", "spare"]
    found, calls = ask_model(monkeypatch, [429, GOOD])
    assert O.verdict(found) == O.RECEIPT and len(calls) == 2
    found, calls = ask_model(monkeypatch, ["", GOOD])  # an empty answer: the other model is asked
    assert O.verdict(found) == O.RECEIPT and [m for m, _s in calls] == ["main", "spare"]
    found, calls = ask_model(monkeypatch, [400, GOOD])  # the schema is refused: asked without it
    assert O.verdict(found) == O.RECEIPT and calls == [("main", True), ("main", False)]


def test_without_ai_nothing_is_accepted(monkeypatch):
    monkeypatch.setattr(config, "AI_ENABLED", False)
    assert O.verdict(run(O.extract_receipt(object(), "F", "photo"))) == O.ERROR


# ---------------------------------------------------------------- 2. an ordinary receipt


def test_a_clear_receipt_goes_straight_to_the_topic(fam):  # noqa: F811
    fam.install(1)
    fam.read = {**CLEAR, "payment_code": "AB123456"}
    bot, state = ApiBot(), FakeState()
    assert send(bot, state, "A", uid=STUDENT).startswith(SENT)
    (post,) = to_group(bot)
    assert post.message_thread_id == LOG_THREAD and state.state is None
    assert "OKTABR 2026" in post.caption and "AB123456" not in post.caption
    assert "kodi" not in post.caption and "♻️" not in post.caption and "xira" not in post.caption


# ---------------------------------------------------------------- 3. pay_ok


def test_confirming_only_edits_the_receipt(fam):  # noqa: F811
    fam.install(1)
    bot, state = ApiBot(), FakeState()
    send(bot, state, "A")
    row = stored(bot)
    bot.calls.clear()
    in_topic(bot, state, CARD_OWNER, f"pay_ok:{row['id']}", row["log_message_id"])
    assert to_group(bot) == [] and not bot.of("DeleteMessage")
    (edit,) = bot.of("EditMessageCaption")
    assert (edit.chat_id, edit.message_id, edit.reply_markup) == (LOG_CHAT, row["log_message_id"], None)
    assert "✅ Pul tushdi — tasdiqladi" in edit.caption
    assert toasts(bot) == ["✅ Pul tushdi — tasdiqlandi!"]
    told = [m.text for m in bot.of("SendMessage", PARENT) if "Chekingiz tasdiqlandi" in m.text]
    assert len(told) == 1 and "500,000" in told[0] and "OKTABR 2026" in told[0] and "Qolgan qarz" in told[0]
    bot.calls.clear()
    in_topic(bot, state, CARD_OWNER, f"pay_ok:{row['id']}", row["log_message_id"])
    assert toasts(bot) == ["Bu chek allaqachon ko‘rib chiqilgan."] and not bot.of("SendMessage")


@pytest.mark.parametrize("data,toast", [
    ("pay_ok:1", "✅ Pul tushdi — tasdiqlandi!"), ("pay_no:1", "❌ Chek rad etildi va guruhdan o'chirildi."),
])
def test_a_slow_decision_still_ends_as_a_toast(monkeypatch, data, toast):
    """The cause of «✅ Pul tushdi» in General: a tap answered early by the
    middleware turned the handler's own toast into a group message."""
    monkeypatch.setattr(config, "PAYMENT_LOG_CHAT_ID", LOG_CHAT)
    monkeypatch.setattr(middlewares, "AUTO_ANSWER_DELAY", 0.01)
    bot = ApiBot()
    guard = middlewares.CallbackAnswerGuardRequestMiddleware()
    asked = []

    async def through(_bot, method):
        asked.append(method)
        return True

    class Guarded:
        async def answer_callback_query(self, query_id, text=None, **_kw):
            from aiogram.methods import AnswerCallbackQuery

            return await guard(through, bot, AnswerCallbackQuery(callback_query_id=query_id, text=text))

    guarded = Guarded()

    async def slow(event, _data):
        await asyncio.sleep(0.05)
        await guarded.answer_callback_query(event.id, toast)
        await guarded.answer_callback_query(event.id, "ikkinchi javob")  # must not reach the group either

    msg = Message(message_id=5, date=NOW, chat=Chat(id=LOG_CHAT, type="supergroup"))
    event = CallbackQuery(id=f"slow-{data}", from_user=User(id=CARD_OWNER, is_bot=False, first_name="E"),
                          chat_instance="1", data=data, message=msg)
    run(middlewares.CallbackAutoAnswerMiddleware()(slow, event, {"bot": guarded}))
    assert [m.text for m in asked] == [toast] and to_group(bot) == []


# ---------------------------------------------------------------- 4. pay_no


def test_rejecting_removes_the_receipt_and_posts_nothing(fam):  # noqa: F811
    sheets = fam.install(1)
    bot, state = ApiBot(), FakeState()
    send(bot, state, "A")
    row = stored(bot)
    bot.calls.clear()
    for uid in (ADMIN, PARENT):
        in_topic(bot, state, uid, f"pay_no:{row['id']}", row["log_message_id"])
    assert not bot.of("DeleteMessage") and rows() == [(row["id"], "pending")]
    bot.calls.clear()
    for _ in range(2):
        in_topic(bot, state, CARD_OWNER, f"pay_no:{row['id']}", row["log_message_id"])
    (gone,) = bot.of("DeleteMessage")
    assert (gone.chat_id, gone.message_id) == (LOG_CHAT, row["log_message_id"])
    assert to_group(bot) == [] and not bot.of("EditMessageCaption") and sheets.paid == []
    assert toasts(bot) == ["❌ Chek rad etildi va guruhdan o'chirildi.", "Bu chek allaqachon ko‘rib chiqilgan."]
    (told,) = bot.of("SendMessage", PARENT)
    assert told.text.startswith(
        "❌ Chekingiz rad etildi (pul tushmadi). Agar xatolik bo'lgan bo'lsa, chekni qaytadan yuborishingiz "
        "yoki ma'muriyatga murojaat qilishingiz mumkin."
    )
    after = run(database.get_payment_receipt(row["id"]))
    assert after["status"] == "rejected" and after["rejected_by"] == CARD_OWNER and after["rejected_at"]
    # Rejected is final: it cannot be confirmed by an old button.
    in_topic(bot, state, CARD_OWNER, f"pay_ok:{row['id']}", row["log_message_id"])
    assert sheets.paid == [] and rows() == [(row["id"], "rejected")]


@pytest.mark.parametrize("error,reason", [
    (TelegramBadRequest, "Bad Request: message can't be deleted for everyone"),
    (TelegramForbiddenError, "Forbidden: bot is not a member of the supergroup chat"),
])
@pytest.mark.parametrize("caption_fails", [False, True])
def test_undeletable_receipt_loses_its_buttons(fam, error, reason, caption_fails):  # noqa: F811
    fam.install(1)
    bot, state = ApiBot(), FakeState()
    send(bot, state, "A")
    row = stored(bot)
    bot.calls.clear()
    broken = {"DeleteMessage", "EditMessageCaption"} if caption_fails else {"DeleteMessage"}
    bot.fail = lambda m: error(method=m, message=reason) if type(m).__name__ in broken else None
    in_topic(bot, state, CARD_OWNER, f"pay_no:{row['id']}", row["log_message_id"])
    (edit,) = bot.of("EditMessageCaption")
    assert edit.reply_markup is None and "❌ Pul tushmadi — rad etdi" in edit.caption
    if caption_fails:
        (strip,) = bot.of("EditMessageReplyMarkup")
        assert strip.message_id == row["log_message_id"] and strip.reply_markup is None
    alerts = [m for m in bot.of("SendMessage") if "o‘chirilmadi" in m.text]
    assert [m.chat_id for m in alerts] == [ADMIN] and re.search("deleted|member", alerts[0].text)
    assert to_group(bot) == [] and len(bot.of("SendMessage", PARENT)) == 1
    assert toasts(bot) == ["❌ Chek rad etildi. Xabar o'chmadi, tugmalari olib tashlandi."]
    assert rows() == [(row["id"], "rejected")]


def test_receipt_removed_by_hand_is_not_an_error(fam):  # noqa: F811
    fam.install(1)
    bot, state = ApiBot(), FakeState()
    send(bot, state, "A")
    bot.fail = lambda m: TelegramBadRequest(method=m, message="Bad Request: message to delete not found") \
        if type(m).__name__ == "DeleteMessage" else None
    result = run(R.reject_receipt(bot, stored(bot)["id"], CARD_OWNER, "Egasi"))
    assert result["ok"] and result["deleted"] and not bot.of("EditMessageCaption")


# ---------------------------------------------------------------- 5. sending a rejected receipt again


@pytest.mark.parametrize("first,second", [
    ({"payment_code": "CODE12345"}, {"payment_code": "CODE12345", "detected_date": "21.12.2026"}),  # code
    ({"detected_date": None}, {"detected_date": None}),  # the very same file
    ({}, {}),  # another file, the same student + sum + date
])
def test_rejected_receipt_may_be_sent_again(fam, first, second):  # noqa: F811
    sheets = fam.install(1)
    same_file = first == {"detected_date": None}
    bot, state = ApiBot(), FakeState()
    G.note_not_receipt(PARENT)
    G.note_not_receipt(PARENT)
    fam.read = {**CLEAR, **first}
    send(bot, state, "ONE")
    old = stored(bot)
    assert send(bot, state, "ONE") == "⏳ Bu chek hozir tekshirilmoqda. Karta egasi tasdiqlashini kuting."
    assert run(R.reject_receipt(bot, old["id"], CARD_OWNER, "Egasi"))["ok"]

    fam.read = {**CLEAR, **second}
    again = "ONE" if same_file else "TWO"
    assert send(bot, state, again).startswith(SENT)
    post = posts(bot)[1]
    assert post.caption.count(NOTE) == 1 and "kodi" not in post.caption and post.message_thread_id == LOG_THREAD
    new = stored(bot, 1)
    assert new["id"] != old["id"] and new["resubmitted"] == 1 and NOTE not in posts(bot)[0].caption
    assert rows() == [(old["id"], "rejected"), (new["id"], "pending")]
    assert send(bot, state, again).startswith("⏳ Bu chek hozir tekshirilmoqda")

    assert run(R.confirm_receipt(bot, new["id"], CARD_OWNER, "Egasi"))["ok"] and len(sheets.paid) == 1
    assert NOTE in bot.of("EditMessageCaption")[-1].caption
    assert send(bot, state, again) == "✅ Bu chek avval tasdiqlangan!"
    assert len(rows()) == 2 and len(posts(bot)) == 2 and G.pause_minutes(PARENT) == 0


def test_resubmitted_receipt_is_planned_from_todays_debt(fam):  # noqa: F811
    fam.install(1)
    bot, state = ApiBot(), FakeState()
    fam.read = dict(CLEAR)
    send(bot, state, "ONE")
    assert "OKTABR" in posts(bot)[0].caption
    run(R.reject_receipt(bot, stored(bot)["id"], CARD_OWNER, "Egasi"))
    fam.read = {**CLEAR, "detected_date": "23.12.2026"}
    send(bot, state, "OTHER")  # another payment closes October meanwhile
    assert run(R.confirm_receipt(bot, stored(bot, 1)["id"], CARD_OWNER, "Egasi"))["ok"]
    assert "♻️" not in posts(bot)[1].caption
    fam.read = dict(CLEAR)
    send(bot, state, "ONE")
    targets = stored(bot, 2)["target_items"]
    assert [t["cycle_title"].split()[0] for t in targets] == ["NOYABR"]


def test_old_database_gets_the_new_columns_and_has_no_unique_index(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "old.db"))

    async def scenario():
        import aiosqlite

        async with aiosqlite.connect(database.DB_PATH) as db:
            await db.execute(database._RECEIPT_TABLES_SQL[0])
            await db.execute("INSERT INTO payment_receipts (student_id, amount, status, created_at) "
                             "VALUES ('S', 5000, 'rejected', 'x');")
            await db.commit()
        for _ in range(2):
            async with database.db_connect(database.DB_PATH) as db:
                await database._ensure_receipt_tables(db)
                await db.commit()
        async with database.db_connect(database.DB_PATH) as db:
            async with db.execute("PRAGMA index_list(payment_receipts);") as cur:
                indexes = await cur.fetchall()
        return await database.get_payment_receipt(1), [i for i in indexes if i[2]]

    row, unique = run(scenario())
    assert (row["rejected_by"], row["rejected_at"], row["resubmitted"], row["needs_check"]) == (0, "", 0, 0)
    assert unique == []
