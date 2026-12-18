"""
Schedule-aware lesson period spans: the exact DD.MM.YYYY — DD.MM.YYYY range
covered by a cycle's 8 / 12 lessons (or an old-debt month) and the calendar
month(s) it spans, in pure Uzbek Latin and Cyrillic:

    02.11.2026 — 28.11.2026  ->  "Noyabr 2026"            / "Ноябр 2026"
    15.10.2026 — 12.11.2026  ->  "Oktabr – Noyabr 2026"   / "Октябр – Ноябр 2026"
    20.12.2026 — 15.01.2027  ->  "Dekabr 2026 – Yanvar 2027"

Used by active cycles (cycle_periods), old debts (legacy_debts), every payment
receipt / 📜 To'lov tarixi row and the new-cycle start announcements.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Optional

DATE_FMT = "%d.%m.%Y"

MONTHS: dict[str, dict[int, str]] = {
    "latn": {
        1: "Yanvar", 2: "Fevral", 3: "Mart", 4: "Aprel", 5: "May", 6: "Iyun",
        7: "Iyul", 8: "Avgust", 9: "Sentabr", 10: "Oktabr", 11: "Noyabr", 12: "Dekabr",
    },
    "cyrl": {
        1: "Январ", 2: "Феврал", 3: "Март", 4: "Апрел", 5: "Май", 6: "Июн",
        7: "Июл", 8: "Август", 9: "Сентябр", 10: "Октябр", 11: "Ноябр", 12: "Декабр",
    },
}

# Month-name stems accepted in typed / spoken dates ("15-oktabrdan", "15 ноябр").
_MONTH_STEMS: tuple[tuple[str, int], ...] = (
    ("yanv", 1), ("fev", 2), ("mart", 3), ("apr", 4), ("may", 5), ("iyun", 6),
    ("iyul", 7), ("avg", 8), ("sent", 9), ("okt", 10), ("noy", 11), ("dek", 12),
    ("янв", 1), ("фев", 2), ("март", 3), ("апр", 4), ("май", 5), ("мая", 5),
    ("июн", 6), ("июл", 7), ("авг", 8), ("сен", 9), ("окт", 10), ("ноя", 11),
    ("дек", 12),
)

_NUMERIC_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?!\d)")
_WORD_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[-–.\s]?\s*([a-zа-яёўқғҳʻʼ'`]+)(?:\s*,?\s*(\d{4}))?",
    re.IGNORECASE,
)

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "phrase": "{start} sanadan {end} sanagacha bo'lib o'tgan darslar uchun",
        "phrase_future": "{start} sanadan {end} sanagacha bo'lib o'tadigan darslar uchun",
        "range": "{start} sanadan {end} sanagacha",
        "no_dates": "Sana kiritilmagan",
    },
    "cyrl": {
        "phrase": "{start} санадан {end} санагача бўлиб ўтган дарслар учун",
        "phrase_future": "{start} санадан {end} санагача бўлиб ўтадиган дарслар учун",
        "range": "{start} санадан {end} санагача",
        "no_dates": "Сана киритилмаган",
    },
}


def _lang(lang: Optional[str]) -> str:
    return "cyrl" if lang == "cyrl" else "latn"


def fmt_date(value: Optional[date]) -> str:
    return value.strftime(DATE_FMT) if value else ""


def to_date(value: Any) -> Optional[date]:
    """date / 'DD.MM.YYYY' / 'YYYY-MM-DD' -> date (None when unparseable)."""
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text[:10])
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def month_name(month: int, lang: str = "latn") -> str:
    return MONTHS[_lang(lang)].get(int(month), "")


def spanned_months_label(start: Any, end: Any = None, lang: str = "latn") -> str:
    """'Noyabr 2026' (one month) / 'Oktabr – Noyabr 2026' (two or more months)
    / 'Dekabr 2026 – Yanvar 2027' (across a year boundary)."""
    s = to_date(start)
    e = to_date(end) or s
    if s is None:
        return ""
    if e < s:
        s, e = e, s
    lg = _lang(lang)
    if (s.year, s.month) == (e.year, e.month):
        return f"{month_name(s.month, lg)} {s.year}"
    if s.year == e.year:
        return f"{month_name(s.month, lg)} – {month_name(e.month, lg)} {e.year}"
    return f"{month_name(s.month, lg)} {s.year} – {month_name(e.month, lg)} {e.year}"


def today_tashkent_date() -> date:
    """Today's date in Asia/Tashkent (the center's calendar)."""
    from app.utils import today_tashkent

    return today_tashkent()


def is_period_completed(end: Any, today: Optional[date] = None, completed: Optional[bool] = None) -> bool:
    """True when the period is over: explicitly marked completed, or its last
    lesson date is before today (Asia/Tashkent). Ongoing / upcoming -> False."""
    if completed:
        return True
    e = to_date(end)
    if e is None:
        return False
    return e < (today or today_tashkent_date())


def period_phrase(
    start: Any,
    end: Any,
    lang: str = "latn",
    today: Optional[date] = None,
    completed: Optional[bool] = None,
) -> str:
    """
    THE lesson-period phrase used by every payment / receipt / history text:
    * finished (today > end, or ``completed``):
      '15.10.2026 sanadan 12.11.2026 sanagacha bo'lib o'tgan darslar uchun';
    * ongoing or upcoming (today <= end):
      '15.12.2026 sanadan 09.01.2027 sanagacha bo'lib o'tadigan darslar uchun'.
    """
    s, e = to_date(start), to_date(end)
    if s is None:
        return ""
    end_d = e or s
    key = "phrase" if is_period_completed(end_d, today, completed) else "phrase_future"
    return TEXTS[_lang(lang)][key].format(start=fmt_date(s), end=fmt_date(end_d))


def period_range(start: Any, end: Any, lang: str = "latn") -> str:
    """'15.10.2026 sanadan 12.11.2026 sanagacha'."""
    s, e = to_date(start), to_date(end)
    if s is None:
        return ""
    return TEXTS[_lang(lang)]["range"].format(start=fmt_date(s), end=fmt_date(e or s))


def period_dash(start: Any, end: Any) -> str:
    """'15.10.2026 — 12.11.2026'."""
    s, e = to_date(start), to_date(end)
    if s is None:
        return ""
    return f"{fmt_date(s)} — {fmt_date(e or s)}"


def period_full(
    start: Any,
    end: Any,
    lang: str = "latn",
    today: Optional[date] = None,
    completed: Optional[bool] = None,
) -> str:
    """'Oktabr – Noyabr 2026 (15.10.2026 sanadan 12.11.2026 sanagacha bo'lib
    o'tgan / o'tadigan darslar uchun)'; '' when no dates are known."""
    s = to_date(start)
    if s is None:
        return ""
    return f"{spanned_months_label(s, end, lang)} ({period_phrase(s, end, lang, today, completed)})"


