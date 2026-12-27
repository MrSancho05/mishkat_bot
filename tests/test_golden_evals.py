"""
Golden evals: realistic phrases (Uzbek Latin / Cyrillic, Russian, typos) and
payment receipts with the one correct outcome. Any change that breaks routing,
receipt sums or the oldest-month-first rule fails here first.
"""

from datetime import date
from unittest.mock import AsyncMock

import pytest

from app import ai_assistant as ai
from app.handlers import hubs
from app.services import debt_queue, debtors_report, payment_receipts, quick_search, receipt_ocr
from tests.test_app_navigation import (  # noqa: F401
    ADMIN, GROUPS, OBSERVER, PARENT, STUDENT, STUDENTS, TEACHER, app_env, run,
)
from tests.test_receipt_direct_and_cheklar_errors import ApiBot, media

NAMES = [g["Guruh_Nomi"] for g in GROUPS]
ALL_LIST, ALL_PDF = {"pdf": False, "group": None}, {"pdf": True, "group": None}
KIDS, ARAB = "Kids mishkat", "Arab tili 1"

# ------------------------------------------------- 1. debtors: list / PDF / group

DEBTORS = [
    ("qarzdorlar", ALL_LIST),
    ("qarzdorlar ro'yxatini ko'rsat", ALL_LIST),
    ("Qarzdorlarni chiqarib ber", ALL_LIST),
    ("hozir kimlar qarzdor?", ALL_LIST),
    ("қарздорлар рўйхати", ALL_LIST),
    ("Қарздорларни кўрсат", ALL_LIST),
    ("покажи должников", ALL_LIST),
    ("список должников", ALL_LIST),
    ("qarzdorlar pdf", ALL_PDF),
    ("qarzdorlarni PDF qilib tashlab ber", ALL_PDF),
    ("қарздорлар ПДФ", ALL_PDF),
    ("должники pdf", ALL_PDF),
    ("Kids mishkat qarzdorlari", {"pdf": False, "group": KIDS}),
    ("kids mishkat guruhi qarzdorlarini ko'rsat", {"pdf": False, "group": KIDS}),
    ("kids mishkatdagi qarzdorlar pdf", {"pdf": True, "group": KIDS}),
    ("arab tili 1 qarzdorlarini pdf qilib ber", {"pdf": True, "group": ARAB}),
    ("Араб тили 1 қарздорлари", {"pdf": False, "group": ARAB}),
    ("Кидс мишкат қарздорлари пдф", {"pdf": True, "group": KIDS}),
]


@pytest.mark.parametrize("text,expected", DEBTORS)
def test_debtors_phrase(text, expected):
    assert debtors_report.parse_intent(text, NAMES) == expected


@pytest.mark.parametrize("text", [
    "qarzdorlarga eslatma yubor", "Қарздорларга хабар юбор", "Ali qarzini to'ladi", "salom", "спасибо",
])
def test_phrase_is_left_to_the_assistant(text):
    assert debtors_report.parse_intent(text, NAMES) is None


# ------------------------------------------------- 2. idle quick search


@pytest.mark.parametrize("text,ids", [
    ("Muhammad Zohid", {"ST026"}), ("мухаммад зохид", {"ST026"}), ("st026", {"ST026"}),
    ("+998 90 123 45 67", {"ST026"}), ("Valiyev", {"ST025"}), ("Али Каримов", {"ST030"}),
    ("ali", {"ST025", "ST030"}),
])
def test_quick_search_student(text, ids):
    found = quick_search.resolve(text, [dict(s) for s in STUDENTS], [dict(g) for g in GROUPS])
    assert {s["Talaba_ID"] for s in found["students"]} == ids


@pytest.mark.parametrize("text", ["Aliga 300 ming to'lov kirit", "ertaga dars bormi?", "rahmat", "Али қачон тўлайди?"])
def test_a_sentence_is_not_a_search(text):
    assert quick_search.resolve(text, [dict(s) for s in STUDENTS], [dict(g) for g in GROUPS]) is None


# ------------------------------------------------- 3. receipts: sum and FIFO


@pytest.mark.parametrize("reply,amount", [
    ('{"amount_uzs": 425000, "receipt_date": "20.12.2026", "transaction_id": null}', 425_000),
    ('```json\n{"amount_uzs": "850 000,00 UZS", "receipt_date": "20.12.2026"}\n```', 850_000),
    ('{"amount_uzs": "1 275 000 so\'m"}', 1_275_000),
    ('{"amount_uzs": "425,000.00"}', 425_000),
    ('{"amount_uzs": "850.000 so\'m."}', 850_000),
    ('{"amount_uzs": null}', None),
    ("Bu chek emas", None),
])
def test_receipt_sum(reply, amount):
    assert receipt_ocr.parse_model_text(reply, date(2026, 12, 23))["detected_amount"] == amount


