"""Nightly SQLite snapshot: online backup -> gzip -> private admin chat."""

import asyncio
import gzip
import logging
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Optional

from aiogram.types import BufferedInputFile

from app import config
from app.services import idempotency
from app.utils import now_tashkent

logger = logging.getLogger(__name__)

KEEP = 14
MAX_TELEGRAM_BYTES = 49 * 1024 * 1024


def create(db_path: Any, folder: Any, stamp: str) -> Path:
    """Consistent copy even while the bot is writing; verified before it is kept."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    raw = folder / f"mishkat_{stamp}.db.tmp"
    target = folder / f"mishkat_{stamp}.db.gz"
    part = target.with_suffix(".gz.tmp")
    try:
        src = sqlite3.connect(str(db_path), timeout=15)
        dst = sqlite3.connect(str(raw))
        try:
            src.backup(dst)
            if dst.execute("PRAGMA quick_check;").fetchone()[0] != "ok":
                raise RuntimeError("backup integrity check failed")
        finally:
            dst.close()
            src.close()
        with open(raw, "rb") as fin, gzip.open(part, "wb", compresslevel=6) as fout:
            shutil.copyfileobj(fin, fout)
        os.replace(part, target)
        os.chmod(target, 0o600)
    finally:
        raw.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
    return target


def rotate(folder: Any, keep: int = KEEP) -> int:
    files = sorted(Path(folder).glob("mishkat_*.db.gz"))
    old = files[:-keep] if keep else files
    for path in old:
        path.unlink(missing_ok=True)
    return len(old)


def destination() -> tuple[Optional[int], Optional[int]]:
    if config.BACKUP_CHAT_ID:
        return config.BACKUP_CHAT_ID, config.BACKUP_THREAD_ID
    return (config.ADMIN_IDS[0] if config.ADMIN_IDS else None), None


async def nightly(bot: Any) -> Optional[Path]:
    now = now_tashkent()
    folder = Path(config.DB_PATH).parent / "backups"
    try:
        path = await asyncio.to_thread(create, config.DB_PATH, folder, now.strftime("%Y-%m-%d_%H%M"))
    except Exception as exc:
        logger.exception("Nightly backup failed")
        await _tell(bot, f"⚠️ Zaxira nusxa olinmadi. Serverni tekshiring.\nSabab: {type(exc).__name__}")
        return None
    await asyncio.to_thread(rotate, folder)
    await idempotency.prune()
    chat_id, thread_id = destination()
    if not chat_id:
        return path
    size = path.stat().st_size
    if size > MAX_TELEGRAM_BYTES:
        await _tell(bot, f"⚠️ Zaxira nusxa serverda saqlandi, lekin Telegram uchun katta: {size // 2**20} MB")
        return path
    try:
        await bot.send_document(
            chat_id=chat_id,
            document=BufferedInputFile(await asyncio.to_thread(path.read_bytes), filename=path.name),
            caption=f"🗄 Zaxira nusxa · {now:%d.%m.%Y %H:%M} · {max(size // 1024, 1)} KB",
            disable_notification=True,
            **({"message_thread_id": thread_id} if thread_id else {}),
        )
    except Exception:
        logger.exception("Backup %s stays on the server only", path.name)
    return path


async def _tell(bot: Any, text: str) -> None:
    chat_id, thread_id = destination()
    if not chat_id:
        return
    try:
        await bot.send_message(chat_id, text, **({"message_thread_id": thread_id} if thread_id else {}))
    except Exception:
        logger.exception("Backup alert failed")
