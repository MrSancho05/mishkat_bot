"""
Bank receipts that hide most of the card (NBU "Milliy" prints the first 6 and
the last 2 digits, in two columns) and one receipt for several children, by the
parent or an Admin. Every card, name and phone here is invented.

The family tests run on the real SheetsManager over the SQLite mirror.
"""

import asyncio
import json
import sys
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import ai_assistant as ai
from app import config, database
from app import sheets as S
from app.db_conn import connect as db_connect
from app.debt_view import MONTHS_UZ
from app.handlers import family_history
from app.handlers import receipts as H
from app.services import family_group, payment_ops, receipt_gate, sheet_sync
from app.services import payment_receipts as R
from app.services import receipt_ocr as O
from app.services import receipt_verify as V
from app.services.sheet_sync import SheetSync
from app.sheet_mirror import MirrorSpreadsheet, MirrorStore
from app.utils import now_tashkent, today_tashkent
from tests.fake_google import FakeGoogle
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_receipt_direct_and_cheklar_errors import ApiBot, last_kb, media, push, tap

CARD = "5614 6800 0000 0042"
OWNER = "Namunaev Sanjar"


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- masked cards and names


@pytest.mark.parametrize("shown,state", [
    ("561468******42", V.MATCH),  # NBU Milliy: BIN + last 2
    ("5614 68** **** 0042", V.MATCH),
    ("5614-68XX-XXXX-XX42", V.MATCH),
    ("**** **** **** 0042", V.MATCH),  # Click / Payme: last 4
    ("Humo *0042", V.MATCH),
    ("•• 042", V.MATCH),  # last 3
    ("**42", V.MATCH),  # last 2
    ("Uzcard хххх 0042", V.MATCH),  # Cyrillic mask letters
    ("0042", V.MATCH),
    ("5614 6800 0000 0042", V.MATCH),
    ("561468******43", V.MISMATCH),  # other ending
    ("860006******42", V.MISMATCH),  # other bank prefix
    ("**43", V.MISMATCH),
    ("*1142", V.MISMATCH),
    ("5614 6800 0000 1042", V.MISMATCH),
    ("5614 68** **** ****", V.UNKNOWN),  # a bank, not a card
    (None, V.UNKNOWN),
    ("", V.UNKNOWN),
])
def test_masked_cards(shown, state):
    assert V.match_masked_card(shown, CARD) == state


def test_no_card_configured_checks_nothing():
    assert V.match_masked_card("561468******42", "") is None


@pytest.mark.parametrize("shown", [
    "NAMUNAEV S.", "S. Namunaev", "Намунаев С.", "SANJAR NAMUNAEV", "NAMUNAEV SANJAR AKMALOVICH",
])
def test_initialed_and_reordered_names(shown):
    assert V.match_owner_name(shown, OWNER) == V.MATCH


@pytest.mark.parametrize("shown", ["KARIMOV A.", "NAMUNAEV BEKZOD", "SINOVOV ZOKIR ZAXIDOVICH"])
def test_other_people_are_not_the_owner(shown):
    assert V.match_owner_name(shown, OWNER) == V.MISMATCH


def read(**extra):
    base = {
        "document_type": O.RECEIPT, "confidence": 0.97, "detected_amount": 136_000,
        "detected_date": today_tashkent().strftime("%d.%m.%Y"), "payment_code": None, "is_old_date": False,
        "payment_status": "success", "currency": "UZS",
        "recipient_card": "561468******42", "recipient_name": "NAMUNAEV S.",
    }
    return {**base, **extra}


@pytest.fixture
def card(monkeypatch):
    monkeypatch.setenv("PAYMENT_CARD_NUMBER", CARD)
    monkeypatch.setenv("PAYMENT_CARD_OWNER", OWNER)
    monkeypatch.setattr(config, "MAX_RECEIPT_AGE_DAYS", 45)


@pytest.mark.parametrize("extra", [
    {},
    {"recipient_card": "**** 0042"},
    {"recipient_card": "**42", "recipient_name": None},
    {"recipient_card": "*042", "recipient_name": None},
    {"recipient_card": None, "recipient_name": "Намунаев С."},
    {"recipient_card": "5614 68** **** ****"},  # the name proves it
])
def test_genuine_transfers_of_any_app_pass(card, extra):
    assert V.problem(read(**extra)) is None


