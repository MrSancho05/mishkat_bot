"""📋 Bugun: who I am, the day's numbers, search, sync state, Undo."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any

from app import config, database
from app.services import role_switch, undo
from app.services.quick_search import fold
from app.utils import today_tashkent
from app.webapp import core
from app.webapp.core import Ctx, clean, cyrl, is_reserve, sheets

PAGE = Path(__file__).parent / "static"
_TEXT_RE = re.compile(r'\bt\("((?:[^"\\]|\\.)+)"')


def interface_texts() -> dict[str, str]:
    """Every t("…") text of the page -> Cyrillic (the page itself is Latin)."""
    source = "".join(p.read_text("utf-8") for p in sorted(PAGE.glob("*.js")))
    return {text: cyrl(text) for text in sorted(set(_TEXT_RE.findall(source)))}


async def me(ctx: Ctx) -> dict[str, Any]:
    from app.services import payment_receipts as R

    user = await database.get_user(ctx.uid) or {}
    return {
        "id": ctx.uid, "name": ctx.name, "lang": ctx.lang,
        "texts": interface_texts() if ctx.lang == "cyrl" else {},
        "can_decide": R.can_decide(ctx.uid), "card_owner": config.CARD_OWNER_NAME if config.CARD_OWNER_ID else "",
        "today": today_tashkent().isoformat(),
        "roles": list(await role_switch.switchable_roles(ctx.uid)) if config.is_main_admin(ctx.uid) else [],
        "active_role": str(user.get("active_role") or "admin"),
    }


def sync_state() -> dict[str, Any]:
    from app.handlers.sync_admin import when_text

    sync = sheets().sync
    if sync is None:
        return {"state": "off", "pending": 0, "failed": 0, "last": ""}
    status = sync.status()
    return {
        "state": status["state"], "pending": status["pending"], "failed": status["failed"],
        "conflict": "Conflict" in str(status["last_error"] or ""),
        "last": when_text(max(status["last_push"] or "", status["last_pull"] or "")),
    }


DEBTS_FRESH = 10.0
_debts_at: dict[tuple[int, str], float] = {}


async def debtor_groups(ctx: Ctx, refresh: bool = False) -> list[dict[str, Any]]:
    """The bot's own debtors list, recomputed after every change made here."""
    from app.handlers import payments as P

    now, key = time.monotonic(), (ctx.uid, ctx.lang)
    made = _debts_at.get(key, -DEBTS_FRESH)
    stale = refresh or now - made >= DEBTS_FRESH or core.last_write >= made
    views = await P._get_debtor_views(ctx.uid, ctx.lang, refresh=stale)
    if stale:
        _debts_at[key] = now
    return (views or {}).get("groups") or []


async def dashboard(ctx: Ctx) -> dict[str, Any]:
    from app.handlers import hubs
    from app.utils import format_lesson_time_display

    lessons, receipts, requests, groups = await asyncio.gather(
        hubs._safe(hubs.today_lessons(), []), hubs._safe(database.list_pending_receipts(200), []),
        hubs.pending_requests(), hubs._safe(debtor_groups(ctx), []),
    )
    return {
        "date": today_tashkent().isoformat(),
        "lessons": [{**item, "time": format_lesson_time_display(item["time"], ctx.lang)} for item in lessons],
        "receipts": len(receipts), "requests": len(requests),
        "debtors": sum(g["count"] for g in groups), "debt_total": sum(g["total"] for g in groups),
        "sync": sync_state(),
    }


def student_brief(row: dict[str, Any], debts: dict[str, int]) -> dict[str, Any]:
    sid = str(row.get("Talaba_ID") or "").strip()
    return {
        "id": sid, "name": clean(row.get("F.I.O.")) or sid, "group": clean(row.get("Guruh")),
        "phone": clean(row.get("Talaba_Tel")), "reserve": is_reserve(row), "debt": debts.get(sid, 0),
    }


async def debts_by_student(ctx: Ctx) -> dict[str, int]:
    return {e["sid"]: int(e["amount"]) for g in await debtor_groups(ctx) for e in g["entries"]}


_PHONES = ("Talaba_Tel", "Otasi_Tel", "Onasi_Tel", "OtaOna_Tel")


def matches(row: dict[str, Any], query: str) -> bool:
    """Any script, any word order, part of a phone number or the ID."""
    digits = re.sub(r"\D", "", query)
    if len(digits) >= 4 and any(digits in re.sub(r"\D", "", str(row.get(c) or "")) for c in _PHONES):
        return True
    where = f"{fold(row.get('F.I.O.'))} {fold(row.get('Talaba_ID'))}"
    return all(word in where for word in fold(query).split())


async def search(ctx: Ctx) -> dict[str, Any]:
    query = ctx.query.get("q", "").strip()[:60]
    if len(query) < 2:
        return {"students": [], "groups": []}
    students = await asyncio.to_thread(sheets().get_all_students)
    groups = await asyncio.to_thread(sheets().get_all_groups)
    debts = await debts_by_student(ctx)
    needle = fold(query)
    return {
        "students": [student_brief(s, debts) for s in students if matches(s, query)][:20],
        "groups": [g for row in groups if needle in fold(g := str(row.get("Guruh_Nomi") or "").strip())][:8],
    }


async def sync_retry(ctx: Ctx) -> dict[str, Any]:
    sync = sheets().sync
    if sync is not None:
        await asyncio.to_thread(sync.retry_failed)
    return {"sync": sync_state()}


async def sync_refresh(ctx: Ctx) -> dict[str, Any]:
    sync = sheets().sync
    if sync is None:
        raise ctx.fail("Sinxronizatsiya o‘chirilgan.")
    try:
        result = await asyncio.to_thread(sync.pull, True)
    except Exception as exc:
        raise ctx.fail("Google jadvaliga ulanib bo‘lmadi. Birozdan keyin qayta urinib ko‘ring.", 502) from exc
    return {"sync": sync_state(), "message": ctx.say("Jadvaldan yangilandi: {n} ta varaq.", n=result["updated"])}


async def run_undo(ctx: Ctx) -> dict[str, Any]:
    result = await undo.run(ctx.text("token", 40), ctx.uid)
    if not result["ok"]:
        raise ctx.fail(
            "Bekor qilish vaqti tugagan." if result["reason"] == "expired"
            else "Bu ma’lumot keyin o‘zgargan, shuning uchun bekor qilinmadi.", 409,
        )
    if result["kind"] == "payment" and result["info"].get("notice"):
        # The family already got "to'lov tasdiqlandi": the usual question whether
        # to tell them comes to the Admin's chat.
        from app.handlers.payments import send_revert_notify_prompt

        await send_revert_notify_prompt(ctx.bot, ctx.uid, result["info"]["notice"])
    return {"message": ctx.say("Bekor qilindi.")}
