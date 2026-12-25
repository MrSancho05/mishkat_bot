"""
🚫 Who did not get a message, and why.

Every outgoing message passes DeliveryTrackingRequestMiddleware: blocked /
deactivated / unknown chats are remembered in SQLite (user_reachability), and a
running ``collect()`` block gets every failed chat so the Admin sees names, not
just a count.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import html
import logging
from datetime import datetime
from typing import Any, Iterator, Optional

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramRetryAfter,
)

from app import config, database

logger = logging.getLogger(__name__)

LIMIT = 4096
UNREACHABLE = ("blocked", "deactivated", "not_found", "not_started")
_FAILED: "contextvars.ContextVar[Optional[dict[int, str]]]" = contextvars.ContextVar(
    "delivery_failures", default=None
)

_TEXTS = {
    "latn": {
        "blocked": "Botni bloklagan",
        "deactivated": "Akkaunt o‘chirilgan",
        "not_found": "Chat topilmadi",
        "not_started": "Botga /start bosmagan",
        "failed_title": "🚫 Yetkazilmadi: <b>{count} ta</b>",
        "job_title": "⚠️ <b>Avtomatik xabarlar:</b> ayrim qabul qiluvchilarga yetmadi.",
        "list_title": "🚫 <b>Bot yeta olmayotgan foydalanuvchilar: {count} ta</b>",
        "none": "✅ Hozircha botni bloklagan foydalanuvchi yo‘q.",
        "student": "Talaba",
        "father": "Otasi (ota-ona)",
        "mother": "Onasi (ota-ona)",
        "parent": "Ota-ona",
        "relative": "Qarindosh",
        "teacher": "Ustoz",
        "admin": "Admin",
        "observer": "Kuzatuvchi",
        "group_chat": "Guruh chati",
        "unknown_role": "Roli noma’lum",
        "unknown_name": "Ismi noma’lum",
        "child": "👶 Farzand / talaba",
        "group": "📚 Guruh",
        "no_phone": "📞 Telefon: —",
        "reason": "❗️ Sabab",
        "since": "🕒 Aniqlangan",
    },
    "cyrl": {
        "blocked": "Ботни блоклаган",
        "deactivated": "Аккаунт ўчирилган",
        "not_found": "Чат топилмади",
        "not_started": "Ботга /start босмаган",
        "failed_title": "🚫 Етказилмади: <b>{count} та</b>",
        "job_title": "⚠️ <b>Автоматик хабарлар:</b> айрим қабул қилувчиларга етмади.",
        "list_title": "🚫 <b>Бот ета олмаётган фойдаланувчилар: {count} та</b>",
        "none": "✅ Ҳозирча ботни блоклаган фойдаланувчи йўқ.",
        "student": "Талаба",
        "father": "Отаси (ота-она)",
        "mother": "Онаси (ота-она)",
        "parent": "Ота-она",
        "relative": "Қариндош",
        "teacher": "Устоз",
        "admin": "Админ",
        "observer": "Кузатувчи",
        "group_chat": "Гуруҳ чати",
        "unknown_role": "Роли номаълум",
        "unknown_name": "Исми номаълум",
        "child": "👶 Фарзанд / талаба",
        "group": "📚 Гуруҳ",
        "no_phone": "📞 Телефон: —",
        "reason": "❗️ Сабаб",
        "since": "🕒 Аниқланган",
    },
}


def tx(key: str, lang: str = "latn", **kw: Any) -> str:
    value = _TEXTS["cyrl" if lang == "cyrl" else "latn"][key]
    return value.format(**kw) if kw else value


# ----------------------------------------------------------------------
# Capture
# ----------------------------------------------------------------------


def classify(exc: BaseException) -> str:
    """A reason code, or one short line of Telegram's own error."""
    text = str(getattr(exc, "message", "") or exc)
    low = text.lower()
    if isinstance(exc, TelegramForbiddenError):
        if "deactivated" in low:
            return "deactivated"
        return "not_started" if "initiate" in low else "blocked"
    if isinstance(exc, TelegramBadRequest) and ("chat not found" in low or "user not found" in low):
        return "not_found"
    line = text.replace("Telegram server says - ", "").strip().split("\n")[0]
    return line[:120] or type(exc).__name__


def reason_text(reason: str, lang: str = "latn") -> str:
    return tx(reason, lang) if reason in UNREACHABLE else html.escape(reason or "—")


async def record(chat_id: int, exc: BaseException, *, report: bool = True) -> None:
    reason = classify(exc)
    failed = _FAILED.get()
    if report and failed is not None:
        failed[int(chat_id)] = reason
    if int(chat_id) > 0 and reason in UNREACHABLE:
        try:
            await database.mark_user_unreachable(int(chat_id), reason)
        except Exception:
            logger.exception("[DELIVERY] could not mark %s unreachable", chat_id)


async def delivered(chat_id: int) -> None:
    failed = _FAILED.get()
    if failed is not None:
        failed.pop(int(chat_id), None)  # a retry (e.g. plain text) succeeded
    if int(chat_id) > 0:
        try:
            await database.mark_user_active(int(chat_id))
        except Exception:
            logger.debug("[DELIVERY] could not mark %s active", chat_id, exc_info=True)


