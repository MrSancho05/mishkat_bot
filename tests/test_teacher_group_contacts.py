"""👥 Guruhlarim: one button per group, that group's student contacts only."""

import re

import pytest

from app import database
from app.handlers import hubs
from app.middlewares import TOAST_ONLY_PREFIXES
from app.services import observers
from app.services import teacher_contacts as C
from tests.test_app_navigation import (  # noqa: F401
    ADMIN, STUDENTS, TEACHER, StubSheets, app_env, run, say, tap,
)
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_receipt_direct_and_cheklar_errors import ApiBot

OTHER = 9_770_099
KIDS, ARAB = "Kids mishkat", "Arab tili 1"


@pytest.fixture
def roster(app_env, monkeypatch):  # noqa: F811
    students = [dict(s) for s in STUDENTS]
    students.append({"Talaba_ID": "Z1", "F.I.O.": "Zaxira Bola", "Guruh": KIDS, "Status": "O'qimayapti"})
    monkeypatch.setattr(
        StubSheets, "get_all_students",
        lambda self, group_name=None, active_only=False, **_k: [
            dict(s) for s in students
            if group_name in (None, s["Guruh"]) and (not active_only or s["Status"] == "O'qiyapti")
        ],
    )
    run(database.upsert_user(OTHER, "teacher", "Boshqa Ustoz"))
    return students


def press(bot, uid, data):
    tap(bot, FakeState(), uid, data, mid=55)


def card(bot):
    return next(m for m in reversed(bot.calls) if type(m).__name__ == "EditMessageText")


def buttons(msg):
    return [b for row in msg.reply_markup.inline_keyboard for b in row]


def key(name):
    return f"tch_grp:{C.group_key(name)}"


def test_overview_has_one_button_per_group_and_no_students(roster):
    bot = ApiBot()
    say(bot, FakeState(), TEACHER, "👥 Guruhlarim")
    msg = card(bot)
    labels = {b.text: b.callback_data for b in buttons(msg) if b.callback_data.startswith("tch_grp:")}
    assert labels == {f"📚 {KIDS} (2)": key(KIDS), f"📚 {ARAB} (1)": key(ARAB)}
    assert all(len(d.encode()) <= 64 for d in labels.values())
    assert KIDS in msg.text and "Ali Valiyev" not in msg.text and "+998" not in msg.text


def test_one_group_only_with_contacts_and_fallbacks(roster):
    roster[1].update({"F.I.O.": "Ali <Valiyev>", "Talaba_TG": "ali_v", "Onasi_FIO": "Onasi Opa", "Onasi_Tel": ""})
    roster.append({"Talaba_ID": "N1", "F.I.O.": "Bekzod", "Guruh": KIDS, "Status": "O'qiyapti",
                   "Qarzdor_Oylar": "Sentabr"})
    bot = ApiBot()
    press(bot, TEACHER, key(KIDS))
    msg = card(bot)
    text = msg.text
    assert msg.message_id == 55 and f"<b>{KIDS}</b>" in text and "3 ta talaba" in text
    assert "Zaxira Bola" not in text and "Ali Karimov" not in text
    assert text.index("Ali &lt;Valiyev&gt;") < text.index("Bekzod") < text.index("Мухаммад Зохид")
    assert '<a href="tel:+998907654321">+998907654321</a>' in text and "@ali_v" in text
    assert re.search(r'<a href="tg://user\?id=\d+">Telegram profil</a>', text)
    bekzod = text.split("Bekzod")[1].split("Мухаммад")[0]
    assert "Kiritilmagan" in bekzod and "Ulanmagan" in bekzod and "Otasi" not in bekzod and "Onasi" not in bekzod
    assert "Onasi: <b>Onasi Opa</b> | 📞 Kiritilmagan" in text
    assert "so'm" not in text and "qarz" not in text.lower() and "Sentabr" not in text
    assert [b.callback_data for b in buttons(msg)] == [f"tch_add:{C.group_key(KIDS)}", C.BACK]


