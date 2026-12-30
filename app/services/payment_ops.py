"""
↩️ Cancelling one payment and ✅ closing a remaining debt.

A *payment* is what was paid in one go: one button press, one spoken command or
one confirmed receipt (possibly several months, plus advance). It is built from
the To'lov tarixi rows and checked against what is paid *now* (cycle sheets,
partial_payments, legacy_debts): nothing more than that is ever given back, and
money recorded before the ledger knew its month still shows up.

Closing a debt is a ledger entry of kind "waive": the month reads as fully paid,
no money is counted, and it is cancelled like any payment.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from app import database
from app.services import debt_queue, payment_history
from app.services.fin_texts import ft, money
from app.services.learner_text import clean_cycle_labels
from app.services.period_span import spanned_months_label, to_date
from app.sheets import RESERVE_GROUP_NAME
from app.utils import now_tashkent

logger = logging.getLogger(__name__)

LANGS = ("latn", "cyrl")
_LOCKS: dict[str, asyncio.Lock] = {}

TEXTS = {
    "latn": {
        "closed_label": "✅ Qarz yopildi (to‘lovsiz): {period}",
        "advance": "avans",
        "ask": "↩️ <b>Shu to‘lov bekor qilinsinmi?</b>\n\n👤 {name}\n{lines}",
        "line_period": "🗓 {period}",
        "line_amount": "💰 Summa: <b>{amount}</b>",
        "line_date": "🕒 Sana: {when}",
        "line_waive": "ℹ️ Bu to‘lov emas, yopilgan qarz.",
        "done": "↩️ <b>To‘lov bekor qilindi</b>",
        "done_waive": "↩️ <b>Qarz yopilishi bekor qilindi</b>",
        "who": "👤 {name}",
        "remaining": "💼 Hozirgi qolgan qarz: <b>{amount}</b>",
        "advance_missing": "⚠️ Avansning {amount} qismi allaqachon ishlatilgan: o‘sha to‘lovni ham bekor qiling.",
        "closed": "✅ <b>To‘liq to‘langan</b>",
        "closed_amount": "💰 Yopilgan summa: <b>{amount}</b> (to‘lov sifatida hisoblanmaydi)",
        "undo_hint": "Bekor qilish: «{name} to‘lovini bekor qil».",
        "linked_ask": "👨‍👩‍👧‍👦 Bu bitta oilaviy chek, shuning uchun quyidagilar ham birga bekor qilinadi:",
        "linked_done": "👨‍👩‍👧‍👦 Shu chek bo‘yicha yana bekor qilindi:",
        "linked_line": "• {name} — {period}: <b>{amount}</b>",
        "linked_left": " · qolgan qarz: <b>{remaining}</b>",
        "gone": "⚠️ Bu to‘lov allaqachon bekor qilingan yoki o‘zgargan. Qaytadan so‘rang.",
        "changed": "⚠️ Qarz yoki to‘lov summasi o‘zgarib qoldi. Qaytadan so‘rang.",
        "no_permission": "⛔️ Ruxsat yo‘q.",
        "no_debt": "✅ {name}: qarz yo‘q.",
        "no_payment": "ℹ️ {name}: bekor qilinadigan to‘lov yo‘q.",
        "failed": "⚠️ Amalni bajarib bo‘lmadi.",
        "family": "↩️ <b>To‘lov bekor qilindi</b>\n\n👤 Talaba: <b>{name}</b>\n📚 Guruh: <b>{group}</b>\n"
                  "🗓 {period}\n💰 Bekor qilingan summa: <b>{amount}</b>\n💼 Hozirgi qolgan qarz: <b>{remaining}</b>\n\n"
                  "Savolingiz bo‘lsa, admin bilan bog‘laning.\n\nMishkat NTM Ma'muriyati",
    },
    "cyrl": {
        "closed_label": "✅ Қарз ёпилди (тўловсиз): {period}",
        "advance": "аванс",
        "ask": "↩️ <b>Шу тўлов бекор қилинсинми?</b>\n\n👤 {name}\n{lines}",
        "line_period": "🗓 {period}",
        "line_amount": "💰 Сумма: <b>{amount}</b>",
        "line_date": "🕒 Сана: {when}",
        "line_waive": "ℹ️ Бу тўлов эмас, ёпилган қарз.",
        "done": "↩️ <b>Тўлов бекор қилинди</b>",
        "done_waive": "↩️ <b>Қарз ёпилиши бекор қилинди</b>",
        "who": "👤 {name}",
        "remaining": "💼 Ҳозирги қолган қарз: <b>{amount}</b>",
        "advance_missing": "⚠️ Аванснинг {amount} қисми аллақачон ишлатилган: ўша тўловни ҳам бекор қилинг.",
        "closed": "✅ <b>Тўлиқ тўланган</b>",
        "closed_amount": "💰 Ёпилган сумма: <b>{amount}</b> (тўлов сифатида ҳисобланмайди)",
        "undo_hint": "Бекор қилиш: «{name} тўловини бекор қил».",
        "linked_ask": "👨‍👩‍👧‍👦 Бу битта оилавий чек, шунинг учун қуйидагилар ҳам бирга бекор қилинади:",
        "linked_done": "👨‍👩‍👧‍👦 Шу чек бўйича яна бекор қилинди:",
        "linked_line": "• {name} — {period}: <b>{amount}</b>",
        "linked_left": " · қолган қарз: <b>{remaining}</b>",
        "gone": "⚠️ Бу тўлов аллақачон бекор қилинган ёки ўзгарган. Қайтадан сўранг.",
        "changed": "⚠️ Қарз ёки тўлов суммаси ўзгариб қолди. Қайтадан сўранг.",
        "no_permission": "⛔️ Рухсат йўқ.",
        "no_debt": "✅ {name}: қарз йўқ.",
        "no_payment": "ℹ️ {name}: бекор қилинадиган тўлов йўқ.",
        "failed": "⚠️ Амални бажариб бўлмади.",
        "family": "↩️ <b>Тўлов бекор қилинди</b>\n\n👤 Талаба: <b>{name}</b>\n📚 Гуруҳ: <b>{group}</b>\n"
                  "🗓 {period}\n💰 Бекор қилинган сумма: <b>{amount}</b>\n💼 Ҳозирги қолган қарз: <b>{remaining}</b>\n\n"
                  "Саволингиз бўлса, админ билан боғланинг.\n\nМишкат НТМ Маъмурияти",
    },
}


def tx(key: str, lang: str = "latn", **kw: Any) -> str:
    template = TEXTS["cyrl" if lang == "cyrl" else "latn"][key]
    return template.format(**kw) if kw else template


@dataclass
class Month:
    """One cycle month of the student as it stands now."""

    group: str
    title: str
    cycle: dict[str, Any]
    due: int
    paid: int
    is_paid: bool
    partial_at: str = ""


@dataclass
class Part:
    kind: str  # "cycle" | "legacy"
    group: str
    amount: int
    row_id: int = 0
    title: str = ""
    debt_id: int = 0
    labels: dict[str, str] = field(default_factory=dict)


@dataclass
class Payment:
    key: str
    parts: list[Part] = field(default_factory=list)
    advance: int = 0  # surplus this receipt added to the advance balance
    receipt_id: int = 0
    waive: bool = False
    from_advance: int = 0  # paid out of the advance: cancelling gives it back
    when: str = ""
    sort: tuple[str, tuple[int, int], int] = ("", (0, 0), 0)

    @property
    def amount(self) -> int:
        return sum(p.amount for p in self.parts) + self.advance

    def period(self, lang: str = "latn") -> str:
        lang = "cyrl" if lang == "cyrl" else "latn"
        labels = [p.labels.get(lang, "") for p in self.parts]
        if self.advance:
            labels.append(tx("advance", lang))
        return ", ".join(dict.fromkeys(x for x in labels if x)) or "—"

    @property
    def admin_only(self) -> bool:
        """Old debts, advances and closed debts are the Admin's business."""
        return bool(self.waive or self.advance or self.from_advance or any(p.kind == "legacy" for p in self.parts))


