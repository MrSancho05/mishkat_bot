"""
📎 Chek biriktirish everywhere, photo / PDF sent straight to the bot, Cheklar
delivery errors reported to the Admin and /test_check_log.

Updates are real aiogram objects pushed through the real receipts router, so
the filters and their order are tested too; only the Bot API call is faked.
"""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.types import CallbackQuery, Chat, Document, Message, PhotoSize, User, Voice

from app import config, database
from app.handlers import payments as P
from app.handlers import receipts as H
from app.keyboards import admin_money_menu_kb
from app.services import payment_receipts as R
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import (  # noqa: F401  (fixture)
    ADMIN, GROUP, TEACHER, _student, penv,
)
from tests.test_payment_receipts_cheklar import (  # noqa: F401  (fixture)
    CARD_OWNER, DEC, LOG_CHAT, LOG_THREAD, NOV, OCT, STRANGER, renv,
)

NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)
SID = "RD-1"
BASE = 9_270_000
STUDENT, PARENT = BASE + 1, BASE + 2


class ApiBot(Bot):
    """Records every Bot API method; `fail(method)` may return an exception."""

    def __init__(self, fail=None):
        super().__init__("42:TEST")
        self.calls, self.fail, self._mid = [], fail, 1000

    async def __call__(self, method, request_timeout=None):
        self.calls.append(method)
        exc = self.fail(method) if self.fail else None
        if exc:
            raise exc
        name = type(method).__name__
        if not name.startswith("Send"):
            return True
        self._mid += 1
        return Message(message_id=self._mid, date=NOW, chat=Chat(id=method.chat_id, type="private")).as_(self)

    def of(self, name, chat_id=None):
        return [m for m in self.calls if type(m).__name__ == name
                and chat_id in (None, getattr(m, "chat_id", None))]


def run(coro):
    return asyncio.run(coro)


def datas(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def media(bot, uid, *, pdf=None, chat_type="private", mid=10, **extra):
    if pdf:
        extra["document"] = Document(file_id=pdf, file_unique_id=pdf, file_name="chek.pdf",
                                     mime_type="application/octet-stream")
    elif not extra.get("voice") and not extra.get("document") and not extra.get("text"):
        extra["photo"] = [PhotoSize(file_id=f, file_unique_id=f, width=1, height=1) for f in ("SMALL", "BIG")]
    return Message(message_id=mid, date=NOW, chat=Chat(id=uid if chat_type == "private" else -5, type=chat_type),
                   from_user=User(id=uid, is_bot=False, first_name="Ali"), **extra).as_(bot)


def push(bot, state, event):
    kind = "message" if isinstance(event, Message) else "callback_query"
    return run(H.router.propagate_event(kind, event, state=state, raw_state=state.state, bot=bot))


def tap(bot, state, uid, data, prompt_mid=50, source=None):
    msg = Message(message_id=prompt_mid, date=NOW, chat=Chat(id=uid, type="private"), text="x",
                  reply_to_message=source).as_(bot)
    return push(bot, state, CallbackQuery(id="1", from_user=User(id=uid, is_bot=False, first_name="Ali"),
                                          chat_instance="1", data=data, message=msg).as_(bot))


def last_kb(bot):
    return next(m.reply_markup for m in reversed(bot.calls) if getattr(m, "reply_markup", None))


@pytest.fixture
def env(renv, monkeypatch):  # noqa: F811
    run(database.init_db())
    sheets = renv.install([_student(SID, "Oybek", BASE)], [dict(OCT), dict(NOV), dict(DEC)], teacher_cid=TEACHER)
    monkeypatch.setattr(sheets, "get_all_students", lambda *_a, **_k: list(sheets.students.values()), raising=False)
    monkeypatch.setattr(sheets, "get_teacher_groups",
                        lambda uid: [sheets._group()] if int(uid) == TEACHER else [], raising=False)

    async def ocr(_bot, file_id, file_type, mime=""):
        renv.read = (file_id, file_type, mime)
        return {"detected_amount": 425_000, "detected_date": "22.12.2026", "is_old_date": False}

    monkeypatch.setattr("app.services.receipt_ocr.extract_receipt", ocr)
    return renv


# ---------------------------------------------------------------- 1. buttons


def test_button_in_money_menu_and_payment_flow(env):
    for lang, label in (("latn", "📎 Chek biriktirish"), ("cyrl", "📎 Чек бириктириш")):
        assert label in [b.text for r in admin_money_menu_kb(lang).keyboard for b in r]
    bot, state = ApiBot(), FakeState()
    run(P.cmd_payment_start(media(bot, ADMIN, text="x"), state))
    assert "rcpt:menu" in datas(last_kb(bot))

    def cb(data):
        return CallbackQuery(id="1", from_user=User(id=ADMIN, is_bot=False, first_name="A"), chat_instance="1",
                             data=data, message=media(bot, ADMIN, text="x")).as_(bot)

    run(P.cb_payment_select_group(cb(f"pay_grp:{GROUP}"), state))
    assert f"rcpt:grp:{GROUP}" in datas(last_kb(bot))
    run(P.cb_payment_select_student(cb(f"pay_stu:{SID}"), state))
    assert f"rcpt:start:{SID}" in datas(last_kb(bot))
    run(P.cb_payment_select_cycle(cb("pay_cyc:0"), state))
    assert f"rcpt:start:{SID}" in datas(last_kb(bot)) and "pay_cancel" == datas(last_kb(bot))[-1]
    tap(bot, state, ADMIN, f"rcpt:start:{SID}")
    assert state.state == "ReceiptStates:waiting_file" and state.data["rcpt_sid"] == SID


def test_menu_button_opens_picker_then_asks_for_file(env):
    from app.middlewares.fsm_switch import is_menu_button

    assert is_menu_button("📎 Chek biriktirish")
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, ADMIN, text="📎 Chek biriktirish"))
    assert datas(last_kb(bot)) == [f"rcpt:grp:{GROUP}", "rcpt:cancel"]
    tap(bot, state, ADMIN, f"rcpt:grp:{GROUP}")
    assert datas(last_kb(bot)) == [f"rcpt:stu:{SID}", "rcpt:menu", "rcpt:cancel"]
    tap(bot, state, ADMIN, f"rcpt:stu:{SID}")
    assert state.state == "ReceiptStates:waiting_file"


