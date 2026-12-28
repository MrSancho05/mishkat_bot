"""
Receipts of linked families go straight to the card owner: 1 student / 1 child
at once, 2+ children through «Barchasi uchun» (one combined receipt)
or one child; duplicates, unlinked accounts and interrupted confirmations.
"""

from types import SimpleNamespace

import aiosqlite
import pytest
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.exceptions import TelegramBadRequest

from app import config, database
from app.handlers import payments as P
from app.handlers import receipts as H
from app.services import payment_receipts as R
from app.services import receipt_gate
from app.services.receipt_ocr import parse_model_text
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import (  # noqa: F401  (fixture)
    ADMIN, GROUP, TEACHER, SpanSheets, penv,
)
from tests.test_payment_receipts_cheklar import (  # noqa: F401  (fixtures)
    _db, CARD_OWNER, LOG_CHAT, NOV, OCT, STRANGER, renv,
)
from tests.test_receipt_direct_and_cheklar_errors import ApiBot, datas, last_kb, media, push, run, tap

PARENT, STUDENT = 9_280_002, 9_280_001
FEE = 500_000
SENT = ("✅ Chekingiz qabul qilindi va tasdiqlash uchun mas'ul xodimga yuborildi. "
        "Tasdiqlangach, sizga xabar beramiz.")


class FamilySheets(SpanSheets):
    """Every student has their own cycles."""

    def __init__(self, students, months):
        super().__init__(students, [], fee=str(FEE), teacher_cid=TEACHER)
        self.by = {s["Talaba_ID"]: [dict(c) for c in months] for s in students}
        self.paid, self.fail_for = [], None

    async def a_confirm_student_payment(self, student_id, group_name, cycle_title):
        if student_id == self.fail_for:
            raise RuntimeError("Sheets quota")
        for cycle in self.by[student_id]:
            if cycle["cycle_title"] == cycle_title:
                cycle["is_paid"] = True
        self.paid.append((student_id, cycle_title))
        return True

    def get_unpaid_cycles_for_students(self, students):
        return {
            s["Talaba_ID"]: [
                {"title": c["cycle_title"], "cycle_number": c["cycle_number"], "dates": [], "date_strs": [],
                 "lesson_count": 12, "payment_status": ""}
                for c in self.by[s["Talaba_ID"]] if not c["is_paid"]
            ] for s in students
        }

    def get_teacher_groups(self, uid):
        return [self._group()] if int(uid) == TEACHER else []


@pytest.fixture
def fam(renv, monkeypatch):  # noqa: F811
    H._READ_CACHE.clear()
    H._SEEN_ALBUMS.clear()
    receipt_gate.reset()
    out = SimpleNamespace(read={"detected_amount": FEE, "detected_date": "22.12.2026", "is_old_date": False,
                                "payment_code": None}, reads=0)

    async def ocr(_bot, _fid, _kind, mime=""):
        out.reads += 1
        return {"document_type": "bank_transfer", "confidence": 0.97, "reason": "test", **out.read}

    async def wipe():
        async with aiosqlite.connect(database.DB_PATH) as db:
            await db.execute("DELETE FROM student_advance;")
            await db.commit()

    def install(n, months=(OCT, NOV), **extra):
        run(wipe())
        students = [
            {"Talaba_ID": f"FM-{i}", "F.I.O.": f"Bola {i}", "Guruh": GROUP, "Qarzdor_Oylar": "",
             "Status": "O'qiyapti", "Talaba_Chat_ID": str(STUDENT) if i == 1 else "",
             "Otasi_Chat_ID": str(PARENT), **extra}
            for i in range(1, n + 1)
        ]
        sheets = FamilySheets(students, months)
        renv.install(students)
        for mod in (P, renv.S):
            monkeypatch.setattr(mod, "get_sheets_manager", lambda: sheets)
        monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sheets)
        monkeypatch.setattr(P, "_fetch_full_cycle_history_sync", lambda _g, s: [dict(c) for c in sheets.by[s]])
        return sheets

    monkeypatch.setattr("app.services.receipt_ocr.extract_receipt", ocr)
    out.install = install
    return out