@dataclass
class Account:
    """A student's money as it stands now."""

    student: dict[str, Any]
    groups: list[str]
    months: dict[tuple[str, str], Month]
    rows: list[dict[str, Any]]
    legacy: list[dict[str, Any]]

    @property
    def name(self) -> str:
        fallback = next((str(r.get("student_name") or "") for r in [*self.rows, *self.legacy]), "")
        return str(self.student.get("F.I.O.") or "").strip() or fallback or str(self.student.get("Talaba_ID") or "")


def _lower(value: Any) -> str:
    return str(value or "").strip().lower()


def _stamp(value: str) -> tuple[str, str]:
    """(sortable ISO text, "DD.MM.YYYY HH:MM") of any stored timestamp."""
    text = str(value or "").strip()
    for fmt in (None, "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
        try:
            when = datetime.fromisoformat(text) if fmt is None else datetime.strptime(text, fmt)
        except ValueError:
            continue
        return when.strftime("%Y-%m-%dT%H:%M:%S"), when.strftime("%d.%m.%Y %H:%M")
    return "", text


async def load_account(student_id: str, sheets: Any = None) -> Account:
    from app.handlers import payments as P

    sid = str(student_id or "").strip()
    sheets = sheets or _sheets()
    student = dict(await sheets.a_get_student_by_id(sid) or {"Talaba_ID": sid})
    rows = await database.list_payment_history(sid)
    legacy = await database.get_legacy_debts(sid, include_paid=True)
    partials = (await database.get_partial_payments_for_students([sid])).get(sid, [])

    current = str(student.get("Guruh") or "").strip()
    if _lower(current) == _lower(RESERVE_GROUP_NAME):
        current = str(student.get("Sobiq_Guruh") or "").strip()
    groups: dict[str, str] = {}
    for name in [current, *(p["group_name"] for p in partials), *(r.get("group_name") for r in rows)]:
        name = str(name or "").strip()
        if name and _lower(name) != _lower(RESERVE_GROUP_NAME):
            groups.setdefault(_lower(name), name)

    months: dict[tuple[str, str], Month] = {}
    for group in groups.values():
        try:
            cycles = await asyncio.to_thread(P._fetch_full_cycle_history_sync, group, sid)
            info = await sheets.a_get_group(group) or {}
        except Exception:
            logger.warning("Cycles of %s in %s unavailable", sid, group, exc_info=True)
            continue
        fee = P._parse_group_fee(info) or None
        for cycle in cycles:
            title = str(cycle.get("cycle_title") or "").strip()
            due = P._cycle_due_amount(cycle, fee)
            partial = next(
                (p for p in partials
                 if p["cycle_title"] == title and _lower(p["group_name"]) in ("", _lower(group))),
                None,
            )
            is_paid = bool(cycle.get("is_paid"))
            paid = due if is_paid else int((partial or {}).get("paid_amount") or 0)
            months[(_lower(group), title)] = Month(
                group, title, cycle, due, paid, is_paid, str((partial or {}).get("updated_at") or "")
            )
    return Account(student, list(groups.values()), months, rows, legacy)


def _active_rows(account: Account) -> list[dict[str, Any]]:
    """Money rows that are still in force, newest first."""
    rows = [
        r for r in account.rows
        if int(r.get("amount") or 0) > 0 and not r.get("reverted_at")
        and r.get("kind") not in ("revert", "waive_revert")
    ]
    return sorted(rows, key=lambda r: (str(r.get("created_ts") or ""), int(r.get("id") or 0)), reverse=True)


def _is_row_of(row: dict[str, Any], month: Month) -> bool:
    from app.handlers.payments import _format_cycle_display_title

    if int(row.get("legacy_debt_id") or 0):
        return False
    if row.get("group_name") and _lower(row["group_name"]) != _lower(month.group):
        return False
    if row.get("cycle_title"):
        return str(row["cycle_title"]).strip() == month.title
    # Rows written before they stored their month: match the label.
    display = _format_cycle_display_title(month.cycle, "latn")
    label = str(row.get("target_period_label") or "")
    return label == display or label.endswith("— " + display) or label.startswith(display + " (")


def _allocate(rows: list[dict[str, Any]], paid: int, fill_gap: bool) -> list[tuple[Optional[dict[str, Any]], int]]:
    """Splits what is paid now over the newest rows; a rest nobody recorded
    becomes its own (undated) entry when ``fill_gap``."""
    out: list[tuple[Optional[dict[str, Any]], int]] = []
    left = max(0, int(paid))
    for row in rows:
        if left <= 0:
            break
        take = min(left, int(row["amount"]))
        out.append((row, take))
        left -= take
    if left > 0 and (fill_gap or not out):
        out.append((None, left))
    return out


async def _month_labels(month: Month) -> dict[str, str]:
    """'Noyabr 2026 (01.11 – 28.11)': month name and dates, never a cycle number."""
    from app.handlers import payments as P

    span = await P._resolve_cycle_span(month.group, month.cycle)
    out = {}
    for lang in LANGS:
        if span:
            start, end = to_date(span["start"]), to_date(span.get("end") or span["start"])
            out[lang] = f"{spanned_months_label(start, end, lang)} ({start:%d.%m} – {end:%d.%m})"
        else:
            out[lang] = clean_cycle_labels(P._format_cycle_display_title(month.cycle, lang))
    return out


def _legacy_labels(row: dict[str, Any]) -> dict[str, str]:
    return {lang: clean_cycle_labels(debt_queue.legacy_source(row, lang)) for lang in LANGS}


async def _month_price(sid: str, month: Month, rows: list[dict[str, Any]]) -> int:
    """What a paid month cost when it was paid (the fee may have changed)."""
    stored = next((int(r["due_amount"]) for r in rows if int(r.get("due_amount") or 0)), 0)
    return stored or await database.get_cycle_fee_charge(month.group, month.title, sid) or month.due


async def active_payments(student_id: str, account: Optional[Account] = None) -> list[Payment]:
    """Every payment (partial, full, receipt, manual, closed debt) that can
    still be cancelled, newest first."""
    from app.services import payment_receipts

    sid = str(student_id or "").strip()
    account = account or await load_account(sid)
    rows = _active_rows(account)
    found: dict[str, Payment] = {}

    def add(row: Optional[dict[str, Any]], part: Part, at: str, order: tuple[int, int], synthetic: str) -> None:
        group_key = (str(row.get("op_id") or "") or f"h{row['id']}") if row else synthetic
        payment = found.setdefault(group_key, Payment(key=group_key))
        payment.parts.append(part)
        iso, shown = _stamp(str(row.get("created_ts") or "") if row else at)
        rank = (iso, order, int(row["id"]) if row else 0)
        if rank >= payment.sort:
            payment.sort = rank
            payment.when = str(row.get("confirmed_at") or shown) if row else shown
        if row:
            part.row_id = int(row["id"])
            payment.receipt_id = payment.receipt_id or int(row.get("receipt_id") or 0)
            payment.waive = payment.waive or row.get("kind") == "waive"
            if row.get("confirmed_by_role") == payment_receipts.ADVANCE_ACTOR_NAME:
                payment.from_advance += part.amount

    for (_group, title), month in account.months.items():
        if month.paid <= 0:
            continue
        own = [r for r in rows if _is_row_of(r, month)]
        paid = await _month_price(sid, month, own) if month.is_paid else month.paid
        labels = await _month_labels(month)
        order = (int(month.cycle.get("cycle_year") or 0), int(month.cycle.get("cycle_number") or 0))
        for row, amount in _allocate(own, paid, not month.is_paid):
            add(row, Part("cycle", month.group, amount, title=title, labels=labels),
                month.partial_at, order, f"c:{month.group}:{title}")

    for debt in account.legacy:
        original = int(debt.get("original_amount") or 0) or int(debt.get("amount") or 0)
        paid = int(debt.get("paid_amount") or 0) or (original if int(debt.get("is_paid") or 0) else 0)
        if paid <= 0:
            continue
        own = [r for r in rows if int(r.get("legacy_debt_id") or 0) == int(debt["id"])]
        labels = _legacy_labels(debt)
        for row, amount in _allocate(own, paid, True):
            add(row, Part("legacy", str(debt.get("group_name") or ""), amount, debt_id=int(debt["id"]), labels=labels),
                str(debt.get("paid_at") or ""), (0, 0), f"l:{debt['id']}")

    for receipt in await database.list_confirmed_receipts(sid):
        rid = int(receipt["id"])
        for child in payment_receipts.receipt_children(receipt):
            surplus = int(child.get("surplus") or 0)
            if str(child.get("student_id")) != sid or surplus <= 0 or child.get("reverted"):
                continue
            group_key = f"r{rid}:{sid}"
            payment = found.setdefault(group_key, Payment(key=group_key))
            payment.advance, payment.receipt_id = surplus, rid
            if not payment.when:
                iso, payment.when = _stamp(str(receipt.get("decided_at") or ""))
                payment.sort = (iso, (0, 0), 0)

    payments = sorted(found.values(), key=lambda p: p.sort, reverse=True)
    for payment in payments:
        payment.key = hashlib.sha1(payment.key.encode("utf-8")).hexdigest()[:10]
    return payments


async def _may_touch(actor_id: int, payment: Payment) -> bool:
    from app.handlers import payments as P

    if await P._is_admin(actor_id):
        return True
    if payment.admin_only:
        return False
    for group in {p.group for p in payment.parts}:
        if not await P._can_manage_group(actor_id, group):
            return False
    return True


async def visible_payments(actor_id: int, student_id: str) -> list[Payment]:
    """``active_payments`` the actor is allowed to cancel."""
    return [p for p in await active_payments(student_id) if await _may_touch(actor_id, p)]


async def total_debt(student_id: str, sheets: Any) -> int:
    summary = await database.compute_student_debt_summary(str(student_id), sheets=sheets)
    return int(summary.get("total_debt_amount") or 0)


async def _give_back_month(sheets: Any, sid: str, month: Month, amount: int) -> bool:
    """Takes ``amount`` off one month: its cell reads unpaid or partly paid again."""
    from app.handlers import payments as P

    left = max(0, month.paid - amount)
    if left >= month.due:  # the fee was lowered since
        left = max(0, month.due - amount)
    if month.is_paid:
        if not await sheets.a_revert_student_payment(student_id=sid, group_name=month.group, cycle_title=month.title):
            return False
        await database.clear_partial_payment(sid, month.title)
    if left > 0:
        previous = 0 if month.is_paid else month.paid
        return await P._store_partial_atomic(sheets, sid, month.group, month.title, left, month.due, previous) is not None
    if not month.is_paid:
        if not await sheets.a_clear_partial_payment(sid, month.group, month.title):
            return False
        await database.clear_partial_payment(sid, month.title)
    return True


async def linked_payments(student_id: str, payment: Payment) -> list[tuple[str, str, Payment]]:
    """(student ID, name, portion) of the OTHER students paid by the same receipt
    that can still be cancelled: a family receipt is cancelled as a whole."""
    from app.services import payment_receipts

    if not payment.receipt_id:
        return []
    receipt = await database.get_payment_receipt(payment.receipt_id)
    if not receipt:
        return []
    found = []
    for child in payment_receipts.receipt_children(receipt):
        other = str(child.get("student_id") or "").strip()
        if other == str(student_id).strip() or child.get("reverted"):
            continue
        account = await load_account(other)
        found += [
            (other, account.name, part)
            for part in await active_payments(other, account) if part.receipt_id == payment.receipt_id
        ]
    return found


async def revert_payment(
    bot: Any,
    actor_id: int,
    actor_name: str,
    student_id: str,
    key: str,
    expected_amount: Optional[int] = None,
) -> dict[str, Any]:
    """Cancels one payment; a receipt of several children is cancelled for all of
    them ("linked" in the result). ``expected_amount`` is the picked student's."""
    sid = str(student_id or "").strip()
    payment = next((p for p in await active_payments(sid) if p.key == key), None)
    linked = await linked_payments(sid, payment) if payment else []
    for _other, _name, part in linked:
        if not await _may_touch(actor_id, part):
            return {"ok": False, "reason": "no_permission"}
    result = await _revert_one(bot, actor_id, actor_name, sid, key, expected_amount)
    if not linked or not result.get("ok"):
        return result
    others = [
        await _revert_one(bot, actor_id, actor_name, other, part.key) for other, _name, part in linked
    ]
    result["linked"] = [o for o in others if o.get("period")]
    result["advance_missing"] += sum(int(o.get("advance_missing") or 0) for o in others)
    if not all(o.get("ok") for o in others):
        result.update(ok=False, reason="failed")
    return result


async def _revert_one(
    bot: Any,
    actor_id: int,
    actor_name: str,
    student_id: str,
    key: str,
    expected_amount: Optional[int] = None,
) -> dict[str, Any]:
    """Cancels one payment: months, old debts and advance go back, the ledger
    keeps both the original and the cancellation. {"ok", "reason", ...}."""
    from app.handlers import payments as P

    sid = str(student_id or "").strip()
    async with _LOCKS.setdefault(sid, asyncio.Lock()):
        sheets = _sheets()
        account = await load_account(sid, sheets)
        payment = next((p for p in await active_payments(sid, account) if p.key == key), None)
        if payment is None:
            return {"ok": False, "reason": "gone"}
        if expected_amount is not None and payment.amount != int(expected_amount):
            return {"ok": False, "reason": "changed"}
        if not await _may_touch(actor_id, payment):
            return {"ok": False, "reason": "no_permission"}

        done: list[Part] = []
        by_month: dict[tuple[str, str], list[Part]] = {}
        for part in payment.parts:
            if part.kind == "cycle":
                by_month.setdefault((_lower(part.group), part.title), []).append(part)
        failed = False
        for month_key, parts in by_month.items():
            if not await _give_back_month(sheets, sid, account.months[month_key], sum(p.amount for p in parts)):
                failed = True
                break
            done += parts
        if not failed:
            for part in (p for p in payment.parts if p.kind == "legacy"):
                if await database.reverse_legacy_debt_payment(part.debt_id, part.amount):
                    done.append(part)
        if failed and not done:
            return {"ok": False, "reason": "failed"}

        advance_missing = 0
        if payment.advance and not failed:
            back = min(await database.get_advance_balance(sid), payment.advance)
            if back > 0:
                await database.take_advance_balance(sid, back)
            advance_missing = payment.advance - back
        if payment.from_advance and not failed:
            await database.add_advance_balance(sid, payment.from_advance)
        if payment.receipt_id and not failed:
            await _mark_receipt_reverted(payment.receipt_id, sid)

        name = account.name
        kind = "waive_revert" if payment.waive else "revert"
        await database.mark_payment_rows_reverted(sid, actor_name, row_ids=[p.row_id for p in done if p.row_id])
        role = "Admin" if await P._is_admin(actor_id) else "Ustoz"
        for part in done:
            await payment_history.record_payment(
                sid, -part.amount, ft("hist_revert_label", "latn", period=part.labels["latn"]),
                actor_id=actor_id, actor_name=actor_name, actor_role=role,
                student_name=name, group_name=part.group, sheets=sheets,
                legacy_debt_id=part.debt_id, cycle_title=part.title, kind=kind,
            )
        group = next((p.group for p in payment.parts if p.group), "")
        reverted = sum(p.amount for p in done)
        await database.log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_DEBT_CLOSE_REVERTED if payment.waive else database.AUDIT_PAYMENT_REVERTED,
            target=f"{name} ({sid}) | {group} | {payment.period()}",
            amount=reverted,
            details=f"Talaba: {name}; Guruh: {group}; Davr: {payment.period()}",
            actor_name=actor_name,
        )
        if any(p.kind == "legacy" for p in done):
            await debt_queue.sync_legacy_sheet(sid, name, group)
        await database.sync_student_debt_everywhere(sid, sheets=sheets, reason="payment reverted")
        if done and not payment.waive:
            # The family is told only if the actor says so (2 buttons).
            await P.send_revert_notify_prompt(bot, actor_id, {
                "kind": "payment",
                "group_name": group,
                "student_id": sid,
                "student_name": name,
                "period": {lang: payment.period(lang) for lang in LANGS},
                "amount": reverted,
            })
        return {
            "ok": not failed,
            "reason": "failed" if failed else "",
            "name": name,
            "amount": reverted + (0 if failed else payment.advance),
            "period": {lang: payment.period(lang) for lang in LANGS},
            "remaining": await total_debt(sid, sheets),
            "advance_missing": advance_missing,
            "waive": payment.waive,
        }


