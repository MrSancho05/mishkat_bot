"""
👁 Kuzatuvchi (observer) role.

Management (used by the admin buttons, the /start deep link and the AI tools):
invite links, assign / remove, status text.

Centralized mirroring: ``ObserverMirrorRequestMiddleware`` (app/middlewares.py)
calls :func:`schedule_mirror` after every successful outgoing request. Every
private message delivered to an Ustoz / Talaba / Ota-ona chat is copied ONCE to
every active observer with the header

    👁 Kuzatuvchi nusxasi | {Rol}: {Ism} ({chat_id})

followed by the exact message text, localized into the observer's saved script.

Never mirrored: Admin chats (ADMIN_IDS, dynamic admins, any user whose roles
contain 'admin'), group / supergroup / channel chats (chat_id < 0), guests and
unknown chats, and the observers themselves (no loops). Delivery to observers
runs in background tasks (never delays the primary message) and every error is
swallowed and logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import html
import logging
import re
import secrets
import time
from collections import OrderedDict
from typing import Any, Optional

from app import database
from app.db_conn import connect as db_connect
from app.config import ADMIN_IDS, OBSERVER_MIRRORED_ROLES, OBSERVER_ROLE
from app.locales import t
from app.services.uz_script import enforce_script

logger = logging.getLogger(__name__)

OBSERVER_LINK_PREFIX = "obs_"
OFFICIAL_SIGNATURE = {"latn": "Mishkat NTM Ma'muriyati", "cyrl": "Мишкат НТМ Маъмурияти"}

# True inside an observer delivery task: those requests are never mirrored again.
_IN_MIRROR: contextvars.ContextVar[bool] = contextvars.ContextVar("observer_mirror_active", default=False)
# Active ObserverDigest while an identical broadcast (lesson reminders, new
# cycle announcement) is being fanned out: individual private-chat mirrors are
# suppressed and ONE copy per unique payload is sent when the scope closes.
_DIGEST: "contextvars.ContextVar[Optional[ObserverDigest]]" = contextvars.ContextVar(
    "observer_digest_active", default=None
)
_PENDING_TASKS: set[asyncio.Task] = set()
_OBSERVER_LOCKS: dict[int, tuple[Any, asyncio.Lock]] = {}


def _observer_lock(obs_id: int) -> asyncio.Lock:
    """Per-observer delivery lock, bound to the running event loop."""
    loop = asyncio.get_running_loop()
    entry = _OBSERVER_LOCKS.get(obs_id)
    if entry is None or entry[0] is not loop:
        entry = (loop, asyncio.Lock())
        _OBSERVER_LOCKS[obs_id] = entry
    return entry[1]
# (chat_id, message_id) of transient bubbles ("🧠 Tahlil qilyapman...") whose
# final content arrives later as an edit; mirrored once the real text lands.
_DEFERRED: "OrderedDict[tuple[int, int], bool]" = OrderedDict()
_DEFERRED_LIMIT = 2000
_TARGET_CACHE: dict[int, tuple[float, Optional[tuple[str, str]]]] = {}
_TARGET_TTL = 60.0
_TRANSIENT_TEXTS: Optional[frozenset[str]] = None

_CAPTION_MEDIA = {"SendPhoto", "SendVideo", "SendDocument", "SendAudio", "SendVoice", "SendAnimation"}
_PLAIN_MEDIA = {"SendVideoNote", "SendSticker", "SendLocation", "SendContact", "SendVenue", "SendPoll", "SendDice"}
CAPTION_LIMIT = 1024


def with_signature(text: str, lang: str) -> str:
    sig = OFFICIAL_SIGNATURE.get(lang, OFFICIAL_SIGNATURE["latn"])
    return text if sig in text else f"{text}\n\n<i>{sig}</i>"


def clear_caches() -> None:
    _TARGET_CACHE.clear()
    database.invalidate_observer_cache()


# ----------------------------------------------------------------------
# Management
# ----------------------------------------------------------------------


async def is_admin_account(telegram_id: int) -> bool:
    tid = int(telegram_id)
    if tid in ADMIN_IDS:
        return True
    try:
        if await database.is_dynamic_admin(tid):
            return True
    except Exception:
        logger.debug("dynamic admin check failed", exc_info=True)
    user = await database.get_user(tid)
    if user:
        roles = set(user.get("roles") or []) | {str(user.get("role") or ""), str(user.get("active_role") or "")}
        if "admin" in roles:
            return True
    return False


async def admin_ids() -> list[int]:
    ids = list(ADMIN_IDS)
    try:
        for row in await database.get_all_dynamic_admins():
            tid = int(row["telegram_id"])
            if tid not in ids:
                ids.append(tid)
    except Exception:
        logger.debug("dynamic admins listing failed", exc_info=True)
    return ids


async def create_invite_link(bot: Any, created_by: int) -> str:
    code = secrets.token_hex(5).upper()
    await database.create_observer_invite(code, created_by)
    me = await bot.get_me()
    return f"https://t.me/{me.username}?start={OBSERVER_LINK_PREFIX}{code}"


async def display_name(telegram_id: int, fallback: str = "") -> str:
    obs = await database.get_observer(telegram_id)
    if obs and str(obs.get("full_name") or "").strip():
        return str(obs["full_name"]).strip()
    user = await database.get_user(telegram_id)
    if user and str(user.get("full_name") or "").strip():
        return str(user["full_name"]).strip()
    return fallback or str(telegram_id)


async def notify_admins(bot: Any, key: str, exclude: Optional[int] = None, **kwargs: Any) -> int:
    sent = 0
    for aid in await admin_ids():
        if exclude is not None and aid == exclude:
            continue
        try:
            lang = await database.get_user_lang(aid)
            await bot.send_message(chat_id=aid, text=with_signature(t(key, lang, **kwargs), lang), parse_mode="HTML")
            sent += 1
        except Exception:
            logger.debug("observer admin notice to %s failed", aid, exc_info=True)
    return sent


async def register_via_invite(
    bot: Any, telegram_id: int, code: str, full_name: str = "", username: str = ""
) -> tuple[bool, str]:
    """/start obs_<code>: (ok, locale key of the reply)."""
    if await is_admin_account(telegram_id):
        return False, "observer_admin_cannot"
    invite = await database.claim_observer_invite(code, telegram_id)
    if not invite:
        return False, "observer_link_invalid"
    await database.add_observer(telegram_id, full_name, username, added_by=int(invite["created_by"]))
    await database.upsert_user(telegram_id=telegram_id, full_name=full_name or None)
    clear_caches()
    await notify_admins(
        bot, "observer_admin_joined", name=html.escape(full_name or str(telegram_id)), tg_id=telegram_id
    )
    logger.info("[OBSERVER] %s joined via invite %s", telegram_id, code)
    return True, "observer_welcome"


async def assign_observer(bot: Any, actor_id: int, target_id: int) -> tuple[bool, str, str]:
    """Admin assigns an existing bot user as observer: (ok, locale key, name)."""
    target_id = int(target_id)
    if await is_admin_account(target_id):
        return False, "observer_admin_cannot", str(target_id)
    name = await display_name(target_id)
    user = await database.get_user(target_id)
    await database.add_observer(target_id, name if name != str(target_id) else "", added_by=int(actor_id))
    clear_caches()
    if bot is not None:
        try:
            lang = await database.get_user_lang(target_id) if user else "latn"
            from app.keyboards import observer_menu_kb

            await bot.send_message(
                chat_id=target_id,
                text=with_signature(t("observer_assigned_notice", lang), lang),
                reply_markup=observer_menu_kb(lang),
                parse_mode="HTML",
            )
        except Exception:
            logger.debug("observer assigned notice to %s failed", target_id, exc_info=True)
    logger.info("[OBSERVER] %s assigned by %s", target_id, actor_id)
    return True, "observer_assigned_ok", name


async def remove_observer(bot: Any, actor_id: int, target_id: int) -> tuple[bool, str, str]:
    target_id = int(target_id)
    name = await display_name(target_id)
    if not await database.remove_observer(target_id):
        return False, "observer_not_found", name
    clear_caches()
    if bot is not None:
        try:
            from aiogram.types import ReplyKeyboardRemove

            lang = await database.get_user_lang(target_id)
            await bot.send_message(
                chat_id=target_id,
                text=with_signature(t("observer_removed_notice", lang), lang),
                reply_markup=ReplyKeyboardRemove(),
                parse_mode="HTML",
            )
        except Exception:
            logger.debug("observer removed notice to %s failed", target_id, exc_info=True)
    logger.info("[OBSERVER] %s removed by %s", target_id, actor_id)
    return True, "observer_removed_ok", name


async def find_assignable_users(query: str) -> list[dict[str, Any]]:
    """Bot users (not admins, not already observers) matching a name / id / @username."""
    import aiosqlite

    from app.config import DB_PATH
    from app.services.uz_script import cyrillic_to_latin as to_latin

    q = to_latin(str(query or "")).strip().lower().lstrip("@")
    if not q:
        return []
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT telegram_id, full_name, role, active_role FROM users;") as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    observers = set(await database.get_active_observer_ids())
    hits: list[dict[str, Any]] = []
    for row in rows:
        tid = int(row["telegram_id"])
        if tid in observers or await is_admin_account(tid):
            continue
        name = to_latin(str(row.get("full_name") or "")).lower()
        if q.isdigit():
            if q == str(tid):
                hits.append(row)
            continue
        words = q.split()
        if name and all(any(part.startswith(w) or w in part for part in name.split()) for w in words):
            hits.append(row)
    return hits


async def panel(lang: str) -> tuple[str, Any]:
    from app.keyboards import observers_panel_kb

    rows = await database.list_observers()
    lines = [t("observers_panel_title", lang), "", t("observers_panel_hint", lang), ""]
    if not rows:
        lines.append(t("observers_panel_empty", lang))
    for idx, row in enumerate(rows, start=1):
        uname = f" @{html.escape(str(row['username']))}" if row.get("username") else ""
        lines.append(
            f"{idx}. <b>{html.escape(str(row.get('full_name') or row['telegram_id']))}</b>{uname} "
            f"— <code>{int(row['telegram_id'])}</code>"
        )
    return "\n".join(lines), observers_panel_kb(rows, lang)


async def status_text(telegram_id: int, lang: str) -> str:
    obs = await database.get_observer(telegram_id) or {}
    since_raw = str(obs.get("created_at") or "")
    since = since_raw[:10]
    if len(since) == 10 and since[4] == "-":
        since = f"{since[8:10]}.{since[5:7]}.{since[0:4]}"
    stats = await database.get_observer_stats(telegram_id)
    count = len(await database.get_active_observer_ids())
    return with_signature(
        t("observer_status", lang, since=since or "—", count=count, today=stats["today"], total=stats["total"]),
        lang,
    )


# ----------------------------------------------------------------------
# Mirroring
# ----------------------------------------------------------------------


def _transient_texts() -> frozenset[str]:
    """AI "thinking" stages and the hubs' "⏳": replaced by the real answer via an edit."""
    global _TRANSIENT_TEXTS
    if _TRANSIENT_TEXTS is None:
        values: set[str] = set()
        try:
            from app import ai_assistant

            for lang in ("latn", "cyrl"):
                for key in ai_assistant.THINKING_STAGES:
                    values.add(ai_assistant.tr(key, lang))
        except Exception:
            logger.debug("thinking texts unavailable", exc_info=True)
        try:
            from app.handlers.hubs import TEXTS as hub_texts

            values.update(table["loading"] for table in hub_texts.values())
        except Exception:
            logger.debug("hub texts unavailable", exc_info=True)
        _TRANSIENT_TEXTS = frozenset(v for v in values if v)
    return _TRANSIENT_TEXTS


