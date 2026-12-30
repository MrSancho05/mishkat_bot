"""
🔐 The deterministic check of a bank transfer receipt. The AI only reads the
file; whether the money went to the centre is decided here, against the card of
.env, and fails closed.

``problem(detected)`` returns None or the reason the file must stop:
* "unpaid"        — the transfer failed or is still pending;
* "currency"      — the sum is not in so'm;
* "wrong_card"    — a visible digit of the recipient card contradicts ours;
* "wrong_name"    — the receipt names another recipient;
* "no_recipient"  — neither the recipient card nor the name could be verified;
* "too_old"       — dated more than MAX_RECEIPT_AGE_DAYS ago.

The recipient is checked only for what .env has configured (PAYMENT_CARD_NUMBER /
CARD_NUMBER, PAYMENT_CARD_OWNER / CARD_OWNER). CARD_OWNER_NAME is accepted as
another spelling of the owner; it is required only when neither of the two is set.
The configured card number is never logged or returned.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Any, NamedTuple, Optional

from app import config
from app.services.uz_script import cyrillic_to_latin
from app.utils import today_tashkent

MATCH, MISMATCH, UNKNOWN = "match", "mismatch", "unknown"
# What an unreadable picture cannot prove: it is asked for again instead.
UNRELIABLE_WHEN_BLURRY = frozenset({"wrong_card", "wrong_name", "no_recipient", "too_old"})

_APOSTROPHES = re.compile("['’‘ʻʼ`´]")
# Spellings one name has in Uzbek Latin, Cyrillic and bank (Russian style) Latin.
_SPELLINGS = (
    ("dzh", "j"), ("dj", "j"), ("zh", "j"), ("kh", "h"), ("gh", "g"), ("x", "h"),
    ("q", "k"), ("w", "v"), ("ye", "e"), ("iy", "i"),
)
_NOT_NAMES = {"ogli", "ugli", "uli", "kizi", "mr", "mrs", "yatt", "ytt", "ip"}
_PATRONYMIC_ENDINGS = ("ovich", "evich", "ovna", "evna")


class _Word(NamedTuple):
    start: str
    end: str = ""
    full: bool = True  # False: an initial or a masked word, only its edges are known


def _words(name: Any) -> list[_Word]:
    text = _APOSTROPHES.sub("", cyrillic_to_latin(str(name or "")).casefold())
    for old, new in _SPELLINGS:
        text = text.replace(old, new)
    text = re.sub(r"([a-z])\1+", r"\1", text)
    words: list[_Word] = []
    for token in re.findall(r"[a-z*•]+\.?", text):
        raw = token.rstrip(".")
        if "*" in raw or "•" in raw:
            edges = re.split(r"[*•]+", raw)
            if edges[0] or edges[-1]:
                words.append(_Word(edges[0], edges[-1], full=False))
        elif len(raw) == 1 or raw in {"sh", "ch"} or (token.endswith(".") and raw in {"yu", "ya", "yo"}):
            words.append(_Word(raw, full=False))
        elif raw not in _NOT_NAMES:
            words.append(_Word(raw))
    return words


def _same_word(a: str, b: str) -> bool:
    if a == b:
        return True
    short = min(len(a), len(b))
    if short >= 5 and (a.startswith(b) or b.startswith(a)):
        return True  # banks cut long names
    first_a, first_b = ("o" if c == "u" else c for c in (a[0], b[0]))
    return short >= 4 and first_a == first_b and SequenceMatcher(None, a, b).ratio() >= 0.8


def _compare(shown: _Word, expected: _Word) -> Optional[bool]:
    """None = different words; True = real evidence; False = only an initial fits."""
    if shown.full and expected.full:
        return True if _same_word(shown.start, expected.start) else None
    if not shown.full and not expected.full:
        fits = shown.start.startswith(expected.start) or expected.start.startswith(shown.start)
        return False if fits else None
    part, word = (shown, expected.start) if expected.full else (expected, shown.start)
    if not (word.startswith(part.start) and word.endswith(part.end)):
        return None
    return len(part.start) + len(part.end) >= 3


def _best_pairing(shown: list[_Word], expected: list[_Word]) -> tuple[int, int, list[_Word]]:
    """(pairs, pairs that are real evidence, unpaired shown words) of the best pairing."""
    if not shown:
        return 0, 0, []
    head, rest = shown[0], shown[1:]
    pairs, strong, left = _best_pairing(rest, expected)
    best = (pairs, strong, [head, *left])
    for index, word in enumerate(expected):
        verdict = _compare(head, word)
        if verdict is None:
            continue
        pairs, strong, left = _best_pairing(rest, expected[:index] + expected[index + 1:])
        candidate = (pairs + 1, strong + int(verdict), left)
        if candidate[:2] > best[:2]:
            best = candidate
    return best


def compare_names(shown: Any, expected: Any) -> str:
    """MATCH, MISMATCH (explicitly somebody else) or UNKNOWN (too little to say)."""
    got, want = _words(shown)[:6], _words(expected)[:6]
    if not got or not want:
        return UNKNOWN
    pairs, strong, left = _best_pairing(got, want)
    extra = [w for w in left if not (w.full and w.start.endswith(_PATRONYMIC_ENDINGS))]
    if not pairs or (pairs < len(want) and extra):
        return MISMATCH
    if strong or (pairs >= 2 and not extra):
        return MATCH
    return UNKNOWN


# Everything banks print instead of a hidden digit ("x" is also typed in Cyrillic).
_MASKS = "*•·●∙…_#xXхХ"
_MASK_CLASS = "[" + re.escape(_MASKS) + "]"
_CARD_TOKEN = re.compile(
    rf"(?:\d|{_MASK_CLASS}|\.{{2,}})(?:[\d \u00a0\-–]|{_MASK_CLASS}|\.{{2,}})*"
)


def card_token(shown: Any) -> str:
    """The card number inside a printed field, hidden digits as "*":
    "Humo 5614 68** **** **97" -> "561468********97"; "" without a digit."""
    best = ""
    for token in _CARD_TOKEN.findall(str(shown or "")):
        if sum(c.isdigit() for c in token) > sum(c.isdigit() for c in best):
            best = token
    best = re.sub(rf"{_MASK_CLASS}|\.{{2,}}", "*", best)
    return re.sub(r"[^\d*]", "", best)


def match_masked_card(extracted: Any, env_card: str) -> Optional[str]:
    """
    A printed recipient card against the card of .env: MATCH, MISMATCH (a visible
    digit contradicts ours), UNKNOWN (too little to say) or None (no card set).
    Banks show the first 4-6 and / or the last 2, 3 or 4 digits.
    """
    card = re.sub(r"\D", "", str(env_card or ""))
    if len(card) < 4:
        return None
    token = card_token(extracted)
    if "*" not in token:
        if len(token) >= 12:
            return MATCH if token == card else MISMATCH
        if not 2 <= len(token) <= 4:
            return UNKNOWN
        token = "*" + token
    parts = token.split("*")
    prefix, suffix = parts[0], parts[-1]
    # Only a full configured number has a known beginning.
    if prefix and len(card) >= 12 and not card.startswith(prefix):
        return MISMATCH
    if suffix and not card.endswith(suffix[-len(card):]):
        return MISMATCH
    # The beginning alone names a bank, not a card.
    return MATCH if len(suffix) >= 2 else UNKNOWN


def match_owner_name(extracted: Any, env_owner: str) -> str:
    """A printed recipient name against the owner of .env: any word order, Latin
    or Cyrillic, initials and names the bank has cut."""
    return compare_names(extracted, env_owner)


def _name_state(owners: list[str], shown: Any) -> Optional[str]:
    owners = [o for o in owners if _words(o)]
    if not owners:
        return None  # not configured
    states = {match_owner_name(shown, owner) for owner in owners}
    if MATCH in states:
        return MATCH
    return MISMATCH if states == {MISMATCH} else UNKNOWN


def _recipient_problem(detected: dict[str, Any]) -> Optional[str]:
    number, owner = config.get_payment_card()
    approver = config.CARD_OWNER_NAME
    if approver.casefold() == "karta egasi":  # the default is a label, not a name
        approver = ""
    card = match_masked_card(
        detected.get("recipient_card") or detected.get("recipient_card_last4"), number
    )
    name = _name_state([owner, approver], detected.get("recipient_name"))
    # CARD_OWNER_NAME names the person who presses the buttons and may be a
    # nickname: while the card or its owner is configured it can only confirm.
    if not owner and card is not None and name != MATCH:
        name = None
    if card is None and name is None:
        return None
    if card == MISMATCH:
        return "wrong_card"
    if name == MISMATCH:
        return "wrong_name"
    return None if MATCH in (card, name) else "no_recipient"


def age_days(detected: dict[str, Any], today: Optional[date] = None) -> Optional[int]:
    try:
        when = datetime.strptime(str(detected.get("detected_date") or ""), "%d.%m.%Y").date()
    except ValueError:
        return None
    return ((today or today_tashkent()) - when).days


def problem(detected: dict[str, Any], today: Optional[date] = None) -> Optional[str]:
    if detected.get("payment_status") in {"failed", "pending"}:
        return "unpaid"
    if detected.get("currency") not in (None, "UZS"):
        return "currency"
    recipient = _recipient_problem(detected)
    if recipient:
        return recipient
    limit, age = config.MAX_RECEIPT_AGE_DAYS, age_days(detected, today)
    if limit > 0 and age is not None and age > limit:
        return "too_old"
    return None
