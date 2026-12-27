"""❌ Pul tushmadi: whoever sent the receipt is told, once, in their language."""

import pytest

from app import config, database
from app.services import payment_receipts as R
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import ADMIN, GROUP, TEACHER, penv  # noqa: F401
from tests.test_payment_receipts_cheklar import CARD_OWNER, _db, renv  # noqa: F401
from tests.test_receipt_auto_forward_and_family import (  # noqa: F401
    PARENT, STUDENT, fam, posts, receipt_id, send_to_picker,
)
from tests.test_receipt_direct_and_cheklar_errors import ApiBot, media, push, run, tap


def dms(bot, uid, text="Chekingiz rad etildi"):
    return [m.text for m in bot.of("SendMessage") if m.chat_id == uid and text in (m.text or "")]


def test_sender_is_told_and_may_send_again(fam):  # noqa: F811
    sheets = fam.install(1)
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, STUDENT, pdf="A"))
    rid = receipt_id(posts(bot)[0])
    tap(bot, state, ADMIN, f"pay_no:{rid}")  # not the card owner: nothing is decided
    assert not dms(bot, STUDENT)
    tap(bot, state, CARD_OWNER, f"pay_no:{rid}")
    tap(bot, state, CARD_OWNER, f"pay_no:{rid}")  # pressed twice: told once
    (text,) = dms(bot, STUDENT)
    assert all(x in text for x in (f"#{rid}", "Bola 1", "500,000", "Mishkat NTM Ma'muriyati"))
    assert dms(bot, ADMIN, "Pul tushmadi") and sheets.paid == []
    push(bot, state, media(bot, STUDENT, pdf="A", mid=11))
    assert len(posts(bot)) == 2


def test_combined_receipt_names_everybody_in_cyrillic(fam, monkeypatch):  # noqa: F811
    fam.install(2)
    bot, state = ApiBot(), FakeState()
    tap(bot, state, PARENT, "rcpt:fam:all", source=send_to_picker(bot, state))

    async def cyrl(_uid):
        return "cyrl"

    monkeypatch.setattr(database, "get_user_lang", cyrl)
    tap(bot, state, CARD_OWNER, f"pay_no:{receipt_id(posts(bot)[0])}")
    (text,) = dms(bot, PARENT, "Чекингиз рад этилди")
    assert "Bola 1, Bola 2" in text and "Мишкат НТМ Маъмурияти" in text


@pytest.mark.parametrize("uid,told", [(TEACHER, 1), (ADMIN, 0), (CARD_OWNER, 0)])
def test_staff_sender_is_told_once(fam, monkeypatch, uid, told):  # noqa: F811
    sheets = fam.install(1)
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    bot = ApiBot()
    detected = {"detected_amount": 500_000}
    children = run(R.plan_students([sheets.students["FM-1"]], 500_000))
    receipt = run(R.submit_children(
        bot, children=children, detected=detected, file_id="F", file_type="photo",
        file_unique_id="U", submitted_by=uid, submitted_by_name="X", amount_assumed=False,
    ))
    result = run(R.reject_receipt(bot, receipt["id"], CARD_OWNER, "Egasi"))
    assert result["ok"] and result["submitter_notified"] is bool(told)
    assert len(dms(bot, uid)) == told
    assert len(dms(bot, ADMIN, "Pul tushmadi")) == 1


def test_blocked_bot_does_not_break_the_rejection(fam):  # noqa: F811
    fam.install(1)
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, STUDENT))
    rid = receipt_id(posts(bot)[0])

    class Blocked:
        def __getattr__(self, name):
            return getattr(bot, name)

        async def send_message(self, chat_id, *args, **kwargs):
            raise RuntimeError("Forbidden: bot was blocked by the user")

    result = run(R.reject_receipt(Blocked(), rid, CARD_OWNER, "Egasi"))
    assert result == {"ok": True, "deleted": True, "admins_notified": 0, "submitter_notified": False}
    assert run(database.get_payment_receipt(rid))["status"] == "rejected"
