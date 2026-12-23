"""
🧾 Payment receipts in the admin «Cheklar» topic: month-by-month targets,
caption (no "summa mos kelmadi"), card-owner / Admin only buttons,
idempotent «✅ Pul tushdi», «❌ Pul tushmadi» and the 💰 advance balance.
"""

import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite
import pytest

from app import config, database
from app.handlers import payments as P
from app.handlers import receipts as H
from app.services import debt_queue
from app.services import payment_receipts as R
from app.services.receipt_ocr import parse_model_text
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import (  # noqa: F401  (fixture)
    ADMIN,
    GROUP,
    TEACHER,
    _student,
    penv,
)

CARD_OWNER = 9_250_777
STRANGER = 9_250_999
LOG_CHAT = -100_925_000
LOG_THREAD = 77
FEE = 425_000


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _db():
    run(database.init_db())

    async def wipe():  # the duplicate guard must not see receipts of other tests
        async with aiosqlite.connect(database.DB_PATH) as db:
            await database._ensure_receipt_tables(db)
            await db.execute("DELETE FROM payment_receipts;")
            await db.commit()

    run(wipe())


def _month(num, title, dates, paid=False):
    return {
        "cycle_title": title,
        "cycle_number": num,
        "cycle_year": 2026,
        "is_paid": paid,
        "lessons": [{"date": d, "mark": ""} for d in dates],
        "lesson_count": 12,
    }


OCT = _month(1, "OKTABR 2026 (Sikl #1)", ("15.10", "19.10", "11.11"))
NOV = _month(2, "NOYABR 2026 (Sikl #2)", ("13.11", "16.11", "09.12"))
DEC = _month(3, "DEKABR 2026 (Sikl #3)", ("11.12", "14.12", "08.01"))


