"""
🧾 Payment receipts -> admin group "Cheklar" topic -> card owner confirms.

Flow
1. A linked student or parent sends a receipt (photo or PDF): it goes to the
   card owner at once; one receipt may cover several children. Staff pick the
   student first. Gemini only READS the amount / date / payment code
   (app.services.receipt_ocr); nothing is approved automatically and the
   detected amount is never compared against the debt.
2. Targets are resolved strictly up to the paid amount, oldest first
   (FIFO): 425,000 so'm with 3 open months -> ONLY the oldest month. An
   explicit choice ("first N months") is stored as-is. Money beyond the
   targets becomes ``advance_balance``.
3. The receipt is posted to PAYMENT_LOG_CHAT_ID / PAYMENT_LOG_THREAD_ID
   (fallback: the card owner's / main admin's DM) with the card owner tagged
   and [✅ Pul tushdi] [❌ Pul tushmadi]. When Telegram refuses the post, every
   Admin gets the exact reason, the configured IDs and a 🔄 retry button.
4. ONLY CARD_OWNER_ID may decide (Admins may not). A confirmed receipt gets its
   caption edited in place; a rejected one is deleted from the topic (the SQLite
   row stays, and the same payment may be sent again). Neither ever posts a new
   message to the group. pending -> processing ->
   confirmed / rejected is an atomic SQLite compare-and-set, so a double click
   never pays, writes Sheets or notifies twice. A receipt of several children
   records each paid child, so a retry after an error continues, never repeats.
5. A new cycle charged on its 1st lesson is paid from the advance balance
   automatically when it covers the monthly fee.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import weakref
from typing import Any, Optional

from aiogram.exceptions import TelegramAPIError

from app import config, database
from app.services.fin_texts import money
from app.services.learner_text import clean_cycle_labels
from app.services.period_span import fmt_date, span_from_cycle, span_from_row, spanned_months_label
from app.utils import now_tashkent

logger = logging.getLogger(__name__)

CAPTION_LIMIT = 1023  # Telegram allows 1024
TEXT_LIMIT = 4096
SYSTEM_ACTOR_ID = 0
ADVANCE_ACTOR_NAME = "Avans hisobi"

TX = {
    "latn": {
        "title": "🧾 <b>Yangi to‘lov cheki</b>",
        "owner": "👤 {mention}",
        "student": "🎓 Talaba: <code>{name}</code>",
        "group": "📚 Guruh: <b>{group}</b>",
        "amount": "💰 Chekdagi summa: <b>{amount}</b>",
        "amount_none": "💰 Chekdagi summa: <i>aniqlanmadi</i>",
        "declared": "🧮 Kiritilgan summa: <b>{amount}</b>",
        "corrected": "✏️ Tuzatilgan summa: <b>{amount}</b>",
        "date": "📅 Chek sanasi: <b>{date}</b>",
        "date_old": " ⚠️ eski sana",
        "date_none": "📅 Chek sanasi: <i>aniqlanmadi</i>",
        "targets": "🗂 Yopiladigan oy(lar):",
        "target_line": "• {label}{span} — <b>{amount}</b>",
        "target_partial": " (qisman)",
        "ai_read": " 🤖 (AI o‘qidi)",
        "after": "📉 Tasdiqlangach qoladigan qarz: <b>{amount}</b>{months}",
        "after_total": "📉 Jami qoladigan qarz: <b>{amount}</b>",
        "after_months": " (oylar: {labels})",
        "closed_title": "🗂 Yopildi:",
        "closed_line": "• {name}{label} — {amount}",
        "closed_advance": "• ➕ Avansga: {amount}",
        "debt_clear": "Qarzingiz to‘liq yopildi — qolgan qarz: 0 so‘m ✅",
        "debt_left": "📉 Qolgan qarz: <b>{amount}</b>{months}",
        "targets_none": "• Ochiq qarz yo‘q",
        "targets_more": "• … va yana {n} ta oy",
        "advance": "➕ Avansga: <b>+{amount}</b>",
        "sender": "📨 Yubordi: {name}",
        "note": "Iltimos, shu summa kartaga tushganini tasdiqlang.",
        "btn_ok": "✅ Pul tushdi",
        "btn_confirm": "✅ Tasdiqlash",
        "btn_kin": "👨‍👩‍👧‍👦 Oila / Barcha farzandlar ({n} ta)",
        "kin_min": "Kamida bitta farzand belgilangan bo‘lishi kerak.",
        "kin_denied": "Buni faqat admin yoki karta egasi o‘zgartira oladi.",
        "btn_no": "❌ Pul tushmadi",
        "resubmitted": "♻️ Qayta yuborilgan (avval rad etilgan)",
        "needs_check": "⚠️ Chek xira — qo'lda tekshiring",
        "toast_ok": "✅ Pul tushdi — tasdiqlandi!",
        "toast_no": "❌ Chek rad etildi va guruhdan o'chirildi.",
        "toast_no_kept": "❌ Chek rad etildi. Xabar o'chmadi, tugmalari olib tashlandi.",
        "delete_failed": (
            "⚠️ Rad etilgan chek #{id} «Cheklar» bo‘limidan o‘chirilmadi.\n"
            "❗️ Sabab: <code>{reason}</code>\n"
            "Xabar «rad etildi» deb belgilandi. Botga guruhda xabarlarni o‘chirish huquqini bering "
            "yoki xabarni qo‘lda o‘chiring."
        ),
        "check_outage": (
            "⚠️ <b>Cheklar avtomatik tekshirilmayapti</b>\n\n"
            "Ketma-ket bir nechta chek tekshiruvdan o‘tmadi (sabab: <code>{reason}</code>). "
            "Yuboruvchilardan keyinroq qayta yuborish so‘raldi. GEMINI_API_KEY va AI limitini tekshiring."
        ),
        "junk_sender": (
            "ℹ️ {name} (ID: <code>{id}</code>) ketma-ket 3 marta to‘lov cheki bo‘lmagan fayl yubordi. "
            "Chek qabul qilish u uchun 5 daqiqaga to‘xtatildi."
        ),
        "done_ok": "✅ Pul tushdi — tasdiqladi: {actor} ({when})",
        "done_no": "❌ Pul tushmadi — rad etdi: {actor} ({when})",
        "assumed": "🧮 Hisobga olinadi: <b>{amount}</b> (eng eski 1 oy)",
        "title_many": "🧾 <b>Yangi to‘lov cheki — {n} kishi uchun</b>",
        "child": "🎓 <code>{name}</code> — <b>{group}</b>",
        "child_owed": "💳 Qarz: <b>{amount}</b> · ajratildi: <b>{paid}</b>",
        "child_none": "• summa ajratilmadi",
        "lines_more": "• … va yana {n} qator",
        "denied": "Faqat karta egasi ({owner}) tasdiqlay oladi!",
        "no_owner": "Karta egasi sozlanmagan (CARD_OWNER_ID). Hozircha hech kim tasdiqlay olmaydi.",
        "no_owner_warn": "\n\n⚠️ CARD_OWNER_ID kiritilmagan: chekni hech kim tasdiqlay olmaydi.",
        "already": "Bu chek allaqachon ko‘rib chiqilgan.",
        "busy": "Tasdiqlanmoqda…",
        "dates_missing": "Avvalgi qarz sanalari kiritilmagan. Admin avval sanalarni kiritsin.",
        "submitter_ok": "✅ Chekingiz tasdiqlandi.\n🎓 {name}\n💰 Summa: <b>{amount}</b>",
        "family_ok": "✅ To‘lovingiz tasdiqlandi.\n🎓 {name}\n💰 Summa: <b>{amount}</b>",
        "signature": "Mishkat NTM Ma'muriyati",
        "submitter_no": (
            "❌ Chekingiz rad etildi (pul tushmadi). Agar xatolik bo'lgan bo'lsa, chekni qaytadan "
            "yuborishingiz yoki ma'muriyatga murojaat qilishingiz mumkin.\n\n"
            "🧾 Chek #{id}\n"
            "🎓 {name}\n"
            "💰 Summa: <b>{amount}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "partial": (
            "{done}/{total} kishining to‘lovi yozildi, qolganida xatolik bo‘ldi. "
            "Davom ettirish uchun «✅ Pul tushdi»ni qayta bosing."
        ),
        "failed": "To‘lovni yozib bo‘lmadi. Keyinroq qayta urinib ko‘ring.",
        "admin_rejected": (
            "❌ <b>Pul tushmadi</b> (chek #{id})\n\n"
            "🎓 Talaba: <code>{name}</code>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "💰 Chekdagi summa: <b>{amount}</b>\n"
            "🗂 Oy(lar): {targets}\n"
            "👤 Rad etdi: {actor} ({when})"
        ),
        "admin_dates": (
            "⚠️ Chek #{id} ({name}) tasdiqlanmadi: avvalgi qarz sanalari kiritilmagan. "
            "Talaba kartasi → 📜 Avvalgi qarzlar → 📅 Sanalarni tahlil / kiritish, "
            "so‘ng karta egasi chekda «✅ Pul tushdi»ni qayta bosadi."
        ),
        "post_failed": (
            "⚠️ <b>Chek #{id} «Cheklar» bo‘limiga yuborilmadi</b>\n\n"
            "🎓 Talaba: <code>{name}</code>\n"
            "❗️ Sabab: <code>{reason}</code>\n"
            "{config}{hint}\n\n"
            "Chek saqlangan. Sababni tuzatgach, qayta yuboring:"
        ),
        "log_config": (
            "📍 PAYMENT_LOG_CHAT_ID: <code>{chat}</code>\n"
            "📍 PAYMENT_LOG_THREAD_ID: <code>{thread}</code>"
        ),
        "log_config_dm": "\n📍 Yuborilgan manzil (lichka): <code>{chat}</code>",
        "not_set": "kiritilmagan",
        "hint": "\n💡 {text}",
        "hint_thread": "Topic topilmadi: PAYMENT_LOG_THREAD_ID ni tekshiring.",
        "hint_chat": "Guruh topilmadi: bot guruhga qo‘shilganini va PAYMENT_LOG_CHAT_ID (-100…) to‘g‘riligini tekshiring.",
        "hint_rights": "Guruh sozlamalarida a'zolarga xabar, rasm va fayl yuborish ruxsatini yoqing (bot admin bo‘lishi shart emas).",
        "hint_kicked": "Bot guruhda yo‘q yoki foydalanuvchi botni ishga tushirmagan / bloklagan.",
        "no_destination": "Yuborish manzili sozlanmagan",
        "btn_resend": "🔄 Qayta yuborish",
        "resent": "✅ Chek #{id} yuborildi.",
        "resend_failed": "Yana yuborilmadi. Sababi alohida xabarda.",
        "test_text": "✅ Cheklar topic ulanishi ishlayapti",
        "test_ok": (
            "✅ <b>Sinov xabari yuborildi.</b>\n\n{config}\n\n"
            "Chek rasmi va PDF uchun guruhda media yuborish ruxsati ham yoqilgan bo‘lsin."
        ),
        "test_fail": "❌ <b>Sinov xabari yuborilmadi.</b>\n\n❗️ Sabab: <code>{reason}</code>\n{config}{hint}",
        "test_here": "\n\nℹ️ Shu yerdagi chat ID: <code>{chat}</code>, topic ID: <code>{thread}</code>",
        "test_auto_off": "\n\n⚠️ PAYMENT_LOG_AUTO_SEND o‘chirilgan: cheklar guruhga emas, karta egasining lichkasiga boradi.",
        "advance_note": (
            "💰 <b>Avans</b>\n\n"
            "👤 Talaba: <b>{name}</b>\n"
            "➕ Avansga o‘tkazildi: <b>{added}</b>\n"
            "💼 Jami avans: <b>{balance}</b>\n\n"
            "Keyingi oy boshlanganda avans hisobidan avtomatik to‘lanadi.\n"
            "Mishkat NTM Ma'muriyati"
        ),
        "advance_paid": (
            "✅ <b>Avans hisobidan to‘landi</b>\n\n"
            "👤 Talaba: <b>{name}</b>\n"
            "📚 Guruh: <b>{group}</b>\n"
            "📅 O'quv oyi: <b>{cycle}</b>\n"
            "💵 Summa: <b>{amount}</b>\n"
            "💼 Qoldiq avans: <b>{remaining}</b>\n\n"
            "Mishkat NTM Ma'muriyati"
        ),
    },
    "cyrl": {
        "submitter_ok": "✅ Чекингиз тасдиқланди.\n🎓 {name}\n💰 Сумма: <b>{amount}</b>",
        "family_ok": "✅ Тўловингиз тасдиқланди.\n🎓 {name}\n💰 Сумма: <b>{amount}</b>",
        "signature": "Мишкат НТМ Маъмурияти",
        "target_partial": " (қисман)",
        "after_months": " (ойлар: {labels})",
        "closed_title": "🗂 Ёпилди:",
        "closed_line": "• {name}{label} — {amount}",
        "closed_advance": "• ➕ Авансга: {amount}",
        "debt_clear": "Қарзингиз тўлиқ ёпилди — қолган қарз: 0 сўм ✅",
        "debt_left": "📉 Қолган қарз: <b>{amount}</b>{months}",
        "submitter_no": (
            "❌ Чекингиз рад этилди (пул тушмади). Агар хатолик бўлган бўлса, чекни қайтадан "
            "юборишингиз ёки маъмуриятга мурожаат қилишингиз мумкин.\n\n"
            "🧾 Чек #{id}\n"
            "🎓 {name}\n"
            "💰 Сумма: <b>{amount}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "advance_note": (
            "💰 <b>Аванс</b>\n\n"
            "👤 Талаба: <b>{name}</b>\n"
            "➕ Авансга ўтказилди: <b>{added}</b>\n"
            "💼 Жами аванс: <b>{balance}</b>\n\n"
            "Кейинги ой бошланганда аванс ҳисобидан автоматик тўланади.\n"
            "Мишкат НТМ Маъмурияти"
        ),
        "advance_paid": (
            "✅ <b>Аванс ҳисобидан тўланди</b>\n\n"
            "👤 Талаба: <b>{name}</b>\n"
            "📚 Гуруҳ: <b>{group}</b>\n"
            "📅 Ўқув ойи: <b>{cycle}</b>\n"
            "💵 Сумма: <b>{amount}</b>\n"
            "💼 Қолдиқ аванс: <b>{remaining}</b>\n\n"
            "Мишкат НТМ Маъмурияти"
        ),
    },
}


def tx(key: str, lang: str = "latn", **kw: Any) -> str:
    lg = "cyrl" if lang == "cyrl" and key in TX["cyrl"] else "latn"
    text = TX[lg][key]
    return text.format(**kw) if kw else text


# ----------------------------------------------------------------------
# Targets: strictly up to the paid amount, oldest first
# ----------------------------------------------------------------------


def target_view(item: dict[str, Any]) -> dict[str, Any]:
    """Serializable description of one queue item (old debt or cycle):
    label ('1-eski oy qarzi — Sentabr – Oktabr 2026' / 'NOYABR 2026 (Sikl #1)')
    plus its exact lesson dates."""
    from app.services import debt_queue

    if item.get("kind") == "legacy":
        row = item.get("row") or {}
        span = span_from_row(row)
        source = (
            spanned_months_label(span["start"], span["end"]) if span
            else debt_queue.legacy_source(row)
        )
    else:
        span = span_from_cycle(item.get("cycle") or {})
        source = str(item.get("source") or item.get("cycle_title") or "")
    label = f"{item.get('label')} — {source}" if item.get("is_old") and item.get("label") else source
    return {
        "key": str(item.get("key") or ""),
        "kind": str(item.get("kind") or ""),
        "label": label,
        "due": int(item.get("due") or 0),
        "start": fmt_date(span["start"]) if span else "",
        "end": fmt_date(span["end"]) if span else "",
        "debt_id": item.get("debt_id"),
        "cycle_title": str(item.get("cycle_title") or ""),
    }


def resolve_targets(
    items: list[dict[str, Any]],
    amount: Optional[int] = None,
    count: Optional[int] = None,
) -> dict[str, Any]:
    """
    -> {"targets": [item...], "amount": paid, "apply": to debts, "surplus": to advance}
    * count given (explicit "first N months" choice): exactly those items;
    * amount given: oldest items while money remains (the last one may be
      partial) — 425,000 with 2 open months of 425,000 -> ONLY the oldest;
    * neither: the single oldest item.
    """
    items = [i for i in items if int(i.get("due") or 0) > 0]
    if count is not None:
        targets = items[: max(0, int(count))]
        total = sum(int(i["due"]) for i in targets)
        paid = int(amount) if amount is not None else total
    elif amount is None:
        targets = items[:1]
        paid = sum(int(i["due"]) for i in targets)
        total = paid
    else:
        paid = int(amount)
        left = paid
        targets = []
        for item in items:
            if left <= 0:
                break
            targets.append(item)
            left -= min(left, int(item["due"]))
        total = sum(int(i["due"]) for i in targets)
    apply = min(paid, total)
    return {"targets": targets, "amount": paid, "apply": apply, "surplus": max(0, paid - total)}


def is_payable(student: dict[str, Any]) -> bool:
    """Studying now, or already left but still owing."""
    from app.sheets import RESERVE_GROUP_NAME

    status = str(student.get("Status") or "").strip() or "O'qiyapti"
    group = str(student.get("Guruh") or "").strip().lower()
    if status == "O'qiyapti" and group and group != RESERVE_GROUP_NAME.lower():
        return True
    return str(student.get("Qarzdor_Oylar") or "").strip().lower() not in {"", "0", "-", "—", "yo'q", "yo‘q"}


def allocate_children(entries: list[dict[str, Any]], amount: Optional[int]) -> list[dict[str, Any]]:
    """
    Splits one payment between students ({..., "items": queue views, "fee"}):
    every student's oldest month first, then everyone's 2nd month, and so on.
    What is left after all debts becomes advance, one monthly fee per student in
    turn (so each next month can be paid from it). ``amount`` None = exactly the
    oldest month of each student.
    """
    out = [{**e, "targets": [], "amount": 0, "surplus": 0} for e in entries]
    if amount is None:
        amount = sum(int(c["items"][0]["due"]) for c in out if c["items"])
    left = int(amount)
    for depth in range(max((len(c["items"]) for c in out), default=0)):
        for child in out:
            if left <= 0 or depth >= len(child["items"]):
                continue
            item = child["items"][depth]
            pay = min(left, int(item["due"]))
            child["targets"].append(item)
            child["amount"] += pay
            left -= pay
    while left > 0 and out:
        for child in out:
            part = min(left, max(1_000, int(child.get("fee") or 0)))
            child["surplus"] += part
            child["amount"] += part
            left -= part
    for child in out:
        # What this child will still owe once the receipt is confirmed.
        left = child["amount"] - child["surplus"]
        rest = []
        for item in child["items"]:
            part = min(left, int(item["due"]))
            left -= part
            if int(item["due"]) > part:
                rest.append((str(item.get("label") or ""), int(item["due"]) - part))
        child["remaining_due"] = sum(due for _label, due in rest)
        child["remaining_labels"] = [label for label, _due in rest if label]
        child["owed"] = sum(int(i["due"]) for i in child["items"])
    return [{k: v for k, v in c.items() if k not in {"items", "fee"}} for c in out]


def covers_everyone(entries: list[dict[str, Any]], amount: Optional[int]) -> bool:
    """True when nobody has to be asked whom ``amount`` is for: it pays all the
    debt, or at least the oldest month of EVERY student (a monthly fee for a
    student who owes nothing)."""
    if not amount or not entries:
        return False
    total = sum(int(i["due"]) for e in entries for i in e["items"])
    if total > 0 and amount >= total:
        return True
    one_month = sum(int(e["items"][0]["due"]) if e["items"] else int(e.get("fee") or 0) for e in entries)
    return one_month > 0 and amount >= one_month


async def student_entries(students: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every student with their unpaid queue and monthly fee."""
    from app.handlers import payments as P
    from app.services import debt_queue

    entries = []
    for student in students:
        sid = str(student.get("Talaba_ID") or "").strip()
        group_name = str(student.get("Guruh") or "").strip()
        queue = await debt_queue.load_queue(group_name, sid)
        group = await P.get_sheets_manager().a_get_group(group_name) or {}
        entries.append({
            "student_id": sid,
            "student_name": str(student.get("F.I.O.") or sid).strip(),
            "group_name": group_name,
            "items": [target_view(i) for i in queue["items"] if int(i.get("due") or 0) > 0],
            "fee": P._parse_group_fee(group),
        })
    return entries


