"""
Who is a receipt for? Every student tied to the account counts, in any open
role; a receipt is posted without a question only when it can be for exactly
one person and the sender is not staff.
"""

import pytest

from app import database
from app.handlers import payments as P
from app.handlers import receipts as H
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import ADMIN, GROUP, TEACHER, penv  # noqa: F401
from tests.test_payment_receipts_cheklar import CARD_OWNER, OCT, STRANGER, _db, renv  # noqa: F401
from tests.test_receipt_auto_forward_and_family import (  # noqa: F401
    PARENT, SENT, STUDENT, fam, last_text, posts, receipt_id, send_to_picker,
)
from tests.test_receipt_direct_and_cheklar_errors import ApiBot, datas, last_kb, media, push, run, tap

ATTACH = "📎 Chek biriktirish"


@pytest.fixture
def world(fam):  # noqa: F811
    """install(n) + link(sid, uid): 🔗 Ota–Bola link; people(sid, **columns)."""
    linked = []

    def link(sid, uid, relation="father"):
        row = run(database.add_family_link(sid, uid, relation, student_name=sid, group_name=GROUP))
        linked.append(row["id"])

    fam.link = link
    yield fam
    for link_id in linked:
        run(database.delete_family_link(link_id))


def labels(bot):
    return [r[0].text for r in last_kb(bot).inline_keyboard]


def lone(sheets, sid, uid=None, column="Talaba_Chat_ID"):
    """Makes `uid` the only account of this student."""
    sheets.students[sid].update({"Talaba_Chat_ID": "", "Otasi_Chat_ID": "", "Onasi_Chat_ID": "", "OtaOna_Chat_ID": ""})
    if uid:
        sheets.students[sid][column] = str(uid)


# ---------------------------------------------------------------- Case A


@pytest.mark.parametrize("column", ["Talaba_Chat_ID", "Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"])
def test_a_exactly_one_person_is_forwarded_at_once(world, column):
    sheets = world.install(2)
    lone(sheets, "FM-1", 9_290_001, column)
    lone(sheets, "FM-2")
    bot = ApiBot()
    push(bot, FakeState(), media(bot, 9_290_001))
    assert len(posts(bot)) == 1 and f"tg://user?id={CARD_OWNER}" in posts(bot)[0].caption
    text = last_text(bot)
    assert text.startswith(SENT) and all(x in text for x in ("Bola 1", GROUP, "500,000", "OKTABR 2026"))


def test_a_only_a_family_linked_relative(world):
    sheets = world.install(1)
    lone(sheets, "FM-1")
    world.link("FM-1", 9_290_002)
    bot = ApiBot()
    push(bot, FakeState(), media(bot, 9_290_002))
    assert len(posts(bot)) == 1 and "Bola 1" in posts(bot)[0].caption


def test_same_student_linked_twice_is_one_person(world):
    sheets = world.install(1)
    sheets.students["FM-1"].update({"Onasi_Chat_ID": str(PARENT), "OtaOna_Chat_ID": str(PARENT)})
    world.link("FM-1", PARENT)
    bot = ApiBot()
    push(bot, FakeState(), media(bot, PARENT))
    assert len(posts(bot)) == 1


# ---------------------------------------------------------------- Case B


@pytest.mark.parametrize("via_link", [True, False])
def test_b_student_with_a_relative_is_asked(world, via_link):
    sheets = world.install(2)
    lone(sheets, "FM-1", STUDENT)
    lone(sheets, "FM-2", None if via_link else STUDENT, "Otasi_Chat_ID")
    if via_link:
        world.link("FM-2", STUDENT)
    world.read["detected_amount"] = 900_000  # less than a month for both
    bot, state = ApiBot(), FakeState()
    source = send_to_picker(bot, state, uid=STUDENT)
    assert not posts(bot) and "Kim uchun to‘lov qilyapsiz?" in last_text(bot)
    assert labels(bot) == ["🙋 O‘zim uchun (Bola 1)", f"👤 Bola 2 ({GROUP})",
                           "👨‍👩‍👧‍👦 Barchasi uchun (2 kishi)", "❌ Bekor qilish"]
    H._READ_CACHE.clear()
    world.read["detected_amount"] = 1_000_000
    tap(bot, state, STUDENT, "rcpt:fam:all", source=source)
    assert len(posts(bot)) == 1 and "Bola 1" in posts(bot)[0].caption and "Bola 2" in posts(bot)[0].caption
    rid = receipt_id(posts(bot)[0])
    for uid in (ADMIN, STUDENT, STRANGER):
        tap(bot, state, uid, f"pay_ok:{rid}")
        tap(bot, state, uid, f"pay_no:{rid}")
        assert bot.of("AnswerCallbackQuery")[-1].show_alert is True
    assert sheets.paid == [] and run(database.get_payment_receipt(rid))["status"] == "pending"
    tap(bot, state, CARD_OWNER, f"pay_ok:{rid}")
    assert sheets.paid == [("FM-1", OCT["cycle_title"]), ("FM-2", OCT["cycle_title"])]


