"""
🧾 Payment receipts -> admin group "Cheklar" topic -> card owner confirms.

Flow
1. A student / parent / Admin attaches a receipt (photo or PDF) for one
   student. Gemini only READS the amount / date (app.services.receipt_ocr);
   nothing is approved automatically and the detected amount is never
   compared against the debt (no "summa mos kelmadi" for month-by-month
   payers).
2. Targets are resolved strictly up to the paid amount, oldest first
   (FIFO): 425,000 so'm with 3 open months -> ONLY the oldest month. An
   explicit choice ("first N months") is stored as-is. Money beyond the
   targets becomes ``advance_balance``.
3. The receipt is posted to PAYMENT_LOG_CHAT_ID / PAYMENT_LOG_THREAD_ID
   (fallback: the card owner's / main admin's DM) with the card owner tagged
   and [✅ Pul tushdi] [❌ Pul tushmadi]. When Telegram refuses the post, every
   Admin gets the exact reason, the configured IDs and a 🔄 retry button.
4. Only CARD_OWNER_ID or an Admin may decide. pending -> processing ->
   confirmed / rejected is an atomic SQLite compare-and-set, so a double
   click never pays, writes Sheets or notifies twice.
5. A new cycle charged on its 1st lesson is paid from the advance balance
   automatically when it covers the monthly fee.
"""

from __future__ import annotations

import html
import json
import logging
from typing import Any, Optional

from aiogram.exceptions import TelegramAPIError

from app import config, database
from app.services.fin_texts import money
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
        "date": "📅 Chek sanasi: <b>{date}</b>",
        "date_old": " ⚠️ eski sana",
        "date_none": "📅 Chek sanasi: <i>aniqlanmadi</i>",
        "targets": "🗂 Yopiladigan oy(lar):",
        "target_line": "• {label}{span} — <b>{amount}</b>",
        "target_partial": " (qisman)",
        "targets_none": "• Ochiq qarz yo‘q",
        "targets_more": "• … va yana {n} ta oy",
        "advance": "➕ Avansga: <b>+{amount}</b>",
        "sender": "📨 Yubordi: {name}",
        "note": "Iltimos, shu summa kartaga tushganini tasdiqlang.",
        "btn_ok": "✅ Pul tushdi",
        "btn_no": "❌ Pul tushmadi",
        "done_ok": "✅ Pul tushdi — tasdiqladi: {actor} ({when})",
        "done_no": "❌ Pul tushmadi — rad etdi: {actor} ({when})",
        "denied": "Faqat karta egasi yoki Admin tasdiqlay oladi.",
        "already": "Bu chek allaqachon ko‘rib chiqilgan.",
        "busy": "Tasdiqlanmoqda…",
        "dates_missing": "Avvalgi qarz sanalari kiritilmagan. Admin avval sanalarni kiritsin.",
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
            "so‘ng chekni qayta tasdiqlang."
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


def build_caption(receipt: dict[str, Any], suffix: str = "", limit: int = CAPTION_LIMIT) -> str:
    targets = list(receipt.get("target_items") or [])
    amount = int(receipt.get("amount") or 0)
    surplus = int(receipt.get("surplus") or 0)
    apply = max(0, amount - surplus)
    lines = [tx("title"), tx("owner", mention=owner_mention()), ""]
    lines.append(tx("student", name=html.escape(str(receipt.get("student_name") or receipt.get("student_id") or "—")[:80])))
    lines.append(tx("group", group=html.escape(str(receipt.get("group_name") or "—")[:80])))
    detected = receipt.get("detected_amount")
    if detected:
        lines.append(tx("amount", amount=money(detected)))
    else:
        lines.append(tx("amount_none"))
        if amount:
            lines.append(tx("declared", amount=money(amount)))
    if receipt.get("detected_date"):
        lines.append(
            tx("date", date=html.escape(str(receipt["detected_date"])))
            + (tx("date_old") if int(receipt.get("is_old_date") or 0) else "")
        )
    else:
        lines.append(tx("date_none"))
    lines.append("")
    lines.append(tx("targets"))
    body: list[str] = []
    for target, part in zip(targets, _allocations(targets, apply)):
        span = f" (<code>{target['start']} – {target['end']}</code>)" if target.get("start") else ""
        body.append(
            tx(
                "target_line",
                label=html.escape(str(target.get("label") or "—")),
                span=span,
                amount=money(part),
            )
            + (tx("target_partial") if part < int(target.get("due") or 0) else "")
        )
    if not body:
        body.append(tx("targets_none"))
    foot: list[str] = []
    if surplus > 0:
        foot.append(tx("advance", amount=money(surplus)))
    if receipt.get("submitted_by_name"):
        foot.append(tx("sender", name=html.escape(str(receipt["submitted_by_name"])[:60])))
    foot += ["", tx("note")]
    if suffix:
        foot += ["", suffix]
    # Too long for a caption: the newest months collapse into "… va yana N ta oy".
    shown = len(body)
    text = "\n".join([*lines, *body, *foot])
    while shown > 0 and len(text) > limit:
        shown -= 1
        more = tx("targets_more", n=len(body) - shown)
        text = "\n".join([*lines, *body[:shown], more, *foot])
    return text