async def manual_limit(students: list[dict[str, Any]]) -> int:
    """The largest sum that may be typed by hand for these students together."""
    from app.services import receipt_gate

    return receipt_gate.manual_limit(sum(int(e["fee"]) for e in await student_entries(students)))


async def plan_students(students: list[dict[str, Any]], amount: Optional[int]) -> list[dict[str, Any]]:
    """The children list of a receipt: what is paid for whom."""
    return allocate_children(await student_entries(students), amount)


def receipt_children(receipt: dict[str, Any]) -> list[dict[str, Any]]:
    """Every student of the receipt (one entry for an ordinary receipt)."""
    children = receipt.get("children")
    if children:
        return [dict(c) for c in children]
    return [{
        "student_id": str(receipt.get("student_id") or ""),
        "student_name": str(receipt.get("student_name") or ""),
        "group_name": str(receipt.get("group_name") or ""),
        "amount": int(receipt.get("amount") or 0),
        "surplus": int(receipt.get("surplus") or 0),
        "targets": list(receipt.get("target_items") or []),
    }]


def _allocations(targets: list[dict[str, Any]], apply: int) -> list[int]:
    left = int(apply)
    out = []
    for t in targets:
        part = min(left, int(t.get("due") or 0))
        out.append(part)
        left -= part
    return out


