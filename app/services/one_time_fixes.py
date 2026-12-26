"""
🛠 One-time corrections of live data, run once at startup after a deploy.

Each fix checks that the record is exactly the one it was written for, runs
through the same code as the Admin's own buttons, logs a before / after
summary and sends it to the Admins. ``bot_state`` remembers it, so a restart
never repeats it; a Google outage leaves it for the next start.
"""

from __future__ import annotations

import html
import logging
from datetime import date
from difflib import SequenceMatcher
from typing import Any

from app import database
from app.services import delivery, start_date
from app.services.money_input import format_uzs
from app.services.uz_script import cyrillic_to_latin

logger = logging.getLogger(__name__)

# Added as "mid-cycle" by mistake: 20.12 left empty, 371,900 instead of 425,000.
START_FIXES: tuple[dict[str, Any], ...] = (
    {
        "key": "fix_start_ST026_2026_12_20",
        "student_id": "ST026",
        "name": "Мухаммад Зохид",
        "group": "Kids mishkat",
        "start": date(2026, 12, 20),
        "fee": 425_000,
    },
)


def _norm(text: Any) -> str:
    return cyrillic_to_latin(" ".join(str(text or "").split())).casefold()


def _same_name(a: Any, b: Any) -> bool:
    """Tolerates a spelling variant (Зохид / Зоҳид); the ID is the real key."""
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio() >= 0.8


def _describe(view: dict[str, Any], day: date) -> str:
    record = view.get("record") or {}
    return (
        f"joined_from={record.get('joined_from')} from_cycle_start={record.get('from_cycle_start')} "
        f"override={view.get('override')} fee={view.get('amount')} "
        f"{view['sheet']}!{view['cells'].get(day)}={view['marks'].get(day)!r}"
    )


def _report(fix: dict[str, Any], result: dict[str, Any]) -> str:
    before, after, day = result["before"], result["after"], fix["start"]
    cell = f"{before['sheet']}!{before['cells'].get(day)}"

    def mark(view: dict[str, Any]) -> str:
        return view["marks"].get(day) or "bo‘sh"

    return "\n".join(
        [
            "🛠 <b>Ma’lumot tuzatildi</b>",
            f"👤 {html.escape(fix['name'])} (<code>{fix['student_id']}</code>) · {html.escape(before['group'])}",
            f"📅 Boshlanish: {before['start']:%d.%m.%Y} → <b>{after['start']:%d.%m.%Y}</b>",
            f"✅ Davomat {day:%d.%m} (<code>{html.escape(cell)}</code>): {mark(before)} → <b>{mark(after)}</b>",
            f"💰 Oylik: {format_uzs(before['amount'])} → <b>{format_uzs(after['amount'])}</b>",
            f"💳 Jami qarzi: {format_uzs(result['debt_before'])} → <b>{format_uzs(result['debt_after'])}</b>",
        ]
    )


async def _run_start_fix(sheets: Any, fix: dict[str, Any]) -> str:
    """The Admin's summary (or why the fix was not applied)."""
    label = f"🛠 {html.escape(fix['name'])} ({fix['student_id']}): tuzatish bajarilmadi — "
    student = await sheets.a_get_student_by_id(fix["student_id"])
    if not student:
        return label + "talaba topilmadi."
    if not _same_name(student.get("F.I.O."), fix["name"]) or _norm(student.get("Guruh")) != _norm(fix["group"]):
        return label + "bazadagi ism yoki guruh boshqacha."
    view = await start_date.load(sheets, student)
    if not view["found"] or view["dates"][0] != fix["start"]:
        return label + f"joriy sikl {fix['start']:%d.%m.%Y} dan boshlanmagan."
    if view["fee"] != fix["fee"]:
        return label + f"guruh narxi {format_uzs(view['fee'])}."
    logger.info("[FIX] %s before: %s", fix["key"], _describe(view, fix["start"]))
    result = await start_date.change(sheets, student, only_mark={fix["start"]})
    if not result["ok"]:
        reasons = {"paid": "bu sikl uchun to‘lov allaqachon tasdiqlangan."}
        return label + reasons.get(result["error"], "sikl ma’lumoti mos kelmadi.")
    logger.info("[FIX] %s after: %s", fix["key"], _describe(result["after"], fix["start"]))
    return _report(fix, result)


async def run(bot: Any, sheets: Any) -> None:
    for fix in START_FIXES:
        if await database.get_bot_state(fix["key"]):
            continue
        try:
            text = await _run_start_fix(sheets, fix)
        except Exception:
            logger.exception("[FIX] %s failed; it runs again on the next start", fix["key"])
            continue
        await database.set_bot_state(fix["key"], text)
        logger.info("[FIX] %s: %s", fix["key"], text)
        for admin_id in await delivery.admin_ids():
            try:
                await bot.send_message(admin_id, text, parse_mode="HTML")
            except Exception:
                logger.warning("[FIX] summary to %s failed", admin_id, exc_info=True)