class LogBot:
    """Records every send / edit (Cheklar topic + private DMs)."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.sent: list[tuple[int, str]] = []
        self._next = 500

    def _msg(self):
        self._next += 1
        return SimpleNamespace(message_id=self._next)

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((int(chat_id), text))
        self.calls.append(("send_message", {"chat_id": int(chat_id), "text": text, **kw}))
        return self._msg()

    async def send_photo(self, chat_id, photo=None, caption="", **kw):
        self.calls.append(("send_photo", {"chat_id": int(chat_id), "photo": photo, "caption": caption, **kw}))
        return self._msg()

    async def send_document(self, chat_id, document=None, caption="", **kw):
        self.calls.append(("send_document", {"chat_id": int(chat_id), "document": document, "caption": caption, **kw}))
        return self._msg()

    async def edit_message_caption(self, **kw):
        self.calls.append(("edit_message_caption", kw))

    async def edit_message_text(self, text, **kw):
        self.calls.append(("edit_message_text", {"text": text, **kw}))

    def of(self, name):
        return [kw for n, kw in self.calls if n == name]

    def to(self, chat_id):
        return [t for c, t in self.sent if c == chat_id]


class CB:
    def __init__(self, data, user_id, bot, name="Karta Egasi"):
        self.data = data
        self.bot = bot
        self.from_user = SimpleNamespace(id=user_id, full_name=name)
        self.message = None
        self.alerts: list[tuple[str, bool]] = []

    async def answer(self, text=None, show_alert=False, **_kw):
        self.alerts.append((text or "", show_alert))


@pytest.fixture
def renv(penv, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "CARD_OWNER_ID", CARD_OWNER)
    monkeypatch.setattr(config, "CARD_OWNER_NAME", "Karta Egasi")
    monkeypatch.setattr(config, "PAYMENT_LOG_CHAT_ID", LOG_CHAT)
    monkeypatch.setattr(config, "PAYMENT_LOG_THREAD_ID", LOG_THREAD)
    monkeypatch.setattr(config, "PAYMENT_LOG_AUTO_SEND", True)
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])

    async def can_manage(uid, _group):
        # Real rule: Admin / Ustoz, or the ONE trusted actor of this call.
        return int(uid) in {ADMIN, TEACHER} or P._TRUSTED_PAYMENT_ACTOR.get() == int(uid)

    monkeypatch.setattr(P, "_can_manage_group", AsyncMock(side_effect=can_manage))
    return penv


async def _submit(bot, sid, amount, detected=None, count=None, file_type="photo"):
    from app.sheets import get_sheets_manager

    student = await get_sheets_manager().a_get_student_by_id(sid)
    queue = await debt_queue.load_queue(GROUP, sid)
    plan = R.resolve_targets(queue["items"], amount, count=count)
    det = detected if detected is not None else {
        "detected_amount": amount, "detected_date": "20.12.2026", "is_old_date": False,
    }
    return await R.submit_receipt(
        bot, student=student, group_name=GROUP, plan=plan, detected=det,
        file_id="FILE-123", file_type=file_type, submitted_by=9_251_001, submitted_by_name="Ota",
    )


# ----------------------------------------------------------------------
# 1. Month-by-month: 425,000 with 2 open months -> ONLY the oldest
# ----------------------------------------------------------------------


def test_resolve_targets_strictly_up_to_paid_amount():
    items = [{"key": k, "due": FEE} for k in ("A", "B", "C")]
    one = R.resolve_targets(items, 425_000)
    assert [i["key"] for i in one["targets"]] == ["A"] and one["surplus"] == 0
    two = R.resolve_targets(items, 850_000)
    assert [i["key"] for i in two["targets"]] == ["A", "B"]
    partial = R.resolve_targets(items, 600_000)
    assert [i["key"] for i in partial["targets"]] == ["A", "B"] and partial["apply"] == 600_000
    over = R.resolve_targets(items, 1_500_000)
    assert len(over["targets"]) == 3 and over["surplus"] == 1_500_000 - 3 * FEE
    assert [i["key"] for i in R.resolve_targets(items, None)["targets"]] == ["A"]
    chosen = R.resolve_targets(items, 850_000, count=2)
    assert [i["key"] for i in chosen["targets"]] == ["A", "B"] and chosen["surplus"] == 0
    assert R.resolve_targets([], 425_000)["surplus"] == 425_000


def test_425k_with_two_months_owed_pays_only_the_oldest(renv):
    sid = "RC-ONE"
    sheets = renv.install([_student(sid, "Dilmurod 9252", 9_252_000)], [dict(OCT), dict(NOV)],
                          teacher_cid=TEACHER)
    bot = LogBot()
    receipt = run(_submit(bot, sid, 425_000))
    assert [t["cycle_title"] for t in receipt["target_items"]] == ["OKTABR 2026 (Sikl #1)"]
    assert receipt["surplus"] == 0

    res = run(R.confirm_receipt(bot, receipt["id"], CARD_OWNER, "Karta Egasi"))
    assert res["ok"] and res["applied"] == 425_000 and res["surplus"] == 0
    assert sheets.confirmed == ["OKTABR 2026 (Sikl #1)"]
    assert [c["is_paid"] for c in sheets.cycles] == [True, False]
    hist = run(database.list_payment_history(sid))
    assert len(hist) == 1 and hist[0]["confirmed_by_role"] == "Karta Egasi"
    assert run(database.get_advance_balance(sid)) == 0
    assert run(database.get_payment_receipt(receipt["id"]))["status"] == "confirmed"
    # Student + teacher are told through the normal confirmation flow.
    assert any("tasdiqlandi" in t for t in bot.to(9_252_001))
    assert bot.to(TEACHER)


# ----------------------------------------------------------------------
# 2. Caption: amount / date, card owner tagged, never "Summa mos kelmadi"
# ----------------------------------------------------------------------


def test_caption_posts_to_cheklar_topic_with_owner_tag(renv):
    sid = "RC-CAP"
    renv.install([_student(sid, "Sardor <9253>", 9_253_000)], [dict(OCT), dict(NOV)])
    bot = LogBot()
    receipt = run(_submit(bot, sid, 900_000, detected={
        "detected_amount": 900_000, "detected_date": "01.12.2026", "is_old_date": True,
    }))
    photo = bot.of("send_photo")
    assert len(photo) == 1
    post = photo[0]
    assert post["chat_id"] == LOG_CHAT and post["message_thread_id"] == LOG_THREAD
    assert post["photo"] == "FILE-123" and post["parse_mode"] == "HTML"
    cap = post["caption"]
    assert len(cap) < 1024
    assert f'<a href="tg://user?id={CARD_OWNER}">Karta Egasi</a>' in cap
    assert "<code>Sardor &lt;9253&gt;</code>" in cap and GROUP in cap
    assert "Chekdagi summa: <b>900,000 so'm</b>" in cap
    assert "Chek sanasi: <b>01.12.2026</b> ⚠️ eski sana" in cap
    assert "OKTABR 2026 (Sikl #1)" in cap and "15.10.2026 – 11.11.2026" in cap
    assert "NOYABR 2026 (Sikl #2)" in cap and "13.11.2026 – 09.12.2026" in cap
    assert "Avansga" in cap  # 900,000 - 850,000 = 50,000
    assert "Iltimos, shu summa kartaga tushganini tasdiqlang." in cap
    low = cap.lower()
    assert "mos kelmadi" not in low and "kutilgan" not in low
    kb = post["reply_markup"].inline_keyboard[0]
    assert [b.callback_data for b in kb] == [f"pay_ok:{receipt['id']}", f"pay_no:{receipt['id']}"]
    assert [b.text for b in kb] == ["✅ Pul tushdi", "❌ Pul tushmadi"]


def test_caption_unknown_amount_and_fresh_date_and_document_post(renv):
    sid = "RC-DOC"
    renv.install([_student(sid, "Jasur 9254", 9_254_000)], [dict(OCT)])
    bot = LogBot()
    run(_submit(bot, sid, None, detected={"detected_amount": None, "detected_date": "20.12.2026",
                                          "is_old_date": False}, file_type="document"))
    post = bot.of("send_document")[0]
    cap = post["caption"]
    assert "Chekdagi summa: <i>aniqlanmadi</i>" in cap
    assert "eski sana" not in cap and "Chek sanasi: <b>20.12.2026</b>" in cap
    assert post["document"] == "FILE-123"


def test_post_falls_back_to_text_and_card_owner_dm(renv, monkeypatch):
    sid = "RC-FB"
    renv.install([_student(sid, "Aziz 9255", 9_255_000)], [dict(OCT)])
    monkeypatch.setattr(config, "PAYMENT_LOG_CHAT_ID", None)
    bot = LogBot()
    receipt = run(_submit(bot, sid, 425_000, file_type=""))
    msgs = bot.of("send_message")
    assert msgs and msgs[0]["chat_id"] == CARD_OWNER and "message_thread_id" not in msgs[0]
    assert run(database.get_payment_receipt(receipt["id"]))["log_is_media"] == 0


# ----------------------------------------------------------------------
# 3. ONLY the card owner may press the buttons (no Admin bypass)
# ----------------------------------------------------------------------


def test_unauthorized_user_cannot_press_buttons(renv, monkeypatch):
    sid = "RC-AUTH"
    sheets = renv.install([_student(sid, "Bekzod 9256", 9_256_000)], [dict(OCT)])
    bot = LogBot()
    receipt = run(_submit(bot, sid, 425_000))
    before = run(database.get_payment_receipt(receipt["id"]))
    calls = len(bot.calls)
    for user in (STRANGER, TEACHER, ADMIN):
        for handler, data in ((H.cb_pay_ok, f"pay_ok:{receipt['id']}"), (H.cb_pay_no, f"pay_no:{receipt['id']}")):
            cb = CB(data, user, bot)
            run(handler(cb))
            assert cb.alerts == [("Faqat karta egasi (Karta Egasi) tasdiqlay oladi!", True)]
        assert run(R.confirm_receipt(bot, receipt["id"], user, "x"))["reason"] == "denied"
        assert run(R.reject_receipt(bot, receipt["id"], user, "x"))["reason"] == "denied"
    assert run(database.get_payment_receipt(receipt["id"])) == before and before["status"] == "pending"
    assert sheets.confirmed == [] and len(bot.calls) == calls
    # Not configured: nobody can confirm, not even an Admin.
    monkeypatch.setattr(config, "CARD_OWNER_ID", None)
    for user in (ADMIN, CARD_OWNER):
        cb = CB(f"pay_ok:{receipt['id']}", user, bot)
        run(H.cb_pay_ok(cb))
        assert "CARD_OWNER_ID" in cb.alerts[0][0] and cb.alerts[0][1] is True
    assert run(database.get_payment_receipt(receipt["id"])) == before


def test_trusted_actor_is_scoped_to_one_call(monkeypatch):
    monkeypatch.setattr(P, "_is_admin", AsyncMock(return_value=False))
    monkeypatch.setattr(P, "get_sheets_manager", lambda: SimpleNamespace(get_teacher_groups=lambda _u: []))
    assert not run(P._can_manage_group(CARD_OWNER, GROUP))
    with P.trusted_payment_actor(CARD_OWNER, "Karta egasi"):
        assert run(P._can_manage_group(CARD_OWNER, GROUP))
        assert not run(P._can_manage_group(STRANGER, GROUP))
    assert not run(P._can_manage_group(CARD_OWNER, GROUP))


# ----------------------------------------------------------------------
# 4. Double «✅ Pul tushdi» is idempotent
# ----------------------------------------------------------------------


def test_double_ok_click_is_idempotent(renv):
    sid = "RC-IDEM"
    sheets = renv.install([_student(sid, "Ulug'bek 9257", 9_257_000)], [dict(OCT), dict(NOV)])
    bot = LogBot()
    receipt = run(_submit(bot, sid, 425_000))
    cb1 = CB(f"pay_ok:{receipt['id']}", CARD_OWNER, bot)
    cb2 = CB(f"pay_ok:{receipt['id']}", CARD_OWNER, bot)

    async def both():
        await asyncio.gather(H.cb_pay_ok(cb1), H.cb_pay_ok(cb2))

    run(both())
    run(H.cb_pay_ok(CB(f"pay_ok:{receipt['id']}", CARD_OWNER, bot)))
    assert sheets.confirmed == ["OKTABR 2026 (Sikl #1)"]
    assert len(run(database.list_payment_history(sid))) == 1
    assert len(sheets.history_rows) == 1
    alerts = [a[0] for a in cb1.alerts + cb2.alerts]
    assert alerts.count("✅ Pul tushdi") == 1
    assert "Bu chek allaqachon ko‘rib chiqilgan." in alerts
    edits = bot.of("edit_message_caption")
    assert len(edits) == 1 and edits[0]["reply_markup"] is None
    assert "✅ Pul tushdi — tasdiqladi:" in edits[0]["caption"]
    assert edits[0]["message_id"] == receipt["log_message_id"] and edits[0]["chat_id"] == LOG_CHAT
    # A confirmed receipt can no longer be rejected.
    cb3 = CB(f"pay_no:{receipt['id']}", CARD_OWNER, bot)
    run(H.cb_pay_no(cb3))
    assert cb3.alerts[0][0] == "Bu chek allaqachon ko‘rib chiqilgan."


def test_reject_touches_nothing_and_alerts_admins(renv, monkeypatch):
    sid = "RC-NO"
    sheets = renv.install([_student(sid, "Shoxrux 9258", 9_258_000)], [dict(OCT), dict(NOV)])
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN, 9_258_500])
    bot = LogBot()
    receipt = run(_submit(bot, sid, 425_000))
    cb = CB(f"pay_no:{receipt['id']}", CARD_OWNER, bot)
    run(H.cb_pay_no(cb))
    assert sheets.confirmed == [] and run(database.list_payment_history(sid)) == []
    assert run(database.get_advance_balance(sid)) == 0
    edit = bot.of("edit_message_caption")[0]
    assert "❌ Pul tushmadi — rad etdi: Karta Egasi" in edit["caption"] and edit["reply_markup"] is None
    for admin in (ADMIN, 9_258_500):
        dm = bot.to(admin)
        assert dm and "Shoxrux 9258" in dm[0] and "OKTABR 2026 (Sikl #1)" in dm[0]
    assert run(database.get_payment_receipt(receipt["id"]))["status"] == "rejected"
    # Re-press after rejection: nothing happens.
    run(H.cb_pay_ok(CB(f"pay_ok:{receipt['id']}", CARD_OWNER, bot)))
    assert sheets.confirmed == []


# ----------------------------------------------------------------------
# 5. Overpayment -> advance -> auto-paid next cycle
# ----------------------------------------------------------------------


def test_overpayment_goes_to_advance_and_pays_next_cycle(renv):
    sid = "RC-ADV"
    sheets = renv.install([_student(sid, "Madina 9259", 9_259_000)], [dict(OCT), dict(NOV)])
    bot = LogBot()
    receipt = run(_submit(bot, sid, 3 * FEE))  # 2 open months + one month ahead
    assert len(receipt["target_items"]) == 2 and receipt["surplus"] == FEE
    res = run(R.confirm_receipt(bot, receipt["id"], CARD_OWNER, "Karta Egasi"))
    assert res["ok"] and res["applied"] == 2 * FEE and res["surplus"] == FEE
    assert sheets.confirmed == ["OKTABR 2026 (Sikl #1)", "NOYABR 2026 (Sikl #2)"]
    assert run(database.get_advance_balance(sid)) == FEE
    assert any("Avansga o‘tkazildi" in t for t in bot.to(9_259_001))

    # December's 1st lesson charges the new month -> paid from the advance.
    sheets.cycles.append(dict(DEC))
    student = sheets.get_student_by_id(sid)
    paid = run(R.apply_advance_on_new_cycle(
        bot, GROUP, DEC["cycle_title"], [{"student": student, "amount": FEE, "charged": True}]
    ))
    assert paid == [{"student_id": sid, "amount": FEE, "remaining": 0}]
    assert sheets.confirmed[-1] == "DEKABR 2026 (Sikl #3)"
    assert run(database.get_advance_balance(sid)) == 0
    for cid in (9_259_001, 9_259_002):
        notes = [t for t in bot.to(cid) if "Avans hisobidan to‘landi" in t]
        assert notes and "Qoldiq avans: <b>0 so'm</b>" in notes[-1].replace("\u00a0", " ")
    hist = run(database.list_payment_history(sid))
    assert hist[-1]["confirmed_by_role"] == R.ADVANCE_ACTOR_NAME


def test_advance_smaller_than_fee_is_kept(renv):
    sid = "RC-ADV2"
    sheets = renv.install([_student(sid, "Kamola 9260", 9_260_000)], [dict(OCT)])
    run(database.add_advance_balance(sid, 100_000))
    bot = LogBot()
    paid = run(R.apply_advance_on_new_cycle(
        bot, GROUP, OCT["cycle_title"],
        [{"student": sheets.get_student_by_id(sid), "amount": FEE, "charged": True}],
    ))
    assert paid == [] and sheets.confirmed == []
    assert run(database.get_advance_balance(sid)) == 100_000
    assert run(database.take_advance_balance(sid, FEE)) is None


def test_attendance_hooks_advance_after_cycle_fee():
    import inspect

    from app.handlers import attendance

    src = inspect.getsource(attendance)
    assert src.index("activate_cycle_fee_on_first_lesson(") < src.index("apply_advance_on_new_cycle(")


# ----------------------------------------------------------------------
# OCR parsing + handler wiring
# ----------------------------------------------------------------------


def test_ocr_parse_amount_date_and_old_flag():
    today = date(2026, 12, 21)
    r = parse_model_text('```json\n{"amount": "425 000", "date": "10.12.2026"}\n```', today=today)
    assert r == {"detected_amount": 425_000, "detected_date": "10.12.2026",
                 "payment_code": None, "is_old_date": True}
    r = parse_model_text('{"amount": 850000, "date": "2026-12-20"}', today=today)
    assert r["detected_amount"] == 850_000 and r["detected_date"] == "20.12.2026" and not r["is_old_date"]
    r = parse_model_text('{"amount": null, "date": "01.01.2030"}', today=today)
    assert r["detected_amount"] is None and r["detected_date"] is None
    assert parse_model_text("garbage", today=today)["detected_amount"] is None


def test_admin_card_and_family_view_have_receipt_button():
    from app.keyboards import student_actions_kb

    kb = student_actions_kb("RC-KB", "O'qiyapti", "latn", has_device=True)
    datas = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert "rcpt:start:RC-KB" in datas
    entry = H.entry_kb([{"Talaba_ID": "A1", "F.I.O.": "Ali"}, {"Talaba_ID": "B2", "F.I.O.": "Vali"}])
    assert [r[0].callback_data for r in entry.inline_keyboard] == ["rcpt:start:A1", "rcpt:start:B2"]


def test_receipts_router_runs_before_ai_media_router():
    import inspect

    import main

    src = inspect.getsource(main)
    assert src.index("dp.include_router(receipts_router)") < src.index("dp.include_router(ai_media_router)")


def test_config_optional_values_do_not_crash(monkeypatch):
    monkeypatch.setenv("PAYMENT_LOG_CHAT_ID", "")
    monkeypatch.setenv("CARD_OWNER_ID", "not-a-number")
    assert config._optional_int("PAYMENT_LOG_CHAT_ID") is None
    assert config._optional_int("CARD_OWNER_ID") is None
    monkeypatch.setenv("PAYMENT_LOG_THREAD_ID", "12")
    assert config._optional_int("PAYMENT_LOG_THREAD_ID") == 12
    monkeypatch.delenv("PAYMENT_LOG_AUTO_SEND", raising=False)
    assert config._env_bool("PAYMENT_LOG_AUTO_SEND", True) is True
    monkeypatch.setenv("PAYMENT_LOG_AUTO_SEND", "false")
    assert config._env_bool("PAYMENT_LOG_AUTO_SEND", True) is False


class Msg:
    def __init__(self, bot, user_id, photo=None, document=None, text=None):
        self.bot = bot
        self.from_user = SimpleNamespace(id=user_id, full_name="Ota Test")
        self.photo = photo
        self.document = document
        self.text = text
        self.answers: list[tuple[str, object]] = []
        self.edits: list[tuple[str, object]] = []

    async def answer(self, text, reply_markup=None, **_kw):
        self.answers.append((text, reply_markup))
        return SimpleNamespace(delete=AsyncMock())

    async def edit_text(self, text, reply_markup=None, **_kw):
        self.edits.append((text, reply_markup))

    async def edit_reply_markup(self, reply_markup=None, **_kw):
        self.edits.append(("", reply_markup))


def test_parent_flow_attach_choose_months_and_send(renv, monkeypatch):
    sid = "RC-FLOW"
    parent = 9_261_002
    renv.install([_student(sid, "Oybek 9261", 9_261_000)], [dict(OCT), dict(NOV)])
    bot = LogBot()

    async def fake_ocr(_bot, file_id, file_type, mime=""):
        assert file_id == "PH-BIG" and file_type == "photo"
        return {"detected_amount": None, "detected_date": "19.12.2026", "is_old_date": False}

    monkeypatch.setattr("app.services.receipt_ocr.extract_receipt", fake_ocr)
    state = FakeState()

    # A stranger may not start a receipt for this student.
    cb = CB(f"rcpt:start:{sid}", STRANGER, bot)
    cb.message = Msg(bot, STRANGER)
    run(H.cb_receipt_start(cb, state))
    assert cb.alerts[0][1] is True and state.state is None

    cb = CB(f"rcpt:start:{sid}", parent, bot)
    cb.message = Msg(bot, parent)
    run(H.cb_receipt_start(cb, state))
    assert state.state == "ReceiptStates:waiting_file"

    photo = [SimpleNamespace(file_id="PH-SMALL"), SimpleNamespace(file_id="PH-BIG")]
    msg = Msg(bot, parent, photo=photo)
    run(H.msg_receipt_file(msg, state))
    assert state.state == "ReceiptStates:waiting_amount"  # OCR could not read the sum

    msg = Msg(bot, parent, text="850 000")
    run(H.msg_receipt_amount(msg, state))
    assert state.state == "ReceiptStates:choosing_targets"
    text, kb = msg.answers[-1]
    rows = [[b.callback_data for b in r] for r in kb.inline_keyboard]
    assert rows[0] == ["rcpt:tg:0"] and rows[1] == ["rcpt:tg:1"]
    assert all(b.text.startswith("☑️") for r in kb.inline_keyboard[:2] for b in r)
    assert "mos kelmadi" not in text.lower()

    # Untick November -> only October stays selected (FIFO prefix).
    cb = CB("rcpt:tg:1", parent, bot)
    cb.message = Msg(bot, parent)
    run(H.cb_receipt_toggle(cb, state))
    marks = [r[0].text[:2] for r in cb.message.edits[-1][1].inline_keyboard[:2]]
    assert marks[0].startswith("☑") and marks[1].startswith("⬜")
    assert "Avansga" in cb.message.edits[-1][0]  # 850,000 - 425,000

    cb = CB("rcpt:send", parent, bot)
    cb.message = Msg(bot, parent)
    run(H.cb_receipt_send(cb, state))
    assert state.state is None
    receipts = bot.of("send_photo")
    assert len(receipts) == 1 and receipts[0]["photo"] == "PH-BIG"
    assert "Kiritilgan summa: <b>850,000 so'm</b>" in receipts[0]["caption"]
    rid = int(receipts[0]["reply_markup"].inline_keyboard[0][0].callback_data.split(":")[1])
    stored = run(database.get_payment_receipt(rid))
    assert stored["receipt_file_id"] == "PH-BIG" and stored["receipt_file_type"] == "photo"
    assert [t["cycle_title"] for t in stored["target_items"]] == ["OKTABR 2026 (Sikl #1)"]
    assert stored["surplus"] == 425_000 and stored["amount"] == 850_000
    assert "Chek yuborildi" in cb.message.answers[-1][0]