# ----------------------------------------------------------------------
# Caption
# ----------------------------------------------------------------------


def owner_mention() -> str:
    name = html.escape(config.CARD_OWNER_NAME or "Karta egasi")
    if config.CARD_OWNER_ID:
        return f'<a href="tg://user?id={int(config.CARD_OWNER_ID)}">{name}</a>'
    return name


def _target_lines(child: dict[str, Any], spans: bool = True) -> list[str]:
    targets = list(child.get("targets") or [])
    apply = max(0, int(child.get("amount") or 0) - int(child.get("surplus") or 0))
    out = []
    for target, part in zip(targets, _allocations(targets, apply)):
        span = (
            f" (<code>{target['start']} – {target['end']}</code>)" if spans and target.get("start") else ""
        )
        out.append(
            tx("target_line", label=html.escape(str(target.get("label") or "—")), span=span, amount=money(part))
            + (tx("target_partial") if part < int(target.get("due") or 0) else "")
        )
    return out


def script_label(text: Any, lang: str) -> str:
    """A month / debt label in the reader's script, HTML-safe."""
    from app.services.uz_script import latin_to_cyrillic

    value = str(text or "—")
    return html.escape(latin_to_cyrillic(value) if lang == "cyrl" else value)


def _months(labels: list[str], lang: str = "latn") -> str:
    if not labels:
        return ""
    shown = [script_label(x.split(" — ")[-1], lang) for x in labels[:3]]
    if len(labels) > 3:
        shown.append(f"+{len(labels) - 3}")
    return tx("after_months", lang, labels=", ".join(shown))


def _after_line(child: dict[str, Any]) -> str:
    if "remaining_due" not in child:
        return ""
    return tx(
        "after", amount=money(child["remaining_due"]),
        months=_months(list(child.get("remaining_labels") or [])),
    )


def _child_lines(children: list[dict[str, Any]], spans: bool, owed: bool = True) -> list[str]:
    out: list[str] = []
    for child in children:
        out.append(tx(
            "child",
            name=html.escape(str(child.get("student_name") or child.get("student_id") or "—")[:40]),
            group=html.escape(str(child.get("group_name") or "—")[:30]),
        ))
        body = _target_lines(child, spans)
        if int(child.get("surplus") or 0) > 0:
            body.append("• " + tx("advance", amount=money(child["surplus"])))
        body = body or [tx("child_none")]
        if owed and "owed" in child:
            body.insert(0, tx("child_owed", amount=money(child["owed"]), paid=money(child.get("amount") or 0)))
        after = _after_line(child)
        out += body + ([after] if after else [])
    return out