async def send_revert_notice(
    bot: Any, student: dict[str, Any], payload: dict[str, Any], actor_id: int
) -> None:
    """"✅ Ha, xabar yuborilsin": amount, month(s) and what is owed now ->
    student, parents, the group's teacher and linked relatives."""
    from app.services import family_links

    sheets = _sheets()
    sid = str(student.get("Talaba_ID") or "")
    name = str(student.get("F.I.O.") or sid)
    group = str(payload.get("group_name") or student.get("Guruh") or "")
    amount = int(payload.get("amount") or 0)
    period = payload.get("period") or {}
    remaining = await total_debt(sid, sheets)
    info = await sheets.a_get_group(group) or {}
    recipients: list[int] = []
    for raw in (
        student.get("Talaba_Chat_ID"), student.get("Otasi_Chat_ID"), student.get("Onasi_Chat_ID"),
        student.get("OtaOna_Chat_ID"), info.get("Ustoz_Chat_ID"),
    ):
        chat = str(raw or "").strip()
        if chat.isdigit() and int(chat) != int(actor_id) and int(chat) not in recipients:
            recipients.append(int(chat))
    for chat_id in recipients:
        try:
            lang = await database.get_user_lang(chat_id)
            await bot.send_message(
                chat_id=chat_id,
                text=tx(
                    "family", lang,
                    name=html.escape(name), group=html.escape(group or "—"),
                    period=html.escape(str(period.get(lang) or period.get("latn") or "—")),
                    amount=money(amount, lang), remaining=money(remaining, lang),
                ),
                parse_mode="HTML",
            )
        except Exception:
            logger.warning("Revert notice failed for chat_id=%s", chat_id, exc_info=True)
    await family_links.notify_family_links(
        bot, sid, "revert", student_name=name, group=group, amount=amount,
        period=str(period.get("latn") or ""), period_by_lang=period,
        exclude=[*recipients, actor_id],
    )