def no_dates_text(lang: str = "latn") -> str:
    return TEXTS[_lang(lang)]["no_dates"]


# ----------------------------------------------------------------------
# Group schedule
# ----------------------------------------------------------------------


def _group_schedule(group: Optional[dict[str, Any]]) -> tuple[list[int], int, int]:
    """(weekday indexes, lessons per cycle, sessions per lesson day)."""
    from app.sheets import _parse_lesson_count, get_group_daily_lessons, parse_weekdays

    grp = group or {}
    days = parse_weekdays(str(grp.get("Dars_Kunlari") or grp.get("Dars_kunlari") or ""))
    count = _parse_lesson_count(grp.get("Oylik_Dars_Soni") or grp.get("Oylik_dars_soni"), 12)
    return days, max(1, count), get_group_daily_lessons(grp)


def compute_lesson_period_span(
    group: Optional[dict[str, Any]],
    period_start_date: Any = None,
    period_end_date: Any = None,
    lesson_count: Optional[int] = None,
) -> dict[str, Any]:
    """
    Exact period of one cycle / old-debt month of a group.

    - start: period_start_date (or the group's Boshlanish_sanasi) as given;
    - end: period_end_date when given, otherwise the date of the cycle's last
      lesson (Oylik_Dars_Soni lessons, double-lesson days counted twice). A
      group without lesson days ends 4 weeks after the start.
    Returns {} when no start date is known, else
      {"start", "end" (date), "start_date", "end_date" ("DD.MM.YYYY"),
       "lesson_count", "lesson_dates" ([date]), "label_latn", "label_cyrl",
       "spanned_months_label" (latn)}.
    """
    grp = group or {}
    start = to_date(period_start_date) or to_date(
        grp.get("Boshlanish_sanasi") or grp.get("period_start_date")
    )
    if start is None:
        return {}
    days, count, daily = _group_schedule(grp)
    if lesson_count:
        count = max(1, int(lesson_count))
    explicit_end = to_date(period_end_date)
    lesson_dates: list[date] = []
    if days:
        from app.sheets import first_lesson_date_on_or_after, generate_cycle_slots

        if explicit_end is None:
            # The entered start date is kept as-is; lessons are counted from
            # the first scheduled lesson day on or after it.
            first = first_lesson_date_on_or_after(start, days)
            slots = generate_cycle_slots(first, days, count, daily)
            lesson_dates = sorted({d for d, _s in slots})
        else:
            cursor = start
            while cursor <= explicit_end:
                if cursor.weekday() in days:
                    lesson_dates.append(cursor)
                cursor += timedelta(days=1)
    end = explicit_end or (lesson_dates[-1] if lesson_dates else start + timedelta(days=27))
    if end < start:
        start, end = end, start
    return {
        "start": start,
        "end": end,
        "start_date": fmt_date(start),
        "end_date": fmt_date(end),
        "lesson_count": count if explicit_end is None else (len(lesson_dates) * daily or count),
        "lesson_dates": lesson_dates,
        "label_latn": spanned_months_label(start, end, "latn"),
        "label_cyrl": spanned_months_label(start, end, "cyrl"),
        "spanned_months_label": spanned_months_label(start, end, "latn"),
    }