def posts(bot):
    return bot.of("SendPhoto", LOG_CHAT) + bot.of("SendDocument", LOG_CHAT)


def last_text(bot):
    return next(m.text for m in reversed(bot.calls) if type(m).__name__ in {"EditMessageText", "SendMessage"})


def receipt_id(post):
    return int(post.reply_markup.inline_keyboard[0][0].callback_data.split(":")[1])


def send_to_picker(bot, state, uid=PARENT, pdf="F1", mid=10):
    source = media(bot, uid, pdf=pdf, mid=mid)
    push(bot, state, source)
    return source


# ---------------------------------------------------------------- one student / one child


@pytest.mark.parametrize("uid", [STUDENT, PARENT])
@pytest.mark.parametrize("pdf", [None, "PDF-7"])
def test_single_student_is_forwarded_at_once(fam, uid, pdf):
    sheets = fam.install(1)
    fam.read["payment_code"] = "BP12345"
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, uid, pdf=pdf))
    assert len(posts(bot)) == 1 and state.state is None
    post = posts(bot)[0]
    assert len(post.caption) < 1024 and f'tg://user?id={CARD_OWNER}' in post.caption
    closing = post.caption.split("📉")[0]
    assert "Bola 1" in post.caption and "OKTABR 2026" in closing and "NOYABR" not in closing
    assert "BP12345" not in post.caption and "kodi" not in post.caption
    assert [b.text for b in post.reply_markup.inline_keyboard[0]] == ["✅ Pul tushdi", "❌ Pul tushmadi"]
    text = last_text(bot)
    assert text.startswith(SENT) and "Bola 1" in text and "500,000" in text and "OKTABR 2026" in text
    assert not bot.of("SendMessage", ADMIN) and not bot.of("SendMessage", TEACHER)
    stored = run(database.get_payment_receipt(receipt_id(post)))
    assert stored["payment_code"] == "BP12345" and stored["receipt_file_id"] == (pdf or "BIG")
    assert run(R.confirm_receipt(bot, stored["id"], CARD_OWNER, "Egasi"))["ok"]
    assert sheets.paid == [("FM-1", OCT["cycle_title"])]


def test_unreadable_receipt_asks_once_and_may_be_sent_without_the_sum(fam):
    fam.install(1)
    fam.read = {}
    bot = ApiBot()
    state = FakeState()
    push(bot, state, media(bot, PARENT))
    assert not posts(bot) and datas(last_kb(bot)) == ["rcpt:skipamt", "rcpt:cancel"]
    tap(bot, state, PARENT, "rcpt:skipamt", prompt_mid=state.data["rcpt_view"])
    cap = posts(bot)[0].caption
    assert "aniqlanmadi" in cap and "eng eski 1 oy" in cap and "Kiritilgan" not in cap and "OKTABR" in cap


def test_unreadable_receipt_without_debt_asks_the_amount(fam):
    fam.install(1, months=())
    fam.read = {}
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, PARENT))
    assert not posts(bot) and state.state == "ReceiptStates:waiting_amount"
    push(bot, state, media(bot, PARENT, text="500000"))
    assert state.state is None and "Avansga: <b>+500,000" in posts(bot)[0].caption


def test_open_form_is_left_alone_by_a_single_students_receipt(fam):
    fam.install(1)
    bot, state = ApiBot(), FakeState({"k": 1}, "ProfileEditStates:sharing_phone")
    push(bot, state, media(bot, PARENT))
    assert len(posts(bot)) == 1 and state.data == {"k": 1}
    assert state.state == "ProfileEditStates:sharing_phone"


def test_failed_delivery_tells_parent_and_admin_and_resend_works(fam):
    fam.install(1)
    bot = ApiBot(lambda m: TelegramBadRequest(method=m, message="Bad Request: message thread not found")
                 if getattr(m, "chat_id", None) == LOG_CHAT else None)
    push(bot, FakeState(), media(bot, PARENT))
    assert "yuborib bo‘lmadi" in last_text(bot)
    assert "message thread not found" in bot.of("SendMessage", ADMIN)[0].text
    # The same receipt again is a retry of the undelivered one, not a duplicate.
    bot.fail, bot.calls = None, []
    push(bot, FakeState(), media(bot, PARENT, mid=11))
    assert len(posts(bot)) == 1 and last_text(bot).startswith(SENT)


