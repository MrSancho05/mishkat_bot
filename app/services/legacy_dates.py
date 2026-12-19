"""
📅 Old-debt (legacy) month dates: analysis + entry, shared by the
"📅 Sanalarni tahlil / kiritish" buttons and the AI agent.

* ``analysis_block`` – the "📊 Eski qarzlar tahlili" block: unpaid month count,
  total unpaid amount and each month's exact DD.MM.YYYY — DD.MM.YYYY range +
  spanned month(s) (or "Sana kiritilmagan").
* ``apply_legacy_dates`` – sets one old month's range: an explicit range is
  kept as is, a lone start date gets its end from the group's lesson days and
  monthly lesson count; ``cascade=True`` also fills every following old month
  back to back (next lesson day after the previous end).
"""

from __future__ import annotations

import html
import logging
from datetime import date
from typing import Any, Optional

from app import database
from app.services.money_input import format_amount
from app.services.period_span import (
    compute_lesson_period_span,
    next_period_start,
    no_dates_text,
    period_dash,
    span_from_row,
    spanned_months_label,
    to_date,
)

logger = logging.getLogger(__name__)

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "title": "📊 <b>Eski qarzlar tahlili</b>",
        "totals": "🧮 To‘lanmagan oylar: <b>{months} ta</b> · Jami: <b>{amount} so'm</b>",
        "all_paid": "✅ Barcha eski qarzlar to‘langan.",
        "line": "#{idx} {icon} <b>{amount} so'm</b> — {dates}",
        "dates": "📅 {range} · <b>{label}</b>",
        "no_dates": "📅 <i>{none}</i>",
        "missing_hint": "ℹ️ Sanasi kiritilmagan oylar: {items}",
    },
    "cyrl": {
        "title": "📊 <b>Эски қарзлар таҳлили</b>",
        "totals": "🧮 Тўланмаган ойлар: <b>{months} та</b> · Жами: <b>{amount} сўм</b>",
        "all_paid": "✅ Барча эски қарзлар тўланган.",
        "line": "#{idx} {icon} <b>{amount} сўм</b> — {dates}",
        "dates": "📅 {range} · <b>{label}</b>",
        "no_dates": "📅 <i>{none}</i>",
        "missing_hint": "ℹ️ Санаси киритилмаган ойлар: {items}",
    },
}


def _tx(key: str, lang: str, **kwargs: Any) -> str:
    table = TEXTS.get(lang) or TEXTS["latn"]
    return table[key].format(**kwargs)


def _row_amount(row: dict[str, Any]) -> int:
    remaining = max(0, int(row.get("amount") or 0))
    if int(row.get("is_paid") or 0):
        return max(remaining, int(row.get("original_amount") or 0))
    return remaining


def row_dates_text(row: dict[str, Any], lang: str, escape: bool = True) -> str:
    span = span_from_row(row)
    if not span:
        return _tx("no_dates", lang, none=no_dates_text(lang))
    label = spanned_months_label(span["start"], span["end"], lang)
    return _tx(
        "dates",
        lang,
        range=period_dash(span["start"], span["end"]),
        label=html.escape(label) if escape else label,
    )


def analysis_block(rows: list[dict[str, Any]], lang: str) -> str:
    """'📊 Eski qarzlar tahlili' (HTML) for ALL old-debt rows of a student."""
    lines = [_tx("title", lang)]
    unpaid = [r for r in rows if not int(r.get("is_paid") or 0)]
    if unpaid:
        lines.append(
            _tx(
                "totals",
                lang,
                months=len(unpaid),
                amount=format_amount(sum(max(0, int(r.get("amount") or 0)) for r in unpaid)),
            )
        )
    else:
        lines.append(_tx("all_paid", lang))
    for idx, row in enumerate(rows, start=1):
        paid = bool(int(row.get("is_paid") or 0))
        lines.append(
            _tx(
                "line",
                lang,
                idx=idx,
                icon="✅" if paid else "❗️",
                amount=format_amount(_row_amount(row)),
                dates=row_dates_text(row, lang),
            )
        )
    missing = [f"#{i}" for i, r in enumerate(rows, start=1) if not span_from_row(r)]
    if missing and rows:
        lines.append(_tx("missing_hint", lang, items=", ".join(missing)))
    return "\n".join(lines)


