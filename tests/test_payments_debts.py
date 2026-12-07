"""Payments / debtors: debt math, prorated cycles, legacy debts, cash summary."""

from datetime import date

from app.database import AUDIT_PAYMENT_CONFIRMED, AUDIT_PAYMENT_REVERTED
from app.debt_view import build_child_debt, count_debt_months, debt_titles_from_raw, format_uzs


def _student(debt_raw="", group="Kids 1"):
    return {"Talaba_ID": "S1", "F.I.O.": "Ali Valiyev", "Guruh": group, "Qarzdor_Oylar": debt_raw}


def test_debt_month_counting():
    assert count_debt_months("") == 0
    assert count_debt_months("0") == 0
    assert count_debt_months("2") == 2
    assert count_debt_months("NOYABR 2026; DEKABR 2026") == 2
    assert debt_titles_from_raw("NOYABR 2026; 0; DEKABR 2026") == ["NOYABR 2026", "DEKABR 2026"]


def test_full_fee_debt_plus_legacy():
    child = build_child_debt(
        _student("NOYABR 2026; DEKABR 2026"),
        400_000,
        [{"title": "NOYABR 2026"}, {"title": "DEKABR 2026"}],
        [{"id": 7, "cycle_label": "Eski", "months": 1, "amount": 150_000}],
    )
    assert child["current_months"] == 2
    assert child["current_sum"] == 800_000
    assert child["legacy_sum"] == 150_000
    assert child["total_sum"] == 950_000
    assert child["total_months"] == 3


def test_prorated_cycle_uses_custom_amount_only_for_its_group():
    overrides = [
        {"cycle_title": "DEKABR 2026", "group_name": "Kids 1", "remaining_lessons": 3, "custom_amount": 100_000},
        {"cycle_title": "NOYABR 2026", "group_name": "Other", "remaining_lessons": 2, "custom_amount": 1},
    ]
    child = build_child_debt(
        _student("NOYABR 2026; DEKABR 2026"),
        400_000,
        [{"title": "NOYABR 2026"}, {"title": "DEKABR 2026"}],
        [],
        overrides,
    )
    assert child["current_sum"] == 400_000 + 100_000
    assert list(child["overrides"]) == ["DEKABR 2026"]


def test_no_debt():
    child = build_child_debt(_student(""), 400_000, [], [])
    assert child["total_sum"] == 0 and child["total_months"] == 0


def test_cash_summary_nets_reverts_and_filters_month():
    from app.handlers.menus import summarize_cash

    rows = [
        ("02.12.2026 10:00:00", AUDIT_PAYMENT_CONFIRMED, 400_000),
        ("02.12.2026 11:00:00", AUDIT_PAYMENT_CONFIRMED, 300_000),
        ("02.12.2026 12:00:00", AUDIT_PAYMENT_REVERTED, 300_000),
        ("01.12.2026 09:00:00", AUDIT_PAYMENT_CONFIRMED, 200_000),
        ("30.11.2026 09:00:00", AUDIT_PAYMENT_CONFIRMED, 999_999),
        ("02.12.2026 13:00:00", "other_action", 5),
    ]
    cash = summarize_cash(rows, date(2026, 12, 2))
    assert cash == {"today_count": 1, "today_amount": 400_000, "month_count": 2, "month_amount": 600_000}
    assert format_uzs(600_000) == "600,000"


def test_delivery_errors_are_human_uzbek():
    from app.handlers.payments import _humanize_delivery_error

    assert _humanize_delivery_error(Exception("Forbidden: bot was blocked by the user")) == "botni bloklagan"
    assert "chat topilmadi" in _humanize_delivery_error(Exception("Bad Request: chat not found"))
    assert _humanize_delivery_error(Exception("weird")) == "xabar yetkazilmadi"