# ---------------------------------------------------------------- staff / unlinked


@pytest.mark.parametrize("uid", [ADMIN, TEACHER])
def test_staff_always_pick_group_and_student(fam, uid):
    fam.install(1)
    bot = ApiBot()
    push(bot, FakeState(), media(bot, uid))
    assert not posts(bot) and datas(last_kb(bot)) == [f"rcpt:grp:{GROUP}", "rcpt:cancel"]


def test_unlinked_account_is_refused(fam):
    fam.install(3)
    bot, state = ApiBot(), FakeState()
    source = media(bot, STRANGER)
    push(bot, state, source)
    assert not posts(bot) and "ulanmagan" in last_text(bot) and fam.reads == 0
    for data in ("rcpt:fam:all", "rcpt:fam:FM-1", "rcpt:stu:FM-1"):
        tap(bot, state, STRANGER, data, source=source)
    assert not posts(bot) and state.state is None
    form = FakeState(state="GuestLeadStates:sharing_phone")
    assert push(ApiBot(), form, media(bot, STRANGER)) is UNHANDLED


# ---------------------------------------------------------------- several children


def test_three_children_one_combined_receipt(fam):
    sheets = fam.install(3)
    fam.read["detected_amount"] = 1_500_000
    bot, state = ApiBot(), FakeState()
    send_to_picker(bot, state)  # one month of everybody: nothing to ask
    assert "Kim uchun" not in last_text(bot) and last_text(bot).startswith(SENT)
    assert len(posts(bot)) == 1 and fam.reads == 1
    cap = posts(bot)[0].caption
    assert len(cap) < 1024 and "3 kishi uchun" in cap and cap.count("OKTABR 2026") == 3
    for i in (1, 2, 3):
        assert f"<code>Bola {i}</code> — <b>{GROUP}</b>" in cap
    rid = receipt_id(posts(bot)[0])

    tap(bot, state, ADMIN, f"pay_ok:{rid}")
    assert sheets.paid == [] and "Faqat karta egasi" in bot.of("AnswerCallbackQuery")[-1].text
    tap(bot, state, CARD_OWNER, f"pay_ok:{rid}")
    tap(bot, state, CARD_OWNER, f"pay_ok:{rid}")
    assert sheets.paid == [(f"FM-{i}", OCT["cycle_title"]) for i in (1, 2, 3)]
    for i in (1, 2, 3):
        history = run(database.list_payment_history(f"FM-{i}"))
        assert [h["amount"] for h in history][-1] == FEE
        assert run(database.get_advance_balance(f"FM-{i}")) == 0
        assert any(f"Bola {i}" in m.text for m in bot.of("SendMessage", PARENT))
    edits = bot.of("EditMessageCaption")
    assert len(edits) == 1 and "✅ Pul tushdi — tasdiqladi" in edits[0].caption and edits[0].reply_markup is None


def test_one_child_of_several(fam):
    sheets = fam.install(3)
    bot, state = ApiBot(), FakeState()
    source = send_to_picker(bot, state)
    assert "to‘g‘ri keladi" not in last_text(bot)
    tap(bot, state, PARENT, "rcpt:fam:FM-2", source=source)
    assert "Bola 2" in posts(bot)[0].caption and "Bola 1" not in posts(bot)[0].caption
    tap(bot, state, CARD_OWNER, f"pay_ok:{receipt_id(posts(bot)[0])}")
    assert sheets.paid == [("FM-2", OCT["cycle_title"])]


