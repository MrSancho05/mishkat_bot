"""
Grammar of the Baza_Talabalar ``Qarzdor_Oylar`` cell — the ONE place that
knows how the cell is written and read.

The cell always shows the student's TOTAL unpaid months:

* cycle part — what it always held: cycle titles
  (``NOYABR 2026 (Sikl #1); DEKABR 2026 (Sikl #2)``) or a bare month count
  (``1``), maintained by the payment / new-month code;
* old-debt part — one trailing token mirroring the unpaid SQLite
  ``legacy_debts`` months: ``Avvalgi qarz: 2 oy``.

Example: ``NOYABR 2026 (Sikl #1); Avvalgi qarz: 2 oy`` = 3 months in total.

Cycle consumers read ONLY the cycle part (``cycle_months`` /
``cycle_titles``); old debts are always taken from SQLite, so the token is a
mirror for people reading the sheet and can never be counted twice.
"""

from __future__ import annotations

import re
from typing import Any

LEGACY_TOKEN_FMT = "Avvalgi qarz: {n} oy"
_LEGACY_TOKEN_RE = re.compile(
    r"^\s*(?:avvalgi\s+qarz|аввалги\s+қарз)\s*[:：]\s*(\d+)\s*(?:oy|ой)?\s*$",
    re.IGNORECASE,
)


def is_legacy_token(item: Any) -> bool:
    return bool(_LEGACY_TOKEN_RE.match(str(item or "")))


def split_debt_raw(raw: Any) -> tuple[str, int]:
    """'TITLE; Avvalgi qarz: 2 oy' -> ('TITLE', 2). The cycle part is returned
    exactly as the cycle code expects it ('' when there is none)."""
    text = str(raw or "").strip()
    if not text or text == "0":
        return "", 0
    legacy = 0
    cycle_items: list[str] = []
    for item in text.split(";"):
        piece = item.strip()
        if not piece or piece == "0":
            continue
        match = _LEGACY_TOKEN_RE.match(piece)
        if match:
            legacy += int(match.group(1))
            continue
        cycle_items.append(piece)
    return "; ".join(cycle_items), legacy


def cycle_raw(raw: Any) -> str:
    return split_debt_raw(raw)[0]


def cycle_months(raw: Any) -> int:
    """Unpaid CYCLE months in the cell (the old-debt token is never counted)."""
    part = cycle_raw(raw)
    if not part or part == "0":
        return 0
    if part.isdigit():
        return int(part)
    return len([x for x in part.split(";") if x.strip() and x.strip() != "0"])


def cycle_titles(raw: Any) -> list[str]:
    part = cycle_raw(raw)
    if not part or part.isdigit():
        return []
    return [
        x.strip()
        for x in part.split(";")
        if x.strip() and x.strip() != "0" and not x.strip().isdigit()
    ]


def legacy_months_in(raw: Any) -> int:
    return split_debt_raw(raw)[1]


def total_months(raw: Any) -> int:
    """What the cell shows: cycle months + mirrored old-debt months."""
    return cycle_months(raw) + legacy_months_in(raw)


def compose_debt_raw(cycle_part: Any, legacy_months: int) -> str:
    """Cell value for a cycle part + N unpaid old months ('0' = no debt)."""
    part = cycle_raw(cycle_part)
    items = [part] if part and part != "0" else []
    if int(legacy_months or 0) > 0:
        items.append(LEGACY_TOKEN_FMT.format(n=int(legacy_months)))
    return "; ".join(items) if items else "0"


def with_cycle_part(raw: Any, new_cycle_part: Any) -> str:
    """Replaces the cycle part, keeping the old-debt token as it is."""
    return compose_debt_raw(new_cycle_part, legacy_months_in(raw))