def build_caption(receipt: dict[str, Any], suffix: str = "", limit: int = CAPTION_LIMIT) -> str:
    children = receipt_children(receipt)
    many = len(children) > 1
    amount = int(receipt.get("amount") or 0)
    lines = [
        tx("title_many", n=len(children)) if many else tx("title"),
        *(tx(flag) for flag in ("resubmitted", "needs_check") if int(receipt.get(flag) or 0)),
        tx("owner", mention=owner_mention()),
        "",
    ]
    if not many:
        child = children[0]
        lines.append(tx("student", name=html.escape(str(child["student_name"] or child["student_id"] or "—")[:80])))
        lines.append(tx("group", group=html.escape(str(child["group_name"] or "—")[:80])))
    detected = receipt.get("detected_amount")
    if detected:
        lines.append(tx("amount", amount=money(detected)) + tx("ai_read"))
        if int(receipt.get("amount_corrected") or 0):
            lines.append(tx("corrected", amount=money(amount)))
    else:
        lines.append(tx("amount_none"))
        if amount:
            key = "assumed" if int(receipt.get("amount_assumed") or 0) else "declared"
            lines.append(tx(key, amount=money(amount)))
    if receipt.get("detected_date"):
        lines.append(
            tx("date", date=html.escape(str(receipt["detected_date"])))
            + (tx("date_old") if int(receipt.get("is_old_date") or 0) else "")
        )
    else:
        lines.append(tx("date_none"))
    lines += ["", tx("targets")]
    foot: list[str] = []
    if many:
        body = _child_lines(children, spans=True)
    else:
        body = _target_lines(children[0]) or [tx("targets_none")]
        surplus = int(children[0].get("surplus") or 0)
        if surplus > 0:
            foot.append(tx("advance", amount=money(surplus)))
        if _after_line(children[0]):
            foot.append(_after_line(children[0]))
    if many and all("remaining_due" in c for c in children):
        foot.append(tx("after_total", amount=money(sum(int(c["remaining_due"]) for c in children))))
    if receipt.get("submitted_by_name"):
        foot.append(tx("sender", name=html.escape(str(receipt["submitted_by_name"])[:60])))
    foot += ["", tx("note")]
    if suffix:
        foot += ["", suffix]
    text = "\n".join([*lines, *body, *foot])
    if many and len(text) > limit:
        # Several children: every child stays listed, only the exact dates go.
        body = _child_lines(children, spans=False)
        text = "\n".join([*lines, *body, *foot])
        if len(text) > limit:
            body = _child_lines(children, spans=False, owed=False)
            text = "\n".join([*lines, *body, *foot])
    # Still too long for a caption: the last lines collapse into "… va yana N".
    shown = len(body)
    while shown > 0 and len(text) > limit:
        shown -= 1
        more = tx("lines_more" if many else "targets_more", n=len(body) - shown)
        text = "\n".join([*lines, *body[:shown], more, *foot])
    return text


def decision_kb(receipt_id: int, family: int = 0) -> Any:
    """✅ / ❌, plus the family button when the receipt's student has siblings."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    rows = [[
        InlineKeyboardButton(text=tx("btn_ok"), callback_data=f"pay_ok:{int(receipt_id)}"),
        InlineKeyboardButton(text=tx("btn_no"), callback_data=f"pay_no:{int(receipt_id)}"),
    ]]
    if family > 1:
        rows.append([InlineKeyboardButton(text=tx("btn_kin", n=family), callback_data=f"rcpt:kin:{int(receipt_id)}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ----------------------------------------------------------------------
# 👨‍👩‍👧‍👦 Whom a waiting receipt pays (Admin / card owner, before ✅)
# ----------------------------------------------------------------------


async def receipt_family(receipt: dict[str, Any]) -> list[dict[str, Any]]:
    """The students of the receipt and their siblings, ordered by ID."""
    from app.services import family_group
    from app.sheets import get_sheets_manager

    students = []
    for child in receipt_children(receipt):
        row = await get_sheets_manager().a_get_student_by_id(str(child["student_id"])) or {}
        students.append({
            **row, "Talaba_ID": str(child["student_id"]),
            "Guruh": str(row.get("Guruh") or child.get("group_name") or ""),
            "F.I.O.": str(row.get("F.I.O.") or child.get("student_name") or child["student_id"]),
        })
    return await family_group.family_of(students)


async def review_kb(receipt: dict[str, Any]) -> Any:
    try:
        family = len(await receipt_family(receipt))
    except Exception:
        logger.warning("[RECEIPT] #%s family unknown", receipt.get("id"), exc_info=True)
        family = 0
    return decision_kb(int(receipt["id"]), family)


def family_kb(receipt: dict[str, Any], family: list[dict[str, Any]]) -> Any:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    rid = int(receipt["id"])
    chosen = {str(c["student_id"]) for c in receipt_children(receipt)}
    rows = []
    for student in family:
        sid = str(student["Talaba_ID"])
        mark = "✅" if sid in chosen else "⬜"
        label = f"{mark} {str(student.get('F.I.O.') or sid)[:30]} ({str(student.get('Guruh') or '—')[:20]})"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"rcpt:kin:{rid}:{sid}")])
    rows.append([InlineKeyboardButton(text=tx("btn_kin", n=len(family)), callback_data=f"rcpt:kin:{rid}:*")])
    rows.append([
        InlineKeyboardButton(text=tx("btn_confirm"), callback_data=f"pay_ok:{rid}"),
        InlineKeyboardButton(text=tx("btn_no"), callback_data=f"pay_no:{rid}"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def refresh_review(bot: Any, receipt: dict[str, Any], kb: Any, pressed: Any = None) -> None:
    """Redraws the posted receipt, and the copy the button was pressed on."""
    await _edit_log_message(bot, receipt, "", kb)
    if pressed is None or int(pressed.message_id) == int(receipt.get("log_message_id") or 0):
        return
    try:
        if pressed.photo or pressed.document:
            await pressed.edit_caption(caption=build_caption(receipt), reply_markup=kb, parse_mode="HTML")
        else:
            await pressed.edit_text(
                build_caption(receipt, limit=TEXT_LIMIT), reply_markup=kb, parse_mode="HTML"
            )
    except Exception:
        logger.debug("[RECEIPT] #%s copy not redrawn", receipt.get("id"), exc_info=True)


async def set_receipt_family(receipt_id: int, toggle: str = "") -> dict[str, Any]:
    """
    ``toggle``: a student ID adds / removes that student, "*" takes the whole
    family, "" changes nothing. The receipt's sum is split again over the chosen
    ones, oldest months first. Nothing is paid here.
    -> {"ok", "reason": already | kin_min, "receipt", "family"}
    """
    receipt = await database.get_payment_receipt(receipt_id) or {}
    stored = list(receipt.get("children") or [])
    children = receipt_children(receipt)
    if receipt.get("status") != "pending" or any("applied" in c for c in children):
        return {"ok": False, "reason": "already"}
    family = await receipt_family(receipt)
    chosen = {str(c["student_id"]) for c in children}
    wanted = set(chosen)
    if toggle == "*":
        wanted = {str(s["Talaba_ID"]) for s in family}
    elif toggle and any(str(s["Talaba_ID"]) == toggle for s in family):
        wanted ^= {toggle}
    if not wanted:
        return {"ok": False, "reason": "kin_min"}
    if wanted != chosen:
        picked = [s for s in family if str(s["Talaba_ID"]) in wanted]
        plan = await plan_students(picked, int(receipt.get("amount") or 0))
        if not await database.set_receipt_children(receipt_id, plan, stored):
            return {"ok": False, "reason": "already"}
        receipt = await database.get_payment_receipt(receipt_id) or {}
        logger.info("[RECEIPT] #%s now pays %s student(s)", receipt_id, len(plan))
    return {"ok": True, "receipt": receipt, "family": family}


# ----------------------------------------------------------------------
# Submit + post
# ----------------------------------------------------------------------


def log_destination() -> tuple[Optional[int], Optional[int]]:
    """(chat_id, thread_id): the Cheklar topic, else the card owner / main admin DM."""
    if config.PAYMENT_LOG_CHAT_ID and config.PAYMENT_LOG_AUTO_SEND:
        # The "General" topic (id 1) is addressed WITHOUT message_thread_id.
        thread = config.PAYMENT_LOG_THREAD_ID
        return int(config.PAYMENT_LOG_CHAT_ID), thread if thread != 1 else None
    fallback = config.CARD_OWNER_ID or config.MAIN_ADMIN_ID
    return (int(fallback), None) if fallback else (None, None)


def error_reason(exc: BaseException) -> str:
    """Exact Telegram reason: "TelegramBadRequest: Bad Request: message thread not found"."""
    detail = str(getattr(exc, "message", "") or exc)
    return f"{type(exc).__name__}: {detail}"[:500]


def _error_hint(reason: str) -> str:
    low = reason.lower()
    if "thread not found" in low or "topic" in low:
        key = "hint_thread"
    elif "not enough rights" in low or "have no rights" in low or "chat_send_" in low:
        key = "hint_rights"
    elif "chat not found" in low:
        key = "hint_chat"
    elif "forbidden" in low:
        key = "hint_kicked"
    else:
        return ""
    return tx("hint", text=tx(key))


def log_config_text() -> str:
    return tx(
        "log_config",
        chat=config.PAYMENT_LOG_CHAT_ID or tx("not_set"),
        thread=config.PAYMENT_LOG_THREAD_ID or tx("not_set"),
    )


async def notify_post_failure(bot: Any, receipt: dict[str, Any], reason: str, chat_id: Optional[int]) -> int:
    """DMs every Admin why the receipt was not posted, with a 🔄 retry button."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    if bot is None:
        return 0
    cfg = log_config_text()
    if chat_id is not None and chat_id != config.PAYMENT_LOG_CHAT_ID:
        cfg += tx("log_config_dm", chat=chat_id)
    text = tx(
        "post_failed",
        id=receipt.get("id"),
        name=html.escape(str(receipt.get("student_name") or receipt.get("student_id") or "—")),
        reason=html.escape(reason),
        config=cfg,
        hint=_error_hint(reason),
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=tx("btn_resend"), callback_data=f"rcpt:resend:{int(receipt['id'])}")
    ]])
    sent = 0
    for admin_id in dict.fromkeys(config.ADMIN_IDS):
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML", reply_markup=kb)
            sent += 1
        except Exception:
            logger.warning("[RECEIPT] post-failure notice to %s failed", admin_id, exc_info=True)
    return sent


