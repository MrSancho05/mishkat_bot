"""🚫 Blocked / unreachable users: remembered, listed with full details, cleared again."""

import re

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage
from aiogram.types import CallbackQuery, Chat, Message, User

# Imported before ADMIN_IDS is patched below: these copy the list at import time.
from app import ai_assistant, config, database, scheduler  # noqa: F401
from app.handlers import start  # noqa: F401
from app.handlers import blocked_users as B
from app.handlers import receipt_announce as A
from app.keyboards import BLOCKED_BUTTON_RE, admin_more_menu_kb
from app.middlewares import ReachabilityMiddleware
from app.middlewares.fsm_switch import is_menu_button
from app.services import delivery, observers  # noqa: F401
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import ADMIN, GROUP, TEACHER, penv  # noqa: F401
from tests.test_payment_receipts_cheklar import STRANGER, _db, renv  # noqa: F401
from tests.test_receipt_auto_forward_and_family import PARENT, STUDENT, fam  # noqa: F401
from tests.test_receipt_direct_and_cheklar_errors import NOW, ApiBot, media, run

EMPTY = "✅ Hozircha botni bloklagan foydalanuvchi yo‘q."


class TrackedBot(ApiBot):
    """ApiBot whose calls pass the delivery middleware, like the real session."""

    async def __call__(self, method, request_timeout=None):
        async def make_request(_bot, m):
            return await ApiBot.__call__(self, m)

        return await delivery.DeliveryTrackingRequestMiddleware()(make_request, self, method)


def forbidden(*chat_ids, message="Forbidden: bot was blocked by the user"):
    return lambda m: TelegramForbiddenError(method=m, message=message) if getattr(m, "chat_id", None) in chat_ids else None


def texts(bot, uid):
    return [m.text for m in bot.of("SendMessage", uid)]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])

    def wipe():
        for row in run(database.get_reachability_rows()):
            run(database.mark_user_active(row["chat_id"]))

    wipe()
    yield
    wipe()


@pytest.fixture
def people(fam):  # noqa: F811
    sheets = fam.install(2)
    sheets.students["FM-1"].update({"Talaba_Chat_ID": str(STUDENT), "Talaba_Tel": "+998901112233",
                                    "Talaba_TG": "@bola_bir"})
    for sid in ("FM-1", "FM-2"):
        sheets.students[sid].update({"Otasi_Chat_ID": str(PARENT), "Otasi_FIO": "Karim Aliyev",
                                     "OtaOna_Chat_ID": "", "Onasi_Chat_ID": "", "Otasi_Tel": "+998907776655"})
    return sheets


def blocked_ids():
    return {r["chat_id"] for r in run(database.get_reachability_rows())}


# ---------------------------------------------------------------- capture


@pytest.mark.parametrize("error,message,reason", [
    (TelegramForbiddenError, "Forbidden: bot was blocked by the user", "blocked"),
    (TelegramForbiddenError, "Forbidden: user is deactivated", "deactivated"),
    (TelegramForbiddenError, "Forbidden: bot can't initiate conversation with a user", "not_started"),
    (TelegramBadRequest, "Bad Request: chat not found", "not_found"),
])
def test_failed_send_marks_the_user(error, message, reason):
    bot = TrackedBot(fail=lambda m: error(method=m, message=message))
    with pytest.raises(error):
        run(bot.send_message(STUDENT, "x"))
    (row,) = run(database.get_reachability_rows())
    assert (row["chat_id"], row["bot_blocked_reason"]) == (STUDENT, reason) and row["bot_blocked_at"]


def test_other_errors_are_reported_but_not_marked_and_retries_are_not_failures():
    bot = TrackedBot(fail=lambda m: TelegramBadRequest(method=m, message="Bad Request: message is too long"))
    with delivery.collect() as failed, pytest.raises(TelegramBadRequest):
        run(bot.send_message(STUDENT, "x"))
    assert failed == {STUDENT: "Bad Request: message is too long"} and not blocked_ids()
    bot = TrackedBot(fail=lambda m: TelegramRetryAfter(method=m, message="flood", retry_after=1))
    with delivery.collect() as failed, pytest.raises(TelegramRetryAfter):
        run(bot.send_message(STUDENT, "x"))
    assert failed == {}


@pytest.mark.parametrize("text", ["/start", "Salom"])
def test_any_message_or_button_makes_the_user_active_again(text):
    run(database.mark_user_unreachable(STUDENT, "blocked"))

    async def handler(_e, _d):
        return "done"

    bot = ApiBot()
    event = media(bot, STUDENT, text=text)
    assert run(ReachabilityMiddleware()(handler, event, {})) == "done" and not blocked_ids()

    run(database.mark_user_unreachable(STUDENT, "blocked"))
    msg = Message(message_id=1, date=NOW, chat=Chat(id=STUDENT, type="private"), text="x")
    cb = CallbackQuery(id="1", from_user=User(id=STUDENT, is_bot=False, first_name="A"), chat_instance="1",
                       data="x", message=msg)
    run(ReachabilityMiddleware()(handler, cb, {}))
    assert not blocked_ids()


