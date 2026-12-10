"""
Deterministic Uzbek Latin <-> Cyrillic script enforcement.

The AI assistant must answer ONLY in the user's saved script (``latn`` /
``cyrl``) and never in Russian. Gemini usually follows the prompt, but voice
transcripts and short replies sometimes come back mixed ("Hammasi tayyor,
пожалуйста"). ``enforce_script`` makes the final text 100 % one script:

* ``cyrl``: Latin Uzbek -> Uzbek Cyrillic (o‘ -> ў, g‘ -> ғ, q -> қ, h -> ҳ,
  sh -> ш, ch -> ч, yo/yu/ya -> ё/ю/я, word-initial e -> э) and Russian-only
  letters are replaced by their Uzbek equivalents (ы -> и, щ -> ш, ь dropped).
* ``latn``: any Cyrillic -> Uzbek Latin (ў -> o‘, ғ -> g‘, ц -> ts, е after a
  vowel / at word start -> ye ...).
* Both: common Russian words ("пожалуйста", "группа", "урок"...) become
  their Uzbek equivalents first.

URLs, @usernames, e-mails, Telegram commands and IDs that mix letters with
digits (``T-0012``, ``Kids2``) are kept as they are.
"""

from __future__ import annotations

import re

# Apostrophe variants users / models type for o‘ g‘ and the tutuq belgisi.
_APOS = "'’‘ʻʼ`´"
_APOS_CLASS = "[" + re.escape(_APOS) + "]"

_PROTECT_RE = re.compile(
    r"(https?://\S+|t\.me/\S+|@[A-Za-z0-9_]{3,}|\S+@\S+\.\S+|/[a-z_]{2,}\b"
    r"|\b[A-Za-zА-Яа-яЁё]+[-_]?\d[\w-]*|<[^>]+>|&[a-z]+;|&#\d+;)"
)

_LATN_VOWELS = set("aeiouAEIOU")
_CYR_VOWELS = set("аеёиоуўэюяыАЕЁИОУЎЭЮЯЫ")

# Multi-letter Latin sequences first (longest match wins).
_LAT_MULTI: list[tuple[str, str]] = [
    ("yo" + "'", "йў"),
    ("o" + "'", "ў"),
    ("g" + "'", "ғ"),
    ("sh", "ш"),
    ("ch", "ч"),
    ("yo", "ё"),
    ("yu", "ю"),
    ("ya", "я"),
    ("ye", "е"),
    ("ts", "ц"),
]
_LAT_SINGLE = {
    "a": "а", "b": "б", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "ҳ",
    "i": "и", "j": "ж", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о",
    "p": "п", "q": "қ", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в",
    "x": "х", "y": "й", "z": "з", "c": "к", "w": "в",
}

_CYR_TO_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ё": "yo", "ж": "j",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n",
    "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "’", "ы": "i",
    "ь": "", "э": "e", "ю": "yu", "я": "ya", "ў": "o‘", "қ": "q", "ғ": "g‘",
    "ҳ": "h",
}

# Russian-only Cyrillic letters -> Uzbek Cyrillic.
_RU_TO_UZ = {"ы": "и", "Ы": "И", "щ": "ш", "Щ": "Ш", "ь": "", "Ь": ""}

# Common Russian words a model may slip in -> Uzbek (Cyrillic) equivalents.
_RU_WORDS = {
    "пожалуйста": "илтимос",
    "спасибо": "раҳмат",
    "хорошо": "яхши",
    "здравствуйте": "ассалому алайкум",
    "привет": "салом",
    "группа": "гуруҳ",
    "группы": "гуруҳ",
    "урок": "дарс",
    "уроки": "дарслар",
    "сегодня": "бугун",
    "завтра": "эртага",
    "вчера": "кеча",
    "оплата": "тўлов",
    "студент": "талаба",
    "студенты": "талабалар",
    "учитель": "устоз",
    "готово": "тайёр",
    "нет": "йўқ",
    "всё": "ҳаммаси",
    "все": "ҳамма",
    "отменить": "бекор қилиш",
    "подтвердить": "тасдиқлаш",
}
_RU_WORD_RE = re.compile(r"\b(" + "|".join(sorted(_RU_WORDS, key=len, reverse=True)) + r")\b", re.IGNORECASE)