async def post_receipt(bot: Any, receipt: dict[str, Any]) -> Optional[int]:
    """Posts the receipt (photo / PDF + caption + 2 buttons in ONE message; plain
    text only when no file is attached). Returns the message id, or None after
    telling every Admin the exact reason."""
    chat_id, thread_id = log_destination()
    if bot is None or chat_id is None:
        logger.warning("[RECEIPT] #%s: no destination configured", receipt.get("id"))
        await notify_post_failure(bot, receipt, tx("no_destination"), None)
        return None
    extra: dict[str, Any] = {"reply_markup": await review_kb(receipt), "parse_mode": "HTML"}
    if thread_id:
        extra["message_thread_id"] = int(thread_id)
    file_id = str(receipt.get("receipt_file_id") or "")
    kind = str(receipt.get("receipt_file_type") or "")
    is_media = bool(file_id) and kind in {"photo", "document"}
    try:
        if is_media and kind == "photo":
            msg = await bot.send_photo(chat_id, photo=file_id, caption=build_caption(receipt), **extra)
        elif is_media:
            msg = await bot.send_document(chat_id, document=file_id, caption=build_caption(receipt), **extra)
        else:
            msg = await bot.send_message(
                chat_id, build_caption(receipt, limit=TEXT_LIMIT), disable_web_page_preview=True, **extra
            )
    except TelegramAPIError as exc:
        logger.warning("[RECEIPT] #%s post failed: %s", receipt.get("id"), exc)
        await notify_post_failure(bot, receipt, error_reason(exc), chat_id)
        return None
    except Exception as exc:
        logger.exception("[RECEIPT] #%s post crashed", receipt.get("id"))
        await notify_post_failure(bot, receipt, error_reason(exc), chat_id)
        return None
    message_id = int(getattr(msg, "message_id", 0) or 0)
    await database.set_receipt_log_message(int(receipt["id"]), int(chat_id), message_id, is_media)
    receipt.update(log_chat_id=int(chat_id), log_message_id=message_id, log_is_media=1 if is_media else 0)
    return message_id


async def test_log_destination(bot: Any) -> tuple[bool, str]:
    """/test_check_log: a tiny text to the Cheklar topic -> (ok, report for the Admin)."""
    cfg = log_config_text()
    if not config.PAYMENT_LOG_CHAT_ID:
        reason = f"PAYMENT_LOG_CHAT_ID {tx('not_set')}"
        return False, tx("test_fail", reason=reason, config=cfg, hint="")
    thread = config.PAYMENT_LOG_THREAD_ID
    extra = {"message_thread_id": int(thread)} if thread and thread != 1 else {}
    try:
        await bot.send_message(int(config.PAYMENT_LOG_CHAT_ID), tx("test_text"), **extra)
    except Exception as exc:
        logger.warning("[RECEIPT] /test_check_log failed: %s", exc)
        reason = error_reason(exc)
        return False, tx("test_fail", reason=html.escape(reason), config=cfg, hint=_error_hint(reason))
    report = tx("test_ok", config=cfg)
    if not config.PAYMENT_LOG_AUTO_SEND:
        report += tx("test_auto_off")
    if not config.CARD_OWNER_ID:
        report += tx("no_owner_warn")
    return True, report


# Receipts being posted right now: a second identical submission must not post too.
_POSTING: set[int] = set()
_STORE_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _store_lock() -> asyncio.Lock:
    """One lock per event loop (asyncio locks cannot be shared between loops)."""
    return _STORE_LOCKS.setdefault(asyncio.get_running_loop(), asyncio.Lock())


def _undelivered_twin(receipt: dict[str, Any], student_ids: set[str]) -> bool:
    """An identical receipt whose Cheklar post failed: sending again retries it.
    Without ``student_ids`` (nobody is chosen yet) any undelivered one passes."""
    return (
        receipt.get("status") == "pending"
        and not receipt.get("log_message_id")
        and int(receipt.get("id") or 0) not in _POSTING
        and (not student_ids or {c["student_id"] for c in receipt_children(receipt)} == student_ids)
    )


async def find_duplicate(
    student_ids: list[str], detected: dict[str, Any], file_unique_id: str = ""
) -> Optional[dict[str, Any]]:
    """The already sent receipt this one repeats, or None."""
    twin = await database.find_duplicate_receipt(
        student_ids,
        detected.get("detected_amount"),
        str(detected.get("detected_date") or ""),
        str(detected.get("payment_code") or ""),
        file_unique_id,
    )
    return None if twin is None or _undelivered_twin(twin, set(student_ids)) else twin


async def submit_children(
    bot: Any,
    *,
    children: list[dict[str, Any]],
    detected: dict[str, Any],
    file_id: str,
    file_type: str,
    file_unique_id: str = "",
    submitted_by: int = 0,
    submitted_by_name: str = "",
    amount_assumed: bool = False,
) -> dict[str, Any]:
    """Stores ONE pending receipt for 1..N students and posts ONE message.
    A repeated receipt is neither stored nor posted: {"duplicate": True, ...}."""
    # One store at a time: a second copy must not see this one as stored but not
    # yet marked "being posted", or it would take it for a failed post and repost.
    async with _store_lock():
        receipt = await database.create_payment_receipt(
            children[0]["student_id"],
            sum(int(c["amount"]) for c in children),
            student_name=", ".join(c["student_name"] for c in children),
            group_name=", ".join(dict.fromkeys(c["group_name"] for c in children)),
            detected_amount=detected.get("detected_amount"),
            detected_date=str(detected.get("detected_date") or ""),
            is_old_date=bool(detected.get("is_old_date")),
            payment_code=str(detected.get("payment_code") or ""),
            receipt_file_id=file_id,
            receipt_file_type=file_type,
            file_unique_id=file_unique_id,
            target_items=[t for c in children for t in c["targets"]],
            surplus=sum(int(c["surplus"]) for c in children),
            children=children,
            amount_assumed=amount_assumed,
            needs_check=bool(detected.get("needs_check")),
            submitted_by=int(submitted_by or 0),
            submitted_by_name=submitted_by_name,
            reject_duplicates=True,
        )
        receipt_id = int(receipt["id"])
        if receipt.get("duplicate"):
            if not _undelivered_twin(receipt, {c["student_id"] for c in children}):
                logger.info("[RECEIPT] duplicate of #%s refused (by %s)", receipt_id, submitted_by)
                return receipt
            receipt.pop("duplicate")
        _POSTING.add(receipt_id)  # before the next copy is looked at
    logger.info(
        "[RECEIPT] #%s %s: %s so'm, %s student(s), surplus %s",
        receipt_id, receipt.get("student_id"), receipt.get("amount"), len(children), receipt.get("surplus"),
    )
    try:
        await post_receipt(bot, receipt)
    finally:
        _POSTING.discard(receipt_id)
    return receipt