def next_period_start(group: Optional[dict[str, Any]], previous_end: Any) -> Optional[date]:
    """First lesson day after previous_end (the next consecutive month)."""
    end = to_date(previous_end)
    if end is None:
        return None
    days, _count, _daily = _group_schedule(group)
    if not days:
        return end + timedelta(days=1)
    from app.sheets import get_next_lesson_date_after

    return get_next_lesson_date_after(end, days)


def cascade_spans(
    group: Optional[dict[str, Any]], first_start: Any, months: int
) -> list[dict[str, Any]]:
    """Consecutive spans for `months` old-debt months from first_start."""
    spans: list[dict[str, Any]] = []
    start: Optional[date] = to_date(first_start)
    for _ in range(max(0, int(months))):
        if start is None:
            break
        span = compute_lesson_period_span(group, start)
        if not span:
            break
        spans.append(span)
        start = next_period_start(group, span["end"])
    return spans


# ----------------------------------------------------------------------
# Cycle dicts (Google Sheets cycle tables) -> span
# ----------------------------------------------------------------------


def span_from_cycle(cycle: dict[str, Any]) -> dict[str, Any]:
    """
    {"start", "end"} of a cycle dict from the cycle sheets: its lesson dates
    ("DD.MM", year = cycle_year with Dec -> Jan rollover) or explicit
    period_start_date / period_end_date. {} when nothing is known.
    """
    s = to_date(cycle.get("period_start_date"))
    e = to_date(cycle.get("period_end_date"))
    if s:
        return {"start": s, "end": e or s}
    year = int(cycle.get("cycle_year") or 0) or date.today().year
    raw_dates: list[str] = [
        str(lesson.get("date") or "").strip()
        for lesson in (cycle.get("lessons") or cycle.get("enriched_lessons") or [])
    ]
    if not any(raw_dates):
        raw_dates = [str(cycle.get("start_date") or ""), str(cycle.get("end_date") or "")]
    parsed: list[date] = []
    running_year = year
    prev_month: Optional[int] = None
    for raw in raw_dates:
        m = re.match(r"^\s*(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?", raw)
        if not m:
            continue
        day_v, month_v = int(m.group(1)), int(m.group(2))
        if m.group(3):
            running_year = int(m.group(3))
        elif prev_month is not None and month_v < prev_month:
            running_year += 1
        prev_month = month_v
        try:
            parsed.append(date(running_year, month_v, day_v))
        except ValueError:
            continue
    if not parsed:
        return {}
    return {"start": min(parsed), "end": max(parsed)}