def _sheets() -> Any:
    from app.handlers import payments as P

    return P.get_sheets_manager()


async def _mark_receipt_reverted(receipt_id: int, student_id: str) -> None:
    from app.services import payment_receipts

    receipt = await database.get_payment_receipt(receipt_id)
    if not receipt:
        return
    children = payment_receipts.receipt_children(receipt)
    for child in children:
        if str(child.get("student_id")) == student_id:
            child["reverted"] = now_tashkent().isoformat()
    await database.save_receipt_children(receipt_id, children)


# ----------------------------------------------------------------------
# ✅ Close the remaining debt (Admin only, no money)
# ----------------------------------------------------------------------


async def close_plan(student_id: str, sheets: Any = None) -> tuple[Account, list[Part]]:
    """What "qolgan qarzini yopib yubor" would close: every old month still
    open plus the unpaid months the debt engine counts (never a future one)."""
    from app.handlers import payments as P

    sid = str(student_id or "").strip()
    sheets = sheets or _sheets()
    account = await load_account(sid, sheets)
    summary = await database.compute_student_debt_summary(sid, sheets=sheets)
    child = summary.get("child") or {}
    wanted = {str(c.get("title") or "").strip() for c in child.get("cycles") or []}
    wanted |= {str(t).strip() for t in child.get("extra_titles") or []}

    parts: list[Part] = []
    for debt in account.legacy:
        due = 0 if int(debt.get("is_paid") or 0) else int(debt.get("amount") or 0)
        if due > 0:
            parts.append(Part(
                "legacy", str(debt.get("group_name") or ""), due,
                debt_id=int(debt["id"]), labels=_legacy_labels(debt),
            ))
    if int(summary.get("cycle_unpaid_months") or 0) > 0:
        for (_group, title), month in account.months.items():
            due = 0 if month.is_paid else month.due - month.paid
            if title in wanted and due > 0:
                parts.append(Part("cycle", month.group, due, title=title, labels=await _month_labels(month)))
    return account, parts