# ---------------------------------------------------------------- 2. direct photo / PDF


@pytest.mark.parametrize("pdf,file_id,kind,method", [
    (None, "BIG", "photo", "SendPhoto"), ("PDF-1", "PDF-1", "document", "SendDocument"),
])
def test_admin_direct_file_to_cheklar(env, pdf, file_id, kind, method):
    bot, state = ApiBot(), FakeState()
    source = media(bot, ADMIN, pdf=pdf)
    push(bot, state, source)
    prompt = bot.of("SendMessage")[-1]
    assert "Bu to‘lov chekimi? Qaysi talaba uchun?" in prompt.text
    assert prompt.reply_parameters.message_id == source.message_id
    assert datas(prompt.reply_markup) == [f"rcpt:grp:{GROUP}", "rcpt:cancel"]
    tap(bot, state, ADMIN, f"rcpt:grp:{GROUP}", source=source)
    tap(bot, state, ADMIN, f"rcpt:stu:{SID}", source=source)
    assert state.data["rcpt_file_id"] == file_id and state.data["rcpt_file_type"] == kind
    assert env.read[:2] == (file_id, kind) and (not pdf or env.read[2] == "application/pdf")
    tap(bot, state, ADMIN, "rcpt:send", prompt_mid=state.data["rcpt_view"])

    post = bot.of(method, LOG_CHAT)
    assert len(post) == 1 and not bot.of("SendMessage", LOG_CHAT)
    post = post[0]
    assert getattr(post, "photo" if kind == "photo" else "document") == file_id
    assert post.message_thread_id == LOG_THREAD and post.parse_mode == "HTML" and len(post.caption) < 1024
    assert f'<a href="tg://user?id={CARD_OWNER}">Karta Egasi</a>' in post.caption
    assert "<code>Oybek</code>" in post.caption and "425,000" in post.caption and "22.12.2026" in post.caption
    # 425,000 closes ONLY the oldest of the 3 open months.
    assert "OKTABR 2026" in post.caption and "NOYABR" not in post.caption and "DEKABR" not in post.caption
    assert "mos kelmadi" not in post.caption.lower()
    assert [b.text for b in post.reply_markup.inline_keyboard[0]] == ["✅ Pul tushdi", "❌ Pul tushmadi"]