def analysis_data(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Plain (AI tool) version of the analysis block."""
    months: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, start=1):
        span = span_from_row(row)
        months.append(
            {
                "index": idx,
                "debt_id": int(row.get("id") or 0),
                "label": f"{idx}-eski oy",
                "source": str(row.get("cycle_label") or ""),
                "amount": _row_amount(row),
                "is_paid": bool(int(row.get("is_paid") or 0)),
                "start": span["start"].strftime("%d.%m.%Y") if span else "",
                "end": span["end"].strftime("%d.%m.%Y") if span else "",
                "months": spanned_months_label(span["start"], span["end"], "latn") if span else "",
                "months_cyrl": spanned_months_label(span["start"], span["end"], "cyrl") if span else "",
                "dates": period_dash(span["start"], span["end"]) if span else "Sana kiritilmagan",
            }
        )
    unpaid = [m for m in months if not m["is_paid"]]
    return {
        "unpaid_months": len(unpaid),
        "unpaid_total": sum(m["amount"] for m in unpaid),
        "unpaid_total_text": f"{format_amount(sum(m['amount'] for m in unpaid))} so'm",
        "months": months,
        "missing_dates": [m["index"] for m in months if not m["start"]],
    }


async def student_group(student: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Schedule source for old months: the current group, else Sobiq_Guruh."""
    if not student:
        return None
    from app.sheets import get_sheets_manager

    sheets = get_sheets_manager()
    for col in ("Guruh", "Sobiq_Guruh"):
        name = str(student.get(col) or "").strip()
        if not name:
            continue
        try:
            grp = await sheets.a_get_group(name)
        except Exception:
            logger.debug("Group lookup failed for %s", name, exc_info=True)
            grp = None
        if grp:
            return grp
    return None


def plan_spans(
    group: Optional[dict[str, Any]],
    rows: list[dict[str, Any]],
    index: int,
    start: Any,
    end: Any = None,
    cascade: bool = False,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """[(row, {"start", "end"})] the change would write (index is 1-based)."""
    if index < 1 or index > len(rows):
        return []
    first_start = to_date(start)
    if first_start is None:
        return []
    explicit_end = to_date(end)
    targets = rows[index - 1:] if cascade else [rows[index - 1]]
    plan: list[tuple[dict[str, Any], dict[str, Any]]] = []
    cur_start: Optional[date] = first_start
    for pos, row in enumerate(targets):
        if cur_start is None:
            break
        if pos == 0 and explicit_end is not None:
            span = {"start": cur_start, "end": max(cur_start, explicit_end)}
        else:
            computed = compute_lesson_period_span(group, cur_start)
            if not computed:
                break
            span = {"start": computed["start"], "end": computed["end"]}
        plan.append((row, span))
        cur_start = next_period_start(group, span["end"])
    return plan


async def apply_legacy_dates(
    student_id: str,
    index: int,
    start: Any,
    end: Any = None,
    cascade: bool = False,
    group: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Writes the plan; returns the updated legacy rows (with their spans).
    Each row carries ``history_synced`` = re-labelled To'lov tarixi entries."""
    rows = await database.get_legacy_debts(str(student_id), include_paid=True)
    if group is None:
        from app.sheets import get_sheets_manager

        student = await get_sheets_manager().a_get_student_by_id(str(student_id))
        group = await student_group(student)
    updated: list[dict[str, Any]] = []
    for row, span in plan_spans(group, rows, index, start, end, cascade):
        saved = await database.set_legacy_debt_period(
            int(row["id"]),
            span["start"].strftime("%d.%m.%Y"),
            span["end"].strftime("%d.%m.%Y"),
            spanned_months_label(span["start"], span["end"], "latn"),
        )
        if saved:
            # 🔄 Already (partly) paid month: its 📜 To'lov tarixi entries now
            # name the exact months / dates instead of "Avvalgi qarz".
            try:
                from app.services.debt_queue import sync_legacy_history

                saved["history_synced"] = await sync_legacy_history(saved)
            except Exception:
                logger.exception("[LEGACY_DATES] history sync failed for #%s", saved.get("id"))
                saved["history_synced"] = 0
            updated.append(saved)
    logger.info(
        "[LEGACY_DATES] %s #%s start=%s end=%s cascade=%s -> %s row(s)",
        student_id, index, start, end, cascade, len(updated),
    )
    return updated