class DeliveryTrackingRequestMiddleware(BaseRequestMiddleware):
    """Sees the final outcome of every send / copy / forward."""

    async def __call__(self, make_request: Any, bot: Any, method: Any) -> Any:
        if not type(method).__name__.startswith(("Send", "Copy", "Forward")):
            return await make_request(bot, method)
        try:
            chat_id = int(getattr(method, "chat_id", None))
        except (TypeError, ValueError):
            return await make_request(bot, method)
        try:
            result = await make_request(bot, method)
        except (TelegramRetryAfter, TelegramMigrateToChat):
            raise  # retried by the caller
        except Exception as exc:
            from app.services.observers import _IN_MIRROR

            # Kuzatuvchi copies are not the recipients being reported on.
            await record(chat_id, exc, report=not _IN_MIRROR.get())
            raise
        await delivered(chat_id)
        return result


@contextlib.contextmanager
def collect() -> Iterator[dict[int, str]]:
    """{chat_id: reason} of every send that fails inside the block (nested
    blocks share the outer collection)."""
    outer = _FAILED.get()
    if outer is not None:
        yield outer
        return
    failed: dict[int, str] = {}
    token = _FAILED.set(failed)
    try:
        yield failed
    finally:
        _FAILED.reset(token)


# ----------------------------------------------------------------------
# Who is behind a chat_id
# ----------------------------------------------------------------------


def _chat(raw: Any) -> int:
    try:
        return int(str(raw or "").strip())
    except ValueError:
        return 0


