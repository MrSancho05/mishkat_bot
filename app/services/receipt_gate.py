"""
🚧 What the bot remembers about files that did not pass the receipt check
(app.services.receipt_ocr), per sender and in memory only:

* 3 files in a row that are not receipts within 10 minutes -> a 5 minute pause;
* a first unreadable receipt photo is sent back for a retake; when another file
  is unreadable too, the sum may be typed by hand (the card owner is warned);
* several failed checks in a row -> the Admins are told, at most once an hour.

A restart forgets all of it, which only gives the sender a clean start.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from app import config

logger = logging.getLogger(__name__)

JUNK_LIMIT = 3
JUNK_WINDOW_SECONDS = 10 * 60
COOLDOWN_SECONDS = 5 * 60
BLURRY_WINDOW_SECONDS = 60 * 60
OUTAGE_LIMIT = 3
OUTAGE_WINDOW_SECONDS = 30 * 60
OUTAGE_ALERT_EVERY_SECONDS = 60 * 60

# A typed sum above max(MANUAL_LIMIT, MANUAL_FEES monthly fees) is not accepted.
MANUAL_LIMIT = 5_000_000
MANUAL_FEES = 3

_junk: dict[int, list[float]] = {}
_paused_until: dict[int, float] = {}
_blurry: dict[int, tuple[float, str]] = {}  # user -> (when, file_unique_id)
_outages: list[float] = []
_outage_alert_at = float("-inf")


def _now() -> float:
    return time.monotonic()


def reset() -> None:
    global _outage_alert_at
    for store in (_junk, _paused_until, _blurry, _outages):
        store.clear()
    _outage_alert_at = float("-inf")


def pause_minutes(user_id: int) -> int:
    """Whole minutes until this sender may try again; 0 = no pause."""
    left = _paused_until.get(int(user_id), 0.0) - _now()
    if left <= 0:
        _paused_until.pop(int(user_id), None)
        return 0
    return max(1, int(-(-left // 60)))


def note_not_receipt(user_id: int) -> bool:
    """Counts one file that is not a receipt; True when it starts a pause."""
    uid, now = int(user_id), _now()
    _blurry.pop(uid, None)
    _outages.clear()
    recent = [at for at in _junk.get(uid, []) if now - at < JUNK_WINDOW_SECONDS] + [now]
    if len(recent) < JUNK_LIMIT:
        _junk[uid] = recent
        return False
    _junk.pop(uid, None)
    _paused_until[uid] = now + COOLDOWN_SECONDS
    return True


def note_receipt(user_id: int) -> None:
    """A real receipt: the "in a row" counters start again."""
    _junk.pop(int(user_id), None)
    _blurry.pop(int(user_id), None)
    _outages.clear()


def note_blurry(user_id: int, file_unique_id: str) -> bool:
    """True when an EARLIER, different file of this sender was unreadable too.
    The very same file sent again is not a retake."""
    uid, now = int(user_id), _now()
    _junk.pop(uid, None)
    _outages.clear()
    seen = _blurry.get(uid)
    if seen and now - seen[0] < BLURRY_WINDOW_SECONDS and seen[1] != file_unique_id:
        _blurry.pop(uid, None)
        return True
    _blurry[uid] = (now, file_unique_id)
    return False


def note_outage() -> bool:
    """Counts one failed check; True when the Admins should be told now."""
    global _outage_alert_at
    now = _now()
    _outages[:] = [at for at in _outages if now - at < OUTAGE_WINDOW_SECONDS] + [now]
    if len(_outages) < OUTAGE_LIMIT or now - _outage_alert_at < OUTAGE_ALERT_EVERY_SECONDS:
        return False
    _outage_alert_at = now
    return True


def manual_limit(monthly_fee: int) -> int:
    """The largest sum that may be typed by hand for a receipt."""
    return max(MANUAL_LIMIT, MANUAL_FEES * max(0, int(monthly_fee or 0)))


async def alert_admins(bot: Any, text: str) -> int:
    """A short notice to every Admin in private, never to a group."""
    sent = 0
    for admin_id in dict.fromkeys(config.ADMIN_IDS):
        try:
            await bot.send_message(int(admin_id), text, parse_mode="HTML")
            sent += 1
        except Exception:
            logger.warning("[RECEIPT] admin alert to %s failed", admin_id, exc_info=True)
    return sent
