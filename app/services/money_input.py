"""
Universal smart money input + the single money format of the whole bot.

Parsing (every place where an amount is typed or spoken):
* "300000", "250 000", "1,500,000", "300.000 so'm"  -> exact, no question
* "300k", "300 ming", "300 минг", "1.5 mln", "1,5 млн" -> exact, no question
* a bare short number 1..9999 ("300", "45", "250")  -> ambiguous: the user is
  asked "Oxiriga 000 qo'shilsinmi?" with
  [✅ Ha, 300,000 so'm] [🔹 Yo'q, 300 so'm]
  and the tap completes the very action that asked (payment, partial payment,
  partial payment edit, group / course fee, legacy debt, AI command).

Formatting: always "500,000 so'm" (Cyrillic: "500,000 сўм"); Google Sheets
money cells use the number format  #,##0" so'm".

This module has no project imports at module level, so utils / locales /
handlers can all use it without import cycles.
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

MAX_AMOUNT = 1_000_000_000
SHORT_MAX = 9_999
PENDING_TTL_SECONDS = 30 * 60
CALLBACK_PREFIX = "money:"
SHEETS_MONEY_FORMAT = '#,##0" so\'m"'

_CURRENCY_RE = re.compile(
    r"(so['‘’ʻʼ`]?m|сўм|сум|сом|uzs|узс|sum\b|som\b)", re.IGNORECASE
)
_UNIT_MULTIPLIERS: dict[str, int] = {
    "mlrd": 1_000_000_000, "milliard": 1_000_000_000, "млрд": 1_000_000_000,
    "миллиард": 1_000_000_000,
    "mln": 1_000_000, "million": 1_000_000, "millon": 1_000_000, "миллион": 1_000_000,
    "млн": 1_000_000,
    "ming": 1_000, "минг": 1_000, "мың": 1_000, "тыс": 1_000, "тысяч": 1_000,
    "тысяча": 1_000, "тысячи": 1_000, "k": 1_000, "к": 1_000,
}
_UNIT_PATTERN = "|".join(sorted((re.escape(u) for u in _UNIT_MULTIPLIERS), key=len, reverse=True))
_UNIT_RE = re.compile(
    # Uzbek case endings may follow the unit: "350 mingga", "1 mlnni", "300 мингдан".
    rf"(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>{_UNIT_PATTERN})\.?"
    r"(?:ga|ni|dan|lik|ta|cha|га|ни|дан|лик|та|ча)?(?![a-zа-яёўқғҳ'‘’])",
    re.IGNORECASE,
)
# "250 000", "1,500,000", "300.000", "1 200 000" (groups of exactly 3 digits)
_GROUPED_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:[  .,]\d{3})+(?![\d.,]*\d)")
_PLAIN_RE = re.compile(r"(?<![\d.,])\d+(?![\d.,]*\d)")


@dataclass(frozen=True)
class MoneyParse:
    """Result of parse_money(): either an exact amount or an ambiguous short one."""

    amount: Optional[int] = None  # exact value (no question needed)
    short: Optional[int] = None  # bare 1..9999 number: ask "Oxiriga 000 qo'shilsinmi?"

    @property
    def ok(self) -> bool:
        return self.amount is not None or self.short is not None

    @property
    def ambiguous(self) -> bool:
        return self.amount is None and self.short is not None

    @property
    def long(self) -> Optional[int]:
        """The "000 added" variant of an ambiguous number."""
        return self.short * 1000 if self.short is not None else None


INVALID = MoneyParse()


def parse_money(raw: Any, max_amount: int = MAX_AMOUNT) -> MoneyParse:
    """Parses an amount typed or spoken by a user (see the module docstring)."""
    if isinstance(raw, bool) or raw is None:
        return INVALID
    if isinstance(raw, int):
        return MoneyParse(amount=raw) if 0 < raw <= max_amount else INVALID
    text = str(raw).strip().lower().replace(" ", " ")
    if not text:
        return INVALID
    text = _CURRENCY_RE.sub(" ", text)

    unit_match = _UNIT_RE.search(text)
    if unit_match:
        number = float(unit_match.group("num").replace(",", "."))
        value = int(round(number * _UNIT_MULTIPLIERS[unit_match.group("unit").lower()]))
        return MoneyParse(amount=value) if 0 < value <= max_amount else INVALID

    grouped = _GROUPED_RE.search(text)
    if grouped:
        value = int(re.sub(r"\D", "", grouped.group(0)))
        return MoneyParse(amount=value) if 0 < value <= max_amount else INVALID

    if re.search(r"\d[.,]\d", text):
        # "1.5" without a unit is not an amount of money.
        return INVALID
    plain = _PLAIN_RE.search(text)
    if not plain:
        return INVALID
    value = int(plain.group(0))
    if value <= 0 or value > max_amount:
        return INVALID
    if value <= SHORT_MAX:
        return MoneyParse(short=value)
    return MoneyParse(amount=value)


def parse_money_exact(raw: Any, max_amount: int = MAX_AMOUNT) -> Optional[int]:
    """Exact amount, or the literal number for an ambiguous input (no question)."""
    parsed = parse_money(raw, max_amount)
    return parsed.amount if parsed.amount is not None else parsed.short


# ----------------------------------------------------------------------
# Formatting
# ----------------------------------------------------------------------


def format_amount(amount: Any) -> str:
    """500000 -> '500,000' (any digits in the input are used)."""
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        value = int(amount)
    else:
        digits = re.sub(r"[^\d-]", "", str(amount or ""))
        value = int(digits) if digits and digits != "-" else 0
    return f"{value:,}"


def currency(lang: str = "latn") -> str:
    return "сўм" if lang == "cyrl" else "so'm"


def format_uzs(amount: Any, lang: str = "latn") -> str:
    """500000 -> "500,000 so'm" (Cyrillic: "500,000 сўм")."""
    return f"{format_amount(amount)} {currency(lang)}"


# ----------------------------------------------------------------------
# "Oxiriga 000 qo'shilsinmi?" question + pending context
# ----------------------------------------------------------------------

PROMPT_TEXTS = {
    "latn": "❓ <b>{value}</b> deb yozdingiz.\nOxiriga 000 qo'shilsinmi?",
    "cyrl": "❓ <b>{value}</b> деб ёздингиз.\nОхирига 000 қўшилсинми?",
}
YES_TEXTS = {"latn": "✅ Ha, {amount}", "cyrl": "✅ Ҳа, {amount}"}
NO_TEXTS = {"latn": "🔹 Yo'q, {amount}", "cyrl": "🔹 Йўқ, {amount}"}
CHOSEN_TEXTS = {"latn": "✅ Tanlandi: <b>{amount}</b>", "cyrl": "✅ Танланди: <b>{amount}</b>"}
EXPIRED_TEXTS = {
    "latn": "⌛️ Bu so'rov eskirgan. Summani qaytadan kiriting.",
    "cyrl": "⌛️ Бу сўров эскирган. Суммани қайтадан киритинг.",
}


def prompt_text(short: int, lang: str = "latn") -> str:
    return PROMPT_TEXTS.get(lang, PROMPT_TEXTS["latn"]).format(value=short)


def choice_button_texts(short: int, lang: str = "latn") -> tuple[str, str]:
    safe = lang if lang in YES_TEXTS else "latn"
    return (
        YES_TEXTS[safe].format(amount=format_uzs(short * 1000, safe)),
        NO_TEXTS[safe].format(amount=format_uzs(short, safe)),
    )


def choice_keyboard(token: str, short: int, lang: str = "latn", prefix: str = CALLBACK_PREFIX) -> Any:
    """[✅ Ha, 300,000 so'm] [🔹 Yo'q, 300 so'm] (callback '<prefix><token>:1|0')."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    yes_text, no_text = choice_button_texts(short, lang)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=yes_text, callback_data=f"{prefix}{token}:1")],
            [InlineKeyboardButton(text=no_text, callback_data=f"{prefix}{token}:0")],
        ]
    )