@pytest.mark.parametrize("extra,reason", [
    ({"recipient_card": "860006******80"}, "wrong_card"),
    ({"recipient_card": "**80", "recipient_name": None}, "wrong_card"),
    ({"recipient_card": "*9999"}, "wrong_card"),
    ({"recipient_name": "SINOVOV ZOKIR ZAXIDOVICH"}, "wrong_name"),
    ({"recipient_card": None, "recipient_name": "KARIMOV A."}, "wrong_name"),
    ({"recipient_card": "5614 68** **** ****", "recipient_name": None}, "no_recipient"),
    ({"payment_status": "failed"}, "unpaid"),
    ({"currency": "USD"}, "currency"),
])
def test_everything_else_stays_blocked(card, extra, reason):
    assert V.problem(read(**extra)) == reason


def test_a_hardware_store_receipt_is_never_a_receipt():
    store = O.parse_model_text(json.dumps({
        "document_type": "store_receipt", "confidence": 0.99, "reason": "furnimax_invoice",
        "recipient_card": "561468******42", "recipient_name": "NAMUNAEV S.",
    }))
    assert O.verdict(store) == O.NOT_RECEIPT


def test_no_card_is_written_into_the_prompt():
    assert "561468" not in O.PROMPT and "Mijoz" in O.PROMPT and "Qabul karta raqami" in O.PROMPT


# ---------------------------------------------------------------- the two-column PDF


def pdf(items):
    stream = "".join(f"BT /F1 10 Tf {x} {y} Td ({t}) Tj ET\n" for x, y, t in items).encode("latin-1")
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n" % len(stream) + stream + b"endstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % at for at in offsets)
    return out + b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, start)


SENDER, RECIPIENT = "860000******11", "561468******42"
ABOVE = [  # labels over their values, sender left
    (40, 700, "Mijoz:"), (320, 700, "Qabul qiluvchi:"),
    (40, 685, "SINOVOV ZOKIR ZAXIDOVICH"), (320, 685, "NAMUNAEV S."),
    (40, 660, "Karta:"), (320, 660, "Qabul karta raqami:"), (40, 645, SENDER), (320, 645, RECIPIENT),
    (40, 600, "MUVAFFAQIYATLI TO'LANDI : 136 000.00"),
]
INLINE = [
    (40, 700, "Mijoz: SINOVOV ZOKIR"), (320, 700, "Qabul qiluvchi: NAMUNAEV S."),
    (40, 680, f"Karta: {SENDER}"), (320, 680, f"Qabul karta raqami: {RECIPIENT}"),
]
TABLE = [
    (40, 700, "Mijoz:"), (320, 700, "SINOVOV ZOKIR"), (40, 680, "Karta:"), (320, 680, SENDER),
    (40, 660, "Qabul qiluvchi:"), (320, 660, "NAMUNAEV S."),
    (40, 640, "Qabul karta raqami:"), (320, 640, RECIPIENT), (40, 620, "Summa:"), (320, 620, "136 000.00"),
]
SWAPPED = [  # recipient on the left
    (40, 700, "Qabul qiluvchi:"), (320, 700, "Mijoz:"), (40, 685, "NAMUNAEV S."), (320, 685, "SINOVOV ZOKIR"),
    (40, 660, "Qabul karta raqami:"), (320, 660, "Karta:"), (40, 645, RECIPIENT), (320, 645, SENDER),
]


@pytest.mark.parametrize("layout", [ABOVE, INLINE, TABLE, SWAPPED], ids=["above", "inline", "table", "swapped"])
def test_the_recipient_is_read_from_the_labels(layout):
    assert O.pdf_recipient(pdf(layout)) == {"recipient_card": RECIPIENT, "recipient_name": "NAMUNAEV S."}