def _clean(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text in {"-", "—", "Ma'lumot kiritilmagan", "Kiritilmagan"} else text


async def _sheet(method: str, *args: Any) -> list[dict[str, Any]]:
    from app.sheets import get_sheets_manager

    try:
        return await asyncio.to_thread(getattr(get_sheets_manager(), method), *args)
    except Exception:
        logger.warning("[DELIVERY] %s unavailable for the report", method, exc_info=True)
        return []


async def profiles(failed: dict[int, str], since: Optional[dict[int, str]] = None) -> list[dict[str, Any]]:
    """One dict per chat: full_name, roles (keys), children [(name, group)],
    group, phone, username, chat_id, reason, detected_at."""
    if not failed:
        return []
    students = await _sheet("get_all_students", None, False)
    teachers = await _sheet("get_all_teachers")
    users = await database.get_users_activity()
    usernames = {
        int(r["chat_id"]): str(r.get("tg_username") or "")
        for r in await database.get_reachability_rows(only_blocked=False)
    }
    by_sid = {str(s.get("Talaba_ID") or "").strip(): s for s in students}
    result = []
    for chat_id, reason in failed.items():
        item: dict[str, Any] = {
            "chat_id": chat_id, "reason": reason, "detected_at": (since or {}).get(chat_id, ""),
            "full_name": "", "roles": [], "children": [], "group": "", "phone": "",
            "username": usernames.get(chat_id, ""),
        }

        def add(role: str, name: Any = "", phone: Any = "") -> None:
            if role not in item["roles"]:
                item["roles"].append(role)
            item["full_name"] = item["full_name"] or _clean(name)
            item["phone"] = item["phone"] or _clean(phone)

        def child(row: dict[str, Any]) -> None:
            entry = (_clean(row.get("F.I.O.")) or str(row.get("Talaba_ID") or ""), _clean(row.get("Guruh")))
            if entry not in item["children"]:
                item["children"].append(entry)

        if chat_id < 0:
            add("group_chat", "")
        for s in students:
            if _chat(s.get("Talaba_Chat_ID")) == chat_id:
                add("student", s.get("F.I.O."), s.get("Talaba_Tel"))
                item["group"] = item["group"] or _clean(s.get("Guruh"))
                item["username"] = item["username"] or _clean(s.get("Talaba_TG")).lstrip("@")
            for column, role, name, phone in (
                ("Otasi_Chat_ID", "father", "Otasi_FIO", "Otasi_Tel"),
                ("Onasi_Chat_ID", "mother", "Onasi_FIO", "Onasi_Tel"),
                ("OtaOna_Chat_ID", "parent", "Otasi_FIO", "OtaOna_Tel"),
            ):
                if _chat(s.get(column)) == chat_id:
                    add(role, s.get(name), s.get(phone))
                    child(s)
        for link in await database.get_family_links_for_target(chat_id):
            sid = str(link.get("student_id") or "").strip()
            add("relative")
            child(by_sid.get(sid) or {"F.I.O.": link.get("student_name"), "Guruh": link.get("group_name")})
        for t in teachers:
            if _chat(t.get("Chat_ID") or t.get("Ustoz_Chat_ID")) == chat_id:
                add("teacher", t.get("F.I.O."), t.get("Telefon"))
        user = users.get(chat_id) or {}
        if chat_id in config.ADMIN_IDS:
            add("admin")
        if not item["roles"] and user.get("role") in {"student", "parent", "teacher", "admin", "observer"}:
            add(user["role"])
        linked = str(user.get("linked_student_id") or "").strip()
        if linked in by_sid and not item["children"] and "student" not in item["roles"]:
            child(by_sid[linked])
        item["full_name"] = item["full_name"] or _clean(user.get("full_name"))
        item["phone"] = item["phone"] or _clean(user.get("phone"))
        result.append(item)
    return result


# ----------------------------------------------------------------------
# Text for the Admin
# ----------------------------------------------------------------------


def _when(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return ""


def block(index: int, item: dict[str, Any], lang: str) -> str:
    roles = ", ".join(tx(r, lang) for r in item["roles"]) or tx("unknown_role", lang)
    name = html.escape(item["full_name"] or tx("unknown_name", lang))
    lines = [f"<b>{index}. {name}</b> — {roles}"]
    if item["group"]:
        lines.append(f"{tx('group', lang)}: {html.escape(item['group'])}")
    for child, group in item["children"]:
        suffix = f" ({html.escape(group)})" if group else ""
        lines.append(f"{tx('child', lang)}: {html.escape(child)}{suffix}")
    lines.append(f"📞 {html.escape(item['phone'])}" if item["phone"] else tx("no_phone", lang))
    user = f"@{html.escape(item['username'])} · " if item["username"] else ""
    lines.append(f"💬 {user}ID: <code>{item['chat_id']}</code>")
    lines.append(f"{tx('reason', lang)}: <b>{reason_text(item['reason'], lang)}</b>")
    if _when(item["detected_at"]):
        lines.append(f"{tx('since', lang)}: {_when(item['detected_at'])}")
    return "\n".join(lines)


def split_messages(header: str, blocks: list[str], limit: int = LIMIT) -> list[str]:
    """Whole blocks per message; a block longer than a message splits by lines."""
    messages, current = [], header
    for text in blocks:
        if len(current) + 2 + len(text) <= limit:
            current = f"{current}\n\n{text}" if current else text
            continue
        if current:
            messages.append(current)
        current = ""
        for line in text.split("\n"):
            if current and len(current) + 1 + len(line) > limit:
                messages.append(current)
                current = ""
            current = f"{current}\n{line}" if current else line
    if current:
        messages.append(current)
    return messages


def render(header: str, items: list[dict[str, Any]], lang: str) -> list[str]:
    return split_messages(header, [block(i, item, lang) for i, item in enumerate(items, 1)])


# ----------------------------------------------------------------------
# Sending the report
# ----------------------------------------------------------------------


async def admin_ids() -> list[int]:
    """ADMIN_IDS (.env) + the admins added in the bot."""
    ids = [int(a) for a in config.ADMIN_IDS]
    try:
        ids += [int(r["telegram_id"]) for r in await database.get_all_dynamic_admins()]
    except Exception:
        logger.debug("[DELIVERY] dynamic admins listing failed", exc_info=True)
    return list(dict.fromkeys(ids))


async def report(bot: Any, chat_ids: list[int], failed: dict[int, str], *, title: str = "") -> None:
    """Sends the detailed list of ``failed`` to every chat in ``chat_ids``."""
    if bot is None or not failed:
        return
    items = await profiles(dict(failed))
    for chat_id in dict.fromkeys(chat_ids):
        lang = await database.get_user_lang(chat_id)
        header = tx("failed_title", lang, count=len(items))
        if title:
            header = f"{tx(title, lang)}\n{header}"
        for text in render(header, items, lang):
            try:
                await bot.send_message(chat_id, text, parse_mode="HTML", disable_web_page_preview=True)
            except Exception:
                logger.warning("[DELIVERY] report to %s failed", chat_id, exc_info=True)
                break


async def report_actor(bot: Any, actor_id: int, failed: dict[int, str]) -> None:
    """The one who sent gets the list; the Admins get it too when that was not one of them."""
    if not failed:
        return
    admins = await admin_ids()
    targets = [actor_id] if actor_id in admins else [actor_id, *admins]
    await report(bot, targets, failed)


def reports_to_actor(handler: Any) -> Any:
    """For a button handler that messages many people."""

    @functools.wraps(handler)
    async def wrapper(callback: Any, *args: Any, **kwargs: Any) -> Any:
        with collect() as failed:
            try:
                return await handler(callback, *args, **kwargs)
            finally:
                await report_actor(callback.bot, callback.from_user.id, failed)

    return wrapper


def reports_to_admins(func: Any) -> Any:
    """For automatic notices (first argument: the bot). Inside another
    collection the outer one reports."""

    @functools.wraps(func)
    async def wrapper(bot: Any, *args: Any, **kwargs: Any) -> Any:
        if _FAILED.get() is not None:
            return await func(bot, *args, **kwargs)
        with collect() as failed:
            try:
                return await func(bot, *args, **kwargs)
            finally:
                if failed:
                    try:
                        await report(bot, await admin_ids(), failed, title="job_title")
                    except Exception:
                        logger.exception("[DELIVERY] automatic report failed")

    return wrapper
