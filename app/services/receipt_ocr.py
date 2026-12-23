"""
🧾 Receipt reading with Gemini — a HELPER for the card owner, never an approval.

Extracts from a payment receipt photo / PDF:
* detected_amount (int, UZS) or None,
* detected_date ('DD.MM.YYYY') or None,
* payment_code (the receipt's own unique code, e.g. Beepul "Код платежа") or None,
* is_old_date (True when the date is more than OLD_AFTER_DAYS before today).

Any problem (no key, rate limit, network, unreadable image, odd JSON) returns
the empty result: posting the receipt to the "Cheklar" topic never depends on
it. The amount is only DISPLAYED; nothing is compared against the debt, so a
month-by-month payer never sees a "summa mos kelmadi" style warning.
"""

from __future__ import annotations

import io
import json
import logging
import re
from datetime import date, datetime
from typing import Any, Optional

from app.utils import today_tashkent

logger = logging.getLogger(__name__)

OLD_AFTER_DAYS = 7
MAX_BYTES = 8 * 1024 * 1024

PROMPT = (
    "This image is a bank / payment-app transfer receipt from Uzbekistan. "
    "Return ONLY compact JSON: {\"amount\": <integer total amount in UZS or null>, "
    "\"date\": \"DD.MM.YYYY\" or null, \"payment_code\": <string or null>}. "
    "Ignore commissions / fees and balances; use the transferred amount. "
    "payment_code is the identifier that is UNIQUE to this one transaction, copied "
    "exactly (labels such as 'Код платежа', 'Номер чека', 'ID транзакции', "
    "'Tranzaksiya raqami', 'Chek raqami', 'RRN'). Never use a card number, phone "
    "number, terminal, merchant, account or tax number. If unreadable or absent, use null."
)


def empty_result() -> dict[str, Any]:
    return {"detected_amount": None, "detected_date": None, "payment_code": None, "is_old_date": False}


def _parse_amount(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        amount = int(value)
    else:
        digits = re.sub(r"[^\d]", "", str(value).split(".")[0].split(",")[0])
        if not digits:
            return None
        amount = int(digits)
    return amount if 1_000 <= amount <= 100_000_000 else None


def _parse_date(value: Any) -> Optional[date]:
    text = str(value or "").strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


_CARD_RE = re.compile(r"(?:8600|9860|5614|6262|5440|4\d{3}|5[1-5]\d{2})\d{12}")
_PHONE_RE = re.compile(r"998\d{9}")


def _parse_code(value: Any) -> Optional[str]:
    """Normalized payment code. Card / phone numbers are refused: they repeat on
    every receipt and would make different payments look like duplicates."""
    text = str(value if value is not None else "").strip()
    if "*" in text:
        return None
    code = re.sub(r"[\W_]", "", text).upper()
    if not 5 <= len(code) <= 64 or not any(ch.isdigit() for ch in code):
        return None
    if _CARD_RE.fullmatch(code) or _PHONE_RE.fullmatch(code):
        return None
    return code


def parse_model_text(text: str, today: Optional[date] = None) -> dict[str, Any]:
    """Model reply -> normalized result (pure; tolerant to ```json fences)."""
    out = empty_result()
    match = re.search(r"\{.*\}", str(text or ""), re.DOTALL)
    if not match:
        return out
    try:
        data = json.loads(match.group(0))
    except (TypeError, ValueError):
        return out
    if not isinstance(data, dict):
        return out
    out["detected_amount"] = _parse_amount(data.get("amount"))
    out["payment_code"] = _parse_code(data.get("payment_code"))
    when = _parse_date(data.get("date"))
    if when is not None:
        ref = today or today_tashkent()
        if when <= ref:
            out["detected_date"] = when.strftime("%d.%m.%Y")
            out["is_old_date"] = (ref - when).days > OLD_AFTER_DAYS
    return out


async def _download(bot: Any, file_id: str) -> Optional[bytes]:
    buf = io.BytesIO()
    try:
        await bot.download(file_id, destination=buf)
    except Exception:
        logger.warning("[RECEIPT_OCR] download failed", exc_info=True)
        return None
    data = buf.getvalue()
    return data if 0 < len(data) <= MAX_BYTES else None


async def extract_receipt(bot: Any, file_id: str, file_type: str, mime: str = "") -> dict[str, Any]:
    """Best-effort Gemini extraction; the empty result on ANY failure."""
    from app.config import AI_ENABLED, GEMINI_FALLBACK_MODEL, GEMINI_PRIMARY_MODEL

    if not AI_ENABLED or not file_id or bot is None:
        return empty_result()
    mime_type = mime or ("image/jpeg" if file_type == "photo" else "")
    if not (mime_type.startswith("image/") or mime_type == "application/pdf"):
        return empty_result()
    data = await _download(bot, file_id)
    if not data:
        return empty_result()
    try:
        from google.genai import types

        from app.ai_assistant import _get_client

        client = _get_client()
        contents = [types.Part.from_bytes(data=data, mime_type=mime_type), PROMPT]
        config = types.GenerateContentConfig(temperature=0, max_output_tokens=200)
        reply = None
        for model in dict.fromkeys([GEMINI_PRIMARY_MODEL, GEMINI_FALLBACK_MODEL]):
            try:
                reply = await client.aio.models.generate_content(
                    model=model, contents=contents, config=config
                )
                break
            except Exception:
                logger.warning("[RECEIPT_OCR] %s failed", model, exc_info=True)
        if reply is None:
            return empty_result()
        return parse_model_text(getattr(reply, "text", "") or "")
    except Exception:
        logger.warning("[RECEIPT_OCR] extraction failed", exc_info=True)
        return empty_result()
