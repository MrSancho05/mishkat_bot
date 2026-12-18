"""
✅ Admin-only "bot updated" notice, sent once per new deploy.

On startup the running version is read from git (``git rev-parse --short HEAD``
and ``git log -1 --pretty=%s``); when git is unavailable it falls back to the
``BOT_VERSION`` / ``BOT_COMMIT_SUBJECT`` environment variables, then to a
``VERSION`` file in the project root (line 1 = sha, line 2 = subject).

The last announced sha is kept in SQLite (``bot_state.last_notified_commit``):
* a new sha  -> one message to every admin, then the sha is stored;
* same sha   -> nothing is sent (plain restarts are silent).

Teachers, students, parents and observers never get a changelog; they only get
the existing silent keyboard refresh when their keyboard signature changed.
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Optional

from app import config, database
from app.utils import now_tashkent

logger = logging.getLogger(__name__)

STATE_KEY = "last_notified_commit"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
VERSION_FILE = PROJECT_ROOT / "VERSION"

TEMPLATE = (
    "✅ <b>Bot muvaffaqiyatli yangilandi!</b>\n"
    "🔖 Versiya: <code>{sha}</code>\n"
    "📝 O'zgarish: {subject}\n"
    "🕒 Vaqt: {time}"
)


def _git(*args: str) -> str:
    try:
        out = subprocess.run(
            ["git", *args],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.stdout or "").strip()


def _from_file() -> tuple[str, str]:
    try:
        lines = VERSION_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return "", ""
    sha = lines[0].strip() if lines else ""
    subject = lines[1].strip() if len(lines) > 1 else ""
    return sha, subject


def current_version() -> tuple[str, str]:
    """(short_sha, commit_subject); ('', '') when no source knows the version."""
    sha = _git("rev-parse", "--short", "HEAD")
    subject = _git("log", "-1", "--pretty=%s") if sha else ""
    if not sha:
        sha = (os.getenv("BOT_VERSION") or "").strip()
        subject = (os.getenv("BOT_COMMIT_SUBJECT") or "").strip()
    if not sha:
        sha, subject = _from_file()
    return sha, subject


def render_notice(sha: str, subject: str, when: Optional[str] = None) -> str:
    return TEMPLATE.format(
        sha=html.escape(sha, quote=False),
        subject=html.escape(subject or "—", quote=False),
        time=when or now_tashkent().strftime("%d.%m.%Y %H:%M"),
    )


def _admin_ids() -> list[int]:
    seen: list[int] = []
    for raw in list(getattr(config, "ADMIN_IDS", []) or []):
        try:
            uid = int(raw)
        except (TypeError, ValueError):
            continue
        if uid > 0 and uid not in seen:
            seen.append(uid)
    return seen


async def notify_admins_on_deploy(bot: Any, version: Optional[tuple[str, str]] = None) -> int:
    """
    Send the update notice to each admin once per new commit.
    Returns the number of admins successfully notified (0 when unchanged).
    """
    try:
        sha, subject = version if version is not None else await asyncio.to_thread(current_version)
    except Exception:
        logger.exception("Deploy notice: version detection failed")
        return 0
    sha = str(sha or "").strip()
    if not sha:
        logger.info("Deploy notice: version unknown, skipping")
        return 0
    try:
        last = await database.get_bot_state(STATE_KEY)
    except Exception:
        logger.exception("Deploy notice: could not read %s", STATE_KEY)
        return 0
    if last == sha:
        logger.info("Deploy notice: %s already announced", sha)
        return 0

    text = render_notice(sha, str(subject or ""))
    sent = 0
    for admin_id in _admin_ids():
        try:
            await bot.send_message(chat_id=admin_id, text=text, parse_mode="HTML")
            sent += 1
        except Exception as exc:
            logger.warning("Deploy notice to admin %s failed: %s", admin_id, exc)
    try:
        await database.set_bot_state(STATE_KEY, sha)
    except Exception:
        logger.exception("Deploy notice: could not store %s", STATE_KEY)
    logger.info("Deploy notice for %s sent to %d admin(s)", sha, sent)
    return sent