def test_b_relative_choice_never_touches_the_sender(world):
    sheets = world.install(2)
    lone(sheets, "FM-1", STUDENT)
    lone(sheets, "FM-2")
    world.link("FM-2", STUDENT)
    bot, state = ApiBot(), FakeState()
    source = send_to_picker(bot, state, uid=STUDENT)
    tap(bot, state, STUDENT, "rcpt:fam:FM-2", source=source)
    assert "Bola 2" in posts(bot)[0].caption and "Bola 1" not in posts(bot)[0].caption
    tap(bot, state, CARD_OWNER, f"pay_ok:{receipt_id(posts(bot)[0])}")
    assert sheets.paid == [("FM-2", OCT["cycle_title"])]


def test_b_same_amount_same_day_for_two_children_is_not_a_duplicate(world):
    world.install(2)
    bot, state = ApiBot(), FakeState()
    tap(bot, state, PARENT, "rcpt:fam:FM-1", source=send_to_picker(bot, state, pdf="A"))
    source = send_to_picker(bot, state, pdf="B", mid=11)
    assert "hozir tekshirilmoqda" not in last_text(bot)
    tap(bot, state, PARENT, "rcpt:fam:FM-2", source=source)
    assert len(posts(bot)) == 2
    tap(bot, state, PARENT, "rcpt:fam:FM-1", source=send_to_picker(bot, state, pdf="C", mid=12))
    assert len(posts(bot)) == 2 and "hozir tekshirilmoqda" in last_text(bot)


def test_b_one_student_in_two_groups_is_not_several_people(world):
    sheets = world.install(2)
    for sid in ("FM-1", "FM-2"):
        lone(sheets, sid, STUDENT)
    sheets.students["FM-2"].update({"F.I.O.": "Bola 1", "Guruh": "Boshqa"})
    bot = ApiBot()
    push(bot, FakeState(), media(bot, STUDENT))
    assert not posts(bot)
    assert labels(bot) == [f"🙋 O‘zim uchun (Bola 1, {GROUP})", "🙋 O‘zim uchun (Bola 1, Boshqa)",
                           "📚 Barcha guruhlarim uchun", "❌ Bekor qilish"]


def test_former_student_is_not_offered(world):
    sheets = world.install(2)
    lone(sheets, "FM-1", STUDENT)
    lone(sheets, "FM-2", STUDENT, "Otasi_Chat_ID")
    sheets.students["FM-1"]["Status"] = "Ketgan"
    bot = ApiBot()
    push(bot, FakeState(), media(bot, STUDENT))
    assert len(posts(bot)) == 1 and "Bola 2" in posts(bot)[0].caption


# ---------------------------------------------------------------- Case C / D


@pytest.mark.parametrize("uid", [ADMIN, TEACHER])
@pytest.mark.parametrize("column,label", [
    ("Talaba_Chat_ID", "🙋 O‘zim uchun (Bola 1)"), ("Otasi_Chat_ID", f"👤 Bola 1 ({GROUP})"),
])
def test_c_staff_with_one_linked_person_is_asked(world, uid, column, label):
    sheets = world.install(2)
    lone(sheets, "FM-1", uid, column)
    lone(sheets, "FM-2")
    bot, state = ApiBot(), FakeState()
    source = send_to_picker(bot, state, uid=uid)
    assert not posts(bot) and labels(bot) == [label, "🏫 Boshqa talaba uchun", "❌ Bekor qilish"]
    tap(bot, state, uid, "rcpt:other", source=source)
    assert datas(last_kb(bot)) == [f"rcpt:grp:{GROUP}", "rcpt:menu", "rcpt:cancel"]
    tap(bot, state, uid, f"rcpt:grp:{GROUP}", source=source)
    tap(bot, state, uid, "rcpt:stu:FM-2", source=source)
    assert "OKTABR 2026" in posts(bot)[0].caption  # no "which month?" question
    assert "Bola 2" in posts(bot)[0].caption and "Bola 1" not in posts(bot)[0].caption