def _private_chat_id(raw: Any) -> Optional[int]:
    try:
        chat_id = int(str(raw))
    except (TypeError, ValueError):
        return None  # "@channel" usernames are never private chats
    return chat_id if chat_id > 0 else None


async def mirror_target(chat_id: int) -> Optional[tuple[str, str]]:
    """(role, name) when chat_id is an Ustoz / Talaba / Ota-ona private chat, else None."""
    if chat_id <= 0 or chat_id in ADMIN_IDS:
        return None
    if await database.is_observer(chat_id):
        return None
    now = time.monotonic()
    cached = _TARGET_CACHE.get(chat_id)
    if cached and now - cached[0] < _TARGET_TTL:
        return cached[1]
    result: Optional[tuple[str, str]] = None
    if not await is_admin_account(chat_id):
        user = await database.get_user(chat_id) or {}
        roles = [str(r) for r in (user.get("roles") or [])]
        active = str(user.get("active_role") or user.get("role") or "")
        role = active if active in OBSERVER_MIRRORED_ROLES else next(
            (r for r in roles if r in OBSERVER_MIRRORED_ROLES), ""
        )
        if not role:
            try:
                if await database.get_teacher_by_telegram_id(chat_id):
                    role = "teacher"
            except Exception:
                logger.debug("teacher lookup failed", exc_info=True)
        if role:
            result = (role, str(user.get("full_name") or "").strip() or str(chat_id))
    _TARGET_CACHE[chat_id] = (now, result)
    return result