def span_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """{"start", "end"} stored on a legacy_debts / payment_history row."""
    s = to_date(row.get("period_start_date"))
    if s is None:
        return {}
    return {"start": s, "end": to_date(row.get("period_end_date")) or s}


# ----------------------------------------------------------------------
# Typed / spoken dates
# ----------------------------------------------------------------------


def _month_from_word(word: str) -> Optional[int]:
    w = word.casefold().replace("ʻ", "").replace("ʼ", "").replace("'", "").replace("`", "")
    for stem, num in _MONTH_STEMS:
        if w.startswith(stem):
            return num
    return None


def _resolve_year(day_v: int, month_v: int, year: Optional[int], today: date, prefer_past: bool) -> Optional[date]:
    if year is not None:
        if year < 100:
            year += 2000
        try:
            return date(year, month_v, day_v)
        except ValueError:
            return None
    try:
        candidate = date(today.year, month_v, day_v)
    except ValueError:
        return None
    if prefer_past and candidate > today:
        try:
            candidate = date(today.year - 1, month_v, day_v)
        except ValueError:
            return None
    return candidate


def parse_dates(text: Any, today: Optional[date] = None, prefer_past: bool = True) -> list[date]:
    """
    Every date in a typed / spoken text, in order: '15.10.2026', '15.10.26',
    '15.10', '15-oktabrdan', '15 ноябр 2026'. A missing year is the current
    year (the previous one when prefer_past and the date would be in the future).
    """
    from app.utils import today_tashkent

    today = today or today_tashkent()
    raw = str(text or "")
    found: list[tuple[int, date]] = []
    for m in _NUMERIC_DATE_RE.finditer(raw):
        year = int(m.group(3)) if m.group(3) else None
        d = _resolve_year(int(m.group(1)), int(m.group(2)), year, today, prefer_past)
        if d:
            found.append((m.start(), d))
    for m in _WORD_DATE_RE.finditer(raw):
        month_v = _month_from_word(m.group(2))
        if not month_v:
            continue
        year = int(m.group(3)) if m.group(3) else None
        d = _resolve_year(int(m.group(1)), month_v, year, today, prefer_past)
        if d and all(abs(pos - m.start()) > 0 for pos, _ in found):
            found.append((m.start(), d))
    found.sort(key=lambda x: x[0])
    return [d for _pos, d in found]


def parse_period_input(
    text: Any, today: Optional[date] = None, prefer_past: bool = True
) -> tuple[Optional[date], Optional[date]]:
    """'15.10.2026' -> (start, None); '15.10.2026 - 12.11.2026' -> (start, end)."""
    dates = parse_dates(text, today=today, prefer_past=prefer_past)
    if not dates:
        return None, None
    if len(dates) == 1:
        return dates[0], None
    start, end = dates[0], dates[1]
    if end < start:
        start, end = end, start
    return start, end
