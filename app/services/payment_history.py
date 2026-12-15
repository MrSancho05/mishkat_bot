"""
📜 To'lov tarixi: one ledger row per confirmed payment (button or AI, full or
partial, old-debt FIFO settlements, reverts as negative rows). Stored in
SQLite (payment_history) and mirrored best-effort to the Tolov_Tarixi sheet.
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any, Optional

from app import database
from app.services.fin_texts import ft, money, role_name

logger = logging.getLogger(__name__)

PAGE_SIZE = 10


async def actor_role_label(actor_id: Optional[int]) -> str:
    """'Admin' for admins, 'Ustoz' for everyone else who can confirm payments."""
    if not actor_id:
        return "Tizim"
    try:
        from app.config import ADMIN_IDS

        if int(actor_id) in set(ADMIN_IDS or ()):
            return "Admin"
        if await database.is_dynamic_admin(int(actor_id)):
            return "Admin"
    except Exception:
        logger.debug("Admin lookup failed for %s", actor_id, exc_info=True)
    return "Ustoz"


async def record_payment(
    student_id: str,
    amount: int,
    period_label: str,
    *,
    actor_id: Optional[int] = None,
    actor_name: str = "",
    actor_role: Optional[str] = None,
    student_name: str = "",
    group_name: str = "",
    sheets: Any = None,
) -> dict[str, Any]:
    """Appends the ledger row (SQLite first, then the Sheets mirror). Never raises."""
    try:
        role = actor_role or await actor_role_label(actor_id)
        row = await database.add_payment_history(
            student_id,
            int(amount or 0),
            period_label,
            confirmed_by_name=actor_name,
            confirmed_by_role=role,
            student_name=student_name,
            group_name=group_name,
        )
    except Exception:
        logger.exception("payment_history write failed for %s", student_id)
        return {}
    if sheets is not None:
        appender = getattr(sheets, "append_payment_history_row", None)
        if callable(appender):
            try:
                await asyncio.to_thread(appender, row)
            except Exception:
                logger.warning("Tolov_Tarixi sheet append failed for %s", student_id, exc_info=True)
    return row


async def render_history(
    student_id: str,
    student_name: str,
    lang: str = "latn",
    page: int = 0,
    group_name: str = "",
    title: Optional[str] = None,
) -> tuple[str, int, int]:
    """Chronological page (10 rows) -> (html text, page, pages)."""
    total_rows = await database.count_payment_history(student_id)
    pages = max(1, (total_rows + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(0, int(page)), pages - 1)
    rows = await database.list_payment_history(
        student_id, limit=PAGE_SIZE, offset=page * PAGE_SIZE
    )
    head = title or ft("hist_title", lang, student_name=html.escape(student_name or student_id))
    lines = [head]
    if group_name:
        lines.append(ft("hist_group", lang, group=html.escape(group_name)))
    lines.append("")
    if not rows:
        lines.append(ft("hist_empty", lang))
        return "\n".join(lines), page, pages
    for idx, row in enumerate(rows, start=page * PAGE_SIZE + 1):
        lines.append(
            ft(
                "hist_line",
                lang,
                n=idx,
                when=html.escape(str(row.get("confirmed_at") or "")),
                amount=money(row.get("amount"), lang) if int(row.get("amount") or 0) >= 0
                else "−" + money(abs(int(row.get("amount") or 0)), lang),
                period=html.escape(str(row.get("target_period_label") or "—")),
                by=html.escape(str(row.get("confirmed_by_name") or "—")),
                role=role_name(str(row.get("confirmed_by_role") or ""), lang),
            )
        )
    all_rows = await database.list_payment_history(student_id)
    total = sum(int(r.get("amount") or 0) for r in all_rows)
    lines += ["", ft("hist_total", lang, total=money(max(0, total), lang))]
    if pages > 1:
        lines.append(ft("hist_page", lang, page=page + 1, pages=pages))
    return "\n".join(lines), page, pages


async def history_rows(student_id: str, limit: Optional[int] = None) -> list[dict[str, Any]]:
    """Chronological rows; with ``limit`` only the newest ``limit`` rows."""
    rows = await database.list_payment_history(student_id)
    if limit:
        rows = rows[-int(limit):]
    return rows