async def submit_receipt(
    bot: Any,
    *,
    student: dict[str, Any],
    group_name: str,
    plan: dict[str, Any],
    detected: dict[str, Any],
    file_id: str,
    file_type: str,
    submitted_by: int,
    submitted_by_name: str = "",
    file_unique_id: str = "",
    amount_assumed: bool = False,
) -> dict[str, Any]:
    """One student with explicitly chosen months (staff / «📎 Chek biriktirish»)."""
    targets = [
        dict(i) if "start" in i and "row" not in i and "cycle" not in i else target_view(i)
        for i in plan.get("targets") or []
    ]
    sid = str(student.get("Talaba_ID") or "").strip()
    child = {
        "student_id": sid,
        "student_name": str(student.get("F.I.O.") or sid).strip(),
        "group_name": group_name,
        "targets": targets,
        "amount": int(plan.get("amount") or 0),
        "surplus": int(plan.get("surplus") or 0),
    }
    return await submit_children(
        bot, children=[child], detected=detected, file_id=file_id, file_type=file_type,
        file_unique_id=file_unique_id, submitted_by=submitted_by,
        submitted_by_name=submitted_by_name, amount_assumed=amount_assumed,
    )


# ----------------------------------------------------------------------
# Decision (✅ Pul tushdi / ❌ Pul tushmadi)
# ----------------------------------------------------------------------


def can_decide(user_id: int) -> bool:
    """ONLY the configured card owner. Admins have no bypass."""
    return bool(config.CARD_OWNER_ID) and int(user_id) == int(config.CARD_OWNER_ID)


def denied_text() -> str:
    if not config.CARD_OWNER_ID:
        return tx("no_owner")
    return tx("denied", owner=str(config.CARD_OWNER_NAME)[:80])


async def _edit_log_message(bot: Any, receipt: dict[str, Any], suffix: str, kb: Any = None) -> None:
    """Edits the posted receipt in place. A decided receipt (no ``kb``) loses its
    buttons even when the caption itself cannot be changed."""
    chat_id = int(receipt.get("log_chat_id") or 0)
    message_id = int(receipt.get("log_message_id") or 0)
    if bot is None or not chat_id or not message_id:
        return
    try:
        if int(receipt.get("log_is_media") or 0):
            await bot.edit_message_caption(
                chat_id=chat_id, message_id=message_id,
                caption=build_caption(receipt, suffix=suffix), parse_mode="HTML", reply_markup=kb,
            )
        else:
            await bot.edit_message_text(
                build_caption(receipt, suffix=suffix, limit=TEXT_LIMIT),
                chat_id=chat_id, message_id=message_id, parse_mode="HTML", reply_markup=kb,
                disable_web_page_preview=True,
            )
    except Exception:
        logger.warning("[RECEIPT] #%s log message edit failed", receipt.get("id"), exc_info=True)
        if kb is not None:
            return
        try:
            await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)
        except Exception:
            logger.warning("[RECEIPT] #%s buttons could not be removed", receipt.get("id"), exc_info=True)


async def _remove_log_message(bot: Any, receipt: dict[str, Any], suffix: str) -> bool:
    """Deletes a rejected receipt from the Cheklar topic; True when it is gone.
    When Telegram refuses (older than 48 hours, no right to delete), the message
    is marked rejected without buttons and the Admins are told in private."""
    from app.services import receipt_gate

    chat_id = int(receipt.get("log_chat_id") or 0)
    message_id = int(receipt.get("log_message_id") or 0)
    if bot is None or not chat_id or not message_id:
        return True  # it was never posted
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
        return True
    except Exception as exc:
        reason = error_reason(exc)
        if "message to delete not found" in reason.lower():
            return True  # somebody removed it by hand
        logger.warning("[RECEIPT] #%s could not be deleted from the topic: %s", receipt.get("id"), reason)
    await _edit_log_message(bot, receipt, suffix)
    await receipt_gate.alert_admins(bot, tx("delete_failed", id=receipt.get("id"), reason=html.escape(reason)))
    return False


def _family_chats(student: dict[str, Any]) -> list[int]:
    out: list[int] = []
    for col in ("Talaba_Chat_ID", "Otasi_Chat_ID", "Onasi_Chat_ID", "OtaOna_Chat_ID"):
        try:
            cid = int(str(student.get(col) or "").strip())
        except ValueError:
            continue
        if cid > 0 and cid not in out:
            out.append(cid)
    return out


async def _notify_family(bot: Any, student: dict[str, Any], key: str, **kw: Any) -> int:
    sent = 0
    for cid in _family_chats(student):
        try:
            lang = await database.get_user_lang(cid)
            await bot.send_message(cid, tx(key, lang, **kw), parse_mode="HTML")
            sent += 1
        except Exception:
            logger.warning("[RECEIPT] family notice %s to %s failed", key, cid, exc_info=True)
    return sent


async def _current_targets(child: dict[str, Any]) -> tuple[int, int, bool]:
    """(max_items, due sum, dates missing?): the child's stored targets that are
    still the unpaid head of the queue (earlier ones may have been paid meanwhile)."""
    from app.services import debt_queue

    keys = [str(t.get("key") or "") for t in child.get("targets") or []]
    if not keys:
        return 0, 0, False
    queue = await debt_queue.load_queue(str(child.get("group_name") or ""), str(child.get("student_id") or ""))
    items = []
    for item in queue["items"]:
        if item["key"] not in keys:
            break
        items.append(item)
    due = sum(int(i["due"]) for i in items)
    undated = debt_queue.first_undated_legacy(items, min(int(child.get("amount") or 0), due))
    return len(items), due, undated is not None


async def _notify_dates_missing(bot: Any, receipt_id: int, child: dict[str, Any]) -> None:
    text = tx("admin_dates", id=receipt_id, name=html.escape(str(child.get("student_name") or child["student_id"])))
    for admin_id in dict.fromkeys(config.ADMIN_IDS):
        try:
            await bot.send_message(admin_id, text)
        except Exception:
            logger.warning("[RECEIPT] admin dates notice failed", exc_info=True)


async def _notify_advance(bot: Any, child: dict[str, Any]) -> None:
    if bot is None:
        return
    try:
        from app.sheets import get_sheets_manager

        student = await get_sheets_manager().a_get_student_by_id(child["student_id"]) or {}
    except Exception:
        logger.warning("[RECEIPT] advance notice: student lookup failed", exc_info=True)
        student = {}
    await _notify_family(
        bot, student, "advance_note",
        name=html.escape(str(child.get("student_name") or child["student_id"])),
        added=money(child["surplus"]), balance=money(child["balance"]),
    )


async def _refresh_remaining(children: list[dict[str, Any]]) -> None:
    """The exact debt each child has now, after the payment was written."""
    from app.services import debt_queue

    for child in children:
        try:
            queue = await debt_queue.load_queue(str(child.get("group_name") or ""), str(child["student_id"]))
            items = [i for i in queue["items"] if int(i.get("due") or 0) > 0]
            child["remaining_due"] = sum(int(i["due"]) for i in items)
            child["remaining_labels"] = [target_view(i)["label"] for i in items]
        except Exception:
            logger.warning("[RECEIPT] remaining debt of %s unknown", child.get("student_id"), exc_info=True)
            child.pop("remaining_due", None)