def test_group_messages_do_not_clear_and_a_successful_send_does():
    run(database.mark_user_unreachable(STUDENT, "blocked"))

    async def handler(_e, _d):
        return None

    run(ReachabilityMiddleware()(handler, media(ApiBot(), STUDENT, text="hi", chat_type="group"), {}))
    assert blocked_ids() == {STUDENT}
    run(TrackedBot().send_message(STUDENT, "x"))
    assert not blocked_ids()


# ---------------------------------------------------------------- reports


def test_announcement_shows_count_and_full_details(people):
    bot = TrackedBot(fail=forbidden(PARENT, STUDENT))
    run(A.cb_receipt_announce(CallbackQuery(
        id="1", from_user=User(id=ADMIN, is_bot=False, first_name="A"), chat_instance="1", data="rcpt_ann:yes",
        message=Message(message_id=9, date=NOW, chat=Chat(id=ADMIN, type="private"), text="x").as_(bot),
    ).as_(bot)))
    summary, details = texts(bot, ADMIN)[-2:]
    assert re.search(r"📨 Yetkazildi: <b>\d+ ta</b>", summary) and "Karim" not in summary
    assert "🚫 Yetkazilmadi: <b>2 ta</b>" in details and "Traceback" not in details
    for part in ("Karim Aliyev", "Otasi (ota-ona)", f"Bola 1 ({GROUP})", f"Bola 2 ({GROUP})", "+998907776655",
                 f"<code>{PARENT}</code>", "Botni bloklagan", "Talaba", "+998901112233", "@bola_bir",
                 f"<code>{STUDENT}</code>"):
        assert part in details


def test_debt_notice_returns_the_failed_and_teacher_report_reaches_admin_too(people):
    bot = TrackedBot(fail=forbidden(PARENT))
    with delivery.collect() as failed:
        with pytest.raises(TelegramForbiddenError):
            run(bot.send_message(PARENT, "eslatma"))
    run(delivery.report_actor(bot, TEACHER, failed))
    assert texts(bot, TEACHER) and texts(bot, ADMIN) and "Karim Aliyev" in texts(bot, ADMIN)[0]


def test_automatic_job_reports_to_admins(people):
    bot = TrackedBot(fail=forbidden(STUDENT))

    @delivery.reports_to_admins
    async def job(b):
        try:
            await b.send_message(STUDENT, "x")
        except TelegramForbiddenError:
            pass

    run(job(bot))
    (text,) = texts(bot, ADMIN)
    assert "Avtomatik xabarlar" in text and "Bola 1" in text


def test_long_lists_split_under_the_limit_without_losing_anyone():
    items = [{"chat_id": 10_000 + i, "reason": "blocked", "detected_at": "", "full_name": f"Foydalanuvchi {i:03}",
              "roles": ["parent"], "children": [("Farzand " * 4, GROUP)], "group": "", "phone": "+998900000000",
              "username": f"user{i}"} for i in range(120)]
    messages = delivery.render("H", items, "latn")
    assert len(messages) > 1 and all(len(m) <= 4096 for m in messages)
    joined = "\n".join(messages)
    assert all(joined.count(f"<code>{10_000 + i}</code>") == 1 for i in range(120)) and "..." not in joined
    huge = delivery.split_messages("H", ["\n".join(["x" * 100] * 90)])
    assert all(len(m) <= 4096 for m in huge) and sum(m.count("x") for m in huge) == 9000


# ---------------------------------------------------------------- 🚫 Bloklaganlar


def open_list(bot, uid):
    run(B.menu_blocked_users(media(bot, uid, text="🚫 Bloklaganlar (1)"), FakeState()))


def test_list_for_admin_only_with_empty_state(people):
    bot = ApiBot()
    open_list(bot, ADMIN)
    assert texts(bot, ADMIN) == [EMPTY]
    run(database.mark_user_unreachable(PARENT, "deactivated"))
    assert run(database.count_unreachable_users()) == 1
    bot = ApiBot()
    open_list(bot, ADMIN)
    (text,) = texts(bot, ADMIN)
    for part in ("Karim Aliyev", "Bola 1", "+998907776655", "Akkaunt o‘chirilgan", "Aniqlangan", str(PARENT)):
        assert part in text
    for uid in (TEACHER, STUDENT, STRANGER):
        bot = ApiBot()
        open_list(bot, uid)
        assert "huquqi yo‘q" in texts(bot, uid)[0] and "Karim" not in texts(bot, uid)[0]


def test_button_shows_the_live_count_and_stays_a_menu_button():
    for lang in ("latn", "cyrl"):
        for count in (0, 3):
            label = [b.text for row in admin_more_menu_kb(lang, blocked=count).keyboard for b in row
                     if b.text.startswith("🚫")][0]
            assert re.match(BLOCKED_BUTTON_RE, label) and is_menu_button(label)
            assert label.endswith("(3)") is bool(count)


def test_wired_into_the_bot():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    for part in ("DeliveryTrackingRequestMiddleware()", "dp.message.outer_middleware(reachability)",
                 "dp.callback_query.outer_middleware(reachability)", "include_router(blocked_users_router)"):
        assert part in source
