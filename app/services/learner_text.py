"""
Cycle numbers are bookkeeping: students, parents and linked relatives only ever
see month names (and dates), never "Sikl" / "tsikl" / "Цикл".

Only the structured labels produced by the system are rewritten
("DEKABR 2026 (Sikl #2)", "Dekabr 2026 (2-sikl)", "(Sikl #2)"); ordinary words
in free text (homework about a programming loop, say) are left alone.
"""

from __future__ import annotations

import re

from app.services.period_span import MONTHS

_WORD = r"(?:t?sikl|сикл|цикл)"

# "DEKABR 2026 (Sikl #2)" -> "Dekabr 2026"
_TITLE_RE = re.compile(
    rf"(?P<month>[A-Za-zА-Яа-яЎўҚқҒғҲҳЁё'ʻʼ‘’]+)\s+(?P<year>\d{{4}})\s*\(\s*{_WORD}\s*#\s*\d+\s*\)",
    re.IGNORECASE,
)
# "(2-sikl)", "(2-tsikl)", "(Sikl #2)"
_BRACKET_RE = re.compile(
    rf"\s*\(\s*(?:\d+\s*-?\s*{_WORD}|{_WORD}\s*#\s*\d+)\s*\)", re.IGNORECASE
)
# "Sikl #2", "2-sikl"
_BARE_RE = re.compile(
    rf"(?:\b{_WORD}\s*#\s*\d+|\b\d+\s*-\s*{_WORD}\b)\s*", re.IGNORECASE
)

_MONTH_NUMBERS: dict[str, int] = {
    name.casefold(): number for table in MONTHS.values() for number, name in table.items()
}
_CYRILLIC_RE = re.compile(r"[А-Яа-яЎўҚқҒғҲҳЁё]")


def clean_cycle_labels(text: str) -> str:
    """``text`` without cycle numbers; unchanged when it has none."""
    raw = str(text or "")
    if not (_TITLE_RE.search(raw) or _BRACKET_RE.search(raw) or _BARE_RE.search(raw)):
        return raw
    lang = "cyrl" if _CYRILLIC_RE.search(raw) else "latn"

    def _title(match: "re.Match[str]") -> str:
        word = match.group("month")
        number = _MONTH_NUMBERS.get(word.casefold())
        month = MONTHS[lang][number] if number else word
        return f"{month} {match.group('year')}"

    out = _TITLE_RE.sub(_title, raw)
    out = _BRACKET_RE.sub("", out)
    return _BARE_RE.sub("", out)


__all__ = ["clean_cycle_labels"]
