"""
«Chekni shu botga yuboring»: the note and «📎 Chek yuborish» button put under
every private fee / debt reminder, so families know a receipt needs no menu.
The button only explains how to attach; the file itself goes through the usual
receipt routing (app.handlers.receipts).
"""

from __future__ import annotations

import re
from typing import Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

CALLBACK = "rcpt:hint"

_TEXTS = {
    "latn": {
        "button": "📎 Chek yuborish",
        "hint": (
            "💡 Agar onlayn to‘lov qilgan bo‘lsangiz, chekni (skrinshot/rasm yoki PDF) to‘g‘ridan-to‘g‘ri "
            "shu botga yuborishingiz kifoya — to‘lovingiz tekshirilib, tasdiqlanadi."
        ),
        "screen": (
            "💡 Onlayn to‘lov qilgach, chekni (skrinshot/rasm yoki PDF) shu botning o‘ziga yuboring — "
            "tekshirilib, tasdiqlanadi."
        ),
        "welcome": "🧾 Onlayn to‘lov chekini (rasm yoki PDF) istalgan vaqtda shu botga yuborishingiz mumkin.",
        "prompt": (
            "📎 Marhamat, pastdagi skrepka belgisini bosib, to‘lov cheki rasmini (galereyadan) "
            "yoki PDF faylini yuboring."
        ),
    },
    "cyrl": {
        "button": "📎 Чек юбориш",
        "hint": (
            "💡 Агар онлайн тўлов қилган бўлсангиз, чекни (скриншот/расм ёки ПДФ) тўғридан-тўғри "
            "шу ботга юборишингиз кифоя — тўловингиз текширилиб, тасдиқланади."
        ),
        "screen": (
            "💡 Онлайн тўлов қилгач, чекни (скриншот/расм ёки ПДФ) шу ботнинг ўзига юборинг — "
            "текширилиб, тасдиқланади."
        ),
        "welcome": "🧾 Онлайн тўлов чекини (расм ёки ПДФ) исталган вақтда шу ботга юборишингиз мумкин.",
        "prompt": (
            "📎 Марҳамат, пастдаги скрепка белгисини босиб, тўлов чеки расмини (галереядан) "
            "ёки ПДФ файлини юборинг."
        ),
    },
}

_SIGNATURE = re.compile(r"\n+(?=[^\n]*(?:Mishkat NTM|Мишкат НТМ)[^\n]*\s*$)")
_LIMIT = 4096


def text(key: str, lang: str = "latn") -> str:
    return _TEXTS["cyrl" if lang == "cyrl" else "latn"][key]


def with_hint(message: str, lang: str = "latn") -> str:
    """The reminder + the note, above the signature; a message already near
    Telegram's limit stays as it is (the button is still attached)."""
    hint = text("hint", lang)
    if not message or hint in message or len(message) + len(hint) + 2 > _LIMIT:
        return message
    found = _SIGNATURE.search(message)
    if not found:
        return f"{message}\n\n{hint}"
    return f"{message[:found.start()]}\n\n{hint}\n\n{message[found.end():]}"


def button(lang: str = "latn") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text("button", lang), callback_data=CALLBACK)


def keyboard(lang: str = "latn", base: Optional[InlineKeyboardMarkup] = None) -> InlineKeyboardMarkup:
    rows = list(base.inline_keyboard) if base else []
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [button(lang)]])


def has_button(markup: Optional[InlineKeyboardMarkup]) -> bool:
    rows = getattr(markup, "inline_keyboard", None) or []
    return any(b.callback_data == CALLBACK for row in rows for b in row)