def test_back_returns_to_the_group_list_in_place(roster):
    bot = ApiBot()
    press(bot, TEACHER, key(KIDS))
    press(bot, TEACHER, "hub:teach")
    msg = card(bot)
    assert msg.message_id == 55 and key(ARAB) in [b.callback_data for b in buttons(msg)]


@pytest.mark.parametrize("uid", [OTHER, 9_770_003])
def test_somebody_elses_group_is_refused(roster, uid):
    bot = ApiBot()
    press(bot, uid, key(KIDS))
    (answer,) = bot.of("AnswerCallbackQuery")
    assert answer.text == "Bu guruh sizga biriktirilmagan." and answer.show_alert
    assert not bot.of("EditMessageText") and not bot.of("SendMessage")
    assert "tch_grp:" in TOAST_ONLY_PREFIXES


def test_admin_may_open_any_group(roster):
    bot = ApiBot()
    press(bot, ADMIN, key(ARAB))
    assert "Ali Karimov" in card(bot).text


def test_large_group_is_paginated_on_student_boundaries(roster):
    for i in range(37):
        roster.append({
            "Talaba_ID": f"B{i}", "F.I.O.": f"Talaba {i:02d} " + "abdurahmonov " * 8, "Guruh": ARAB,
            "Status": "O'qiyapti", "Talaba_Tel": "+998901112233", "Talaba_Chat_ID": str(5_000_000 + i),
            "Otasi_FIO": "Ota " * 30, "Otasi_Tel": "+998901112244", "Otasi_Chat_ID": str(6_000_000 + i),
            "Onasi_FIO": "Ona " * 30, "Onasi_Tel": "+998901112255", "Onasi_Chat_ID": str(7_000_000 + i),
        })
    bot = ApiBot()
    data, seen, pages = key(ARAB), [], 0
    while data:
        press(bot, TEACHER, data)
        msg = card(bot)
        pages += 1
        assert len(msg.text) <= 4096 and msg.text.count("<b>") == msg.text.count("</b>")
        assert msg.text.count("<a ") == msg.text.count("</a>")
        seen += re.findall(r"^(\d+)\. ", msg.text, re.M)
        data = next((b.callback_data for b in buttons(msg) if b.text.startswith("Keyingi")), None)
    assert pages > 3 and seen == [str(n) for n in range(1, 39)]
    assert any(b.text.startswith("⬅️ Oldingi") for b in buttons(card(bot)))


def test_empty_group(roster):
    roster[:] = [s for s in roster if s["Guruh"] != ARAB]
    bot = ApiBot()
    press(bot, TEACHER, key(ARAB))
    assert "Bu guruhda hozircha faol talaba yo'q." in card(bot).text and "0 ta talaba" in card(bot).text


def test_cyrillic_card_has_no_latin_labels(roster, monkeypatch):
    async def cyrl(_uid):
        return "cyrl"

    monkeypatch.setattr(hubs, "get_user_lang", cyrl)
    roster.append({"Talaba_ID": "N1", "F.I.O.": "Бекзод", "Guruh": ARAB, "Status": "O'qiyapti"})
    roster[:] = [s for s in roster if s["Talaba_ID"] != "ST030"]
    bot = ApiBot()
    press(bot, TEACHER, key(ARAB))
    body = card(bot).text.split("\n\n", 1)[1]
    visible = re.sub(r"<[^>]+>", "", body)
    assert "Киритилмаган" in visible and "Уланмаган" in visible and not re.search("[A-Za-z]", visible)


def test_browsing_is_copied_to_observers_once(monkeypatch):
    observers._BROWSED.clear()
    with observers.browsing():
        assert not observers._already_browsed(1, "page one")
        assert observers._already_browsed(1, "page one")
        assert not observers._already_browsed(1, "page two")
        assert not observers._already_browsed(2, "page one")
    with observers.browsing("note"):
        assert not observers._already_browsed(1, "page one")
    assert not observers._already_browsed(1, "page one")  # ordinary messages are never held back