def parts_period(parts: list[Part], lang: str = "latn") -> str:
    lang = "cyrl" if lang == "cyrl" else "latn"
    return ", ".join(dict.fromkeys(p.labels.get(lang, "") for p in parts)) or "—"


async def close_debt(
    actor_id: int, actor_name: str, student_id: str, expected_amount: Optional[int] = None
) -> dict[str, Any]:
    """Marks the whole remaining debt as fully paid without money."""
    from app.handlers import payments as P

    if not await P._is_admin(actor_id):
        return {"ok": False, "reason": "no_permission"}
    sid = str(student_id or "").strip()
    async with _LOCKS.setdefault(sid, asyncio.Lock()):
        sheets = _sheets()
        account, parts = await close_plan(sid, sheets)
        total = sum(p.amount for p in parts)
        if total <= 0:
            return {"ok": False, "reason": "no_debt", "name": account.name}
        if expected_amount is not None and total != int(expected_amount):
            return {"ok": False, "reason": "changed"}
        name = account.name
        done: list[Part] = []
        with payment_history.operation():
            for part in parts:
                due = 0
                if part.kind == "cycle":
                    due = account.months[(_lower(part.group), part.title)].due
                    if not await sheets.a_confirm_student_payment(
                        student_id=sid, group_name=part.group, cycle_title=part.title
                    ):
                        break
                    await database.clear_partial_payment(sid, part.title)
                elif not await database.apply_legacy_debt_payment(part.debt_id, part.amount):
                    break
                await payment_history.record_payment(
                    sid, part.amount, tx("closed_label", "latn", period=part.labels["latn"]),
                    actor_id=actor_id, actor_name=actor_name, actor_role="Admin",
                    student_name=name, group_name=part.group, sheets=sheets,
                    legacy_debt_id=part.debt_id, cycle_title=part.title, due_amount=due, kind="waive",
                )
                done.append(part)
        if not done:
            return {"ok": False, "reason": "failed"}
        group = next((p.group for p in done if p.group), "")
        closed = sum(p.amount for p in done)
        await database.log_audit_event(
            actor_id=actor_id,
            action=database.AUDIT_DEBT_CLOSED,
            target=f"{name} ({sid}) | {group} | {parts_period(done)}",
            amount=closed,
            details=f"Talaba: {name}; Guruh: {group}; Davr: {parts_period(done)}",
            actor_name=actor_name,
        )
        if any(p.kind == "legacy" for p in done):
            await debt_queue.sync_legacy_sheet(sid, name, group)
        await database.sync_student_debt_everywhere(sid, sheets=sheets, reason="debt closed by admin")
        return {
            "ok": len(done) == len(parts),
            "reason": "" if len(done) == len(parts) else "failed",
            "name": name,
            "amount": closed,
            "period": {lang: parts_period(done, lang) for lang in LANGS},
            "remaining": await total_debt(sid, sheets),
        }