@pytest.mark.parametrize("uid", [STUDENT, PARENT])
def test_linked_family_member_gets_preselected_student(env, uid):
    bot, state = ApiBot(), FakeState()
    source = media(bot, uid)
    push(bot, state, source)
    assert datas(last_kb(bot)) == [f"rcpt:stu:{SID}", "rcpt:cancel"]
    tap(bot, state, uid, f"rcpt:stu:{SID}", source=source)
    assert state.state == "ReceiptStates:choosing_targets" and state.data["rcpt_file_id"] == "BIG"


def test_teacher_picks_own_group_and_strangers_are_ignored(env):
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, TEACHER))
    assert f"rcpt:grp:{GROUP}" in datas(last_kb(bot))
    bot = ApiBot()
    assert push(bot, state, media(bot, STRANGER)) is UNHANDLED and bot.calls == []
    tap(bot, state, STRANGER, f"rcpt:stu:{SID}", source=media(bot, STRANGER))
    assert state.state is None and not bot.of("SendMessage")


def test_groups_voice_and_other_files_are_not_receipts(env):
    bot, state = ApiBot(), FakeState()
    doc = Document(file_id="D", file_unique_id="D", file_name="a.docx", mime_type="application/msword")
    for msg in (media(bot, ADMIN, chat_type="supergroup"), media(bot, ADMIN, document=doc),
                media(bot, ADMIN, voice=Voice(file_id="V", file_unique_id="V", duration=1))):
        assert push(bot, state, msg) is UNHANDLED
    assert bot.calls == []


def test_open_form_survives_until_student_is_chosen_and_album_asks_once(env):
    bot, state = ApiBot(), FakeState({"x": 1}, "StudentAddStates:entering_name")
    for mid in (10, 11, 12):
        push(bot, state, media(bot, ADMIN, mid=mid, media_group_id="ALB"))
    assert len(bot.of("SendMessage")) == 1
    assert state.state == "StudentAddStates:entering_name" and state.data == {"x": 1}


def test_two_receipts_in_a_row_are_never_mixed(env):
    bot, state = ApiBot(), FakeState()
    first, second = media(bot, ADMIN, pdf="F1"), media(bot, ADMIN, pdf="F2", mid=11)
    push(bot, state, first)
    push(bot, state, second)
    tap(bot, state, ADMIN, f"rcpt:stu:{SID}", source=first)
    assert state.data["rcpt_file_id"] == "F1"
    old_view = state.data["rcpt_view"]
    tap(bot, state, ADMIN, f"rcpt:stu:{SID}", source=second)
    assert state.data["rcpt_file_id"] == "F2"
    tap(bot, state, ADMIN, "rcpt:send", prompt_mid=old_view)  # button of the first draft
    assert not bot.of("SendDocument") and "eskirdi" in bot.of("AnswerCallbackQuery")[-1].text


# ---------------------------------------------------------------- observer guard


def test_observer_may_submit_receipts_only(env, monkeypatch):
    from app.middlewares import ObserverReadOnlyMiddleware

    async def is_observer(uid):
        return int(uid) == STRANGER

    monkeypatch.setattr(database, "is_observer", is_observer)
    bot, seen = ApiBot(), []

    async def handler(event, _data):
        seen.append(event)

    def through(event, state):
        seen.clear()
        run(ObserverReadOnlyMiddleware()(handler, event, {"state": state}))
        return bool(seen)

    idle, amount = FakeState(), FakeState(state="ReceiptStates:waiting_amount")
    assert through(media(bot, STRANGER), idle) and through(media(bot, STRANGER, pdf="P"), idle)
    assert through(media(bot, STRANGER, text="425000"), amount)
    assert not through(media(bot, STRANGER, text="425000"), idle)
    assert not through(media(bot, STRANGER, text="💳 To‘lovlar & Qarz"), amount)
    assert not through(media(bot, STRANGER, text="/test_check_log"), amount)
    push(bot, idle, media(bot, STRANGER))
    assert f"rcpt:grp:{GROUP}" in datas(last_kb(bot))


# ---------------------------------------------------------------- 3-4. delivery errors