@dataclass
class PendingMoney:
    user_id: int
    kind: str
    short: int
    context: dict[str, Any] = field(default_factory=dict)
    state: Optional[str] = None  # FSM state that must still be active on tap
    created: float = field(default_factory=time.monotonic)


# Resolver: (target message, FSM context, user, lang, chosen amount, context)
MoneyResolver = Callable[..., Awaitable[Any]]
_PENDING: dict[str, PendingMoney] = {}
_RESOLVERS: dict[str, MoneyResolver] = {}


def register_money_resolver(kind: str) -> Callable[[MoneyResolver], MoneyResolver]:
    """Decorator: the function that completes `kind` once the user tapped Ha / Yo'q."""

    def deco(fn: MoneyResolver) -> MoneyResolver:
        _RESOLVERS[kind] = fn
        return fn

    return deco


def get_resolver(kind: str) -> Optional[MoneyResolver]:
    return _RESOLVERS.get(kind)


def _prune() -> None:
    now = time.monotonic()
    for token in [k for k, v in _PENDING.items() if now - v.created > PENDING_TTL_SECONDS]:
        _PENDING.pop(token, None)


def create_pending(
    user_id: int,
    kind: str,
    short: int,
    context: Optional[dict[str, Any]] = None,
    state: Optional[str] = None,
) -> str:
    """Stores the pending action; returns the short callback token."""
    _prune()
    # A newer question of the same kind replaces the older one (no double save).
    for token in [k for k, v in _PENDING.items() if v.user_id == user_id and v.kind == kind]:
        _PENDING.pop(token, None)
    token = secrets.token_hex(5)
    _PENDING[token] = PendingMoney(int(user_id), kind, int(short), dict(context or {}), state)
    return token