def decision_kb(receipt_id: int) -> Any:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(
        inline_keyboard=[[
            InlineKeyboardButton(text=tx("btn_ok"), callback_data=f"pay_ok:{int(receipt_id)}"),
            InlineKeyboardButton(text=tx("btn_no"), callback_data=f"pay_no:{int(receipt_id)}"),
        ]]
    )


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
    extra: dict[str, Any] = {"reply_markup": decision_kb(int(receipt["id"])), "parse_mode": "HTML"}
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
    return True, tx("test_ok", config=cfg) + ("" if config.PAYMENT_LOG_AUTO_SEND else tx("test_auto_off"))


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
) -> dict[str, Any]:
    """Stores the pending receipt (file id + exact targets) and posts it."""
    targets = [
        dict(i) if "start" in i and "row" not in i and "cycle" not in i else target_view(i)
        for i in plan.get("targets") or []
    ]
    receipt = await database.create_payment_receipt(
        str(student.get("Talaba_ID") or ""),
        int(plan.get("amount") or 0),
        student_name=str(student.get("F.I.O.") or ""),
        group_name=group_name,
        detected_amount=detected.get("detected_amount"),
        detected_date=str(detected.get("detected_date") or ""),
        is_old_date=bool(detected.get("is_old_date")),
        receipt_file_id=file_id,
        receipt_file_type=file_type,
        target_items=targets,
        surplus=int(plan.get("surplus") or 0),
        submitted_by=int(submitted_by or 0),
        submitted_by_name=submitted_by_name,
    )
    logger.info(
        "[RECEIPT] #%s %s: %s so'm -> %s target(s), surplus %s",
        receipt.get("id"), receipt.get("student_id"), receipt.get("amount"),
        len(targets), receipt.get("surplus"),
    )
    await post_receipt(bot, receipt)
    return receipt


# ----------------------------------------------------------------------
# Decision (✅ Pul tushdi / ❌ Pul tushmadi)
# ----------------------------------------------------------------------


async def can_decide(user_id: int) -> bool:
    if config.CARD_OWNER_ID and int(user_id) == int(config.CARD_OWNER_ID):
        return True
    from app.handlers import payments as P

    return bool(await P._is_admin(int(user_id)))


async def _edit_log_message(bot: Any, receipt: dict[str, Any], suffix: str) -> None:
    chat_id = int(receipt.get("log_chat_id") or 0)
    message_id = int(receipt.get("log_message_id") or 0)
    if bot is None or not chat_id or not message_id:
        return
    try:
        if int(receipt.get("log_is_media") or 0):
            await bot.edit_message_caption(
                chat_id=chat_id, message_id=message_id,
                caption=build_caption(receipt, suffix=suffix), parse_mode="HTML", reply_markup=None,
            )
        else:
            await bot.edit_message_text(
                build_caption(receipt, suffix=suffix, limit=TEXT_LIMIT),
                chat_id=chat_id, message_id=message_id, parse_mode="HTML", reply_markup=None,
                disable_web_page_preview=True,
            )
    except Exception:
        logger.warning("[RECEIPT] #%s log message edit failed", receipt.get("id"), exc_info=True)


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


async def _current_targets(receipt: dict[str, Any]) -> tuple[int, int]:
    """(max_items, due sum): the receipt's stored targets that are still the
    unpaid head of the queue now (earlier ones may have been paid meanwhile)."""
    from app.services import debt_queue

    keys = [str(t.get("key") or "") for t in receipt.get("target_items") or []]
    if not keys:
        return 0, 0
    queue = await debt_queue.load_queue(str(receipt.get("group_name") or ""), str(receipt.get("student_id") or ""))
    count, due = 0, 0
    for item in queue["items"]:
        if item["key"] not in keys:
            break
        count += 1
        due += int(item["due"])
    return count, due


