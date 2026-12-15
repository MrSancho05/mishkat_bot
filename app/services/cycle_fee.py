"""
New-month (cycle) fee — charged ONLY after the cycle's 1st lesson is marked.

A cycle block is created at the end of the previous cycle (or on rollover /
group creation) WITHOUT charging anybody. The new month's tuition is assigned
the moment the 1st lesson (1-dars) of that cycle gets its attendance —
whether a teacher / admin submitted it or the stage 3 auto-attendance did:

* every ACTIVE ("O'qiyapti") student of the cycle whose row is not yet paid
  gets the cycle title added to Qarzdor_Oylar in Google Sheets (title-deduped)
  and a row in the SQLite ledger ``cycle_fee_charges``;
* the caller then sends the student and the parents the new-month payment
  notice in their saved script (latn / cyrl).

Idempotent: the activation is claimed once per (group, cycle) in SQLite, so a
re-saved or edited 1st lesson never charges or notifies twice. A cycle that was
created by the legacy upfront-charge code (no "pending" marker) is not charged
again — its students only get the notice.

Debt views stay consistent automatically: Qarzdor_Oylar drives the amounts and
SheetsManager.extract_unpaid_cycles ignores cycles with no marked lesson yet.
"""

import asyncio
import logging
from typing import Any

from app import database
from app.debt_view import get_group_monthly_fee

logger = logging.getLogger(__name__)

ACTIVE_STATUS = "O'qiyapti"


def _is_active(student: dict[str, Any]) -> bool:
    return str(student.get("Status") or "").strip() == ACTIVE_STATUS


async def _prorated_amounts(group_name: str, cycle_title: str, sids: list[str]) -> dict[str, int]:
    """Custom amounts of "🆕 Bugundan qo‘shildi" students for exactly this cycle."""
    if not sids:
        return {}
    try:
        overrides = await database.get_cycle_overrides_for_students(sids)
    except Exception:
        logger.exception("[CYCLE_FEE] overrides lookup failed for %s", group_name)
        return {}
    title = str(cycle_title or "").strip()
    group_key = str(group_name or "").strip().lower()
    out: dict[str, int] = {}
    for sid, items in (overrides or {}).items():
        for item in items or []:
            if (
                str(item.get("cycle_title") or "").strip() == title
                and str(item.get("group_name") or "").strip().lower() == group_key
                and int(item.get("custom_amount") or 0) > 0
            ):
                out[str(sid)] = int(item["custom_amount"])
    return out


async def activate_cycle_fee_on_first_lesson(
    sheets: Any,
    group_name: str,
    cycle_title: str,
    lesson_number: int,
    is_resubmit: bool,
    students_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Charges the new month when THIS attendance completed the cycle's 1st lesson
    (or, when 1-dars was cancelled, the cycle's first lesson with attendance).
    Returns [{"student": dict, "amount": int, "charged": bool}] — the students
    to notify (empty when nothing was due: not the 1st lesson, a re-save, the
    cycle already activated, or everybody already paid).
    The given student dicts get their fresh Qarzdor_Oylar, so the attendance
    notice's debt note in the same submit already includes the new month.
    """
    title = str(cycle_title or "").strip()
    if is_resubmit or not title or not group_name or int(lesson_number or 0) < 1:
        return []
    try:
        snapshot = await asyncio.to_thread(sheets.get_cycle_fee_snapshot, group_name, title)
    except Exception:
        logger.exception("[CYCLE_FEE] could not read cycle %s %r", group_name, title)
        return []
    # The cycle's FIRST held lesson: normally 1-dars; if 1-dars was cancelled,
    # the first lesson that actually got attendance (only one marked column).
    if not snapshot.get("found") or (
        int(lesson_number) != 1 and int(snapshot.get("marked_columns") or 0) > 1
    ):
        return []
    claim = await database.claim_cycle_fee_activation(group_name, title)
    if claim is None:
        logger.info("[CYCLE_FEE] %s %r already activated; nothing to charge", group_name, title)
        return []
    rows = snapshot.get("rows") or []
    try:
        fee = int(await get_group_monthly_fee(sheets, group_name) or 0)
    except Exception:
        logger.exception("[CYCLE_FEE] fee lookup failed for %s", group_name)
        from app.debt_view import default_monthly_fee

        fee = default_monthly_fee()

    due: list[tuple[str, dict[str, Any]]] = []
    for row in rows:
        sid = str(row.get("student_id") or "").strip()
        student = students_by_id.get(sid)
        if not sid or row.get("paid") or not student or not _is_active(student):
            continue
        due.append((sid, student))
    prorated = await _prorated_amounts(group_name, title, [sid for sid, _ in due])

    result: list[dict[str, Any]] = []
    for sid, student in due:
        amount = prorated.get(sid, fee)
        charged = False
        if claim.get("pending"):
            if await database.has_cycle_fee_charge(group_name, title, sid):
                continue
            try:
                ok = await asyncio.to_thread(sheets.add_debt_cycle, sid, title)
            except Exception:
                logger.exception("[CYCLE_FEE] Sheets charge failed for %s in %s", sid, group_name)
                ok = False
            if not ok:
                continue
            await database.record_cycle_fee_charge(group_name, title, sid, amount)
            charged = True
            try:
                fresh = await asyncio.to_thread(sheets.get_student_by_id, sid)
            except Exception:
                fresh = None
            if fresh is not None:
                student["Qarzdor_Oylar"] = str(fresh.get("Qarzdor_Oylar") or "")
        else:
            # Legacy cycle: already charged when it was created -> ledger only.
            if not await database.record_cycle_fee_charge(group_name, title, sid, amount):
                continue
        result.append({"student": student, "amount": amount, "charged": charged})
    charged_ids = [str(it["student"].get("Talaba_ID") or "") for it in result if it["charged"]]
    if charged_ids:
        # New month on Qarzdor_Oylar -> every view / cache in step at once.
        await database.sync_students_debt_batch(charged_ids, sheets=sheets, reason="new month charged")
    logger.info(
        "[CYCLE_FEE] %s %r activated on 1-dars: %d student(s) %s (fee %s)",
        group_name,
        title,
        len(result),
        "charged" if claim.get("pending") else "notified (legacy upfront charge)",
        fee,
    )
    return result