def test_a_milliy_pdf_passes_even_when_the_model_reads_the_sender_column(card, monkeypatch):
    data = pdf(ABOVE)

    class Bot:
        async def download(self, _file_id, destination):
            destination.write(data)

    async def generate(**_kw):
        return SimpleNamespace(text=json.dumps({
            "document_type": "bank_transfer", "confidence": 0.97, "reason": "nbu_milliy",
            "payment_status": "success", "currency": "UZS", "amount_uzs": "136 000.00",
            "recipient_card": SENDER, "recipient_name": "SINOVOV ZOKIR ZAXIDOVICH",  # the wrong column
            "receipt_date": today_tashkent().strftime("%d.%m.%Y"), "transaction_id": "PP000TEST1",
        }))

    monkeypatch.setattr(config, "AI_ENABLED", True)
    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    monkeypatch.setattr(ai, "_get_client", lambda: client)
    found = run(O.extract_receipt(Bot(), "F", "document", "application/pdf"))
    assert (found["recipient_card"], found["recipient_name"]) == (RECIPIENT, "NAMUNAEV S.")
    assert found["detected_amount"] == 136_000 and V.problem(found) is None


# ---------------------------------------------------------------- one family, one receipt

ADMIN, PARENT, BOSS, STRANGER = 9_770_001, 9_770_002, 9_770_003, 9_770_004
LOG_CHAT = -100_9770
GROUP = "Oila sinov guruhi"
KIDS = ["ST7701", "ST7702", "ST7703"]
NAMES = {"ST7701": "Sinov Ali", "ST7702": "Sinov Vali", "ST7703": "Sinov Guli", "ST7704": "Begona Bola"}
FEE = 425_000
PHONE = "+998 90 111 22 33"
_FIRST = now_tashkent().date() - timedelta(days=14)
YEAR = _FIRST.year
TITLE = f"{MONTHS_UZ['latn'][_FIRST.month].upper()} {YEAR} (Sikl #1)"
LESSONS = [_FIRST.strftime("%d.%m"), (_FIRST + timedelta(days=7)).strftime("%d.%m")]


def _row(headers, values):
    return [values.get(h, "") for h in headers]


def _google():
    students = [
        {"Talaba_ID": sid, "F.I.O.": name, "Guruh": GROUP, "Status": "O'qiyapti", "Qarzdor_Oylar": TITLE,
         # Only the first child knows the parent's Telegram; the others only the phone.
         "Otasi_Chat_ID": str(PARENT) if sid == KIDS[0] else "",
         "Otasi_Tel": PHONE if sid in KIDS else "+998 90 999 88 77"}
        for sid, name in NAMES.items()
    ]
    group = {"Guruh_Nomi": GROUP, "Dars_Kunlari": "Du, Chor", "Dars_Vaqti": "14:00", "Oylik_Dars_Soni": "8",
             "Oylik_Tolov_Summa": "425,000 so'm"}
    return FakeGoogle({
        "Baza_Talabalar": [S.STUDENT_HEADERS, *(_row(S.STUDENT_HEADERS, s) for s in students)],
        "Guruhlar": [S.GROUP_HEADERS, _row(S.GROUP_HEADERS, group)],
        "Ustozlar": [S.TEACHER_HEADERS],
        "Qiziquvchilar_Lidlar": [S.LEAD_HEADERS],
        "Audit_Log": [S.AUDIT_HEADERS],
        f"{GROUP}_{YEAR}": [
            [TITLE],
            ["Talaba_ID", "F.I.O.", *LESSONS, "To'lov"],
            *([sid, name, "✅", "✅", "To'lanmagan"] for sid, name in NAMES.items()),
        ],
    })