async def confirm_receipt(bot: Any, receipt_id: int, actor_id: int, actor_name: str) -> dict[str, Any]:
    """✅ Pul tushdi: pays ONLY the receipt's targets, surplus -> advance. Idempotent."""
    from app.handlers import payments as P
    from app.services import debt_queue

    if not await database.transition_receipt_status(receipt_id, "pending", "processing", actor_id, actor_name):
        return {"ok": False, "reason": "already"}
    receipt = await database.get_payment_receipt(receipt_id) or {}
    sid = str(receipt.get("student_id") or "")
    group_name = str(receipt.get("group_name") or "")
    amount = int(receipt.get("amount") or 0)
    applied = 0
    settlement: dict[str, Any] = {}
    try:
        max_items, due = await _current_targets(receipt)
        to_apply = min(amount, due)
        if max_items and to_apply > 0:
            role = "Admin" if await P._is_admin(actor_id) else (config.CARD_OWNER_NAME or "Karta egasi")
            with P.trusted_payment_actor(actor_id, role):
                settlement = await debt_queue.settle_fifo(
                    bot, actor_id, actor_name, group_name, sid, to_apply,
                    max_items=max_items, actor_role=role,
                )
            if settlement.get("reason") == "dates_missing":
                await database.transition_receipt_status(receipt_id, "processing", "pending")
                for admin_id in config.ADMIN_IDS:
                    try:
                        await bot.send_message(
                            admin_id,
                            tx("admin_dates", id=receipt_id, name=html.escape(str(receipt.get("student_name") or sid))),
                        )
                    except Exception:
                        logger.warning("[RECEIPT] admin dates notice failed", exc_info=True)
                return {"ok": False, "reason": "dates_missing"}
            if not settlement.get("ok") and settlement.get("reason") not in {"no_debt"}:
                await database.transition_receipt_status(receipt_id, "processing", "pending")
                return {"ok": False, "reason": str(settlement.get("reason") or "failed")}
            applied = int(settlement.get("applied") or 0)
    except Exception:
        logger.exception("[RECEIPT] #%s settlement crashed", receipt_id)
        await database.transition_receipt_status(receipt_id, "processing", "pending")
        return {"ok": False, "reason": "failed"}

    surplus = max(0, amount - applied)
    balance = await database.get_advance_balance(sid)
    if surplus > 0:
        balance = await database.add_advance_balance(sid, surplus)
    when = now_tashkent().strftime("%d.%m.%Y %H:%M")
    await database.transition_receipt_status(
        receipt_id, "processing", "confirmed", actor_id, actor_name,
        result=json.dumps({"applied": applied, "surplus": surplus, "balance": balance}),
    )
    receipt["surplus"] = surplus
    await _edit_log_message(bot, receipt, tx("done_ok", actor=html.escape(actor_name or str(actor_id)), when=when))
    if surplus > 0 and bot is not None:
        try:
            from app.sheets import get_sheets_manager

            student = await get_sheets_manager().a_get_student_by_id(sid) or {}
        except Exception:
            student = {}
        await _notify_family(
            bot, student, "advance_note",
            name=html.escape(str(receipt.get("student_name") or sid)),
            added=money(surplus), balance=money(balance),
        )
    logger.info("[RECEIPT] #%s confirmed by %s: applied %s, advance +%s", receipt_id, actor_id, applied, surplus)
    return {"ok": True, "applied": applied, "surplus": surplus, "balance": balance, "settlement": settlement}


async def reject_receipt(bot: Any, receipt_id: int, actor_id: int, actor_name: str) -> dict[str, Any]:
    """❌ Pul tushmadi: nothing is paid / written; admins are told at once."""
    if not await database.transition_receipt_status(receipt_id, "pending", "rejected", actor_id, actor_name):
        return {"ok": False, "reason": "already"}
    receipt = await database.get_payment_receipt(receipt_id) or {}
    when = now_tashkent().strftime("%d.%m.%Y %H:%M")
    actor = html.escape(actor_name or str(actor_id))
    await _edit_log_message(bot, receipt, tx("done_no", actor=actor, when=when))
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
    logger.info("[RECEIPT] #%s rejected by %s (%d admin DM)", receipt_id, actor_id, sent)
    return {"ok": True, "admins_notified": sent}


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
    "build_caption",
    "can_decide",
    "confirm_receipt",
    "decision_kb",
    "post_receipt",
    "reject_receipt",
    "resolve_targets",
    "submit_receipt",
    "test_log_destination",
    "target_view",
]
