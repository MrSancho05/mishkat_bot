"""
Single source of truth for attendance-cycle titles ("DEKABR 2026 (Sikl #1)").

The month / year part comes from the cycle's ACTUAL first lesson date; the
cycle number (``Sikl #N``) never changes when dates move. The same title is
the Row 1 banner of the cycle block in '{Group}_{Year}', the debt key on
Talabalar.Qarzdor_Oylar and the key of the cycle rows in SQLite.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Iterable, Optional

from app.locales import MONTHS_UPPER_LATN

TITLE_RE = re.compile(
    r"^\s*(?P<month>[A-Zʻʼ'`ЎҚҒҲА-Я]+)\s+(?P<year>\d{4})\s*\(Sikl\s*#(?P<num>\d+)\)\s*$",
    re.IGNORECASE,
)
_MONTH_BY_NAME = {name: num for num, name in MONTHS_UPPER_LATN.items()}


def derive_cycle_title(start_date: date, cycle_no: int) -> str:
    """date(2026, 12, 13), 1 -> 'DEKABR 2026 (Sikl #1)'."""
    return f"{MONTHS_UPPER_LATN[start_date.month]} {start_date.year} (Sikl #{int(cycle_no)})"


def parse_cycle_title(title: str) -> Optional[tuple[int, int, int]]:
    """'NOYABR 2026 (Sikl #1)' -> (2026, 11, 1); None when not a cycle title."""
    match = TITLE_RE.match(str(title or ""))
    if not match:
        return None
    month = _MONTH_BY_NAME.get(match.group("month").upper())
    if month is None:
        return None
    return int(match.group("year")), month, int(match.group("num"))


def cycle_number_of(title: str, default: int = 1) -> int:
    parsed = parse_cycle_title(title)
    return parsed[2] if parsed else default


def expected_title(title: str, lesson_dates: Iterable[date]) -> Optional[str]:
    """The title the cycle should carry (same Sikl #N), None without dates."""
    dates = sorted(d for d in lesson_dates if isinstance(d, date))
    if not dates:
        return None
    return derive_cycle_title(dates[0], cycle_number_of(title))


def title_outside_span(title: str, lesson_dates: Iterable[date]) -> bool:
    """
    True when the title names a month / year in which the cycle has NO lesson
    at all (e.g. 'NOYABR 2026' above 13.12 … 24.01) — certainly stale.
    """
    parsed = parse_cycle_title(title)
    months = {(d.year, d.month) for d in lesson_dates if isinstance(d, date)}
    if not parsed or not months:
        return False
    return (parsed[0], parsed[1]) not in months


__all__ = [
    "derive_cycle_title",
    "parse_cycle_title",
    "cycle_number_of",
    "expected_title",
    "title_outside_span",
]