@pytest.fixture
def home(tmp_path, monkeypatch):
    run(database.init_db())
    run(database.get_advance_balance(KIDS[0]))  # creates the receipt tables
    run(database.has_cycle_fee_charge(GROUP, TITLE, KIDS[0]))

    async def wipe():
        async with db_connect(database.DB_PATH) as db:
            await database._migrate_period_span_schema(db)
            await db.execute("DELETE FROM payment_receipts;")
            for table in ("payment_history", "partial_payments", "legacy_debts", "student_advance",
                          "cycle_fee_charges", "student_cycle_overrides", "student_family_links"):
                await db.execute(f"DELETE FROM {table} WHERE student_id LIKE 'ST77%';")
            await db.commit()

    run(wipe())
    H._READ_CACHE.clear()
    H._SEEN_ALBUMS.clear()
    receipt_gate.reset()
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(sheet_sync, "MIN_CALL_GAP", 0)
    google = _google()
    sm = S.SheetsManager("x", "y")
    sm._get_remote_spreadsheet = lambda: google
    store = MirrorStore(tmp_path / "bot.db")
    sm.sync = SheetSync(store, sm._get_remote_spreadsheet, sm._lock, min_gap=0)
    sm.sync.on_change = sm.invalidate_all_caches
    sm._mirror = MirrorSpreadsheet(store, "x")
    sm._get_spreadsheet()

    async def is_admin(uid):
        return int(uid) == ADMIN

    for name, value in (("CARD_OWNER_ID", BOSS), ("PAYMENT_LOG_CHAT_ID", LOG_CHAT),
                        ("PAYMENT_LOG_THREAD_ID", None), ("PAYMENT_LOG_AUTO_SEND", True)):
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(config, "ADMIN_IDS", [ADMIN])
    for name, module in list(sys.modules.items()):
        if name.startswith("app."):
            for attr, value in (("get_sheets_manager", lambda: sm), ("_is_admin", is_admin),
                                ("ADMIN_IDS", [ADMIN])):
                if hasattr(module, attr):
                    monkeypatch.setattr(module, attr, value)
    for uid, role in ((ADMIN, "admin"), (PARENT, "parent"), (BOSS, "parent")):
        run(database.upsert_user(uid, role=role, roles=[role], full_name=role, lang="latn"))

    world = SimpleNamespace(sm=sm, google=google, amount=3 * FEE, bot=ApiBot(), state=FakeState())

    async def ocr(_bot, _fid, _kind, mime=""):
        return read(detected_amount=world.amount)

    monkeypatch.setattr("app.services.receipt_ocr.extract_receipt", ocr)
    return world


def posts(world):
    return world.bot.of("SendPhoto", LOG_CHAT) + world.bot.of("SendDocument", LOG_CHAT)


def receipt(world):
    post = posts(world)[-1]
    return run(database.get_payment_receipt(int(post.reply_markup.inline_keyboard[0][0].callback_data.split(":")[1])))


def paid_for(stored):
    return {c["student_id"]: c["amount"] for c in R.receipt_children(stored)}


def texts(markup):
    return [b.text for row in markup.inline_keyboard for b in row]


def button(markup, text):
    return next(b.callback_data for row in markup.inline_keyboard for b in row if b.text.startswith(text))


def shown(world):
    return next(
        m.text for m in reversed(world.bot.calls) if type(m).__name__ in {"EditMessageText", "SendMessage"}
    )


def alert(world):
    return world.bot.of("AnswerCallbackQuery")[-1]


def press(world, uid, data, source=None):
    tap(world.bot, world.state, uid, data, source=source)


def send(world, uid=PARENT, mid=10):
    source = media(world.bot, uid, pdf=f"F{mid}", mid=mid)
    push(world.bot, world.state, source)
    return source


def cells(world):
    world.sm.invalidate_all_caches()
    rows = world.sm._get_spreadsheet().worksheet(f"{GROUP}_{YEAR}").get_all_values()[2:]
    return {row[0]: row[-1] for row in rows}


def rows_of(sid):
    return run(database.list_payment_history(sid))


def test_siblings_are_found_by_the_parents_phone(home):
    first = run(home.sm.a_get_student_by_id(KIDS[0]))
    assert [s["Talaba_ID"] for s in run(family_group.family_of([first]))] == KIDS
    other = run(home.sm.a_get_student_by_id("ST7704"))
    assert [s["Talaba_ID"] for s in run(family_group.family_of([other]))] == ["ST7704"]
    assert family_group.phone_keys({"Otasi_Tel": "000000000", "Onasi_Tel": "Ma'lumot kiritilmagan"}) == set()