_CYR_RE = re.compile(r"[А-Яа-яЁёЎўҚқҒғҲҳ]")
_LAT_RE = re.compile(r"[A-Za-z]")


def _match_case(src: str, out: str) -> str:
    if not src:
        return out
    if src.isupper() and len(src) > 1:
        return out.upper()
    if src[0].isupper():
        return out[:1].upper() + out[1:]
    return out


def latin_to_cyrillic(text: str) -> str:
    """Uzbek Latin -> Uzbek Cyrillic (only Latin letters change)."""
    src = re.sub(r"([OoGg])" + _APOS_CLASS, lambda m: m.group(1) + "'", str(text or ""))
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        prev = src[i - 1] if i > 0 else ""
        word_start = prev == "" or (not prev.isalpha() and prev not in _APOS)
        hit = None
        for seq, cyr in _LAT_MULTI:
            if src[i : i + len(seq)].lower() == seq:
                hit = (seq, cyr)
                break
        if hit is not None:
            seq, cyr = hit
            piece = src[i : i + len(seq)]
            if seq == "ye" and not word_start and prev.lower() not in _LATN_VOWELS:
                # "ye" inside a word after a consonant: й + е is the real sound.
                cyr = "йе"
            out.append(_match_case(piece, cyr))
            i += len(seq)
            continue
        low = ch.lower()
        if low == "e" and word_start:
            out.append(_match_case(ch, "э"))
        elif low in _LAT_SINGLE:
            out.append(_match_case(ch, _LAT_SINGLE[low]))
        elif ch in _APOS and prev.isalpha() and i + 1 < n and src[i + 1].isalpha():
            out.append("ъ")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def cyrillic_to_latin(text: str) -> str:
    """Uzbek / Russian Cyrillic -> Uzbek Latin (only Cyrillic letters change)."""
    src = str(text or "")
    out: list[str] = []
    for i, ch in enumerate(src):
        low = ch.lower()
        if low == "е":
            prev = src[i - 1] if i > 0 else ""
            lat = "ye" if (not prev.isalpha() or prev in _CYR_VOWELS) else "e"
            out.append(_match_case(ch, lat))
        elif low in _CYR_TO_LAT:
            lat = _CYR_TO_LAT[low]
            if ch.isupper() and lat:
                nxt = src[i + 1] if i + 1 < len(src) else ""
                lat = lat.upper() if (nxt.isupper() and len(lat) > 1) else lat[:1].upper() + lat[1:]
            out.append(lat)
        else:
            out.append(ch)
    return "".join(out)


def replace_russian_words(text: str) -> str:
    """'Пожалуйста' -> 'Илтимос', 'группа' -> 'гуруҳ' (case kept)."""
    return _RU_WORD_RE.sub(lambda m: _match_case(m.group(0), _RU_WORDS[m.group(0).lower()]), str(text or ""))


def strip_russian_letters(text: str) -> str:
    """ы -> и, щ -> ш, ь removed: Uzbek Cyrillic has none of them."""
    return "".join(_RU_TO_UZ.get(ch, ch) for ch in str(text or ""))


def _convert_outside_protected(text: str, fn) -> str:
    parts: list[str] = []
    last = 0
    for m in _PROTECT_RE.finditer(text):
        parts.append(fn(text[last : m.start()]))
        parts.append(m.group(0))
        last = m.end()
    parts.append(fn(text[last:]))
    return "".join(parts)


def enforce_script(text: str, lang: str) -> str:
    """Returns `text` written 100 % in the saved script (`latn` / `cyrl`)."""
    if not text:
        return text or ""
    if lang == "cyrl":
        return _convert_outside_protected(
            str(text),
            lambda chunk: strip_russian_letters(latin_to_cyrillic(replace_russian_words(chunk))),
        )
    return _convert_outside_protected(
        str(text), lambda chunk: cyrillic_to_latin(replace_russian_words(chunk))
    )


def has_foreign_letters(text: str, lang: str) -> bool:
    """True when `text` contains letters of the other script (or Russian-only letters)."""
    if not text:
        return False
    body = _PROTECT_RE.sub(" ", str(text))
    if lang == "cyrl":
        return bool(_LAT_RE.search(body)) or any(ch in _RU_TO_UZ for ch in body)
    return bool(_CYR_RE.search(body))
