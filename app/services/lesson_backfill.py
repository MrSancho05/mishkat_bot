"""
📅 Never leave a held lesson blank.

Every live (non-cancelled) lesson date of a group's ACTIVE cycle that is
already over (``lesson_date <= last_date``, Asia/Tashkent) and has NO
attendance at all is treated as held: every enrolled, active student gets
✅ (Sheets + the SQLite lesson counter), silently — no student / parent /
group notification for a lesson that is days old.

Eligibility of one student on a date:
* SQLite enrollment record (``student_enrollments``): "📚 Oy boshidan" ->
  every lesson; otherwise lessons on / after ``joined_from`` (today's lesson
  included);
* no record but a prorated override for this cycle ("🆕 Bugundan qo‘shildi"
  before records existed): only the last ``remaining_lessons`` lessons;
* neither: an old member of the group -> every lesson.

A column some students are already marked in (the teacher did take the
attendance) is never "re-held": only students with an explicit enrollment
record who are eligible but still blank get their ✅ there. Existing ✅ / ❌
marks are never overwritten.

Runs: at start-up (past dates), every evening (today included), and right
after a group is created / its start date moves (today included).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta
from typing import Any, Callable, Optional

from app.utils import today_tashkent

logger = logging.getLogger(__name__)

PRESENT = "✅"


def _norm_sid(value: Any) -> str:
    return str(value or "").strip().upper()


def _is_marked(mark: Any) -> bool:
    from app.sheets import _is_recorded_mark

    return _is_recorded_mark(mark)


def student_eligible(
    sid: str,
    lesson_day: date,
    position: int,
    live_total: int,
    enrollments: dict[str, dict[str, Any]],
    overrides: dict[str, int],
) -> tuple[bool, bool]:
    """(eligible, has_explicit_record) of one student on one lesson date."""
    rec = enrollments.get(sid)
    if rec:
        if rec.get("from_cycle_start"):
            return True, True
        joined = rec.get("joined_from")
        return (joined is None or lesson_day >= joined), True
    remaining = overrides.get(sid)
    if remaining is not None and live_total > 0:
        return position >= max(0, live_total - int(remaining)), False
    return True, False


def plan_lesson_backfill(
    cycle: dict[str, Any],
    dated: list[tuple[dict[str, Any], date]],
    cancelled_cols: set[int],
    last_date: date,
    *,
    active_ids: set[str],
    enrollments: dict[str, dict[str, Any]],
    overrides: dict[str, int],
    cancelled_lessons: Optional[set[tuple[str, int]]] = None,
    provisional: Optional[dict[tuple[str, int], set[str]]] = None,
) -> list[dict[str, Any]]:
    """
    [{"col_idx", "date", "session", "lesson_number", "full_column",
      "rows": [row_idx...], "student_ids": [...]}] — the ✅ cells to write.
    Ids in ``active_ids`` / ``enrollments`` / ``overrides`` are normalized
    (``_norm_sid``). ``provisional``: ✅ a student got only for joining the
    group; alone they do not make a column "already marked".
    """
    from app.sheets import lesson_column_key

    cancelled_lessons = cancelled_lessons or set()
    live: list[tuple[dict[str, Any], date]] = []
    for dc, d in dated:
        session = int(dc.get("session") or 0)
        iso = d.isoformat()
        if dc["col_idx"] in cancelled_cols:
            continue
        if (iso, 0) in cancelled_lessons or (iso, session) in cancelled_lessons:
            continue
        live.append((dc, d))
    live_total = len(live)
    rows = [
        r for r in cycle.get("student_rows") or []
        if _norm_sid(r.get("student_id")) in active_ids
    ]
    plan: list[dict[str, Any]] = []
    for position, (dc, d) in enumerate(live):
        if d > last_date:
            continue
        col = dc["col_idx"]
        joined_only = (provisional or {}).get(lesson_column_key(dc), set())
        marked_ids = {
            _norm_sid(r.get("student_id"))
            for r in cycle.get("student_rows") or []
            if _is_marked((r.get("marks") or {}).get(col, ""))
        }
        column_marked = bool(marked_ids - joined_only)
        picked: list[dict[str, Any]] = []
        for r in rows:
            if _is_marked((r.get("marks") or {}).get(col, "")):
                continue
            sid = _norm_sid(r.get("student_id"))
            eligible, explicit = student_eligible(
                sid, d, position, live_total, enrollments, overrides
            )
            if not eligible or (column_marked and not explicit):
                continue
            picked.append(r)
        # Nobody left to mark, but the lesson itself was never counted as held
        # (every student only has the enrollment ✅): still report it.
        if not picked and (column_marked or not marked_ids):
            continue
        plan.append(
            {
                "col_idx": col,
                "date": d,
                "session": int(dc.get("session") or 0) or None,
                "lesson_number": position + 1,
                "full_column": not column_marked,
                "rows": [r["row_idx"] for r in picked],
                "student_ids": [str(r.get("student_id") or "").strip() for r in picked],
            }
        )
    return plan


async def _planner_inputs(sheets: Any, group_name: str) -> dict[str, Any]:
    from app import database

    students = await asyncio.to_thread(sheets.get_all_students, group_name, True)
    active_ids = {_norm_sid(s.get("Talaba_ID")) for s in students if str(s.get("Talaba_ID") or "").strip()}
    enrollments = {_norm_sid(k): v for k, v in (await database.get_group_enrollments(group_name)).items()}
    group_key = str(group_name or "").strip().lower()
    raw_overrides = await database.get_cycle_overrides_for_students(
        [str(s.get("Talaba_ID") or "").strip() for s in students]
    )
    cancelled = await database.list_cancelled_lessons(group_name)
    return {
        "students": students,
        "active_ids": active_ids,
        "enrollments": enrollments,
        "raw_overrides": raw_overrides,
        "group_key": group_key,
        "cancelled": cancelled,
    }


def make_planner(inputs: dict[str, Any], last_date: date) -> Callable[..., list[dict[str, Any]]]:
    def planner(
        cycle: dict[str, Any],
        dated: list,
        cancelled_cols: set[int],
        provisional: Optional[dict[tuple[str, int], set[str]]] = None,
    ) -> list[dict[str, Any]]:
        title = str(cycle.get("title") or "")
        overrides = {
            _norm_sid(sid): int(o["remaining_lessons"])
            for sid, items in inputs["raw_overrides"].items()
            for o in items
            if o.get("group_name") == inputs["group_key"] and o.get("cycle_title") == title
        }
        return plan_lesson_backfill(
            cycle, dated, cancelled_cols, last_date,
            active_ids=inputs["active_ids"],
            enrollments=inputs["enrollments"],
            overrides=overrides,
            cancelled_lessons=inputs["cancelled"],
            provisional=provisional,
        )

    return planner


async def reconcile_group_lessons(
    bot: Any,
    sheets: Any,
    group_name: str,
    include_today: bool,
    today: Optional[date] = None,
) -> dict[str, Any]:
    """Fills the group's held-but-blank lessons; returns the sheet result."""
    from app import database
    from app.services import group_freeze

    today_val = today or today_tashkent()
    last_date = today_val if include_today else today_val - timedelta(days=1)
    try:
        group = await asyncio.to_thread(sheets.get_group, group_name)
    except Exception:
        group = None
    if await group_freeze.is_group_frozen(group_name, group):
        return {"filled": [], "reason": "frozen"}
    inputs = await _planner_inputs(sheets, group_name)
    if not inputs["active_ids"]:
        return {"filled": [], "reason": "no_students"}
    result = await asyncio.to_thread(
        sheets.backfill_held_lessons, group_name, make_planner(inputs, last_date)
    )
    filled = list(result.get("filled") or [])
    if not filled:
        return result
    try:
        await database.upsert_group_counter(group_name, lesson_count=int(result.get("lesson_count") or 0))
    except Exception:
        logger.exception("[LESSON_BACKFILL] counter mirror failed for %s", group_name)
    for item in filled:
        day_iso = item["date"].isoformat()
        for session_key in {0, int(item.get("session") or 0)}:
            try:
                # The lesson is held: no teacher escalation stage may follow.
                await database.claim_attendance_escalation(group_name, day_iso, session_key, 3)
            except Exception:
                logger.debug("[LESSON_BACKFILL] escalation claim failed", exc_info=True)
    first = next((i for i in filled if i["lesson_number"] == 1 and i["full_column"]), None)
    if first is not None:
        await _charge_new_cycle(bot, sheets, group_name, str(result.get("cycle_title") or ""), inputs["students"])
    logger.info(
        "[LESSON_BACKFILL] %s %r: %s",
        group_name,
        result.get("cycle_title"),
        ", ".join(f"{i['date'].strftime('%d.%m')}×{len(i['student_ids'])}" for i in filled),
    )
    return result