def _child(name, *dues):
    months = ("Oktabr", "Noyabr", "Dekabr")
    return {"student_id": name, "fee": 425_000,
            "items": [{"label": m, "due": d} for m, d in zip(months, dues)]}


@pytest.mark.parametrize("children,amount,paid,left", [
    # one month's money closes the OLDEST month only
    ([_child("A", 425_000, 425_000)], 425_000, {"A": ["Oktabr"]}, {"A": 425_000}),
    # partial: the oldest month stays open with the rest
    ([_child("A", 425_000, 425_000)], 200_000, {"A": ["Oktabr"]}, {"A": 650_000}),
    # spills over into the second month
    ([_child("A", 425_000, 425_000)], 600_000, {"A": ["Oktabr", "Noyabr"]}, {"A": 250_000}),
    # two children: everybody's oldest month before anybody's second
    ([_child("A", 425_000, 425_000), _child("B", 425_000)], 850_000,
     {"A": ["Oktabr"], "B": ["Oktabr"]}, {"A": 425_000, "B": 0}),
    # everything is paid, nothing remains
    ([_child("A", 425_000), _child("B", 425_000)], 850_000, {"A": ["Oktabr"], "B": ["Oktabr"]}, {"A": 0, "B": 0}),
])
def test_receipt_money_goes_oldest_first(children, amount, paid, left):
    out = payment_receipts.allocate_children(children, amount)
    assert {c["student_id"]: [t["label"] for t in c["targets"]] for c in out} == paid
    assert {c["student_id"]: c["remaining_due"] for c in out} == left
    assert sum(c["amount"] for c in out) == amount


def test_old_debt_is_paid_before_the_current_month():
    cycles = [{"cycle_title": f"C{n} 2026 (Sikl #{n})", "cycle_number": n, "is_paid": False,
               "sheet_name": "Kids_2026", "lesson_count": 8} for n in (11, 12)]
    old = [{"id": 1, "amount": 300_000, "is_paid": 0, "cycle_label": "Sentyabr", "created_at": "2026-01-01T10:00:00"}]
    queue = debt_queue.build_queue(cycles, old, 425_000, 425_000)
    assert [i["key"] for i in queue["items"]][0] == "L:1"
    assert debt_queue.blocks(queue, "C12 2026 (Sikl #12)")


# ------------------------------------------------- 4. nobody else gets admin data


@pytest.mark.parametrize("uid", [TEACHER, STUDENT, PARENT, OBSERVER])
@pytest.mark.parametrize("text", ["qarzdorlar pdf", "қарздорлар рўйхати", "список должников"])
def test_other_roles_get_no_debtors(app_env, uid, text):  # noqa: F811
    bot = ApiBot()
    assert not run(hubs.try_debtors_command(media(bot, uid, text=text), uid, text))
    assert bot.calls == []


@pytest.mark.parametrize("role", ["teacher", "student", "parent", "observer"])
@pytest.mark.parametrize("tool", ["send_debtors_report", "prepare_announcement", "prepare_payment_confirmation"])
def test_other_roles_cannot_use_admin_tools(role, tool):
    # A teacher may prepare a payment, but only for their own group.
    own_group = role == "teacher" and tool == "prepare_payment_confirmation"
    assert ai.tool_allowed(ai.ToolContext(5, role, "latn", "U"), tool) is own_group


@pytest.mark.parametrize("uid,allowed", [(777, True), (ADMIN, False), (PARENT, False)])
def test_only_the_card_owner_decides_about_receipts(monkeypatch, uid, allowed):
    monkeypatch.setattr("app.config.CARD_OWNER_ID", 777, raising=False)
    monkeypatch.setattr(payment_receipts, "CARD_OWNER_ID", 777, raising=False)
    assert payment_receipts.can_decide(uid) is allowed


def test_debtors_phrase_reaches_the_report_for_an_admin(app_env, monkeypatch):  # noqa: F811
    deliver = AsyncMock(return_value=True)
    monkeypatch.setattr(debtors_report, "deliver", deliver)
    text = "Kids mishkat qarzdorlarini PDF qilib ber"
    assert run(hubs.try_debtors_command(media(ApiBot(), ADMIN, text=text), ADMIN, text))
    assert deliver.await_args.args[2] == {"pdf": True, "group": KIDS}