def test_parent_pays_all_children_and_cancelling_undoes_them_all(home):
    home.amount = FEE  # not enough for everybody: the parent is asked
    source = send(home)
    labels = texts(last_kb(home.bot))
    assert [x for x in labels if x.startswith("👤")] == [f"👤 {NAMES[s]} ({GROUP})" for s in KIDS]
    assert "👨‍👩‍👧‍👦 Barcha farzandlar uchun (3 ta)" in labels and "☑️ Bir nechtasini tanlash" in labels
    assert not posts(home)

    home.amount = 3 * FEE
    H._READ_CACHE.clear()
    press(home, PARENT, "rcpt:fam:all", source)
    stored = receipt(home)
    assert paid_for(stored) == {sid: FEE for sid in KIDS} and len(posts(home)) == 1

    press(home, ADMIN, f"pay_ok:{stored['id']}")
    assert alert(home).show_alert and set(cells(home).values()) == {"To'lanmagan"}

    before = len(home.bot.calls)
    press(home, BOSS, f"pay_ok:{stored['id']}")
    after = home.bot.calls[before:]
    assert cells(home) == {**{sid: "To'langan" for sid in KIDS}, "ST7704": "To'lanmagan"}
    told = [m.text for m in after if type(m).__name__ == "SendMessage" and m.chat_id == PARENT]
    assert len(told) == 1, told  # one summary, not one notice per child
    assert all(NAMES[sid] in told[0] for sid in KIDS) and "Mishkat NTM Ma'muriyati" in told[0]
    assert "sikl" not in told[0].lower()
    for sid in KIDS:
        assert {int(r["receipt_id"]) for r in rows_of(sid)} == {stored["id"]}
    while home.sm.sync.flush_once():
        pass
    assert [row[-1] for row in home.google.rows(f"{GROUP}_{YEAR}")[2:5]] == ["To'langan"] * 3

    payment = run(payment_ops.active_payments(KIDS[1]))[0]
    linked = run(payment_ops.linked_payments(KIDS[1], payment))
    assert [sid for sid, _name, _part in linked] == [KIDS[0], KIDS[2]]
    question = payment_ops.confirm_text(NAMES[KIDS[1]], payment, "latn", linked)
    assert "oilaviy chek" in question and NAMES[KIDS[0]] in question and NAMES[KIDS[2]] in question

    result = run(payment_ops.revert_payment(home.bot, ADMIN, "Admin", KIDS[1], payment.key, FEE))
    assert result["ok"] and len(result["linked"]) == 2, result
    assert set(cells(home).values()) == {"To'lanmagan"}
    assert all(c["reverted"] for c in R.receipt_children(run(database.get_payment_receipt(stored["id"]))))
    assert all(not run(payment_ops.active_payments(sid)) for sid in KIDS)
    report = payment_ops.revert_text(result, "latn")
    assert all(NAMES[sid] in report for sid in KIDS)


def test_the_history_screen_warns_about_the_whole_family_receipt(home):
    send(home)
    press(home, BOSS, f"pay_ok:{receipt(home)['id']}")
    key = run(payment_ops.active_payments(KIDS[0]))[0].key
    from aiogram.types import CallbackQuery, Chat, Message, User

    from tests.test_receipt_direct_and_cheklar_errors import NOW

    message = Message(message_id=60, date=NOW, chat=Chat(id=ADMIN, type="private"), text="x").as_(home.bot)
    query = CallbackQuery(id="9", from_user=User(id=ADMIN, is_bot=False, first_name="Admin"), chat_instance="1",
                          data=f"prev:ask:{KIDS[0]}:{key}", message=message).as_(home.bot)
    run(family_history.router.propagate_event("callback_query", query, state=FakeState(), raw_state=None,
                                              bot=home.bot))
    assert "oilaviy chek" in shown(home) and NAMES[KIDS[2]] in shown(home)