# ----------------------------------------------------------------------
# Texts
# ----------------------------------------------------------------------


def linked_lines(linked: list[tuple[str, dict[str, str], int]], lang: str) -> list[str]:
    """(name, period by script, amount) of the other children on the same receipt."""
    lang = "cyrl" if lang == "cyrl" else "latn"
    if not linked:
        return []
    return [tx("linked_ask", lang), *(
        tx("linked_line", lang, name=html.escape(name), period=html.escape(str(period.get(lang) or "—")),
           amount=money(amount, lang))
        for name, period, amount in linked
    )]


def confirm_text(
    name: str, payment: Payment, lang: str, linked: Optional[list[tuple[str, str, Payment]]] = None
) -> str:
    lines = [
        tx("line_period", lang, period=html.escape(payment.period(lang))),
        tx("line_amount", lang, amount=money(payment.amount, lang)),
        tx("line_date", lang, when=html.escape(payment.when or "—")),
    ]
    if payment.waive:
        lines.append(tx("line_waive", lang))
    lines += linked_lines(
        [(other, {key: part.period(key) for key in LANGS}, part.amount) for _sid, other, part in linked or []], lang
    )
    return tx("ask", lang, name=html.escape(name), lines="\n".join(lines))


def revert_text(result: dict[str, Any], lang: str) -> str:
    lang = "cyrl" if lang == "cyrl" else "latn"
    if not result.get("period"):
        return tx(result.get("reason") or "failed", lang)
    lines = [
        tx("done_waive" if result.get("waive") else "done", lang),
        tx("who", lang, name=html.escape(result["name"])),
        tx("line_period", lang, period=html.escape(result["period"][lang])),
        tx("line_amount", lang, amount=money(result["amount"], lang)),
        tx("remaining", lang, amount=money(result["remaining"], lang)),
    ]
    if result.get("linked"):
        lines.append(tx("linked_done", lang))
        lines += [
            tx("linked_line", lang, name=html.escape(o["name"]), period=html.escape(o["period"][lang]),
               amount=money(o["amount"], lang))
            + tx("linked_left", lang, remaining=money(o["remaining"], lang))
            for o in result["linked"]
        ]
    if result.get("advance_missing"):
        lines.append(tx("advance_missing", lang, amount=money(result["advance_missing"], lang)))
    if not result.get("ok"):
        lines.insert(0, tx("failed", lang))
    return "\n".join(lines)


def close_text(result: dict[str, Any], lang: str) -> str:
    lang = "cyrl" if lang == "cyrl" else "latn"
    if not result.get("period"):
        reason = result.get("reason") or "failed"
        return tx(reason, lang, name=html.escape(str(result.get("name") or ""))) if reason == "no_debt" else tx(reason, lang)
    lines = [
        tx("closed" if result.get("ok") else "failed", lang),
        tx("who", lang, name=html.escape(result["name"])),
        tx("line_period", lang, period=html.escape(result["period"][lang])),
        tx("closed_amount", lang, amount=money(result["amount"], lang)),
        tx("remaining", lang, amount=money(result["remaining"], lang)),
        tx("undo_hint", lang, name=html.escape(result["name"])),
    ]
    return "\n".join(lines)