def peek_pending(token: str) -> Optional[PendingMoney]:
    _prune()
    return _PENDING.get(token)


def pop_pending(token: str, user_id: int) -> Optional[PendingMoney]:
    """Removes and returns the pending action of this user (None if unknown/foreign)."""
    _prune()
    pending = _PENDING.get(token)
    if pending is None or pending.user_id != int(user_id):
        return None
    return _PENDING.pop(token, None)


def chosen_amount(pending: PendingMoney, add_zeros: bool) -> int:
    return pending.short * 1000 if add_zeros else pending.short


def parse_choice_callback(data: str, prefix: str = CALLBACK_PREFIX) -> Optional[tuple[str, bool]]:
    """'money:<token>:1' -> (token, True)."""
    if not data or not data.startswith(prefix):
        return None
    token, _, flag = data[len(prefix):].partition(":")
    if not token or flag not in {"0", "1"}:
        return None
    return token, flag == "1"


async def ask_add_zeros(
    target: Any,
    user_id: int,
    lang: str,
    kind: str,
    short: int,
    context: Optional[dict[str, Any]] = None,
    state: Optional[str] = None,
) -> str:
    """Sends "Oxiriga 000 qo'shilsinmi?" with the two buttons; returns the token."""
    token = create_pending(user_id, kind, short, context, state)
    await target.answer(
        prompt_text(short, lang),
        reply_markup=choice_keyboard(token, short, lang),
        parse_mode="HTML",
    )
    return token


async def handle_amount_input(
    target: Any,
    user_id: int,
    lang: str,
    raw: Any,
    kind: str,
    apply: Callable[[int], Awaitable[Any]],
    context: Optional[dict[str, Any]] = None,
    state: Optional[str] = None,
    max_amount: int = MAX_AMOUNT,
) -> str:
    """
    One call for every money input handler:
    exact -> `apply(amount)` right away; short -> the 000 question (the
    registered resolver of `kind` finishes it); invalid -> returns "invalid".
    Returns "applied" | "asked" | "invalid".
    """
    parsed = parse_money(raw, max_amount)
    if parsed.amount is not None:
        await apply(parsed.amount)
        return "applied"
    if parsed.short is not None:
        await ask_add_zeros(target, user_id, lang, kind, parsed.short, context, state)
        return "asked"
    return "invalid"
