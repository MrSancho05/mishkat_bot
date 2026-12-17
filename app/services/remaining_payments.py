"""
⚠️ "Qolgan to'lovlar" block: what a student (or a whole family) still owes,
with the exact lesson range of every month.

    —
    ⚠️ Qolgan to'lovlar:
    * Tugagan oy (qarz): 17.11.2026 – 12.12.2026 (425,000 so'm)
    * Yangi boshlangan oy (1-dars boshlangan): 15.12.2026 – 09.01.2027 (425,000 so'm)
    💰 Jami to'lanishi kerak: 850,000 so'm

* "Tugagan oy (qarz)": an unpaid old month (old cycle or old-debt row) or an
  unpaid cycle whose lessons are all held — range = its real lesson dates.
* "Yangi boshlangan oy (1-dars boshlangan)": the unpaid current cycle whose
  1st lesson was already held (attendance) but which is not finished yet —
  range = 1st held lesson date until the projected last lesson.
* A current cycle without any held lesson is not owed yet (the fee is charged
  only after the 1st lesson) and is never listed.

The block is empty ("") when nothing remains, so callers can append it as-is.
"""

from __future__ import annotations

import html
import logging
from datetime import date
from typing import Any, Iterable, Optional

from app.services.money_input import format_amount
from app.services.period_span import (
    _group_schedule,
    compute_lesson_period_span,
    fmt_date,
    span_from_cycle,
    span_from_row,
    to_date,
)

logger = logging.getLogger(__name__)

DONE = "done"
NEW = "new"

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "title": "⚠️ <b>Qolgan to'lovlar:</b>",
        DONE: "Tugagan oy (qarz)",
        NEW: "Yangi boshlangan oy (1-dars boshlangan)",
        "line": "* {label}: {range} ({amount} so'm)",
        "child": "👦 <b>{name}</b>",
        "total": "💰 Jami to'lanishi kerak: <b>{amount} so'm</b>",
        "family_total": "💰 Oila bo'yicha jami to'lanishi kerak: <b>{amount} so'm</b>",
    },
    "cyrl": {
        "title": "⚠️ <b>Қолган тўловлар:</b>",
        DONE: "Тугаган ой (қарз)",
        NEW: "Янги бошланган ой (1-дарс бошланган)",
        "line": "* {label}: {range} ({amount} сўм)",
        "child": "👦 <b>{name}</b>",
        "total": "💰 Жами тўланиши керак: <b>{amount} сўм</b>",
        "family_total": "💰 Оила бўйича жами тўланиши керак: <b>{amount} сўм</b>",
    },
}

_NOT_HELD = {"", "⏳", "-", "—"}


def _tx(key: str, lang: str) -> str:
    return (TEXTS.get(lang) or TEXTS["latn"])[key]


def range_text(start: Any, end: Any = None) -> str:
    """'17.11.2026 – 12.12.2026' (en dash); '' without a start date."""
    s, e = to_date(start), to_date(end)
    if s is None:
        return ""
    return f"{fmt_date(s)} – {fmt_date(e or s)}"


def held_lesson_dates(cycle: dict[str, Any]) -> list[date]:
    """Dates of the cycle's lessons that already have an attendance mark."""
    year = int(cycle.get("cycle_year") or 0) or date.today().year
    out: list[date] = []
    prev_month: Optional[int] = None
    running_year = year
    for lesson in cycle.get("enriched_lessons") or cycle.get("lessons") or []:
        raw = str(lesson.get("date") or "").strip()
        mark = str(lesson.get("mark") or "").strip()
        parts = raw.split(".")
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        day_v, month_v = int(parts[0]), int(parts[1])
        if len(parts) >= 3 and parts[2][:4].isdigit():
            running_year = int(parts[2][:4])
        elif prev_month is not None and month_v < prev_month:
            running_year += 1
        prev_month = month_v
        if mark in _NOT_HELD:
            continue
        try:
            out.append(date(running_year, month_v, day_v))
        except ValueError:
            continue
    return out


def _expected_lessons(cycle: dict[str, Any], group: Optional[dict[str, Any]]) -> int:
    _days, count, _daily = _group_schedule(group or {})
    prorated = int(cycle.get("prorated_remaining") or 0)
    return prorated if prorated > 0 else count


