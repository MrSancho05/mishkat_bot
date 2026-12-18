"""
FIFO month-by-month debt settlement.

Queue order (oldest first):
  1. unpaid legacy months (``legacy_debts``, chronological by creation),
  2. unpaid cycle months of the group, chronological (year, cycle number).
The newest cycle is the "current month"; every other unpaid item is an old
month labelled "1-eski oy", "2-eski oy" ...

Every payment (button or AI, full or partial) is applied to the head of the
queue first. While old debt > 0 the current month cannot be confirmed
directly: payment is routed to "1-eski oy" (``fifo_lock_notice``).
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any, Optional

from app import database
from app.services.fin_texts import ft, money
from app.services.period_span import period_phrase, span_from_row, spanned_months_label
from app.utils import now_tashkent

logger = logging.getLogger(__name__)


def _cycle_key(cycle: dict[str, Any], position: int) -> tuple[int, int, int]:
    try:
        year = int(cycle.get("cycle_year") or 0)
    except (TypeError, ValueError):
        year = 0
    try:
        num = int(cycle.get("cycle_number") or 0)
    except (TypeError, ValueError):
        num = 0
    return (year, num, position)


def cycle_due(cycle: dict[str, Any], monthly_fee: Optional[int], default_fee: int) -> int:
    """Remaining amount of one unpaid cycle (prorated / fee minus partial)."""
    if cycle.get("prorated_amount"):
        full = int(cycle["prorated_amount"])
    elif monthly_fee:
        full = int(monthly_fee)
    else:
        full = int(default_fee)
    paid = int(cycle.get("partial_paid") or 0)
    return max(0, full - paid)


def _cycle_source(cycle: dict[str, Any]) -> str:
    try:
        from app.handlers.payments import _format_cycle_display_title

        return _format_cycle_display_title(cycle, "latn")
    except Exception:
        return str(cycle.get("cycle_title") or "")


def build_queue(
    cycles: list[dict[str, Any]],
    legacy_rows: list[dict[str, Any]],
    monthly_fee: Optional[int] = None,
    default_fee: int = 0,
    lang: str = "latn",
) -> dict[str, Any]:
    """
    Pure queue builder -> {"items", "old", "current", "old_count", "old_sum",
    "head"}. Item: kind ("legacy" | "cycle"), key, debt_id, cycle_title,
    source, due, is_old, old_index, label.
    """
    items: list[dict[str, Any]] = []
    legacy_sorted = sorted(
        (r for r in legacy_rows if not int(r.get("is_paid") or 0)),
        key=lambda r: (str(r.get("created_at") or ""), int(r.get("id") or 0)),
    )
    for row in legacy_sorted:
        due = max(0, int(row.get("amount") or 0))
        if due <= 0:
            continue
        items.append({
            "kind": "legacy",
            "key": f"L:{row.get('id')}",
            "debt_id": int(row.get("id") or 0),
            "cycle_title": "",
            "source": str(row.get("cycle_label") or "").strip() or f"#{row.get('id')}",
            "due": due,
            "original": int(row.get("original_amount") or 0) or due,
            "row": row,
        })

    indexed = list(enumerate(cycles or []))
    current_title = ""
    if indexed:
        latest = max(indexed, key=lambda pc: _cycle_key(pc[1], pc[0]))[1]
        current_title = str(latest.get("cycle_title") or "").strip()
    unpaid_cycles = sorted(
        (pc for pc in indexed if not pc[1].get("is_paid")),
        key=lambda pc: _cycle_key(pc[1], pc[0]),
    )
    current_item: Optional[dict[str, Any]] = None
    for _pos, cyc in unpaid_cycles:
        title = str(cyc.get("cycle_title") or "").strip()
        due = cycle_due(cyc, monthly_fee, default_fee)
        if due <= 0:
            continue
        item = {
            "kind": "cycle",
            "key": f"C:{title}",
            "debt_id": None,
            "cycle_title": title,
            "source": _cycle_source(cyc),
            "due": due,
            "original": due + int(cyc.get("partial_paid") or 0),
            "cycle": cyc,
        }
        if title == current_title:
            current_item = item
        else:
            items.append(item)

    old = list(items)
    for idx, item in enumerate(old, start=1):
        item["is_old"] = True
        item["old_index"] = idx
        item["label"] = ft("fifo_old_label", lang, n=idx)
    if current_item is not None:
        current_item["is_old"] = False
        current_item["old_index"] = None
        current_item["label"] = current_item["source"]
        items.append(current_item)
    return {
        "items": items,
        "old": old,
        "current": current_item,
        "old_count": len(old),
        "old_sum": sum(i["due"] for i in old),
        "head": items[0] if items else None,
    }


def lock_notice(queue: dict[str, Any], lang: str = "latn") -> str:
    """'⚠️ Talabada N oylik eski qarz mavjud. Avval 1-eski oy qarzi (...) yopiladi.'"""
    head = queue["old"][0] if queue.get("old") else None
    return ft(
        "fifo_lock_notice",
        lang,
        n=queue.get("old_count", 0),
        summa=money(head["due"] if head else 0, lang),
    )


def blocks(queue: dict[str, Any], cycle_title: str) -> bool:
    """True when paying ``cycle_title`` directly would skip an older debt."""
    head = queue.get("head")
    if head is None or not queue.get("old_count"):
        return False
    return not (head["kind"] == "cycle" and head["cycle_title"] == str(cycle_title or "").strip())


def period_label_for(queue: dict[str, Any], item: dict[str, Any], lang: str = "latn") -> str:
    """History label: '1-eski oy qarzi — Sentyabr 2026' or the cycle title."""
    if item.get("is_old"):
        return f"{item['label']} — {item['source']}"
    return str(item.get("source") or item.get("cycle_title") or "")


def label_for_cycle(queue: dict[str, Any], cycle_title: str, fallback: str = "") -> str:
    title = str(cycle_title or "").strip()
    for item in queue.get("items", []):
        if item["kind"] == "cycle" and item["cycle_title"] == title:
            return period_label_for(queue, item)
    return fallback or title


def queue_lines(queue: dict[str, Any], lang: str = "latn", limit: int = 8) -> str:
    rows = [
        ft(
            "fifo_queue_line",
            lang,
            n=i["old_index"],
            label=i["label"],
            source=html.escape(i["source"]),
            due=money(i["due"], lang),
        )
        for i in queue.get("old", [])[:limit]
    ]
    return "\n".join(rows) or "—"


# ----------------------------------------------------------------------
# Loading
# ----------------------------------------------------------------------


async def load_queue(
    group_name: str,
    student_id: str,
    cycles: Optional[list[dict[str, Any]]] = None,
    monthly_fee: Optional[int] = None,
    lang: str = "latn",
) -> dict[str, Any]:
    """Queue of one student in one group (cycles fetched when not given)."""
    from app.handlers import payments as P

    if cycles is None:
        cycles = await asyncio.to_thread(P._fetch_full_cycle_history_sync, group_name, student_id)
    try:
        legacy = await database.get_legacy_debts(student_id)
    except Exception:
        logger.exception("Legacy debts lookup failed for %s", student_id)
        legacy = []
    if monthly_fee is None:
        try:
            group = await P.get_sheets_manager().a_get_group(group_name) or {}
            monthly_fee = P._parse_group_fee(group) or None
        except Exception:
            monthly_fee = None
    return build_queue(cycles or [], legacy, monthly_fee, P._get_default_monthly_fee(), lang)


async def sync_legacy_sheet(student_id: str, student_name: str = "", group_name: str = "") -> None:
    """Best-effort mirror of the unpaid legacy queue to the Eski_Qarzlar sheet."""
    try:
        from app.handlers import payments as P

        rows = await database.get_legacy_debts(student_id)
        if rows:
            student_name = student_name or str(rows[0].get("student_name") or "")
            group_name = group_name or str(rows[0].get("group_name") or "")
        sheets = P.get_sheets_manager()
        syncer = getattr(sheets, "sync_legacy_debt_queue", None)
        if callable(syncer):
            await asyncio.to_thread(syncer, student_id, student_name, group_name, rows)
    except Exception:
        logger.warning("Eski_Qarzlar sync failed for %s", student_id, exc_info=True)


# ----------------------------------------------------------------------
# Receipts
# ----------------------------------------------------------------------


def _chat_id(val: Any) -> Optional[int]:
    try:
        cid = int(str(val or "").strip())
    except (TypeError, ValueError):
        return None
    return cid if cid > 0 else None


async def send_old_debt_receipt(
    bot: Any,
    student: dict[str, Any],
    group_name: str,
    settlement: dict[str, Any],
    remaining_count: int,
    remaining_sum: int,
    actor_id: Optional[int] = None,
) -> int:
    """
    🧾 Receipt of one old-month settlement -> student + parents + linked
    family bot users (DMs only; observers get the mirrored copy).
    """
    if bot is None:
        return 0
    from app.database import get_user_lang
    from app.services import family_links

    name = str(student.get("F.I.O.") or student.get("Talaba_ID") or "").strip()
    sid = str(student.get("Talaba_ID") or "").strip()
    when = now_tashkent().strftime("%d.%m.%Y %H:%M")
    recipients: list[int] = []
    for col in ("Talaba_Chat_ID", "Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
        cid = _chat_id(student.get(col))
        if cid is not None and cid not in recipients:
            recipients.append(cid)
    span = settlement.get("span") or {}
    closed = bool(settlement.get("closed"))
    if closed and int(remaining_count or 0) <= 0 and int(remaining_sum or 0) <= 0:
        return await _send_clean_closure(bot, student, group_name, settlement, recipients, actor_id)
    sent = 0
    for cid in recipients:
        try:
            lang = await get_user_lang(cid)
            state = (
                ft("fifo_state_closed", lang)
                if closed
                else ft("fifo_state_partial", lang, remaining=money(settlement.get("remaining"), lang))
            )
            await bot.send_message(
                chat_id=cid,
                text=ft(
                    "fifo_receipt",
                    lang,
                    student_name=html.escape(name),
                    group=html.escape(group_name),
                    label=settlement.get("label_" + lang) or settlement.get("label", ""),
                    source=html.escape(str(settlement.get("source") or "")),
                    applied=money(settlement.get("applied"), lang),
                    state=state,
                    when=when,
                    count=remaining_count,
                    summa=money(remaining_sum, lang),
                    closed_line=ft("fifo_closed_line", lang) if closed else "",
                    period_lines=old_debt_period_lines(span, lang),
                ),
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            logger.exception("Old-debt receipt failed for chat_id=%s", cid)
    rest = {
        lg: ft("fifo_done_rest", lg, count=remaining_count, summa=money(remaining_sum, lg))
        for lg in ("latn", "cyrl")
    }
    sent += await family_links.notify_family_links(
        bot,
        sid,
        "old_closed" if closed else "payment",
        student_name=name,
        group=group_name,
        period=f"{settlement.get('label', '')} — {settlement.get('source', '')}",
        amount=int(settlement.get("applied") or 0),
        exclude=recipients + ([actor_id] if actor_id else []),
        span=span or None,
        details_by_lang=rest if closed else None,
        details=rest["latn"] if closed else "",
    )
    return sent


async def _send_clean_closure(
    bot: Any,
    student: dict[str, Any],
    group_name: str,
    settlement: dict[str, Any],
    recipients: list[int],
    actor_id: Optional[int] = None,
) -> int:
    """
    The last old month is paid (0 old months left): ONE clean
    "✅ To'lovingiz tasdiqlandi!" per chat (+ "⚠️ Qolgan to'lovlar" when the
    current months still owe), never "Qolgan eski qarz: 0 oy, 0 so'm".
    """
    from app.database import get_user_lang
    from app.services import family_links, payment_notice, remaining_payments

    name = str(student.get("F.I.O.") or student.get("Talaba_ID") or "").strip()
    sid = str(student.get("Talaba_ID") or "").strip()
    span = settlement.get("span") or {}
    cycle_label = str(settlement.get("source") or "").strip()
    if cycle_label.startswith("#"):
        cycle_label = ""
    blocks: dict[str, str] = {}
    sent = 0
    for cid in recipients:
        try:
            lang = "cyrl" if await get_user_lang(cid) == "cyrl" else "latn"
            if lang not in blocks:
                blocks[lang] = await remaining_payments.block_for_student(student, lang, group_name=group_name)
            await bot.send_message(
                chat_id=cid,
                text=payment_notice.confirmation_text(
                    lang, name, group_name, cycle_label, span=span or None, remaining_block=blocks[lang]
                ),
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            logger.exception("Old-debt closure confirmation failed for chat_id=%s", cid)
    sent += await family_links.notify_family_links(
        bot,
        sid,
        "payment",
        student_name=name,
        group=group_name,
        period=cycle_label or str(settlement.get("label") or ""),
        amount=int(settlement.get("applied") or 0),
        exclude=recipients + ([actor_id] if actor_id else []),
        span=span or None,
    )
    return sent


async def send_old_debt_revert_notice(
    bot: Any,
    student: dict[str, Any],
    group_name: str,
    payload: dict[str, Any],
    actor_id: Optional[int] = None,
) -> int:
    """'✅ Ha, xabar yuborilsin' after an old-debt payment was reverted:
    student + parents + linked family bot users (DMs only)."""
    if bot is None:
        return 0
    from app.database import get_user_lang
    from app.services import family_links

    name = str(student.get("F.I.O.") or student.get("Talaba_ID") or "").strip()
    sid = str(student.get("Talaba_ID") or "").strip()
    when = now_tashkent().strftime("%d.%m.%Y %H:%M")
    span = payload.get("span") or {}
    amount = int(payload.get("amount") or 0)
    label = str(payload.get("label") or "—")
    recipients: list[int] = []
    for col in ("Talaba_Chat_ID", "Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
        cid = _chat_id(student.get(col))
        if cid is not None and cid not in recipients and cid != actor_id:
            recipients.append(cid)
    sent = 0
    for cid in recipients:
        try:
            lang = await get_user_lang(cid)
            await bot.send_message(
                chat_id=cid,
                text=ft(
                    "fifo_revert_notice",
                    lang,
                    student_name=html.escape(name),
                    group=html.escape(group_name or "—"),
                    label=html.escape(label),
                    period_lines=old_debt_period_lines(span, lang),
                    applied=money(amount, lang),
                    when=when,
                ),
                parse_mode="HTML",
            )
            sent += 1
        except Exception:
            logger.exception("Old-debt revert notice failed for chat_id=%s", cid)
    sent += await family_links.notify_family_links(
        bot,
        sid,
        "revert",
        student_name=name,
        group=group_name,
        period=label,
        amount=amount,
        exclude=recipients + ([actor_id] if actor_id else []),
        span=span or None,
    )
    return sent


def old_debt_period_lines(span: Optional[dict[str, Any]], lang: str) -> str:
    """'🗓 Oy(lar): <b>Oktabr – Noyabr 2026</b>\n📅 <b>15.10.2026 sanadan
    12.11.2026 sanagacha bo'lib o'tgan/o'tadigan darslar uchun</b>\n' (or 'Sana
    kiritilmagan')."""
    if not span or not span.get("start"):
        return ""  # unknown dates: the line is omitted (no "Sana kiritilmagan")
    return ft(
        "fifo_period_lines",
        lang,
        months=html.escape(spanned_months_label(span["start"], span.get("end"), lang)),
        phrase=html.escape(period_phrase(span["start"], span.get("end"), lang), quote=False),
    ) + "\n"


# ----------------------------------------------------------------------
# Settlement
# ----------------------------------------------------------------------


async def settle_fifo(
    bot: Any,
    actor_id: int,
    actor_name: str,
    group_name: str,
    student_id: str,
    amount: Optional[int] = None,
) -> dict[str, Any]:
    """
    Applies ``amount`` (default: the head item's full remaining) to the queue,
    oldest first: legacy rows are reduced / closed, cycle months go through the
    normal partial / full confirmation flow. Every settlement is written to the
    payment history; every old-month settlement sends a receipt.
    Returns {"ok", "reason", "settlements", "leftover", "applied",
    "old_before", "old_after_count", "old_after_sum"}.
    """
    from app.handlers import payments as P
    from app.services import payment_history

    result: dict[str, Any] = {
        "ok": False, "reason": "", "settlements": [], "leftover": 0, "applied": 0,
        "old_before": 0, "old_after_count": 0, "old_after_sum": 0,
    }
    if not await P._can_manage_group(actor_id, group_name):
        result["reason"] = "no_permission"
        return result
    sheets = P.get_sheets_manager()
    student = await sheets.a_get_student_by_id(student_id)
    if not student:
        result["reason"] = "student_not_found"
        return result
    queue = await load_queue(group_name, student_id)
    result["old_before"] = queue["old_count"]
    if not queue["items"]:
        result["reason"] = "no_debt"
        return result
    left = int(amount) if amount is not None else int(queue["items"][0]["due"])
    if left <= 0:
        result["reason"] = "invalid_amount"
        return result
    student_name = str(student.get("F.I.O.") or student_id).strip()
    role = "Admin" if await P._is_admin(actor_id) else "Ustoz"
    remaining_old = {i["key"]: i["due"] for i in queue["old"]}

    for item in queue["items"]:
        if left <= 0:
            break
        pay = min(left, int(item["due"]))
        if pay <= 0:
            continue
        label = period_label_for(queue, item)
        if item["kind"] == "legacy":
            res = await database.apply_legacy_debt_payment(item["debt_id"], pay)
            if not res:
                continue
            applied, remaining, closed = int(res["applied"]), int(res["remaining"]), bool(res["closed"])
            await P.log_audit_event(
                actor_id=actor_id,
                action=P.AUDIT_PAYMENT_CONFIRMED if closed else P.AUDIT_PAYMENT_PARTIAL,
                target=f"{student_name} ({student_id}) | {group_name} | {item['source']}",
                amount=applied,
                details=(
                    f"Eski qarz (FIFO): {label}; Talaba: {student_name}; "
                    f"Qolgan: {remaining}"
                ),
                actor_name=actor_name,
            )
            item_span = span_from_row(item.get("row") or {})
            await payment_history.record_payment(
                student_id, applied, label,
                actor_id=actor_id, actor_name=actor_name, actor_role=role,
                student_name=student_name, group_name=group_name, sheets=sheets,
                period_start=item_span.get("start"), period_end=item_span.get("end"),
            )
        else:
            res = await P.execute_partial_payment(
                bot, actor_id, actor_name, group_name, student_id,
                item["cycle_title"], pay, enforce_fifo=False, period_label=label,
            )
            if not res.get("ok"):
                if not result["settlements"]:
                    result["reason"] = str(res.get("reason") or "failed")
                    return result
                break
            applied = pay
            closed = bool(res.get("full"))
            remaining = 0 if closed else int(res.get("remaining_debt") or 0)
        left -= applied
        result["applied"] += applied
        settlement = {
            "kind": item["kind"],
            "key": item["key"],
            "label": item["label"],
            "label_cyrl": ft("fifo_old_label", "cyrl", n=item["old_index"]) if item.get("is_old") else item["label"],
            "label_latn": item["label"],
            "source": item["source"],
            "applied": applied,
            "remaining": remaining,
            "closed": closed,
            "is_old": bool(item.get("is_old")),
            "period_label": label,
            "span": span_from_row(item.get("row") or {}) if item["kind"] == "legacy" else {},
        }
        result["settlements"].append(settlement)
        if item.get("is_old"):
            remaining_old[item["key"]] = remaining
            after_count = sum(1 for v in remaining_old.values() if v > 0)
            after_sum = sum(remaining_old.values())
            # Old cycle months are confirmed by the normal payment flow above
            # (one clean "✅ To'lovingiz tasdiqlandi!"): no second receipt.
            if item["kind"] == "legacy":
                await send_old_debt_receipt(
                    bot, student, group_name, settlement, after_count, after_sum, actor_id
                )
        if not closed:
            break

    result["leftover"] = max(0, left)
    result["old_after_count"] = sum(1 for v in remaining_old.values() if v > 0)
    result["old_after_sum"] = sum(remaining_old.values())
    result["ok"] = bool(result["settlements"])
    if not result["ok"] and not result["reason"]:
        result["reason"] = "failed"
    if any(s["kind"] == "legacy" for s in result["settlements"]):
        await sync_legacy_sheet(student_id, student_name, group_name)
        # Cycle months sync themselves in the payment code; old months here.
        await database.sync_student_debt_everywhere(
            student_id, sheets=sheets, reason="fifo old-debt payment"
        )
    return result


def render_settlement(result: dict[str, Any], lang: str = "latn") -> str:
    """Admin / Ustoz summary of a FIFO settlement."""
    if not result.get("ok"):
        if result.get("reason") == "no_debt":
            return ft("fifo_no_debt", lang)
        return ft("fifo_failed", lang)
    lines = [ft("fifo_done_title", lang), ""]
    for s in result["settlements"]:
        state = (
            ft("fifo_state_closed", lang)
            if s["closed"]
            else ft("fifo_state_partial", lang, remaining=money(s["remaining"], lang))
        )
        lines.append(
            ft(
                "fifo_done_line",
                lang,
                label=s.get("label_" + lang) or s["label"],
                source=html.escape(s["source"]),
                applied=money(s["applied"], lang),
                state=state,
            )
        )
    lines.append("")
    if result.get("old_before") and result.get("old_after_count", 0) == 0:
        lines.append(ft("fifo_done_rest_zero", lang))
    elif result.get("old_before"):
        lines.append(
            ft(
                "fifo_done_rest",
                lang,
                count=result["old_after_count"],
                summa=money(result["old_after_sum"], lang),
            )
        )
    if result.get("leftover"):
        lines.append(ft("fifo_done_leftover", lang, summa=money(result["leftover"], lang)))
    return "\n".join(lines).rstrip()



def legacy_fifo_head(rows: list[dict[str, Any]]) -> tuple[Optional[dict[str, Any]], int]:
    """
    (oldest unpaid legacy row, its #number in the chronological list) or
    (None, 0). Rows come from get_legacy_debts(..., include_paid=True), which
    is ordered by (created_at, id) — the same order FIFO settles in.
    """
    for idx, row in enumerate(rows, start=1):
        if not int(row.get("is_paid") or 0):
            return row, idx
    return None, 0


async def legacy_fifo_lock(debt: dict[str, Any]) -> Optional[dict[str, Any]]:
    """
    None when ``debt`` is the oldest unpaid old month (may be paid now), else
    {"head", "head_idx", "idx"}: "🔒 Avval #head_idx to‘lansin".
    """
    rows = await database.get_legacy_debts(str(debt.get("student_id") or ""), include_paid=True)
    head, head_idx = legacy_fifo_head(rows)
    if head is None or int(head["id"]) == int(debt.get("id") or 0):
        return None
    idx = next((i for i, r in enumerate(rows, start=1) if int(r["id"]) == int(debt.get("id") or 0)), 0)
    return {"head": head, "head_idx": head_idx, "idx": idx}



async def close_legacy_head(
    actor_id: int,
    actor_name: str,
    student_id: str,
    requested_debt_id: Optional[int] = None,
) -> dict[str, Any]:
    """
    "✅ To‘landi" on a legacy debt (button or AI) under FIFO: the OLDEST unpaid
    legacy month is closed in full, even when a newer one was tapped
    (``rerouted`` = True then). Writes the payment history row.
    Returns {"ok", "reason", "rerouted", "row", "applied", "label", "source"}.
    """
    from app.handlers import payments as P
    from app.services import payment_history

    out: dict[str, Any] = {
        "ok": False, "reason": "", "rerouted": False, "row": None,
        "applied": 0, "label": "", "source": "",
    }
    rows = await database.get_legacy_debts(student_id)
    queue = build_queue([], rows)
    head = queue["head"]
    if head is None:
        out["reason"] = "no_debt"
        return out
    out["rerouted"] = bool(requested_debt_id) and int(requested_debt_id) != head["debt_id"]
    res = await database.apply_legacy_debt_payment(head["debt_id"], head["due"])
    if not res:
        out["reason"] = "failed"
        return out
    row = res["row"]
    student_name = str(row.get("student_name") or student_id)
    group_name = str(row.get("group_name") or "")
    label = period_label_for(queue, head)
    try:
        role = "Admin" if await P._is_admin(actor_id) else "Ustoz"
    except Exception:
        role = "Admin"
    sheets = None
    try:
        sheets = P.get_sheets_manager()
    except Exception:
        sheets = None
    head_span = span_from_row(row) or span_from_row(head.get("row") or {})
    await payment_history.record_payment(
        student_id, int(res["applied"]), label,
        actor_id=actor_id, actor_name=actor_name, actor_role=role,
        student_name=student_name, group_name=group_name, sheets=sheets,
        period_start=head_span.get("start"), period_end=head_span.get("end"),
    )
    await sync_legacy_sheet(student_id, student_name, group_name)
    await database.sync_student_debt_everywhere(
        student_id, sheets=sheets, reason="old month paid"
    )
    out.update(
        ok=True, row=row, applied=int(res["applied"]),
        label=head["label"], source=head["source"], span=head_span,
    )
    return out


async def remaining_old_after(student: dict[str, Any]) -> tuple[int, int]:
    """(count, sum) of the student's still unpaid old months (best effort)."""
    sid = str(student.get("Talaba_ID") or "").strip()
    group_name = str(student.get("Guruh") or "").strip()
    try:
        if group_name:
            queue = await load_queue(group_name, sid)
        else:
            queue = build_queue([], await database.get_legacy_debts(sid))
    except Exception:
        logger.warning("Old debt queue load failed for %s", sid, exc_info=True)
        try:
            queue = build_queue([], await database.get_legacy_debts(sid))
        except Exception:
            return 0, 0
    return int(queue["old_count"]), int(queue["old_sum"])