def _effective_parse_mode(bot: Any, method: Any) -> Optional[str]:
    if getattr(method, "entities", None) or getattr(method, "caption_entities", None):
        return None
    pm = getattr(method, "parse_mode", None)
    if pm is not None and not isinstance(pm, str):
        # aiogram Default("parse_mode") sentinel -> the bot's default.
        default = getattr(bot, "default", None)
        pm = getattr(default, "parse_mode", None) if default is not None else None
    if pm is None:
        return None
    return str(getattr(pm, "value", pm))


def build_header(role: str, name: str, chat_id: int, lang: str, html_mode: bool) -> str:
    role_label = t(f"role_{role}", lang)
    safe_name = enforce_script(name, lang)
    if html_mode:
        safe_name = html.escape(safe_name)
    return t("observer_mirror_header", lang, role=role_label, name=safe_name, chat_id=chat_id)


def compose_copy(
    role: str, name: str, chat_id: int, body: str, lang: str, html_mode: bool, edited: bool = False
) -> str:
    header = build_header(role, name, chat_id, lang, html_mode)
    if html_mode:
        header = f"<b>{header}</b>"
    if edited:
        header = f"{header}\n{t('observer_mirror_edited', lang)}"
    localized = enforce_script(body, lang) if body else ""
    return f"{header}\n\n{localized}" if localized else header