def test_c_staff_with_several_people_and_linked_choice(world):
    world.install(2)
    world.link("FM-1", ADMIN)
    world.link("FM-2", ADMIN)
    bot, state = ApiBot(), FakeState()
    source = send_to_picker(bot, state, uid=ADMIN)
    assert datas(last_kb(bot)) == ["rcpt:fam:FM-1", "rcpt:fam:FM-2", "rcpt:fam:all", "rcpt:other", "rcpt:cancel"]
    tap(bot, state, ADMIN, "rcpt:fam:FM-2", source=source)
    assert len(posts(bot)) == 1 and "Bola 2" in posts(bot)[0].caption


def test_d_staff_duplicate_is_reported_before_choosing(world):
    world.install(1)
    world.read["payment_code"] = "PAY77777"
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, PARENT, pdf="A"))
    push(bot, state, media(bot, ADMIN, pdf="B", mid=11))
    assert len(posts(bot)) == 1 and "hozir tekshirilmoqda" in last_text(bot)


# ---------------------------------------------------------------- Case E / failures


def test_e_unlinked_user_is_refused(world):
    world.install(2)
    bot, state = ApiBot(), FakeState()
    source = send_to_picker(bot, state, uid=STRANGER)
    assert "ulanmagan" in last_text(bot)
    for data in ("rcpt:fam:all", "rcpt:fam:FM-1", "rcpt:other", "rcpt:menu", f"rcpt:grp:{GROUP}", "rcpt:start:FM-1"):
        tap(bot, state, STRANGER, data, source=source)
    assert not posts(bot) and state.state is None


def test_failed_relative_lookup_never_becomes_a_guess(world, monkeypatch):
    world.install(1)

    async def broken(_uid):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(database, "get_family_links_for_target", broken)
    bot = ApiBot()
    with pytest.raises(RuntimeError):
        push(bot, FakeState(), media(bot, STUDENT))
    assert not posts(bot)


# ---------------------------------------------------------------- 📎 Chek biriktirish


def test_menu_button_follows_the_same_matrix(world):
    world.install(2)
    bot, state = ApiBot(), FakeState()
    push(bot, state, media(bot, PARENT, text=ATTACH))
    assert datas(last_kb(bot)) == ["rcpt:fam:FM-1", "rcpt:fam:FM-2", "rcpt:fam:all", "rcpt:cancel"]
    tap(bot, state, PARENT, "rcpt:fam:all")
    assert state.state == "ReceiptStates:waiting_file" and "Bola 1, Bola 2" in last_text(bot)
    push(bot, state, media(bot, PARENT))
    assert state.state is None and len(posts(bot)) == 1 and "2 kishi uchun" in posts(bot)[0].caption
    assert "Bola 1" in posts(bot)[0].caption and "Bola 2" in posts(bot)[0].caption

    push(bot, state, media(bot, STUDENT, text=ATTACH))  # one person: straight to the file
    assert state.state == "ReceiptStates:waiting_file" and "Bola 1" in last_text(bot)


def test_payments_view_names_every_person(world):
    sheets = world.install(2)
    lone(sheets, "FM-1", STUDENT)
    lone(sheets, "FM-2")
    world.link("FM-2", STUDENT)
    bot = ApiBot()
    run(P._send_receipt_entry(media(bot, STUDENT, text="x"), [sheets.students["FM-1"]], "latn"))
    assert datas(last_kb(bot)) == ["rcpt:hint", "rcpt:start:FM-1", "rcpt:start:FM-2", "rcpt:fam:all"]
    assert "Bola 1" in labels(bot)[1] and "Bola 2" in labels(bot)[2]
    assert run(H.can_submit(STUDENT, sheets.students["FM-2"])) and not run(H.can_submit(STRANGER, sheets.students["FM-2"]))
