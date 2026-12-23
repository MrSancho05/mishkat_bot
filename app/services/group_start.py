"""
📅 "Oy boshidan" / 🆕 "Bugundan": the one question asked before ANY student
enters a group whose running cycle already has held lessons (date <= today) —
new students, join requests, transfers and restores from the reserve.

The answer ("full" / "new") is applied by
``SheetsManager.a_apply_start_choice``.
"""

from __future__ import annotations

import html
import logging
from typing import Any, Optional

from aiogram.types import InlineKeyboardMarkup

from app.keyboards import enroll_choice_kb
from app.locales import t
from app.services.money_input import format_uzs

logger = logging.getLogger(__name__)

# transfer_start:<choice> -> mode
START_MODES: dict[str, str] = {"cycle": "full", "today": "new"}


def needs_start_choice(info: Optional[dict[str, Any]]) -> bool:
    """True when the cycle has any lesson date <= today."""
    return held_count(info) > 0


def held_count(info: Optional[dict[str, Any]]) -> int:
    info = info or {}
    return int(info.get("held_dates_count") or info.get("past_dates_count") or 0)


async def load_start_info(sheets: Any, group_name: str) -> dict[str, Any]:
    """Elapsed-lesson info of the group's active cycle; {} when unreadable."""
    try:
        return await sheets.a_get_active_cycle_elapsed_info(group_name) or {}
    except Exception:
        logger.exception("Elapsed-lesson lookup failed for %s", group_name)
        return {}


def start_choice_text(info: dict[str, Any], group_name: str, student_name: str, lang: str) -> str:
    return t(
        "enroll_choice_prompt",
        lang,
        group=html.escape(group_name),
        cycle_title=html.escape(str(info.get("cycle_title") or "—")),
        past_count=held_count(info),
        student_name=html.escape(student_name),
    )


def transfer_start_kb(lang: str = "latn") -> InlineKeyboardMarkup:
    return enroll_choice_kb(
        "transfer_start:cycle",
        "transfer_start:today",
        lang,
        extra_row=(t("btn_cancel", lang), "transfer_start:cancel"),
    )


def start_result_lines(result: Optional[dict[str, Any]], lang: str) -> str:
    """What the choice did (marked dates, prorated amount); '' when not asked."""
    result = result or {}
    if result.get("mode") not in {"full", "new"}:
        return ""
    lines: list[str] = []
    dates = list(result.get("marked_dates") or [])
    if dates:
        lines.append(t("start_marked_dates", lang, dates=", ".join(d.strftime("%d.%m") for d in dates)))
    elif result["mode"] == "new":
        lines.append(t("start_marked_none", lang))
    if result["mode"] == "new" and int(result.get("custom_amount") or 0) > 0:
        lines.append(
            t(
                "enroll_result_new",
                lang,
                remaining=int(result.get("remaining_lessons") or 0),
                amount=format_uzs(int(result["custom_amount"])),
            )
        )
    return "\n".join(lines)