def _remember_deferred(key: tuple[int, int]) -> None:
    _DEFERRED[key] = True
    _DEFERRED.move_to_end(key)
    while len(_DEFERRED) > _DEFERRED_LIMIT:
        _DEFERRED.popitem(last=False)


def _message_ids(result: Any) -> list[int]:
    if isinstance(result, list):
        return [int(m.message_id) for m in result if getattr(m, "message_id", None)]
    mid = getattr(result, "message_id", None)
    return [int(mid)] if mid else []


# Browsing a list (👥 Guruhlarim pages and "back"): the same screen is copied to
# observers once, not on every tap. "" = ordinary, "note" = copy and remember,
# "once" = copy only what was not copied lately.
_BROWSING: contextvars.ContextVar[str] = contextvars.ContextVar("observer_browsing", default="")
_BROWSED: "OrderedDict[tuple[int, str], float]" = OrderedDict()
_BROWSE_TTL = 30 * 60.0


@contextlib.contextmanager
def browsing(mode: str = "once") -> Any:
    token = _BROWSING.set(mode)
    try:
        yield
    finally:
        _BROWSING.reset(token)


@contextlib.contextmanager
def silent() -> Any:
    """Requests made inside are not copied to observers (a reminder's
    Batafsil / Qisqacha toggle edits a message they already have)."""
    token = _IN_MIRROR.set(True)
    try:
        yield
    finally:
        _IN_MIRROR.reset(token)


def _already_browsed(chat_id: int, text: str) -> bool:
    mode = _BROWSING.get()
    if not mode:
        return False
    key, now = (chat_id, normalize_body(text)), time.monotonic()
    seen = now - _BROWSED.get(key, float("-inf")) < _BROWSE_TTL
    if seen and mode == "once":
        return True
    _BROWSED[key] = now
    while len(_BROWSED) > _DEFERRED_LIMIT:
        _BROWSED.popitem(last=False)
    return False


def schedule_mirror(bot: Any, method: Any, result: Any) -> None:
    """
    Called by the request middleware AFTER the primary request succeeded.
    Cheap synchronous checks only; the actual work runs in a background task.
    """
    try:
        if _IN_MIRROR.get():
            return
        if _DIGEST.get() is not None:
            return  # identical broadcast: one digest copy is sent on scope exit
        kind = type(method).__name__
        if kind not in {"SendMessage", "EditMessageText", "DeleteMessage", "SendMediaGroup"} | _CAPTION_MEDIA | _PLAIN_MEDIA:
            return
        chat_id = _private_chat_id(getattr(method, "chat_id", None))
        if chat_id is None:
            return
        if kind == "DeleteMessage":
            _DEFERRED.pop((chat_id, int(getattr(method, "message_id", 0) or 0)), None)
            return
        if kind == "EditMessageText" and result is True:
            return  # inline-message edit (no chat message object)
        task = asyncio.get_running_loop().create_task(_mirror(bot, method, result, chat_id, kind))
        _PENDING_TASKS.add(task)
        task.add_done_callback(_PENDING_TASKS.discard)
    except Exception:
        logger.debug("observer mirror scheduling failed", exc_info=True)