def confirmation_summary(
    receipt: dict[str, Any], children: list[dict[str, Any]], lang: str, header: str = "submitter_ok"
) -> str:
    """Confirmed amount, the closed months and the exact remaining debt."""
    lines = [tx(
        header, lang,
        name=html.escape(str(receipt.get("student_name") or "")),
        amount=money(receipt.get("amount"), lang),
    ), ""]
    closed = []
    for child in children:
        name = f"{html.escape(str(child.get('student_name') or ''))}: " if len(children) > 1 else ""
        targets = list(child.get("targets") or [])
        for target, part in zip(targets, _allocations(targets, int(child.get("applied") or 0))):
            if part <= 0:
                continue
            partial = tx("target_partial", lang) if part < int(target.get("due") or 0) else ""
            closed.append(tx(
                "closed_line", lang, name=name,
                label=script_label(target.get("label"), lang), amount=money(part, lang),
            ) + partial)
        if int(child.get("surplus") or 0) > 0:
            closed.append(tx("closed_advance", lang, amount=money(child["surplus"], lang)))
    if closed:
        lines += [tx("closed_title", lang), *closed, ""]
    if all("remaining_due" in c for c in children):
        left = sum(int(c["remaining_due"]) for c in children)
        labels = list(dict.fromkeys(x for c in children for x in c.get("remaining_labels") or []))
        lines.append(
            tx("debt_left", lang, amount=money(left, lang), months=_months(labels, lang))
            if left > 0 else tx("debt_clear", lang)
        )
    return "\n".join(lines).strip()


async def _notify_submitter(bot: Any, receipt: dict[str, Any], children: list[dict[str, Any]], actor_id: int) -> None:
    """Whoever sent the receipt is told what it paid and what is still owed."""
    uid = int(receipt.get("submitted_by") or 0)
    if bot is None or not uid or uid == int(actor_id):
        return
    try:
        lang = await database.get_user_lang(uid)
        await bot.send_message(uid, confirmation_summary(receipt, children, lang), parse_mode="HTML")
    except Exception:
        logger.warning("[RECEIPT] submitter notice to %s failed", uid, exc_info=True)


async def _notify_submitter_rejected(
    bot: Any, receipt: dict[str, Any], children: list[dict[str, Any]], actor_id: int
) -> bool:
    """❌ to whoever sent the receipt (any role), in their language. The card owner
    who pressed the button and the admins (own notice) are not told twice."""
    uid = int(receipt.get("submitted_by") or 0)
    if bot is None or not uid or uid in {int(actor_id), *(int(a) for a in config.ADMIN_IDS)}:
        return False
    names = [str(c.get("student_name") or c["student_id"]) for c in children]
    try:
        text = tx(
            "submitter_no", await database.get_user_lang(uid),
            id=receipt.get("id"),
            name=html.escape(", ".join(dict.fromkeys(names)) or "—"),
            amount=money(receipt.get("detected_amount") or receipt.get("amount")),
        )
        await bot.send_message(uid, text, parse_mode="HTML")
        return True
    except Exception:
        logger.warning("[RECEIPT] reject notice to submitter %s failed", uid, exc_info=True)
        return False


class _QuietBot:
    """The bot, minus the per-student notices to the given chats: the parents of
    a family receipt get one summary instead."""

    def __init__(self, bot: Any, muted: set[int]) -> None:
        self._bot, self._muted = bot, muted

    def __getattr__(self, name: str) -> Any:
        return getattr(self._bot, name)

    async def send_message(self, chat_id: Any = None, text: Any = None, *args: Any, **kwargs: Any) -> Any:
        try:
            muted = int(chat_id) in self._muted
        except (TypeError, ValueError):
            muted = False
        if muted:
            return None
        return await self._bot.send_message(chat_id, text, *args, **kwargs)


async def _family_recipients(
    children: list[dict[str, Any]], submitter: int
) -> dict[int, list[dict[str, Any]]]:
    """Parent chat -> the children of this receipt that are theirs (siblings
    known only by phone included). Whoever sent the receipt sees all of them."""
    from app.services import family_group
    from app.sheets import get_sheets_manager

    links = await database.list_family_link_pairs(family_group.PARENT_RELATIONS)
    direct: dict[int, set[str]] = {}
    keys: dict[str, set[str]] = {}
    own_chats: set[int] = set()
    for child in children:
        sid = str(child["student_id"])
        row = await get_sheets_manager().a_get_student_by_id(sid) or {}
        try:
            own_chats.add(int(str(row.get("Talaba_Chat_ID") or "").strip()))
        except ValueError:
            pass
        parents = family_group.chat_keys(row) | {target for linked, target in links if linked == sid}
        for chat in parents:
            direct.setdefault(chat, set()).add(sid)
        keys[sid] = family_group.phone_keys(row) | {str(c) for c in family_group.chat_keys(row)}
    out: dict[int, list[dict[str, Any]]] = {}
    for chat, sids in direct.items():
        if chat in own_chats:
            continue
        shared = set().union(*(keys[s] for s in sids))
        mine = [
            c for c in children
            if chat == submitter or str(c["student_id"]) in sids or keys[str(c["student_id"])] & shared
        ]
        out[chat] = mine
    return out


async def _notify_parents(
    bot: Any, receipt: dict[str, Any], recipients: dict[int, list[dict[str, Any]]], actor_id: int
) -> None:
    """One summary per parent of a family receipt."""
    if bot is None:
        return
    for chat_id, children in recipients.items():
        if chat_id == int(actor_id):
            continue
        try:
            lang = await database.get_user_lang(chat_id)
            own = {
                **receipt,
                "student_name": ", ".join(str(c.get("student_name") or c["student_id"]) for c in children),
                "amount": sum(int(c.get("amount") or 0) for c in children),
            }
            header = "submitter_ok" if chat_id == int(receipt.get("submitted_by") or 0) else "family_ok"
            text = clean_cycle_labels(confirmation_summary(own, children, lang, header=header))
            await bot.send_message(chat_id, f"{text}\n\n{tx('signature', lang)}", parse_mode="HTML")
        except Exception:
            logger.warning("[RECEIPT] family summary to %s failed", chat_id, exc_info=True)


async def confirm_receipt(bot: Any, receipt_id: int, actor_id: int, actor_name: str) -> dict[str, Any]:
    """
    ✅ Pul tushdi (card owner only): pays ONLY the receipt's targets of every
    child, surplus -> advance. Idempotent. All children are checked before the
    first one is paid; each paid child is saved, so after an error the next
    press continues with the remaining ones.
    """
    from app.handlers import payments as P
    from app.services import debt_queue, payment_history

    if not can_decide(actor_id):
        return {"ok": False, "reason": "denied"}
    if not await database.transition_receipt_status(receipt_id, "pending", "processing", actor_id, actor_name):
        return {"ok": False, "reason": "already"}
    receipt = await database.get_payment_receipt(receipt_id) or {}
    children = receipt_children(receipt)
    role = config.CARD_OWNER_NAME or "Karta egasi"
    settlement: dict[str, Any] = {}
    reason = ""
    recipients: dict[int, list[dict[str, Any]]] = {}
    notices = bot
    if len(children) > 1 and bot is not None:
        try:
            recipients = await _family_recipients(children, int(receipt.get("submitted_by") or 0))
            notices = _QuietBot(bot, set(recipients))
        except Exception:
            logger.warning("[RECEIPT] #%s family recipients unknown", receipt_id, exc_info=True)
    try:
        for child in children:
            if "applied" not in child and (await _current_targets(child))[2]:
                await database.transition_receipt_status(receipt_id, "processing", "pending")
                await _notify_dates_missing(bot, receipt_id, child)
                return {"ok": False, "reason": "dates_missing"}
        for child in children:
            if child.get("done"):
                continue
            sid, amount = str(child["student_id"]), int(child.get("amount") or 0)
            if "applied" not in child:
                applied = 0
                max_items, due, _undated = await _current_targets(child)
                to_apply = min(amount, due)
                if max_items and to_apply > 0:
                    with P.trusted_payment_actor(actor_id, role), payment_history.operation(
                        f"r{receipt_id}:{sid}", receipt_id
                    ):
                        settlement = await debt_queue.settle_fifo(
                            notices, actor_id, actor_name, str(child["group_name"]), sid, to_apply,
                            max_items=max_items, actor_role=role,
                        )
                    if not settlement.get("ok") and settlement.get("reason") != "no_debt":
                        reason = str(settlement.get("reason") or "failed")
                        break
                    applied = int(settlement.get("applied") or 0)
                child["applied"] = applied
                child["surplus"] = max(0, amount - applied)
                await database.save_receipt_children(receipt_id, children)
            if child["surplus"] > 0:
                child["balance"] = await database.add_advance_balance(sid, child["surplus"])
            else:
                child["balance"] = await database.get_advance_balance(sid)
            child["done"] = True
            await database.save_receipt_children(receipt_id, children)
            if child["surplus"] > 0:
                await _notify_advance(notices, child)
    except Exception:
        logger.exception("[RECEIPT] #%s settlement crashed", receipt_id)
        reason = "failed"
    if reason:
        await database.transition_receipt_status(receipt_id, "processing", "pending")
        logger.warning(
            "[RECEIPT] #%s stopped (%s): %s of %s student(s) paid",
            receipt_id, reason, sum(1 for c in children if c.get("done")), len(children),
        )
        done = sum(1 for c in children if c.get("done"))
        return {"ok": False, "reason": "partial" if done else reason, "done": done, "total": len(children)}

    applied = sum(int(c["applied"]) for c in children)
    surplus = sum(int(c["surplus"]) for c in children)
    balance = int(children[0]["balance"])
    when = now_tashkent().strftime("%d.%m.%Y %H:%M")
    await database.transition_receipt_status(
        receipt_id, "processing", "confirmed", actor_id, actor_name,
        result=json.dumps({"applied": applied, "surplus": surplus, "balance": balance}),
    )
    await _refresh_remaining(children)
    receipt["children"] = children
    await _edit_log_message(bot, receipt, tx("done_ok", actor=html.escape(actor_name or str(actor_id)), when=when))
    if int(receipt.get("submitted_by") or 0) not in recipients:
        await _notify_submitter(bot, receipt, children, actor_id)
    await _notify_parents(bot, receipt, recipients, actor_id)
    logger.info("[RECEIPT] #%s confirmed by %s: applied %s, advance +%s", receipt_id, actor_id, applied, surplus)
    return {"ok": True, "applied": applied, "surplus": surplus, "balance": balance, "settlement": settlement}