def classify_queue(
    queue: dict[str, Any],
    group: Optional[dict[str, Any]] = None,
    stored_periods: Optional[dict[str, dict[str, Any]]] = None,
) -> list[dict[str, Any]]:
    """
    Pure: debt_queue.build_queue() result -> remaining entries
    [{"kind": DONE|NEW, "start", "end", "amount", "source"}], oldest first.
    ``stored_periods`` = {cycle_title: cycle_periods row} (exact recorded range).
    """
    entries: list[dict[str, Any]] = []
    stored = stored_periods or {}
    for item in queue.get("items") or []:
        due = int(item.get("due") or 0)
        if due <= 0:
            continue
        if item.get("kind") == "legacy":
            span = span_from_row(item.get("row") or {})
            entries.append({
                "kind": DONE, "start": span.get("start"), "end": span.get("end"),
                "amount": due, "source": str(item.get("source") or ""),
            })
            continue
        cycle = item.get("cycle") or {}
        title = str(item.get("cycle_title") or "").strip()
        held = held_lesson_dates(cycle)
        expected = _expected_lessons(cycle, group)
        completed = bool(item.get("is_old")) or (expected > 0 and len(held) >= expected)
        rec = stored.get(title) or {}
        rec_start, rec_end = to_date(rec.get("period_start_date")), to_date(rec.get("period_end_date"))
        if completed:
            if held:
                start, end = min(held), max(held)
            elif rec_start:
                start, end = rec_start, rec_end or rec_start
            else:
                span = span_from_cycle(cycle)
                start, end = span.get("start"), span.get("end")
            entries.append({"kind": DONE, "start": start, "end": end, "amount": due, "source": title})
            continue
        if not held:
            continue  # 1st lesson not held yet: not owed (charged after the 1st lesson)
        start = min(held)
        end: Optional[date] = None
        if rec_start == start and rec_end:
            end = rec_end
        if end is None:
            projected = compute_lesson_period_span(group or {}, start, lesson_count=expected)
            end = projected.get("end") if projected else None
        if end is None:
            end = span_from_cycle(cycle).get("end") or max(held)
        entries.append({"kind": NEW, "start": start, "end": end, "amount": due, "source": title})
    return entries


def _entry_line(entry: dict[str, Any], lang: str) -> str:
    rng = range_text(entry.get("start"), entry.get("end")) or html.escape(str(entry.get("source") or "—"))
    return _tx("line", lang).format(
        label=_tx(entry["kind"], lang), range=rng, amount=format_amount(int(entry["amount"]))
    )


def render_block(
    groups: Iterable[tuple[str, list[dict[str, Any]]]], lang: str = "latn"
) -> str:
    """
    groups = [(student_name, entries), ...]. One student -> plain lines; several
    students with debts -> a sub-header per child and the family total.
    """
    lg = "cyrl" if lang == "cyrl" else "latn"
    owing = [(name, ents) for name, ents in groups if ents]
    if not owing:
        return ""
    lines = ["—", _tx("title", lg)]
    family = len(owing) > 1
    total = 0
    for name, ents in owing:
        if family:
            lines.append(_tx("child", lg).format(name=html.escape(str(name or "—"))))
        for entry in ents:
            lines.append(_entry_line(entry, lg))
            total += int(entry["amount"])
    lines.append(_tx("family_total" if family else "total", lg).format(amount=format_amount(total)))
    return "\n".join(lines)


async def _stored_periods(group_name: str, titles: Iterable[str]) -> dict[str, dict[str, Any]]:
    from app import database

    out: dict[str, dict[str, Any]] = {}
    for title in titles:
        if not title:
            continue
        try:
            rec = await database.get_cycle_period(group_name, title)
        except Exception:
            logger.debug("cycle_periods lookup failed", exc_info=True)
            rec = None
        if rec:
            out[title] = rec
    return out


async def student_entries(
    student: dict[str, Any],
    group_name: Optional[str] = None,
    sheets: Any = None,
) -> list[dict[str, Any]]:
    """Remaining entries of one student in their group (never raises)."""
    from app.services import debt_queue

    sid = str(student.get("Talaba_ID") or "").strip()
    gname = str(group_name or student.get("Guruh") or "").strip()
    if not sid or not gname:
        return []
    try:
        if sheets is None:
            from app.handlers import payments as P

            sheets = P.get_sheets_manager()
        group = await sheets.a_get_group(gname) or {}
    except Exception:
        group = {}
    try:
        queue = await debt_queue.load_queue(gname, sid)
    except Exception:
        logger.exception("[REMAINING] queue load failed for %s / %s", gname, sid)
        return []
    titles = [str(i.get("cycle_title") or "") for i in queue.get("items") or [] if i.get("kind") == "cycle"]
    stored = await _stored_periods(gname, titles)
    return classify_queue(queue, group, stored)


async def block_for_student(
    student: dict[str, Any], lang: str = "latn", group_name: Optional[str] = None, sheets: Any = None
) -> str:
    name = str(student.get("F.I.O.") or student.get("Talaba_ID") or "").strip()
    return render_block([(name, await student_entries(student, group_name, sheets))], lang)


async def block_for_family(
    students: Iterable[dict[str, Any]], lang: str = "latn", sheets: Any = None
) -> str:
    """Combined block for a parent / family account (every child once)."""
    seen: set[str] = set()
    groups: list[tuple[str, list[dict[str, Any]]]] = []
    for stu in students:
        sid = str(stu.get("Talaba_ID") or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        name = str(stu.get("F.I.O.") or sid).strip()
        groups.append((name, await student_entries(stu, None, sheets)))
    return render_block(groups, lang)


__all__ = [
    "DONE",
    "NEW",
    "block_for_family",
    "block_for_student",
    "classify_queue",
    "held_lesson_dates",
    "range_text",
    "render_block",
    "student_entries",
]
