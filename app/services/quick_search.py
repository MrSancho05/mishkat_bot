"""
🔎 Zero-menu search: what an idle admin's short text (or voice) points at.

Pure matching: a WHOLE message must be a keyword, a group, a student name, a
Talaba_ID or a phone snippet ("qarz", "Kids", "Muhammad Zohid", "901234567",
"yo'qlama Kids"). Anything else returns None and goes on to the AI assistant.
"""

from __future__ import annotations

import re
from typing import Any, Optional

KEYWORDS: dict[str, frozenset[str]] = {
    "debtors": frozenset({"qarz", "qarzlar", "qarzdor", "qarzdorlar"}),
    "attendance": frozenset({"yoqlama", "davomat"}),
    "pay": frozenset({"tolov", "tolovlar"}),
    "receipts": frozenset({"chek", "cheklar"}),
    "today": frozenset({"bugun"}),
    "report": frozenset({"hisobot", "hisobotlar"}),
    "requests": frozenset({"sorov", "sorovlar"}),
    "reserve": frozenset({"zahira"}),
    "groups": frozenset({"guruh", "guruhlar", "kurs", "kurslar"}),
    "students": frozenset({"talaba", "talabalar"}),
}
# Keywords that make sense together with a group name.
_WITH_GROUP = {"debtors", "attendance", "pay"}
# Small talk that is spelled almost like a first name (salom / Salim).
_SMALL_TALK = frozenset(
    "salom assalom assalomu alaykum rahmat raxmat hop ha yoq ok mayli xayr hayr yordam qalaysiz "
    "qandaysiz yahshi tasdiq bekor kirill lotin menyu".split()
)
_PHONE_COLUMNS = ("Talaba_Tel", "Otasi_Tel", "Onasi_Tel", "OtaOna_Tel")
MAX_RESULTS = 8


def fold(text: Any) -> str:
    """Script-, apostrophe- and x/h-insensitive lower-case form."""
    from app.ai_assistant import _norm

    cleaned = re.sub(r"['`´ʻʼ‘’]", "", _norm(text)).replace("x", "h")
    return " ".join(re.sub(r"[^\w\s+]", " ", cleaned).split())


def _group_hits(query: str, groups: list[dict[str, Any]]) -> list[str]:
    """Exact name, else every group containing all typed words as word prefixes."""
    words = query.split()
    names = [str(g.get("Guruh_Nomi") or "").strip() for g in groups]
    exact = [n for n in names if n and fold(n) == query]
    if exact:
        return exact
    if not words or len(words[0]) < 3:
        return []
    return [n for n in names if n and all(any(p.startswith(w) for p in fold(n).split()) for w in words)]


def _student_hits(query: str, students: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.ai_assistant import _name_match_score

    words = query.split()
    if not words or len(words) > 4 or any(len(w) < 2 or not w.isalpha() for w in words):
        return []
    if len(words) == 1 and len(words[0]) < 3:
        return []
    # One misspelled word alone is too weak a hint: it needs a near-exact match.
    floor = 0.84 if len(words) == 1 else 0.79
    scored = []
    for student in students:
        parts = fold(student.get("F.I.O.")).split()
        score = _name_match_score(words, parts)
        if score > 0 and score + 0.01 * max(0, len(parts) - len(words)) >= floor:
            scored.append((score, student))
    scored.sort(key=lambda item: -item[0])
    if scored and scored[0][0] >= 0.97:
        # "Ali Valiyev" typed in full: only exact namesakes.
        scored = [item for item in scored if item[0] >= 0.97]
    return [student for _score, student in scored]


def resolve(
    text: str, students: list[dict[str, Any]], groups: list[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """
    {"kind": "keyword", "key", "group"?} / {"kind": "group", "groups"} /
    {"kind": "student", "students"} or None (not a lookup).
    """
    raw = str(text or "").strip()
    if not raw or len(raw) > 60 or "?" in raw or "\n" in raw or raw.startswith("/"):
        return None
    query = fold(raw)
    words = query.split()
    if not words or all(w in _SMALL_TALK for w in words):
        return None

    by_id = [s for s in students if fold(s.get("Talaba_ID")) == query]
    if by_id:
        return {"kind": "student", "students": by_id}

    digits = re.sub(r"\D", "", raw)
    if len(digits) >= 4 and not re.search(r"[^\d\s+()\-]", raw):
        tail = digits[-9:]
        hits = [
            s for s in students
            if any(tail in re.sub(r"\D", "", str(s.get(col) or "")) for col in _PHONE_COLUMNS)
        ]
        return {"kind": "student", "students": hits} if hits else None

    for key, names in KEYWORDS.items():
        if query in names:
            return {"kind": "keyword", "key": key}
        rest = [w for w in words if w not in names]
        if key in _WITH_GROUP and len(rest) == len(words) - 1:
            found = _group_hits(" ".join(rest), groups)
            if len(found) == 1:
                return {"kind": "keyword", "key": key, "group": found[0]}

    found_groups = _group_hits(query, groups)
    if found_groups:
        return {"kind": "group", "groups": found_groups}
    found = _student_hits(query, students)
    return {"kind": "student", "students": found} if found else None