def test_parent_ticks_specific_children(home):
    home.amount = FEE
    source = send(home)
    home.amount = 2 * FEE
    H._READ_CACHE.clear()
    press(home, PARENT, button(last_kb(home.bot), "☑️"), source)
    card_kb = last_kb(home.bot)
    assert [t[0] for t in texts(card_kb)[:3]] == ["✅"] * 3 and shown(home).count("➡️") == 3
    press(home, PARENT, button(card_kb, f"✅ {NAMES[KIDS[2]]}"), source)
    assert f"⬜ <b>{NAMES[KIDS[2]]}</b>" in shown(home) and shown(home).count("➡️") == 2
    press(home, PARENT, button(last_kb(home.bot), "✅ Tasdiqlash"), source)
    assert paid_for(receipt(home)) == {KIDS[0]: FEE, KIDS[1]: FEE}


def test_admin_assigns_a_forwarded_receipt_to_the_whole_family(home):
    uid = ADMIN
    source = send(home, uid=uid)
    press(home, uid, f"rcpt:stu:{KIDS[0]}", source)
    card_kb = last_kb(home.bot)
    assert [t[0] for t in texts(card_kb)[:3]] == ["✅", "⬜", "⬜"] and not posts(home)
    assert "👨‍👩‍👧‍👦 Oila / Barcha farzandlar (3 ta)" in texts(card_kb)
    press(home, uid, button(card_kb, "👨‍👩‍👧‍👦"), source)
    preview = shown(home)
    assert all(NAMES[sid] in preview for sid in KIDS) and preview.count("425,000") >= 6 and GROUP in preview
    press(home, uid, button(last_kb(home.bot), "✅ Tasdiqlash"), source)
    stored = receipt(home)
    assert paid_for(stored) == {sid: FEE for sid in KIDS} and stored["status"] == "pending"
    press(home, ADMIN, f"pay_ok:{stored['id']}")  # assigning is not approving
    assert alert(home).show_alert and set(cells(home).values()) == {"To'lanmagan"}
    press(home, BOSS, f"pay_ok:{stored['id']}")
    assert [cells(home)[sid] for sid in KIDS] == ["To'langan"] * 3


def test_the_family_is_chosen_on_the_posted_receipt(home):
    home.amount = 2 * FEE
    press(home, PARENT, f"rcpt:start:{KIDS[0]}")
    send(home)
    stored = receipt(home)
    assert paid_for(stored) == {KIDS[0]: 2 * FEE}
    post_kb = posts(home)[-1].reply_markup
    assert texts(post_kb) == ["✅ Pul tushdi", "❌ Pul tushmadi", "👨‍👩‍👧‍👦 Oila / Barcha farzandlar (3 ta)"]
    kin = f"rcpt:kin:{stored['id']}"

    for outsider in (STRANGER, PARENT):
        press(home, outsider, f"{kin}:*")
        assert alert(home).show_alert and paid_for(run(database.get_payment_receipt(stored["id"]))) == {
            KIDS[0]: 2 * FEE
        }
    press(home, ADMIN, f"{kin}:*")
    now = run(database.get_payment_receipt(stored["id"]))
    assert sum(paid_for(now).values()) == 2 * FEE and set(paid_for(now)) == set(KIDS)
    press(home, ADMIN, f"{kin}:{KIDS[2]}")
    now = run(database.get_payment_receipt(stored["id"]))
    assert paid_for(now) == {KIDS[0]: FEE, KIDS[1]: FEE} and NAMES[KIDS[1]] in now["student_name"]
    keyboard = last_kb(home.bot)
    assert [t[0] for t in texts(keyboard)[:3]] == ["✅", "✅", "⬜"]
    assert button(keyboard, "✅ Tasdiqlash") == f"pay_ok:{stored['id']}"

    press(home, ADMIN, f"{kin}:{KIDS[1]}")
    press(home, ADMIN, f"{kin}:{KIDS[0]}")  # the last one cannot be unticked
    assert alert(home).show_alert
    press(home, ADMIN, f"{kin}:{KIDS[1]}")
    press(home, BOSS, f"pay_ok:{stored['id']}")
    assert [cells(home)[sid] for sid in KIDS] == ["To'langan", "To'langan", "To'lanmagan"]
    press(home, ADMIN, f"{kin}:*")  # decided: nothing moves any more
    assert alert(home).show_alert
