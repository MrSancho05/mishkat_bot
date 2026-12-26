"""Who is calling: Telegram's signed ``initData`` and nothing else."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Optional
from urllib.parse import parse_qsl

MAX_AGE = 24 * 3600
CLOCK_SKEW = 300


def verify_init_data(raw: str, bot_token: str, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    """The signed Telegram user, or None for anything forged, changed or older
    than 24 hours. https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
    if not raw or not bot_token or len(raw) > 8192:
        return None
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return None
    fields = dict(pairs)
    if len(fields) != len(pairs):
        return None  # a repeated key could mean something else to each reader
    given = fields.pop("hash", "")
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), given.encode()):
        return None
    try:
        age = (time.time() if now is None else now) - int(fields.get("auth_date", ""))
        user = json.loads(fields.get("user", ""))
        user["id"] = int(user["id"])
    except (ValueError, TypeError, KeyError):
        return None
    if not -CLOCK_SKEW <= age <= MAX_AGE or user["id"] <= 0:
        return None
    return user
