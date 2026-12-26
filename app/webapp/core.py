"""Shared by every endpoint: the verified caller, errors, texts, one-time writes."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Awaitable, Callable, Optional

from aiohttp import web

from app.services import idempotency
from app.services.uz_script import latin_to_cyrillic

logger = logging.getLogger(__name__)

BOT: web.AppKey[Any] = web.AppKey("bot", object)
WAIT = 12.0  # a longer write answers "pending"; the page then asks /op/{id}
_OP_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
_PLACEHOLDER = re.compile(r"(\{\w*\})")
_TASKS: set[asyncio.Task[Any]] = set()
last_write = 0.0  # time.monotonic() of the last change made through the app


def cyrl(latn: str) -> str:
    """The Cyrillic form of an interface text; {placeholders} are kept."""
    return "".join(p if i % 2 else latin_to_cyrillic(p) for i, p in enumerate(_PLACEHOLDER.split(latn)))


def plain(text: Any) -> str:
    """A bot message (Telegram HTML) as plain text."""
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", str(text or "")))).strip()


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, **extra: Any) -> None:
        super().__init__(message)
        self.message, self.status, self.extra = message, status, extra


@dataclass
class Ctx:
    """One request of a verified Admin. ``uid`` comes from the signature only."""

    bot: Any
    uid: int
    name: str
    lang: str
    query: dict[str, str] = field(default_factory=dict)
    path: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)
    early: Optional[asyncio.Future[Any]] = None

    def say(self, latn: str, **kw: Any) -> str:
        text = cyrl(latn) if self.lang == "cyrl" else latn
        return text.format(**kw) if kw else text

    def fail(self, latn: str, status: int = 400, **kw: Any) -> ApiError:
        return ApiError(self.say(latn, **kw), status)

    def answer_now(self, result: dict[str, Any]) -> None:
        """The data is saved: the page may show it while messages are still sent."""
        global last_write
        last_write = time.monotonic()
        if self.early is not None and not self.early.done():
            self.early.set_result(result)

    # ---- input -----------------------------------------------------------

    def text(self, key: str, limit: int = 200, required: str = "") -> str:
        value = self.body.get(key)
        value = str(value).strip() if value is not None else ""
        if len(value) > limit:
            raise self.fail("Matn juda uzun (ko‘pi bilan {n} belgi).", n=limit)
        if required and not value:
            raise self.fail("{field} kiritilmagan.", field=self.say(required))
        return value

    def money(self, key: str, required: bool = True, zero: bool = False) -> int:
        from app.services.money_input import parse_money_exact

        raw = self.body.get(key)
        if zero and str(raw or "0").strip() == "0":
            return 0
        amount = parse_money_exact(raw if isinstance(raw, int) else str(raw or ""))
        if amount is None and (required or raw):
            raise self.fail("Summani to‘g‘ri kiriting. Masalan: 425000")
        return int(amount or 0)

    def day(self, value: Any) -> date:
        try:
            return date.fromisoformat(str(value or ""))
        except ValueError:
            raise self.fail("Sana noto‘g‘ri.") from None

    def number(self, value: Any) -> int:
        try:
            return int(str(value))
        except ValueError:
            raise self.fail("Ma‘lumot topilmadi.", 404) from None

    def flag(self, key: str) -> bool:
        return self.body.get(key) is True


Handler = Callable[[Ctx], Awaitable[Any]]


def respond(data: Any, status: int = 200) -> web.Response:
    return web.json_response(
        data, status=status, dumps=lambda v: json.dumps(v, ensure_ascii=False, default=str)
    )


def _stored(found: dict[str, Any]) -> web.Response:
    """The answer of an operation that was started earlier."""
    if found["status"] != "done":
        return respond({"pending": True}, 202)
    result = found["result"] or {}
    return respond(result["data"], int(result["status"]))


def _key(ctx: Ctx, operation_id: str) -> str:
    return f"web:{ctx.uid}:{operation_id}"


async def run_once(ctx: Ctx, kind: str, handler: Handler) -> web.Response:
    """
    Runs a change exactly once per operation_id. The work is not tied to the
    connection: a closed app or a proxy timeout never leaves it half done, and
    asking again with the same id returns the same answer.
    """
    operation_id = str(ctx.body.pop("operation_id", "") or "")
    if not _OP_RE.fullmatch(operation_id):
        raise ctx.fail("So‘rov raqami yo‘q. Ilovani yangilang.")
    key = _key(ctx, operation_id)
    found = await idempotency.claim(key, f"web:{kind}", ctx.uid)
    if found:
        return _stored(found)
    ctx.early = asyncio.get_running_loop().create_future()

    async def work() -> dict[str, Any]:
        global last_write
        try:
            result = {"status": 200, "data": {"ok": True, **(await handler(ctx) or {})}}
        except ApiError as exc:
            result = {"status": exc.status, "data": {"error": exc.message, **exc.extra}}
        except Exception:
            logger.exception("[WEBAPP] %s by %s failed", kind, ctx.uid)
            result = {"status": 500, "data": {"error": ctx.say("Xatolik yuz berdi. Natijani tekshirib, qayta urinib ko‘ring.")}}
        last_write = time.monotonic()
        await idempotency.finish(key, result)
        return result

    task = asyncio.create_task(work())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    await asyncio.wait({task, ctx.early}, timeout=WAIT, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        done = task.result()
        return respond(done["data"], done["status"])
    if ctx.early.done():
        return respond({"ok": True, **ctx.early.result(), "pending": True})
    return respond({"pending": True}, 202)


async def operation(ctx: Ctx) -> web.Response:
    """GET /op/{id}: the final answer of a long operation."""
    found = await idempotency.peek(_key(ctx, ctx.path["id"]))
    if found is None:
        raise ctx.fail("Amal topilmadi.", 404)
    return _stored(found)


async def finish_running(timeout: float = 10.0) -> None:
    if _TASKS:
        await asyncio.wait(set(_TASKS), timeout=timeout)


# ----------------------------------------------------------------------
# Data helpers
# ----------------------------------------------------------------------


def sheets() -> Any:
    from app.sheets import get_sheets_manager

    return get_sheets_manager()


def clean(value: Any) -> str:
    text = str(value or "").strip()
    return "" if text in {"-", "—", "Ma'lumot kiritilmagan", "Kiritilmagan", "Yo'q", "yo'q"} else text


async def student_row(ctx: Ctx, sid: Any) -> dict[str, Any]:
    row = await sheets().a_get_student_by_id(str(sid or "").strip()) if sid else None
    if not row:
        raise ctx.fail("Talaba topilmadi.", 404)
    return row


async def group_row(ctx: Ctx, name: Any) -> dict[str, Any]:
    row = await sheets().a_get_group(str(name or "").strip()) if str(name or "").strip() else None
    if not row:
        raise ctx.fail("Guruh topilmadi.", 404)
    return row


def is_reserve(student: dict[str, Any]) -> bool:
    from app.sheets import RESERVE_GROUP_NAME

    group = str(student.get("Guruh") or "").strip().lower()
    return group == RESERVE_GROUP_NAME.lower() or str(student.get("Status") or "").strip().lower() == "o'qimayapti"


def home_group(student: dict[str, Any]) -> str:
    """The group whose months the student pays for (the former one in Zaxira)."""
    from app.sheets import RESERVE_GROUP_NAME

    group = str(student.get("Guruh") or "").strip()
    if not group or group.lower() == RESERVE_GROUP_NAME.lower():
        return str(student.get("Sobiq_Guruh") or "").strip() or group
    return group


async def failed_people(ctx: Ctx, failed: dict[Any, str]) -> list[dict[str, Any]]:
    """Who did not get a message: full identity and the reason."""
    from app.services import delivery

    return [person_view(ctx, p) for p in await delivery.profiles({int(k): v for k, v in (failed or {}).items()})]


def person_view(ctx: Ctx, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import delivery

    return {
        "name": str(p.get("full_name") or p.get("chat_id") or "—"),
        "roles": [delivery.tx(r, ctx.lang) for r in p.get("roles") or []],
        "children": [{"name": n, "group": g} for n, g in p.get("children") or []],
        "group": p.get("group") or "", "phone": p.get("phone") or "", "username": str(p.get("username") or "").lstrip("@"),
        "chat_id": p.get("chat_id"), "reason": delivery.reason_text(str(p.get("reason") or ""), ctx.lang),
        "when": delivery._when(str(p.get("detected_at") or "")),
    }