def test_interrupted_combined_confirmation_continues_without_double_payment(fam):
    sheets = fam.install(3)
    fam.read["detected_amount"] = 1_500_000
    bot, state = ApiBot(), FakeState()
    tap(bot, state, PARENT, "rcpt:fam:all", source=send_to_picker(bot, state))
    rid = receipt_id(posts(bot)[0])
    sheets.fail_for = "FM-2"
    tap(bot, state, CARD_OWNER, f"pay_ok:{rid}")
    assert "1/3" in bot.of("AnswerCallbackQuery")[-1].text and not bot.of("EditMessageCaption")
    # Money is already written for one child: it cannot be rejected any more.
    tap(bot, state, CARD_OWNER, f"pay_no:{rid}")
    assert run(database.get_payment_receipt(rid))["status"] == "pending"
    sheets.fail_for = None
    tap(bot, state, CARD_OWNER, f"pay_ok:{rid}")
    assert sorted(sheets.paid) == [(f"FM-{i}", OCT["cycle_title"]) for i in (1, 2, 3)]
    assert run(database.get_payment_receipt(rid))["status"] == "confirmed"
    assert all(run(database.get_advance_balance(f"FM-{i}")) == 0 for i in (1, 2, 3))


def test_only_payable_children_are_offered(fam):
    sheets = fam.install(3)
    sheets.students["FM-3"].update({"Status": "Ketgan"})
    sheets.students["FM-2"].update({"Status": "Ketgan", "Qarzdor_Oylar": OCT["cycle_title"]})
    bot = ApiBot()
    push(bot, FakeState(), media(bot, PARENT))
    assert datas(last_kb(bot)) == ["rcpt:fam:FM-1", "rcpt:fam:FM-2", "rcpt:fam:all", "rcpt:cancel"]


def _entry(sid, *dues, fee=500):
    return {"student_id": sid, "fee": fee * 1000,
            "items": [{"key": f"{sid}{i}", "due": d * 1000} for i, d in enumerate(dues)]}