async def drain_mirror_tasks() -> None:
    """Waits for every pending observer delivery (used by tests and shutdown)."""
    while _PENDING_TASKS:
        await asyncio.gather(*list(_PENDING_TASKS), return_exceptions=True)


async def _mirror(bot: Any, method: Any, result: Any, chat_id: int, kind: str) -> None:
    _IN_MIRROR.set(True)
    try:
        edited = False
        if kind in {"SendMessage", "EditMessageText"}:
            text = str(getattr(method, "text", "") or "")
            transient = text.strip() in _transient_texts()
            msg_ids = _message_ids(result)
            key = (chat_id, msg_ids[0]) if msg_ids else None
            if transient:
                if key:
                    _remember_deferred(key)
                return
            if kind == "EditMessageText":
                if key is None:
                    key = (chat_id, int(getattr(method, "message_id", 0) or 0))
                edited = _DEFERRED.pop(key, None) is None
            if _already_browsed(chat_id, text):
                return
            if _BROWSING.get():
                edited = False  # a screen being read, not a message that changed
        target = await mirror_target(chat_id)
        if target is None:
            return
        observers = [o for o in await database.get_active_observer_ids() if o != chat_id]
        if not observers:
            return
        role, name = target
        for obs_id in observers:
            await _deliver_one(bot, obs_id, method, result, chat_id, kind, role, name, edited)
    except Exception:
        logger.exception("[OBSERVER] mirror of %s to observers failed", chat_id)


async def _deliver_one(
    bot: Any,
    obs_id: int,
    method: Any,
    result: Any,
    chat_id: int,
    kind: str,
    role: str,
    name: str,
    edited: bool,
) -> None:
    lock = _observer_lock(obs_id)
    async with lock:
        try:
            lang = await database.get_user_lang(obs_id)
            pm = _effective_parse_mode(bot, method)
            html_mode = (pm or "").upper() == "HTML"
            if kind in {"SendMessage", "EditMessageText"}:
                text = compose_copy(role, name, chat_id, str(getattr(method, "text", "") or ""), lang, html_mode, edited)
                from app.services.debt_reminders import observer_keyboard

                extra: dict[str, Any] = {}
                toggle = observer_keyboard(getattr(method, "reply_markup", None), lang)
                if toggle is not None:
                    extra["reply_markup"] = toggle
                await bot.send_message(
                    chat_id=obs_id, text=text, parse_mode=pm, disable_web_page_preview=True, **extra
                )
            else:
                await _deliver_media(bot, obs_id, method, result, chat_id, kind, role, name, lang, pm, html_mode)
            await database.bump_observer_stats(obs_id)
        except Exception:
            logger.warning("[OBSERVER] copy to observer %s failed", obs_id, exc_info=True)


async def _deliver_media(
    bot: Any,
    obs_id: int,
    method: Any,
    result: Any,
    chat_id: int,
    kind: str,
    role: str,
    name: str,
    lang: str,
    pm: Optional[str],
    html_mode: bool,
) -> None:
    msg_ids = _message_ids(result)
    caption = str(getattr(method, "caption", "") or "")
    if kind in _CAPTION_MEDIA and msg_ids:
        combined = compose_copy(role, name, chat_id, caption, lang, html_mode)
        if len(combined) <= CAPTION_LIMIT:
            await bot.copy_message(
                chat_id=obs_id, from_chat_id=chat_id, message_id=msg_ids[0], caption=combined, parse_mode=pm
            )
            return
    header = compose_copy(role, name, chat_id, caption, lang, html_mode)
    header = f"{header}\n\n{t('observer_mirror_media', lang)}" if not caption else header
    await bot.send_message(chat_id=obs_id, text=header, parse_mode=pm, disable_web_page_preview=True)
    if len(msg_ids) > 1:
        await bot.copy_messages(chat_id=obs_id, from_chat_id=chat_id, message_ids=msg_ids)
    elif msg_ids:
        await bot.copy_message(chat_id=obs_id, from_chat_id=chat_id, message_id=msg_ids[0])