def _receipt(kind="photo", targets=1):
    return run(database.create_payment_receipt(
        SID, 425_000, student_name="Oybek <3>", group_name=GROUP, receipt_file_id="F", receipt_file_type=kind,
        target_items=[{"key": str(i), "label": f"OKTABR 2026 (Sikl #{i})", "due": 425_000,
                       "start": "15.10.2026", "end": "11.11.2026"} for i in range(targets)],
    ))


@pytest.mark.parametrize("error,reason,hint", [
    (TelegramBadRequest, "Bad Request: message thread not found", "PAYMENT_LOG_THREAD_ID ni"),
    (TelegramForbiddenError, "Forbidden: not enough rights to send photos to the chat", "ruxsatini yoqing"),
    (TelegramBadRequest, "Bad Request: chat not found", "Guruh topilmadi"),
    (OSError, "network down", ""),
])
def test_failed_post_is_reported_to_admin_and_can_be_retried(env, error, reason, hint):
    def fail(method):
        if getattr(method, "chat_id", None) == LOG_CHAT:
            return error(reason) if error is OSError else error(method=method, message=reason)

    bot, receipt = ApiBot(fail), _receipt()
    assert run(R.post_receipt(bot, receipt)) is None
    assert not bot.of("SendMessage", LOG_CHAT)  # a file never degrades to a bare text
    dm = bot.of("SendMessage", ADMIN)
    assert len(dm) == 1
    assert f"{error.__name__}: {reason}" in dm[0].text and hint in dm[0].text
    assert str(LOG_CHAT) in dm[0].text and f"<code>{LOG_THREAD}</code>" in dm[0].text
    data = f"rcpt:resend:{receipt['id']}"
    assert datas(dm[0].reply_markup) == [data]

    bot.fail, bot.calls = None, []
    tap(bot, FakeState(), TEACHER, data)
    assert not bot.of("SendPhoto")
    tap(bot, FakeState(), ADMIN, data)
    tap(bot, FakeState(), ADMIN, data)  # already posted: nothing is sent twice
    assert len(bot.of("SendPhoto", LOG_CHAT)) == 1
    assert run(database.get_payment_receipt(receipt["id"]))["log_message_id"]


def test_long_caption_stays_valid_and_under_limit(env):
    caption = R.build_caption(_receipt(targets=30) | {"amount": 30 * 425_000, "group_name": "G&" * 100})
    assert len(caption) < 1024 and "va yana" in caption and "Iltimos, shu summa" in caption
    assert "Sikl #0" in caption and "Sikl #29" not in caption
    for tag in ("b", "a", "code", "i"):
        assert caption.count(f"<{tag}>") + caption.count(f"<{tag} ") == caption.count(f"</{tag}>")


# ---------------------------------------------------------------- 5. /test_check_log


def test_check_log_command_is_admin_only_and_reports(env, monkeypatch):
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, TEACHER, text="/test_check_log"))
    assert not bot.of("SendMessage", LOG_CHAT) and "huquqi yo‘q" in bot.of("SendMessage", TEACHER)[0].text

    push(bot, state, media(bot, ADMIN, text="/test_check_log"))
    test = bot.of("SendMessage", LOG_CHAT)
    assert [m.text for m in test] == ["✅ Cheklar topic ulanishi ishlayapti"]
    assert test[0].message_thread_id == LOG_THREAD
    assert "Sinov xabari yuborildi" in bot.of("SendMessage", ADMIN)[-1].text

    bot.fail = lambda m: TelegramBadRequest(method=m, message="Bad Request: message thread not found") \
        if getattr(m, "chat_id", None) == LOG_CHAT else None
    push(bot, state, media(bot, ADMIN, text="/test_check_log"))
    report = bot.of("SendMessage", ADMIN)[-1].text
    assert "yuborilmadi" in report and "message thread not found" in report and str(LOG_CHAT) in report

    monkeypatch.setattr(config, "PAYMENT_LOG_CHAT_ID", None)
    ok, report = run(R.test_log_destination(SimpleNamespace()))
    assert not ok and "kiritilmagan" in report


def test_general_topic_is_sent_without_thread_id(env, monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_LOG_THREAD_ID", 1)
    assert R.log_destination() == (LOG_CHAT, None)