@pytest.mark.parametrize("amount,expected", [
    (None, [(500, 0, 1), (400, 0, 1)]),           # unreadable: the oldest month of each
    (900, [(500, 0, 1), (400, 0, 1)]),            # everyone's oldest month before any 2nd month
    (1_400, [(1_000, 0, 2), (400, 0, 1)]),        # then the 2nd month
    (600, [(500, 0, 1), (100, 0, 1)]),            # not enough: the last one is partial
    (2_600, [(1_700, 700, 2), (900, 500, 1)]),  # debts closed: one fee of advance per child in turn
])
def test_allocation(amount, expected):
    got = R.allocate_children([_entry("A", 500, 500), _entry("B", 400)], amount and amount * 1000)
    assert [(c["amount"] // 1000, c["surplus"] // 1000, len(c["targets"])) for c in got] == expected


def test_combined_caption_lists_every_child_under_limit():
    children = [{
        "student_id": f"S{i}", "student_name": f"Abdurahmonova Muhlisaxon {i}", "group_name": f"Ingliz tili B{i}",
        "amount": 1_000_000, "surplus": 100_000,
        "targets": [{"label": f"OKTABR 2026 (Sikl #{i})", "due": 900_000, "start": "15.10.2026", "end": "11.11.2026"}],
    } for i in range(4)]
    cap = R.build_caption({"children": children, "amount": 4_000_000, "submitted_by_name": "Ota"}, suffix="✅ x")
    assert len(cap) < 1024 and cap.endswith("✅ x") and cap.count("<b>") == cap.count("</b>")
    assert all(f"Muhlisaxon {i}" in cap and f"Sikl #{i}" in cap for i in range(4))


# ---------------------------------------------------------------- duplicates


def test_duplicate_guard(fam):
    fam.install(1)
    fam.read["payment_code"] = "PAY00001"
    bot = ApiBot()

    def send(pdf, **read):
        fam.read.update(read)
        push(bot, FakeState(), media(bot, PARENT, pdf=pdf))
        return len(posts(bot)), "Bu chek hozir tekshirilmoqda" in last_text(bot)

    assert send("A") == (1, False)
    assert send("B", detected_amount=600_000, detected_date="23.12.2026") == (1, True)  # same code
    assert send("A") == (1, True)  # the very same file
    # Same student + amount + date: blocked without a code, allowed with a different one.
    assert send("C", payment_code=None, detected_amount=FEE, detected_date="22.12.2026") == (1, True)
    assert send("D", payment_code="PAY00002") == (2, False)
    # Rejected by the card owner -> it may be sent again.
    rid = receipt_id(posts(bot)[1])
    assert run(R.reject_receipt(bot, rid, CARD_OWNER, "Egasi"))["ok"]
    assert send("E", payment_code="PAY00002") == (3, False)


def test_duplicate_is_reported_before_children_or_months_are_chosen(fam):
    fam.install(3)
    fam.read["payment_code"] = "PAY00003"
    bot, state = ApiBot(), FakeState()
    tap(bot, state, PARENT, "rcpt:fam:FM-1", source=send_to_picker(bot, state))
    send_to_picker(bot, state, pdf="F2", mid=11)
    assert "hozir tekshirilmoqda" in last_text(bot)
    tap(bot, state, ADMIN, "rcpt:stu:FM-2", source=media(bot, ADMIN, pdf="F3"))
    assert "hozir tekshirilmoqda" in last_text(bot) and state.state is None and len(posts(bot)) == 1


def test_simultaneous_copies_post_once(fam):
    import asyncio

    fam.install(1)
    bot = ApiBot()

    async def both():
        await asyncio.gather(*(
            H.router.propagate_event("message", media(bot, PARENT, pdf="Z", mid=m), state=FakeState(),
                                     raw_state=None, bot=bot) for m in (1, 2, 3)))

    run(both())
    assert len(posts(bot)) == 1


@pytest.mark.parametrize("raw,code", [
    ('"1234-5678 90"', "1234567890"), ("987654321", "987654321"), ("null", None), ('"12"', None),
    ('"8600 1234 5678 9012"', None), ('"8600 **** 9012"', None), ('"+998 90 123 45 67"', None),
])
def test_payment_code_parsing(raw, code):
    assert parse_model_text('{"amount_uzs": 5000, "receipt_date": null, "transaction_id": %s}' % raw)["payment_code"] == code


def test_existing_database_gets_new_columns(tmp_path, monkeypatch):
    path = str(tmp_path / "old.db")
    monkeypatch.setattr(database, "DB_PATH", path)

    async def scenario():
        async with aiosqlite.connect(path) as db:
            await db.execute(database._RECEIPT_TABLES_SQL[0])
            await db.execute("INSERT INTO payment_receipts (student_id, student_name, amount, created_at) "
                             "VALUES ('OLD', 'Eski', 5000, 'x');")
            await db.commit()
        return await database.get_payment_receipt(1)

    row = run(scenario())
    assert row["children"] == [] and row["payment_code"] == ""
    assert R.receipt_children(row)[0]["student_id"] == "OLD"


def test_check_log_warns_without_card_owner(fam, monkeypatch):
    monkeypatch.setattr(config, "CARD_OWNER_ID", None)
    ok, report = run(R.test_log_destination(ApiBot()))
    assert ok and "CARD_OWNER_ID" in report


def test_caption_hides_the_payment_code_and_keeps_every_other_line():
    receipt = {
        "amount": FEE, "detected_amount": FEE, "detected_date": "22.12.2026", "payment_code": "49C4781BC83C461B",
        "student_id": "FM-1", "student_name": "Bola 1", "group_name": GROUP, "submitted_by_name": "Ota Ona",
        "children": [],
    }
    caption = R.build_caption(receipt)
    assert "To‘lov kodi" not in caption and "To'lov kodi" not in caption and "49C4781BC83C461B" not in caption
    for part in ("Yangi to‘lov cheki", "Bola 1", GROUP, "Chekdagi summa", "Chek sanasi", "22.12.2026",
                 R.tx("targets"), R.tx("sender", name="Ota Ona"), R.tx("note")):
        assert part in caption, part
    assert [b.text for b in R.decision_kb(1).inline_keyboard[0]] == ["✅ Pul tushdi", "❌ Pul tushmadi"]