# ----------------------------------------------------------------------
# Digest: one observer copy per identical broadcast payload
# ----------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")
_TAG_RE = re.compile(r"<[^>]+>")


def normalize_body(body: str) -> str:
    """Dedup key of a message body: tags stripped, whitespace collapsed, lower-cased."""
    return _WS_RE.sub(" ", _TAG_RE.sub("", str(body or ""))).strip().lower()


class ObserverDigest:
    """
    Collects identical per-recipient messages so observers get ONE copy per
    unique (group, kind, date/time, normalized body) payload with the number of
    students it reached, instead of one copy per student.
    """

    def __init__(self) -> None:
        self.payloads: "OrderedDict[tuple[str, str, str, str], dict[str, Any]]" = OrderedDict()

    def add(
        self,
        *,
        group: str,
        kind: str,
        when: str,
        bodies: dict[str, str],
        recipient: Any,
    ) -> None:
        latn = str(bodies.get("latn") or next(iter(bodies.values()), "") or "")
        key = (str(group or "").strip().lower(), str(kind or ""), str(when or ""), normalize_body(latn))
        entry = self.payloads.get(key)
        if entry is None:
            entry = {"group": str(group or "").strip(), "bodies": dict(bodies), "recipients": set()}
            self.payloads[key] = entry
        entry["recipients"].add(str(recipient))

    def entries(self) -> list[dict[str, Any]]:
        return [e for e in self.payloads.values() if e["recipients"]]


def current_digest() -> Optional[ObserverDigest]:
    return _DIGEST.get()


def compose_digest_copy(group: str, count: int, body: str, lang: str) -> str:
    safe_group = html.escape(enforce_script(group, lang), quote=False)
    header = t("observer_digest_header", lang, group=safe_group, count=count)
    localized = enforce_script(body, lang) if body else ""
    return f"<b>{header}</b>\n\n{localized}" if localized else f"<b>{header}</b>"


async def flush_digest(bot: Any, digest: ObserverDigest) -> int:
    """Sends every collected payload ONCE to every active observer; returns copies sent."""
    entries = digest.entries()
    if not entries:
        return 0
    try:
        observers = list(await database.get_active_observer_ids())
    except Exception:
        logger.exception("[OBSERVER] digest: observer listing failed")
        return 0
    sent = 0
    token = _IN_MIRROR.set(True)
    try:
        for obs_id in observers:
            lock = _observer_lock(obs_id)
            async with lock:
                try:
                    lang = await database.get_user_lang(obs_id)
                except Exception:
                    lang = "latn"
                for entry in entries:
                    bodies = entry["bodies"]
                    body = str(bodies.get(lang) or bodies.get("latn") or next(iter(bodies.values()), ""))
                    text = compose_digest_copy(entry["group"], len(entry["recipients"]), body, lang)
                    try:
                        await bot.send_message(
                            chat_id=obs_id, text=text, parse_mode="HTML", disable_web_page_preview=True
                        )
                        await database.bump_observer_stats(obs_id)
                        sent += 1
                    except Exception:
                        logger.warning("[OBSERVER] digest copy to %s failed", obs_id, exc_info=True)
    finally:
        _IN_MIRROR.reset(token)
    return sent


@contextlib.asynccontextmanager
async def digest_scope(bot: Any):
    """
    ``async with digest_scope(bot) as digest:`` — private-chat mirrors inside the
    block are suppressed; register each delivered payload with ``digest.add``.
    Nested scopes reuse the outer collector (flushed once, by the outer scope).
    """
    outer = _DIGEST.get()
    if outer is not None:
        yield outer
        return
    digest = ObserverDigest()
    token = _DIGEST.set(digest)
    try:
        yield digest
    finally:
        _DIGEST.reset(token)
        try:
            await flush_digest(bot, digest)
        except Exception:
            logger.exception("[OBSERVER] digest flush failed")


__all__ = [
    "OBSERVER_ROLE",
    "ObserverDigest",
    "compose_digest_copy",
    "current_digest",
    "digest_scope",
    "flush_digest",
    "normalize_body",
    "OBSERVER_LINK_PREFIX",
    "assign_observer",
    "build_header",
    "clear_caches",
    "compose_copy",
    "create_invite_link",
    "drain_mirror_tasks",
    "find_assignable_users",
    "is_admin_account",
    "mirror_target",
    "notify_admins",
    "panel",
    "register_via_invite",
    "remove_observer",
    "schedule_mirror",
    "status_text",
]