async def change_amount(bot: Any, receipt_id: int, amount: int, actor_id: int) -> dict[str, Any]:
    """
    ✏️ The card owner corrects the amount of a waiting receipt: the same
    students, their oldest months first, recalculated from today's debts.
    reason: denied | already (decided, half-way confirmed or changed meanwhile) |
    too_big (above ``manual_limit``).
    """
    from app.sheets import get_sheets_manager

    if not can_decide(actor_id):
        return {"ok": False, "reason": "denied"}
    receipt = await database.get_payment_receipt(receipt_id) or {}
    stored = list(receipt.get("children") or [])
    children = receipt_children(receipt)
    if receipt.get("status") != "pending" or int(amount) <= 0 or any("applied" in c for c in children):
        return {"ok": False, "reason": "already"}
    students = []
    for child in children:
        row = await get_sheets_manager().a_get_student_by_id(str(child["student_id"])) or {}
        students.append({
            **row, "Talaba_ID": child["student_id"], "Guruh": child["group_name"],
            "F.I.O.": child["student_name"] or row.get("F.I.O."),
        })
    limit = await manual_limit(students)
    if int(amount) > limit:
        return {"ok": False, "reason": "too_big", "limit": limit}
    plan = await plan_students(students, int(amount))
    if not await database.set_receipt_amount(receipt_id, plan, stored):
        return {"ok": False, "reason": "already"}
    receipt = await database.get_payment_receipt(receipt_id) or {}
    await _edit_log_message(bot, receipt, "", await review_kb(receipt))
    logger.info("[RECEIPT] #%s amount corrected to %s by %s", receipt_id, amount, actor_id)
    return {"ok": True, "receipt": receipt}


async def reject_receipt(bot: Any, receipt_id: int, actor_id: int, actor_name: str) -> dict[str, Any]:
    """❌ Pul tushmadi (card owner only): nothing is paid, the receipt leaves the
    Cheklar topic, and the Admins and the sender are told in private."""
    if not can_decide(actor_id):
        return {"ok": False, "reason": "denied"}
    current = await database.get_payment_receipt(receipt_id) or {}
    children = receipt_children(current)
    done = sum(1 for c in children if "applied" in c)
    if done and current.get("status") == "pending":
        # A confirmation stopped half-way: money is already written for someone.
        return {"ok": False, "reason": "partial", "done": done, "total": len(children)}
    if not await database.transition_receipt_status(receipt_id, "pending", "rejected", actor_id, actor_name):
        return {"ok": False, "reason": "already"}
    receipt = await database.get_payment_receipt(receipt_id) or {}
    when = now_tashkent().strftime("%d.%m.%Y %H:%M")
    actor = html.escape(actor_name or str(actor_id))
    deleted = await _remove_log_message(bot, receipt, tx("done_no", actor=actor, when=when))
    detected = receipt.get("detected_amount")
    targets = ", ".join(
        html.escape(str(t.get("label") or "")) for t in receipt.get("target_items") or []
    ) or "—"
    text = tx(
        "admin_rejected",
        id=receipt_id,
        name=html.escape(str(receipt.get("student_name") or receipt.get("student_id") or "")),
        group=html.escape(str(receipt.get("group_name") or "—")),
        amount=money(detected) if detected else money(receipt.get("amount")),
        targets=targets,
        actor=actor,
        when=when,
    )
    sent = 0
    for admin_id in dict.fromkeys(config.ADMIN_IDS):
        if bot is None or int(admin_id) == int(actor_id):
            continue
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML")
            sent += 1
        except Exception:
            logger.warning("[RECEIPT] admin reject notice to %s failed", admin_id, exc_info=True)
    told = await _notify_submitter_rejected(bot, receipt, children, actor_id)
    logger.info("[RECEIPT] #%s rejected by %s (%d admin DM, sender told: %s)", receipt_id, actor_id, sent, told)
    return {"ok": True, "deleted": deleted, "admins_notified": sent, "submitter_notified": told}


# ----------------------------------------------------------------------
# 💰 Advance -> new cycle (1st lesson charge)
# ----------------------------------------------------------------------


async def apply_advance_on_new_cycle(
    bot: Any, group_name: str, cycle_title: str, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """
    For every student just charged for the new cycle whose advance covers the
    fee: deduct it, pay the month through the normal engine (Sheets + SQLite,
    oldest first) and send "Avans hisobidan to'landi. Qoldiq avans: …".
    """
    from app.handlers import payments as P
    from app.services import debt_queue

    paid: list[dict[str, Any]] = []
    for it in items or []:
        student = it.get("student") or {}
        sid = str(student.get("Talaba_ID") or "").strip()
        fee = int(it.get("amount") or 0)
        if not sid or fee <= 0:
            continue
        try:
            if await database.get_advance_balance(sid) < fee:
                continue
            remaining = await database.take_advance_balance(sid, fee)
            if remaining is None:
                continue
            with P.trusted_payment_actor(SYSTEM_ACTOR_ID, ADVANCE_ACTOR_NAME):
                res = await debt_queue.settle_fifo(
                    bot, SYSTEM_ACTOR_ID, ADVANCE_ACTOR_NAME, group_name, sid, fee,
                    actor_role=ADVANCE_ACTOR_NAME,
                )
            applied = int(res.get("applied") or 0) if res.get("ok") else 0
            paid_label = ", ".join(
                str(x.get("period_label") or x.get("source") or "") for x in res.get("settlements") or []
            ) or cycle_title
            if applied < fee:
                remaining = await database.add_advance_balance(sid, fee - applied)
            if applied <= 0:
                logger.warning("[ADVANCE] %s: not applied (%s)", sid, res.get("reason"))
                continue
        except Exception:
            logger.exception("[ADVANCE] %s auto-payment failed", sid)
            continue
        await _notify_family(
            bot, student, "advance_paid",
            name=html.escape(str(student.get("F.I.O.") or sid)),
            group=html.escape(group_name),
            cycle=html.escape(paid_label),
            amount=money(applied),
            remaining=money(remaining),
        )
        paid.append({"student_id": sid, "amount": applied, "remaining": remaining})
        logger.info("[ADVANCE] %s %r paid %s from advance, left %s", sid, cycle_title, applied, remaining)
    return paid


__all__ = [
    "apply_advance_on_new_cycle",
    "allocate_children",
    "build_caption",
    "can_decide",
    "confirm_receipt",
    "confirmation_summary",
    "covers_everyone",
    "student_entries",
    "decision_kb",
    "denied_text",
    "find_duplicate",
    "manual_limit",
    "is_payable",
    "plan_students",
    "post_receipt",
    "reject_receipt",
    "receipt_children",
    "receipt_family",
    "refresh_review",
    "review_kb",
    "set_receipt_family",
    "resolve_targets",
    "submit_children",
    "submit_receipt",
    "test_log_destination",
    "target_view",
]
