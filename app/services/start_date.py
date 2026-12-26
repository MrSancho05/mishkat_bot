"""
📅 Changing the date a student counts from in the group's running cycle.

One place for the student-edit buttons and the one-time data fixes. It keeps
in step: the enrollment record (joined_from), the student's own ✅ marks, the
fee of this cycle (full, or for the remaining lessons), an existing charge /
partial payment, and Qarzdor_Oylar. Nobody else's data is touched and no
message is sent.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any, Optional

from app import database
from app.debt_view import get_group_monthly_fee
from app.utils import today_tashkent

logger = logging.getLogger(__name__)


async def load(sheets: Any, student: dict[str, Any]) -> dict[str, Any]:
    """The student's current start, fee and lesson dates; {"found": False} when
    they have no row in an active cycle."""
    sid = str(student.get("Talaba_ID") or "").strip()
    group = str(student.get("Guruh") or "").strip()
    view = await asyncio.to_thread(sheets.get_active_cycle_start_view, group, sid)
    view.update(student_id=sid, group=group)
    if not view["found"] or not view["dates"]:
        view["found"] = False
        return view
    row = await sheets.a_get_group(group) or {}
    try:
        total = int(row.get("Oylik_Dars_Soni") or 0)
    except (TypeError, ValueError):
        total = 0
    view["total"] = total or len(view["dates"])
    view["fee"] = int(await get_group_monthly_fee(sheets, group) or 0)
    override = await database.get_cycle_override(sid, group, view["title"])
    view["amount"] = int((override or {}).get("custom_amount") or 0) or view["fee"]
    view["override"] = override
    record = (await database.get_group_enrollments(group)).get(sid)
    first = view["dates"][0]
    if record and record["cycle_title"] == view["title"] and not record["from_cycle_start"]:
        joined = record["joined_from"] or first
        view["start"] = next((d for d in view["dates"] if d >= joined), joined)
    elif override and not record:
        skipped = max(0, view["total"] - int(override["remaining_lessons"]))
        view["start"] = view["dates"][min(skipped, len(view["dates"]) - 1)]
    else:
        view["start"] = first
    view["record"] = record
    return view


def amount_from(view: dict[str, Any], start: date) -> tuple[int, int]:
    """(remaining lessons, amount) when the student counts from ``start``."""
    skipped = sum(1 for d in view["dates"] if d < start)
    if not skipped:
        return view["total"], view["fee"]
    remaining = max(1, view["total"] - skipped)
    return remaining, database.compute_prorated_amount(view["fee"], view["total"], remaining)


async def change(
    sheets: Any,
    student: dict[str, Any],
    start: Optional[date] = None,
    *,
    only_mark: Optional[set[date]] = None,
) -> dict[str, Any]:
    """
    Moves the start to the first lesson on / after ``start`` (None = the
    cycle's first lesson) and recalculates this cycle's fee.
    Returns {"ok", "error", "before": view, "after": view, "marked", "cleared",
    "charge_updated", "debt_before", "debt_after"}; error is "no_cycle" |
    "after_end" | "paid" | "overpaid", and then nothing was changed.
    """
    sid = str(student.get("Talaba_ID") or "").strip()
    before = await load(sheets, student)
    result: dict[str, Any] = {"ok": False, "error": "", "before": before, "marked": [], "cleared": []}
    if not before["found"]:
        result["error"] = "no_cycle"
        return result
    group, title, dates = before["group"], before["title"], before["dates"]
    new_start = dates[0] if start is None else next((d for d in dates if d >= start), None)
    if new_start is None:
        result["error"] = "after_end"
        return result
    remaining, amount = amount_from(before, new_start)
    partial = await database.get_partial_payment(sid, title)
    paid_part = int((partial or {}).get("paid_amount") or 0)
    if before["paid"] and amount != before["amount"]:
        result["error"] = "paid"
        return result
    if paid_part and paid_part >= amount:
        result["error"] = "overpaid"
        return result
    debt_before = await database.compute_student_debt_summary(sid, sheets=sheets)

    # Marks first: if Google is down, nothing about the money has moved yet.
    if new_start > before["start"]:
        result["cleared"] = await asyncio.to_thread(
            sheets.clear_start_marks_before, group, sid, new_start
        )
    result["marked"] = await asyncio.to_thread(
        sheets.mark_start_lessons_for_student, group, sid, today_tashkent(), False, new_start, only_mark
    )
    if paid_part and not before["paid"]:
        await asyncio.to_thread(
            sheets.record_partial_payment, sid, group, title, paid_part, amount - paid_part
        )
        await database.set_partial_payment(sid, group, title, paid_part, amount)
    from_first = new_start == dates[0]
    await database.record_student_enrollment(
        sid, group, title, joined_from=new_start, from_cycle_start=from_first
    )
    if from_first:
        await database.delete_cycle_override(sid, group, title)
    else:
        await database.set_cycle_override(sid, group, title, remaining, amount)
    result["charge_updated"] = await database.update_cycle_fee_charge(group, title, sid, amount)
    debt_after = await database.sync_student_debt_everywhere(sid, sheets=sheets, reason="start date changed")
    result.update(
        ok=True,
        after=await load(sheets, student),
        debt_before=int(debt_before.get("total_debt_amount") or 0),
        debt_after=int(debt_after.get("total_debt_amount") or 0),
    )
    logger.info(
        "[START_DATE] %s in %s %r: %s -> %s, fee %s -> %s, marked %s, cleared %s, debt %s -> %s",
        sid, group, title, before["start"], new_start, before["amount"], amount,
        result["marked"], result["cleared"], result["debt_before"], result["debt_after"],
    )
    return result