async def _charge_new_cycle(
    bot: Any, sheets: Any, group_name: str, cycle_title: str, students: list[dict[str, Any]]
) -> None:
    """The cycle's 1st lesson was back-filled: its fee is due now (same rule
    as a marked 1st lesson), prepaid students pay from their advance."""
    from app.services.cycle_fee import activate_cycle_fee_on_first_lesson

    by_id = {str(s.get("Talaba_ID") or "").strip(): s for s in students}
    try:
        items = await activate_cycle_fee_on_first_lesson(sheets, group_name, cycle_title, 1, False, by_id)
    except Exception:
        logger.exception("[LESSON_BACKFILL] cycle fee failed for %s %r", group_name, cycle_title)
        return
    if not items or bot is None:
        return
    try:
        from app.services.payment_receipts import apply_advance_on_new_cycle

        await apply_advance_on_new_cycle(bot, group_name, cycle_title, items)
    except Exception:
        logger.exception("[LESSON_BACKFILL] advance apply failed for %s", group_name)


async def reconcile_all_groups(bot: Any, include_today: bool, today: Optional[date] = None) -> int:
    """Every active (non-frozen) group; returns the number of lessons filled."""
    from app.services import group_freeze
    from app.sheets import get_sheets_manager

    sheets = get_sheets_manager()
    try:
        groups = await asyncio.to_thread(sheets.get_all_groups)
        groups = await group_freeze.active_groups(groups)
    except Exception:
        logger.exception("[LESSON_BACKFILL] groups load failed")
        return 0
    total = 0
    for group in groups:
        name = str(group.get("Guruh_Nomi") or "").strip()
        if not name:
            continue
        try:
            res = await reconcile_group_lessons(bot, sheets, name, include_today, today)
            total += len(res.get("filled") or [])
        except Exception:
            logger.exception("[LESSON_BACKFILL] group %r failed", name)
    return total


def schedule_group_backfill(bot: Any, group_name: str) -> None:
    """Fire-and-forget pass right after a group is created / its start moves
    (today's lesson counts as held)."""

    async def _run() -> None:
        from app.sheets import get_sheets_manager

        try:
            await reconcile_group_lessons(bot, get_sheets_manager(), group_name, include_today=True)
        except Exception:
            logger.exception("[LESSON_BACKFILL] post-edit pass failed for %s", group_name)

    try:
        task = asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


_tasks: set[asyncio.Task] = set()
