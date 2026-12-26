import asyncio
import html
import logging
import os
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional

import aiosqlite
from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.db_conn import connect as db_connect
from app.services import backup, idempotency
from app.services import delivery
from app.services import receipt_hint
from app.services import group_freeze, observers, remaining_payments
from app.services.money_input import format_amount as _money_format_amount
from app import config
from app.utils import (
    dual_role_header,
    get_lesson_end_times_for_weekday,
    is_agreed_lesson_time,
    get_lesson_time_for_weekday,
    now_tashkent,
    today_tashkent,
)
from app.config import ADMIN_IDS, DB_PATH, TZ
from app.database import (
    claim_agreed_time_reminder,
    claim_attendance_escalation,
    get_all_dynamic_admins,
    is_lesson_cancelled,
    release_agreed_time_reminder,
    release_attendance_escalation,
    get_attendance_escalation,
    get_attendance_escalation_lesson_end,
    reset_attendance_escalation,
    get_group_tg_chat_id,
    set_group_tg_chat_id,
    claim_group_initial_notice,
    claim_group_weekly_reminder,
    current_iso_week,
    ensure_group_initial_due,
    get_group_counter,
    get_group_reminder_state,
    list_due_initial_group_notices,
    release_group_initial_notice,
    release_group_weekly_reminder,
    get_cycle_overrides_for_students,
    get_unpaid_legacy_debts_map,
    get_lesson_topic,
    get_teacher_by_telegram_id,
    get_user,
    get_user_lang,
    has_dual_student_parent_role,
    mark_topics_published,
    upsert_group_counter,
)
from app.debt_view import (
    compute_children_debts,
    format_cycle_title,
)
from app.locales import (
    MONTHS_UZ,
    debt_closing,
    format_uz_date,
    format_uz_date_long,
    format_weekday_full,
    t,
)
from app.sheets import (
    SheetsManager,
    get_next_lesson_date_after,
    get_sheets_manager,
    parse_weekdays,
)

logger = logging.getLogger(__name__)

TIME_RE = re.compile(r"^(\d{1,2})[:.](\d{2})$")


def _get_payment_card_info() -> tuple[str, str]:
    """Configured payment card; '—' placeholders are stripped from messages."""
    from app.config import get_payment_card

    card_number, card_owner = get_payment_card()
    return card_number or "—", card_owner or "—"


def _get_default_monthly_fee() -> int:
    cfg_val = getattr(config, "DEFAULT_MONTHLY_FEE", None)
    if cfg_val is not None and str(cfg_val).strip() != "":
        cleaned = re.sub(r"[^\d]", "", str(cfg_val).strip())
        if cleaned:
            return int(cleaned)
    env_val = os.getenv("DEFAULT_MONTHLY_FEE", "").strip()
    if env_val:
        cleaned = re.sub(r"[^\d]", "", env_val)
        if cleaned:
            return int(cleaned)
    return config.DEFAULT_GROUP_FEE


def _parse_group_fee(group: Optional[dict[str, Any]]) -> int:
    if group:
        raw = str(group.get("Oylik_Tolov_Summa", "")).strip()
        if raw:
            cleaned = re.sub(r"[^\d]", "", raw)
            if cleaned:
                val = int(cleaned)
                if val > 0:
                    return val
    return _get_default_monthly_fee()


def _format_uzs(amount: int) -> str:
    return _money_format_amount(amount)


def _count_debt_months(debt_raw: str) -> int:
    """Cycle months of Qarzdor_Oylar (the old-debt token is never counted)."""
    from app.services.debt_raw import cycle_months

    return cycle_months(debt_raw)


def _parse_int_chat_id(raw: Any) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw != 0 else None
    if isinstance(raw, float):
        try:
            int_val = int(raw)
            return int_val if int_val != 0 and float(int_val) == raw else None
        except (ValueError, OverflowError):
            return None
    val = normalize_chat_id_text(raw)
    if not val:
        return None
    if re.fullmatch(r"-?\d+(?:\.0+)?", val):
        int_val = int(val.split(".", 1)[0])
        return int_val if int_val != 0 else None
    return None


def normalize_chat_id_text(raw: Any) -> str:
    """
    Cleans a chat id read from Google Sheets / SQLite: strips whitespace (incl.
    non-breaking), quotes / apostrophes, the unicode minus sign and a float
    '.0' tail, e.g. " '-1001234567890.0' " -> "-1001234567890".
    Returns "" for empty / placeholder values.
    """
    if raw is None or isinstance(raw, bool):
        return ""
    val = str(raw)
    for junk in ("\u00a0", "\u200b", "\u202f"):
        val = val.replace(junk, "")
    val = val.strip().strip("'\"`‘’“”").strip()
    val = val.replace("\u2212", "-").replace("\u2013", "-").replace(" ", "")
    if not val or val in {"Ma'lumot kiritilmagan", "—", "-"}:
        return ""
    if re.fullmatch(r"-?\d+\.0+", val):
        val = val.split(".", 1)[0]
    return val


def _normalize_phone_key(phone: Any) -> str:
    cleaned = str(phone or "").strip()
    if not cleaned or cleaned in {"Ma'lumot kiritilmagan", "Yo'q", "yo'q", "yoq", "—", "-"}:
        return ""
    digits = re.sub(r"\D", "", cleaned)
    if not digits or len(digits) < 7:
        return ""
    if len(digits) == 9:
        return f"998{digits}"
    if len(digits) == 12 and digits.startswith("998"):
        return digits
    return digits


def _parse_lesson_time(raw: str) -> Optional[time]:
    match = TIME_RE.match((raw or "").strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return time(hour=hour, minute=minute)
    return None


def _collect_parent_chat_ids(
    student: dict[str, Any],
    exclude_chat_id: Optional[int] = None,
    phone_to_parent_cids: Optional[dict[str, set[int]]] = None,
) -> list[int]:
    parent_ids: list[int] = []
    for chat_col, tel_col in (
        ("Otasi_Chat_ID", "Otasi_Tel"),
        ("Onasi_Chat_ID", "Onasi_Tel"),
        ("OtaOna_Chat_ID", "OtaOna_Tel"),
    ):
        cid = _parse_int_chat_id(student.get(chat_col))
        if cid is not None:
            if cid != exclude_chat_id and cid not in parent_ids:
                parent_ids.append(cid)
        elif phone_to_parent_cids:
            p_key = _normalize_phone_key(student.get(tel_col))
            if p_key and p_key in phone_to_parent_cids:
                for p_cid in sorted(phone_to_parent_cids[p_key]):
                    if p_cid != exclude_chat_id and p_cid not in parent_ids:
                        parent_ids.append(p_cid)
    return parent_ids


def _build_phone_parent_map(
    students: list[dict[str, Any]],
) -> dict[str, set[int]]:
    phone_map: dict[str, set[int]] = {}
    for row in students:
        for chat_col, tel_col in (
            ("Otasi_Chat_ID", "Otasi_Tel"),
            ("Onasi_Chat_ID", "Onasi_Tel"),
            ("OtaOna_Chat_ID", "OtaOna_Tel"),
        ):
            cid = _parse_int_chat_id(row.get(chat_col))
            p_key = _normalize_phone_key(row.get(tel_col))
            if cid is not None and p_key:
                phone_map.setdefault(p_key, set()).add(cid)
    return phone_map


def _center_signature(lang: str) -> str:
    if lang == "cyrl":
        return "Мишкат НТМ Маъмурияти"
    return "Mishkat NTM Ma'muriyati"


def reminder_month_name(cycle_title: str = "", lang: str = "latn", today: Optional[date] = None) -> str:
    """'NOYABR 2026 (Sikl #3)' -> 'Noyabr'; without a parsable title the current month."""
    safe = lang if lang in MONTHS_UZ else "latn"
    word = str(cycle_title or "").strip().split(" ", 1)[0].upper()
    for idx, name in MONTHS_UZ["latn"].items():
        if word and name.upper() == word:
            return MONTHS_UZ[safe][idx]
    return MONTHS_UZ[safe][(today or today_tashkent()).month]


def _teacher_signature(teacher_name: str, lang: str) -> str:
    return t("topic_teacher_footer", lang, teacher_name=html.escape(teacher_name))


def _safe_limit_message(text: str, limit: int = 4085) -> str:
    if len(text) <= limit:
        return text
    lines: list[str] = []
    cur = 0
    for line in text.split("\n"):
        add = len(line) + (1 if lines else 0)
        if cur + add > limit - 4:
            break
        lines.append(line)
        cur += add
    return "\n".join(lines) + "\n..."


# Only Telegram's own HTML tags are removed; a literal "<x>" in a name stays.
_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|a|span|tg-spoiler|tg-emoji|blockquote)(?:\s[^>]*)?>",
    re.IGNORECASE,
)


def html_to_plain(text: str) -> str:
    """Telegram-HTML -> plain text (used when Telegram rejects the markup)."""
    return html.unescape(_TAG_RE.sub("", str(text or "")))


def _is_parse_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "can't parse entities" in msg or "unsupported start tag" in msg or (
        "parse" in msg and "entit" in msg
    )


async def deliver_message(
    bot: Bot,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    *,
    tag: str = "[SEND]",
) -> bool:
    """
    The single low-level sender every notification goes through.
    - Telegram flood limit (RetryAfter): waits and retries (up to 3 times).
    - Broken HTML (a stray '<' / '&' in a name): re-sent once as plain text,
      so the message is never dropped because of markup.
    - Every failure is logged with the chat id and the Telegram reason.
    Never raises (except TelegramMigrateToChat, handled by group senders).
    Returns True only when Telegram accepted the message.
    """
    safe_text = _safe_limit_message(text, limit=4085)
    parse_mode: Optional[str] = "HTML"
    for _attempt in range(3):
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=safe_text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
                disable_web_page_preview=True,
            )
            logger.debug("%s delivered to %s", tag, chat_id)
            return True
        except TelegramMigrateToChat:
            # Group -> supergroup: the caller stores the new id and re-sends.
            raise
        except TelegramRetryAfter as exc:
            logger.warning("%s flood limit for %s, retry in %ss", tag, chat_id, exc.retry_after)
            await asyncio.sleep(exc.retry_after + 0.5)
        except TelegramBadRequest as exc:
            if parse_mode and _is_parse_error(exc):
                logger.warning("%s HTML rejected for %s (%s): re-sending as plain text", tag, chat_id, exc)
                parse_mode = None
                safe_text = _safe_limit_message(html_to_plain(text), limit=4085)
                continue
            logger.warning("%s Cannot send to %s: %s", tag, chat_id, exc)
            return False
        except TelegramForbiddenError as exc:
            logger.warning("%s Blocked by %s: %s", tag, chat_id, exc)
            return False
        except Exception as exc:
            logger.exception("%s Unexpected error sending to %s: %s", tag, chat_id, exc)
            return False
    logger.warning("%s Gave up sending to %s after retries", tag, chat_id)
    return False


async def _safe_send_message(
    bot: Bot,
    chat_id: int | str,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    dedupe: Optional[tuple[str, str, str, str]] = None,
) -> bool:
    """`dedupe` = (entity_type, group, student_id, date_or_cycle): skip unchanged repeats."""
    parsed_id = _parse_int_chat_id(chat_id)
    if parsed_id is None:
        if normalize_chat_id_text(chat_id):
            logger.warning("[SEND] Skipped: %r is not a valid chat id", chat_id)
        return False
    if dedupe is not None:
        from app.notify_dedupe import send_once

        return await send_once(
            dedupe,
            parsed_id,
            text,
            lambda: deliver_message(bot, parsed_id, text, reply_markup, tag=f"[{dedupe[0].upper()}]"),
        )
    return await deliver_message(bot, parsed_id, text, reply_markup)


async def _persist_migrated_group_chat(group_name: str, new_chat_id: int) -> None:
    """Stores a supergroup's new chat id in Guruhlar (Sheets) and SQLite."""
    try:
        await asyncio.to_thread(
            get_sheets_manager().link_group_tg_chat, group_name, str(new_chat_id)
        )
    except Exception:
        logger.exception(
            "[GROUP_MSG] Could not store migrated chat id %s for %s in Guruhlar",
            new_chat_id,
            group_name,
        )
    try:
        await set_group_tg_chat_id(group_name, str(new_chat_id))
    except Exception:
        logger.exception(
            "[GROUP_MSG] Could not store migrated chat id %s for %s in SQLite",
            new_chat_id,
            group_name,
        )


async def resolve_group_chat_id(group: Optional[dict[str, Any]]) -> Optional[int]:
    """
    Linked Telegram chat of a group: Guruhlar.Guruh_TG_Chat_ID first, then the
    copy /link_group stored in SQLite (exact name, then a loose name match so
    'Kids 2' / 'kids  2' / 'Kids-2' spelling drift between Sheets and SQLite
    never loses the link).
    """
    if not group:
        return None
    group_name = str(group.get("Guruh_Nomi") or "").strip()
    chat_id = _parse_int_chat_id(group.get("Guruh_TG_Chat_ID"))
    if chat_id is not None:
        return chat_id
    if not group_name:
        return None
    try:
        chat_id = _parse_int_chat_id(await get_group_tg_chat_id(group_name))
    except Exception:
        logger.exception("[GROUP_MSG] SQLite chat id lookup failed for %r", group_name)
        chat_id = None
    if chat_id is not None:
        return chat_id
    try:
        from app.sheets import normalize_sheet_base

        target = normalize_sheet_base(group_name)
        async with db_connect(DB_PATH) as db:
            async with db.execute(
                "SELECT group_name, tg_chat_id FROM group_counters "
                "WHERE tg_chat_id IS NOT NULL AND tg_chat_id != '';"
            ) as cur:
                rows = await cur.fetchall()
        for name, cid in rows:
            if normalize_sheet_base(str(name)) == target:
                return _parse_int_chat_id(cid)
    except Exception:
        logger.exception("[GROUP_MSG] Loose chat id lookup failed for %r", group_name)
    return None


async def send_group_chat_message(
    bot: Bot,
    group: Optional[dict[str, Any]],
    text: str,
    *,
    tag: str = "[GROUP_MSG]",
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    dedupe: Optional[tuple[str, str, str, str]] = None,
) -> bool:
    """
    Sends `text` to the group's linked Telegram chat.
    `dedupe` = (entity_type, group, student_id, date_or_cycle): an unchanged
    repeat of the same broadcast is skipped (see app.notify_dedupe); the key
    uses the RESOLVED chat id, so relinking a group never blocks a message.

    - Chat id: Guruh_TG_Chat_ID, else SQLite (/link_group), else loose name match.
    - Supergroup upgrade (TelegramMigrateToChat): the new id is stored in
      Guruhlar + SQLite and the message is re-sent at once.
    - Flood limits are retried, broken HTML falls back to plain text, and
      every skip / failure is logged with `tag`.
    Never raises. Returns True only when the message was delivered.
    """
    if not group:
        logger.warning("%s Skipped: group record not found", tag)
        return False
    group_name = str(group.get("Guruh_Nomi") or "").strip()
    chat_id = await resolve_group_chat_id(group)
    if chat_id is None:
        raw_id = group.get("Guruh_TG_Chat_ID")
        if normalize_chat_id_text(raw_id):
            logger.warning(
                "%s Skipped for %r: Guruh_TG_Chat_ID %r is not a valid chat id",
                tag,
                group_name,
                raw_id,
            )
        else:
            logger.warning("%s Skipped for %r: no Telegram group linked (/link_group)", tag, group_name)
        return False

    async def _send() -> bool:
        nonlocal chat_id
        ok = False
        for _attempt in range(2):
            try:
                ok = await deliver_message(bot, chat_id, text, reply_markup, tag=tag)
                break
            except TelegramMigrateToChat as exc:
                new_id = int(exc.migrate_to_chat_id)
                logger.warning(
                    "%s Chat of %r migrated to supergroup: %s -> %s (retrying)",
                    tag,
                    group_name,
                    chat_id,
                    new_id,
                )
                await _persist_migrated_group_chat(group_name, new_id)
                group["Guruh_TG_Chat_ID"] = str(new_id)
                chat_id = new_id
        if ok:
            logger.info("%s Delivered to %r (chat %s)", tag, group_name, chat_id)
        else:
            logger.warning("%s FAILED for %r (chat %s)", tag, group_name, chat_id)
        return ok

    if dedupe is not None:
        from app.notify_dedupe import send_once

        return await send_once(dedupe, f"group:{chat_id}", text, _send)
    return await _send()


def _extract_latest_cycle_completion_data(
    sheets: SheetsManager,
    group_name: str,
    reference_date: date,
) -> tuple[Optional[str], date, list[str]]:
    with sheets._lock:
        ss = sheets._get_spreadsheet()
        for year_candidate in (reference_date.year, reference_date.year - 1):
            try:
                ws = sheets._open_group_year_ws(ss, group_name, year_candidate)
            except Exception:
                continue
            cycles = sheets.parse_cycles_from_sheet(ws)
            if not cycles:
                continue
            cycle = cycles[-1]
            cycle_title = cycle["title"].strip()

            prev_d: Optional[date] = None
            running_year = year_candidate
            for dc in cycle["date_columns"]:
                try:
                    d_val, m_val = map(int, dc["date_str"].split("."))
                except ValueError:
                    continue
                if prev_d and m_val < prev_d.month:
                    running_year += 1
                prev_d = date(running_year, m_val, d_val)

            paid_ids = {
                row["student_id"].strip()
                for row in cycle["student_rows"]
                if (
                    "✅" in row.get("payment_status", "")
                    or "to'langan" in row.get("payment_status", "").lower()
                )
                and "to'lanmagan" not in row.get("payment_status", "").lower()
            }
            active_students = sheets.get_all_students(
                group_name=group_name, active_only=True
            )
            unpaid_ids = [
                s["Talaba_ID"].strip()
                for s in active_students
                if s["Talaba_ID"].strip() not in paid_ids
            ]
            last_date = (
                prev_d if (prev_d and prev_d > reference_date) else reference_date
            )
            return cycle_title, last_date, unpaid_ids

    return None, reference_date, []


# ----------------------------------------------------------------------
# 1. Cycle Completion Processor (Aggregated 1 Message per Parent)
# ----------------------------------------------------------------------


def _format_cycle_parent_combined_message(
    items: list[dict[str, Any]],
    lang: str,
    card_number: str,
    card_owner: str,
    has_dual_role: bool,
) -> str:
    prefix = (
        dual_role_header("parent", lang, [str(it.get("student_name") or "") for it in items])
        if has_dual_role
        else ""
    )
    currency = "сўм" if lang == "cyrl" else "so'm"

    grouped: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        key = f"{it['group_name'].strip().lower()}||{it['cycle_title'].strip().lower()}"
        grouped.setdefault(key, []).append(it)

    blocks: list[str] = []
    grand_total = 0

    for grp_items in grouped.values():
        first = grp_items[0]
        group_name = first["group_name"]
        cycle_title = first["cycle_title"]
        fee = int(first["monthly_fee"])
        count = len(grp_items)
        # Prorated ("🆕 Bugundan qo‘shildi") children owe their custom amount for
        # the cycle that just ended; everyone else owes the full monthly fee.
        amounts = [
            int(it["amount"]) if it.get("amount") is not None else int(it["monthly_fee"])
            for it in grp_items
        ]
        sub_total = sum(amounts)
        uniform_fee = all(a == fee for a in amounts)
        grand_total += sub_total

        seen_names: list[str] = []
        for it in grp_items:
            nm = str(it["student_name"]).strip()
            if nm and nm not in seen_names:
                seen_names.append(nm)
        names_str = ", ".join(html.escape(n) for n in seen_names)

        if count > 1:
            money = (
                f"{count} × {_format_uzs(fee)} = {_format_uzs(sub_total)} {currency}"
                if uniform_fee
                else f"{_format_uzs(sub_total)} {currency}"
            )
            if lang == "cyrl":
                blocks.append(
                    f"👶 Фарзандларингиз: <b>{names_str}</b>\n"
                    f"📚 Гуруҳ: <b>{html.escape(group_name)}</b>\n"
                    f"🗓 Якунланган давр: <b>{html.escape(cycle_title)}</b>\n"
                    f"💰 Ойлик тўлов: <b>{money}</b>"
                )
            else:
                blocks.append(
                    f"👶 Farzandlaringiz: <b>{names_str}</b>\n"
                    f"📚 Guruh: <b>{html.escape(group_name)}</b>\n"
                    f"🗓 Yakunlangan davr: <b>{html.escape(cycle_title)}</b>\n"
                    f"💰 Oylik to‘lov: <b>{money}</b>"
                )
        else:
            if lang == "cyrl":
                blocks.append(
                    f"👶 Фарзандингиз: <b>{names_str}</b>\n"
                    f"📚 Гуруҳ: <b>{html.escape(group_name)}</b>\n"
                    f"🗓 Якунланган давр: <b>{html.escape(cycle_title)}</b>\n"
                    f"💰 Ойлик тўлов: <b>{_format_uzs(sub_total)} {currency}</b>"
                )
            else:
                blocks.append(
                    f"👶 Farzandingiz: <b>{names_str}</b>\n"
                    f"📚 Guruh: <b>{html.escape(group_name)}</b>\n"
                    f"🗓 Yakunlangan davr: <b>{html.escape(cycle_title)}</b>\n"
                    f"💰 Oylik to‘lov: <b>{_format_uzs(sub_total)} {currency}</b>"
                )

    header = (
        "🔔 <b>Ўқув ойи якунланди!</b>"
        if lang == "cyrl"
        else "🔔 <b>O‘quv oyi yakunlandi!</b>"
    )
    total_line = (
        f"\n💵 Умумий тўлов суммаси: <b>{_format_uzs(grand_total)} {currency}</b>"
        if len(grouped) > 1
        else ""
    )
    card_block = t(
        "payment_card_block",
        lang,
        card_number=html.escape(card_number),
        card_owner=html.escape(card_owner),
    )

    body = "\n\n━━━━━━━━━━━━━━\n\n".join(blocks)
    return (
        f"{prefix}{header}\n\n"
        f"{body}{total_line}\n\n"
        f"{card_block}\n\n"
        f"{debt_closing(lang)}"
    )


async def handle_cycle_completion(
    bot: Bot,
    sheets: SheetsManager,
    group: dict[str, Any],
    cycle_title: str,
    last_cycle_date: date,
    unpaid_ids: list[str],
    defer_parent_payloads: Optional[dict[int, list[dict[str, Any]]]] = None,
) -> None:
    group_name = group.get("Guruh_Nomi", "").strip()
    if not group_name:
        return

    for uid in unpaid_ids:
        await asyncio.to_thread(sheets.add_debt_cycle, uid, cycle_title)
    if unpaid_ids:
        from app.database import sync_students_debt_batch

        await sync_students_debt_batch(list(unpaid_ids), sheets=sheets, reason="cycle charged")

    await asyncio.to_thread(sheets.reset_group_lesson_counter, group_name)
    await upsert_group_counter(group_name, lesson_count=0)

    lesson_days = parse_weekdays(group.get("Dars_Kunlari", ""))
    next_cycle_info: Optional[dict[str, Any]] = None
    if lesson_days:
        next_start_date = get_next_lesson_date_after(last_cycle_date, lesson_days)
        next_cycle_info = await asyncio.to_thread(
            sheets.create_cycle_table, group_name, next_start_date
        )

    # "🔔 O‘quv oyi yakunlandi!" is sent ONCE per cycle: when the last lesson's
    # attendance already announced it, this fallback only does the bookkeeping.
    from app.database import claim_cycle_event

    if not await claim_cycle_event(group_name, cycle_title, "cycle_ended"):
        logger.info("[CYCLE_END] %s %r end notice already sent", group_name, cycle_title)
        return

    card_number, card_owner = _get_payment_card_info()
    monthly_fee = _parse_group_fee(group)
    grp_escaped = html.escape(group_name)
    cyc_escaped = html.escape(cycle_title)
    card_esc = html.escape(card_number)
    owner_esc = html.escape(card_owner)

    students = await asyncio.to_thread(
        sheets.get_all_students, group_name=group_name, active_only=False
    )
    students_by_id = {s["Talaba_ID"].strip(): s for s in students}

    # Group Telegram chat reminder: COUNT ONLY (never names or personal sums);
    # nothing is sent when every active student has paid.
    unpaid_active = sum(
        1
        for uid in unpaid_ids
        if str((students_by_id.get(uid) or {}).get("Status") or "").strip() == "O'qiyapti"
    )
    if unpaid_active > 0 and (await resolve_group_chat_id(group)):
        group_msg = t(
            "group_weekly_reminder",
            "latn",
            month=html.escape(reminder_month_name(cycle_title, "latn")),
            unpaid_count=unpaid_active,
        )
        await send_group_chat_message(bot, group, group_msg)

    all_students = await asyncio.to_thread(sheets.get_all_students, None, False)
    phone_map = _build_phone_parent_map(all_students)

    local_parent_payloads: dict[int, list[dict[str, Any]]] = (
        defer_parent_payloads if defer_parent_payloads is not None else {}
    )
    cycle_overrides = await get_cycle_overrides_for_students(list(unpaid_ids))

    def _owed_amount(student_id: str) -> int:
        for ov in cycle_overrides.get(student_id, []):
            if (
                ov["cycle_title"] == str(cycle_title or "").strip()
                and ov["group_name"] == group_name.strip().lower()
            ):
                return int(ov["custom_amount"])
        return monthly_fee

    student_bodies = {
        lg: t(
            "cycle_completed_remind_student",
            lg,
            group=grp_escaped,
            cycle_title=cyc_escaped,
            card_number=card_esc,
            card_owner=owner_esc,
        )
        for lg in ("latn", "cyrl")
    }
    # Identical student notices: one Kuzatuvchi copy for the whole group
    # (parents' combined messages are personal and stay individually mirrored).
    async with observers.digest_scope(bot) as digest:
        for uid in unpaid_ids:
            student = students_by_id.get(uid)
            if not student:
                continue
            stu_name_raw = student.get("F.I.O.", "").strip() or uid

            stu_chat_id = _parse_int_chat_id(student.get("Talaba_Chat_ID"))
            parent_cids = _collect_parent_chat_ids(
                student, exclude_chat_id=stu_chat_id, phone_to_parent_cids=phone_map
            )

            if stu_chat_id and stu_chat_id not in parent_cids:
                s_lang = await get_user_lang(stu_chat_id)
                s_prefix = (
                    dual_role_header("student", s_lang)
                    if await has_dual_student_parent_role(stu_chat_id)
                    else ""
                )
                if await _safe_send_message(
                    bot,
                    stu_chat_id,
                    receipt_hint.with_hint(s_prefix + student_bodies.get(s_lang, student_bodies["latn"]), s_lang),
                    reply_markup=receipt_hint.keyboard(s_lang),
                ):
                    digest.add(
                        group=group_name,
                        kind="cycle_ended",
                        when=str(cycle_title or ""),
                        bodies=student_bodies,
                        recipient=uid,
                    )

            for par_chat_id in parent_cids:
                bucket = local_parent_payloads.setdefault(par_chat_id, [])
                if not any(
                    x["student_id"] == uid and x["group_name"].lower() == group_name.lower()
                    for x in bucket
                ):
                    bucket.append(
                        {
                            "student_id": uid,
                            "student_name": stu_name_raw,
                            "group_name": group_name,
                            "cycle_title": cycle_title,
                            "monthly_fee": monthly_fee,
                            "amount": _owed_amount(uid),
                        }
                    )

    if defer_parent_payloads is None:
        for par_chat_id, p_items in local_parent_payloads.items():
            p_lang = await get_user_lang(par_chat_id)
            is_dual = await has_dual_student_parent_role(par_chat_id)
            combined = _format_cycle_parent_combined_message(
                items=p_items,
                lang=p_lang,
                card_number=card_number,
                card_owner=card_owner,
                has_dual_role=is_dual,
            )
            await _send_fee_reminder(bot, par_chat_id, combined, p_lang)

    # Teacher report
    ustoz_chat_id = _parse_int_chat_id(group.get("Ustoz_Chat_ID"))
    if not ustoz_chat_id and ADMIN_IDS:
        ustoz_chat_id = ADMIN_IDS[0]
    if ustoz_chat_id and next_cycle_info:
        u_lang = await get_user_lang(ustoz_chat_id)
        await _safe_send_message(
            bot,
            ustoz_chat_id,
            t(
                "cycle_completed_report_teacher",
                u_lang,
                group=grp_escaped,
                cycle_title=cyc_escaped,
                next_cycle_title=html.escape(next_cycle_info["cycle_title"]),
            ),
        )


@delivery.reports_to_admins
async def process_completed_cycles(bot: Bot) -> None:
    now_date = today_tashkent()
    sheets = get_sheets_manager()
    try:
        groups = await asyncio.to_thread(sheets.get_all_groups)
    except Exception as exc:
        logger.exception("Failed loading groups for cycle check: %s", exc)
        return
    # ❄️ Frozen groups: no new cycle is opened, so no monthly fee accrues.
    groups = await group_freeze.active_groups(groups)

    parent_payloads: dict[int, list[dict[str, Any]]] = {}

    for group in groups:
        group_name = group.get("Guruh_Nomi", "").strip()
        if not group_name:
            continue
        try:
            current_count = int(group.get("Otilgan_Dars_Hisoblagich") or 0)
            limit = int(group.get("Oylik_Dars_Soni") or 12)
        except ValueError:
            continue
        if limit <= 0 or current_count < limit:
            continue

        try:
            cycle_title, last_date, unpaid_ids = await asyncio.to_thread(
                _extract_latest_cycle_completion_data, sheets, group_name, now_date
            )
            if cycle_title:
                await handle_cycle_completion(
                    bot=bot,
                    sheets=sheets,
                    group=group,
                    cycle_title=cycle_title,
                    last_cycle_date=last_date,
                    unpaid_ids=unpaid_ids,
                    defer_parent_payloads=parent_payloads,
                )
        except Exception as exc:
            logger.exception(
                "Error advancing completed cycle for %s: %s", group_name, exc
            )
        await asyncio.sleep(0.3)

    card_number, card_owner = _get_payment_card_info()
    for par_chat_id, p_items in parent_payloads.items():
        p_lang = await get_user_lang(par_chat_id)
        is_dual = await has_dual_student_parent_role(par_chat_id)
        combined = _format_cycle_parent_combined_message(
            items=p_items,
            lang=p_lang,
            card_number=card_number,
            card_owner=card_owner,
            has_dual_role=is_dual,
        )
        await _send_fee_reminder(bot, par_chat_id, combined, p_lang)


async def _send_fee_reminder(bot: Bot, chat_id: int, text: str, lang: str) -> bool:
    """A private fee / debt reminder: + receipt note and «📎 Chek yuborish»."""
    return await _safe_send_message(
        bot, chat_id, receipt_hint.with_hint(text, lang), reply_markup=receipt_hint.keyboard(lang)
    )


# ----------------------------------------------------------------------
# 2. Smart 2-Tier Lesson Reminders (Aggregated 1 Parent = 1 Message)
# ----------------------------------------------------------------------


def _format_lesson_parent_combined_message(
    items: list[dict[str, Any]],
    lang: str,
    has_dual_role: bool,
) -> str:
    prefix = (
        dual_role_header("parent", lang, [str(it.get("student_name") or "") for it in items])
        if has_dual_role
        else ""
    )

    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for it in items:
        key = (
            it["group_name"].strip().lower(),
            it["reminder_key"],
            it["time_str"],
        )
        grouped.setdefault(key, []).append(it)

    blocks: list[str] = []
    for grp_items in grouped.values():
        first = grp_items[0]
        group_name = first["group_name"]
        reminder_key = first["reminder_key"]
        time_str = first["time_str"]

        seen_names: list[str] = []
        for it in grp_items:
            nm = str(it["student_name"]).strip()
            if nm and nm not in seen_names:
                seen_names.append(nm)
        names_str = ", ".join(html.escape(n) for n in seen_names)

        if len(seen_names) > 1:
            child_line = (
                f"👶 Фарзандларингиз: <b>{names_str}</b>"
                if lang == "cyrl"
                else f"👶 Farzandlaringiz: <b>{names_str}</b>"
            )
        else:
            child_line = (
                f"👶 Фарзандингиз: <b>{names_str}</b>"
                if lang == "cyrl"
                else f"👶 Farzandingiz: <b>{names_str}</b>"
            )

        base_rem = t(
            reminder_key,
            lang,
            group=html.escape(group_name),
            time=time_str,
        )
        blocks.append(f"{child_line}\n{base_rem}")

    body = "\n\n━━━━━━━━━━━━━━\n\n".join(blocks)
    return f"{prefix}{body}\n\n{_center_signature(lang)}"


def _parse_group_start_date(group: dict[str, Any]) -> Optional[date]:
    raw = str(group.get("Boshlanish_Sanasi") or "").strip().lstrip("'")
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


async def _send_agreed_time_teacher_reminder(
    bot: Bot, sheets: SheetsManager, group: dict[str, Any], lesson_day: date
) -> bool:
    """
    One-time (per group/day, SQLite) 20:00 reminder ONLY to the group's teacher
    for a "Kelishilgan vaqtda" group whose lesson day is tomorrow.
    """
    group_name = str(group.get("Guruh_Nomi") or "").strip()
    teacher_cid = _parse_int_chat_id(group.get("Ustoz_Chat_ID"))
    if not teacher_cid:
        teacher_id = str(group.get("Ustoz_ID") or "").strip()
        if teacher_id:
            try:
                teacher = await asyncio.to_thread(sheets.get_teacher_by_id, teacher_id)
            except Exception:
                teacher = None
            teacher_cid = _parse_int_chat_id((teacher or {}).get("Chat_ID"))
    if not teacher_cid:
        logger.warning(
            "[AGREED_TIME] Teacher reminder skipped for %r: no teacher chat id",
            group_name,
        )
        return False
    if not await claim_agreed_time_reminder(group_name, lesson_day.isoformat()):
        return False
    lang = await get_user_lang(teacher_cid)
    text = t(
        "agreed_time_teacher_reminder",
        lang,
        guruh_nomi=html.escape(group_name),
        hafta_kuni=html.escape(format_weekday_full(lesson_day, lang)),
    )
    delivered = await _safe_send_message(bot, teacher_cid, text)
    if not delivered:
        await release_agreed_time_reminder(group_name, lesson_day.isoformat())
    return delivered


async def process_lesson_reminders(bot: Bot) -> None:
    now = now_tashkent()
    today = now.date()
    tomorrow = today + timedelta(days=1)
    sheets = get_sheets_manager()

    try:
        groups = await asyncio.to_thread(sheets.get_all_groups)
        all_active_students = await asyncio.to_thread(
            sheets.get_all_students, None, True
        )
    except Exception as exc:
        logger.exception("Failed loading groups/students for reminders: %s", exc)
        return
    # ❄️ Frozen groups get no lesson reminder at all (chat, teacher, students, parents).
    groups = await group_freeze.active_groups(groups)

    phone_map = _build_phone_parent_map(all_active_students)

    students_by_group: dict[str, list[dict[str, Any]]] = {}
    for s in all_active_students:
        g_key = str(s.get("Guruh", "")).strip().lower()
        if g_key:
            students_by_group.setdefault(g_key, []).append(s)

    student_payloads: dict[int, list[dict[str, Any]]] = {}
    parent_payloads: dict[int, list[dict[str, Any]]] = {}

    for group in groups:
        group_name = group.get("Guruh_Nomi", "").strip()
        if not group_name:
            continue

        lesson_days = parse_weekdays(group.get("Dars_Kunlari", ""))
        if not lesson_days:
            continue

        dars_vaqti = str(group.get("Dars_Vaqti", "") or "")
        start_date = _parse_group_start_date(group)

        # "Kelishilgan vaqtda" (individual, agreed time): no timed reminders to
        # students / parents at all — only the teacher is reminded the evening
        # before the lesson day.
        if is_agreed_lesson_time(dars_vaqti):
            if (
                tomorrow.weekday() in lesson_days
                and (start_date is None or tomorrow >= start_date)
                and time(20, 0) <= now.time() < time(20, 15)
            ):
                await _send_agreed_time_teacher_reminder(bot, sheets, group, tomorrow)
            continue

        # Per-day schedules ("Du 14:00, Chor 15:30"): every trigger below uses the
        # exact time of the weekday it refers to (today's for same-day / 1h-before
        # reminders, tomorrow's for the evening-before reminder). Double lessons
        # ("10:00 / 11:30") use the FIRST session's start time.
        today_time = (
            _parse_lesson_time(get_lesson_time_for_weekday(dars_vaqti, today) or "")
            if today.weekday() in lesson_days
            else None
        )
        tomorrow_time = (
            _parse_lesson_time(get_lesson_time_for_weekday(dars_vaqti, tomorrow) or "")
            if tomorrow.weekday() in lesson_days
            else None
        )
        # Nothing before the group's lesson start date (Boshlanish_Sanasi).
        if start_date is not None and today < start_date:
            today_time = None
        if start_date is not None and tomorrow < start_date:
            tomorrow_time = None
        if today_time is not None and await is_lesson_cancelled(
            group_name, today.isoformat(), 1
        ):
            # Teacher pressed "🚫 Bugungi dars bo‘lmaydi" (first session).
            today_time = None
        if today_time is None and tomorrow_time is None:
            continue

        counter = await get_group_counter(group_name)
        last_reminded = counter.get("last_reminded_date") if counter else None
        last_1h_reminded = counter.get("last_1h_reminded_date") if counter else None

        active_in_group = students_by_group.get(group_name.lower(), [])
        group_tg_id = (await resolve_group_chat_id(group))

        # --- Tier 1: Advance reminder ---
        target_advance_date: Optional[date] = None
        reminder_key: Optional[str] = None
        time_str = ""

        if (
            tomorrow_time is not None
            and tomorrow_time < time(10, 0)
            and time(20, 0) <= now.time() < time(20, 15)
            and last_reminded != tomorrow.isoformat()
        ):
            target_advance_date = tomorrow
            reminder_key = "reminder_evening_before"
            time_str = tomorrow_time.strftime("%H:%M")
        elif (
            today_time is not None
            and today_time >= time(10, 0)
            and time(8, 0) <= now.time() < time(8, 15)
            and last_reminded != today.isoformat()
        ):
            target_advance_date = today
            reminder_key = "reminder_morning_today"
            time_str = today_time.strftime("%H:%M")

        if target_advance_date and reminder_key:
            if group_tg_id:
                await send_group_chat_message(
                    bot,
                    group,
                    t(
                        reminder_key,
                        "latn",
                        group=html.escape(group_name),
                        time=time_str,
                    ),
                )

            for student in active_in_group:
                stu_id = str(student.get("Talaba_ID", "")).strip()
                stu_name = str(student.get("F.I.O.", "")).strip() or stu_id
                stu_chat_id = _parse_int_chat_id(student.get("Talaba_Chat_ID"))
                parent_cids = _collect_parent_chat_ids(
                    student,
                    exclude_chat_id=stu_chat_id,
                    phone_to_parent_cids=phone_map,
                )

                if stu_chat_id and stu_chat_id not in parent_cids:
                    s_bucket = student_payloads.setdefault(stu_chat_id, [])
                    if not any(
                        x["group_name"].lower() == group_name.lower()
                        and x["reminder_key"] == reminder_key
                        for x in s_bucket
                    ):
                        s_bucket.append(
                            {
                                "student_id": stu_id,
                                "group_name": group_name,
                                "reminder_key": reminder_key,
                                "time_str": time_str,
                                "lesson_date": target_advance_date.isoformat(),
                            }
                        )

                for p_cid in parent_cids:
                    p_bucket = parent_payloads.setdefault(p_cid, [])
                    if not any(
                        x["student_id"] == stu_id
                        and x["group_name"].lower() == group_name.lower()
                        and x["reminder_key"] == reminder_key
                        for x in p_bucket
                    ):
                        p_bucket.append(
                            {
                                "student_id": stu_id,
                                "student_name": stu_name,
                                "group_name": group_name,
                                "reminder_key": reminder_key,
                                "time_str": time_str,
                                "lesson_date": target_advance_date.isoformat(),
                            }
                        )

            await upsert_group_counter(
                group_name, last_reminded_date=target_advance_date.isoformat()
            )

        # --- Tier 2: 1 hour before lesson start ---
        if today_time is not None and last_1h_reminded != today.isoformat():
            time_str = today_time.strftime("%H:%M")
            lesson_dt = datetime.combine(today, today_time, tzinfo=TZ)
            seconds_until_lesson = (lesson_dt - now).total_seconds()
            if 3300 <= seconds_until_lesson <= 3660:
                for student in active_in_group:
                    stu_id = str(student.get("Talaba_ID", "")).strip()
                    stu_name = str(student.get("F.I.O.", "")).strip() or stu_id
                    stu_chat_id = _parse_int_chat_id(student.get("Talaba_Chat_ID"))
                    parent_cids = _collect_parent_chat_ids(
                        student,
                        exclude_chat_id=stu_chat_id,
                        phone_to_parent_cids=phone_map,
                    )

                    if stu_chat_id and stu_chat_id not in parent_cids:
                        s_bucket = student_payloads.setdefault(stu_chat_id, [])
                        if not any(
                            x["group_name"].lower() == group_name.lower()
                            and x["reminder_key"] == "reminder_1h_before"
                            for x in s_bucket
                        ):
                            s_bucket.append(
                                {
                                    "student_id": stu_id,
                                    "group_name": group_name,
                                    "reminder_key": "reminder_1h_before",
                                    "time_str": time_str,
                                    "lesson_date": today.isoformat(),
                                }
                            )

                    for p_cid in parent_cids:
                        p_bucket = parent_payloads.setdefault(p_cid, [])
                        if not any(
                            x["student_id"] == stu_id
                            and x["group_name"].lower() == group_name.lower()
                            and x["reminder_key"] == "reminder_1h_before"
                            for x in p_bucket
                        ):
                            p_bucket.append(
                                {
                                    "student_id": stu_id,
                                    "student_name": stu_name,
                                    "group_name": group_name,
                                    "reminder_key": "reminder_1h_before",
                                    "time_str": time_str,
                                    "lesson_date": today.isoformat(),
                                }
                            )

                await upsert_group_counter(
                    group_name, last_1h_reminded_date=today.isoformat()
                )

    # Flush: every student / parent still gets an individual DM, but observers
    # receive ONE copy per unique group reminder (digest) instead of one per DM.
    async with observers.digest_scope(bot) as digest:
        await _flush_lesson_reminder_dms(bot, student_payloads, parent_payloads, digest)


def _register_reminder_digest(digest: Any, item: dict[str, Any], recipient: str) -> None:
    group_name = str(item.get("group_name") or "")
    bodies = {
        lang: t(item["reminder_key"], lang, group=html.escape(group_name), time=item["time_str"])
        for lang in ("latn", "cyrl")
    }
    digest.add(
        group=group_name,
        kind=str(item["reminder_key"]),
        when=f"{item.get('lesson_date') or ''} {item.get('time_str') or ''}".strip(),
        bodies=bodies,
        recipient=recipient,
    )


async def _flush_lesson_reminder_dms(
    bot: Bot,
    student_payloads: dict[int, list[dict[str, Any]]],
    parent_payloads: dict[int, list[dict[str, Any]]],
    digest: Any,
) -> None:
    # Flush student DMs (1 message per student)
    for stu_cid, s_items in student_payloads.items():
        s_lang = await get_user_lang(stu_cid)
        s_prefix = (
            dual_role_header("student", s_lang)
            if await has_dual_student_parent_role(stu_cid)
            else ""
        )
        blocks = [
            t(
                it["reminder_key"],
                s_lang,
                group=html.escape(it["group_name"]),
                time=it["time_str"],
            )
            for it in s_items
        ]
        combined_stu = f"{s_prefix}" + "\n\n━━━━━━━━━━━━━━\n\n".join(blocks)
        if await _safe_send_message(bot, stu_cid, combined_stu):
            for it in s_items:
                _register_reminder_digest(digest, it, str(it.get("student_id") or f"chat:{stu_cid}"))

    # Flush parent DMs (Strictly 1 message per parent)
    for p_cid, p_items in parent_payloads.items():
        p_lang = await get_user_lang(p_cid)
        is_dual = await has_dual_student_parent_role(p_cid)
        combined_par = _format_lesson_parent_combined_message(
            items=p_items, lang=p_lang, has_dual_role=is_dual
        )
        if await _safe_send_message(bot, p_cid, combined_par):
            for it in p_items:
                _register_reminder_digest(digest, it, str(it.get("student_id") or f"chat:{p_cid}"))


# ----------------------------------------------------------------------
# 3. 30-Minute Auto-Publish Lesson Topics (1 Parent = 1 Message)
# ----------------------------------------------------------------------


def _parse_topic_timestamp(raw_ts: Any) -> Optional[datetime]:
    val = str(raw_ts or "").strip()
    if not val:
        return None
    normalized = val.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
            try:
                dt = datetime.strptime(val, fmt)
                break
            except ValueError:
                dt = None
        if dt is None:
            return None

    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc)

    now_utc = now_tashkent().astimezone(timezone.utc).replace(tzinfo=None)
    if dt > now_utc + timedelta(minutes=5):
        return dt.replace(tzinfo=TZ).astimezone(timezone.utc)
    return dt.replace(tzinfo=timezone.utc)


def _fmt_topic_date_str(raw_date: str, lang: str) -> str:
    cleaned = str(raw_date or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        try:
            cleaned = datetime.strptime(cleaned, "%Y-%m-%d").strftime("%d.%m")
        except ValueError:
            pass
    return format_uz_date(cleaned, lang)


def _format_topic_group_block(
    group_name: str,
    topic_rows: list[dict[str, Any]],
    teacher_name: str,
    lang: str,
    children_names: Optional[list[str]] = None,
) -> str:
    modes = {str(r.get("edit_mode") or "new").strip() for r in topic_rows}
    if modes == {"appended"}:
        header = (
            "➕ Мавзуларга қўшимча киритилди"
            if lang == "cyrl"
            else "➕ Mavzularga qo'shimcha kiritildi"
        )
    elif "edited" in modes or ("appended" in modes and "new" not in modes):
        header = (
            "✏️ Дарс мавзуси ўзгартирилди"
            if lang == "cyrl"
            else "✏️ Dars mavzusi o'zgartirildi"
        )
    else:
        header = (
            "📚 Янги дарс мавзуси ва режаси"
            if lang == "cyrl"
            else "📚 Yangi dars mavzusi va rejasi"
        )

    lbl_group = "📚 Гуруҳ:" if lang == "cyrl" else "📚 Guruh:"
    lbl_date = "📅 Сана:" if lang == "cyrl" else "📅 Sana:"
    lbl_topic = "📖 Мавзу:" if lang == "cyrl" else "📖 Mavzu:"
    lbl_plan = (
        "📝 Дарс мазмуни / Уйга вазифа:"
        if lang == "cyrl"
        else "📝 Dars mazmuni / Uyga vazifa:"
    )

    child_header = ""
    if children_names:
        names_escaped = ", ".join(html.escape(n) for n in children_names)
        if len(children_names) > 1:
            child_header = (
                f"👶 Фарзандларингиз: <b>{names_escaped}</b>\n"
                if lang == "cyrl"
                else f"👶 Farzandlaringiz: <b>{names_escaped}</b>\n"
            )
        else:
            child_header = (
                f"👶 Фарзандингиз: <b>{names_escaped}</b>\n"
                if lang == "cyrl"
                else f"👶 Farzandingiz: <b>{names_escaped}</b>\n"
            )

    row_blocks: list[str] = []
    for r in topic_rows:
        d_fmt = _fmt_topic_date_str(str(r.get("lesson_date", "")), lang)
        top_val = str(r.get("topic") or r.get("topic_title") or "—").strip()
        pln_val = str(r.get("plan") or r.get("lesson_details") or "—").strip()
        if len(pln_val) > 600:
            pln_val = pln_val[:597] + "..."
        row_blocks.append(
            f"{lbl_date} <b>{html.escape(d_fmt)}</b>\n"
            f"{lbl_topic} <b>{html.escape(top_val)}</b>\n"
            f"{lbl_plan}\n<i>{html.escape(pln_val)}</i>"
        )

    return (
        f"<b>{html.escape(header)}</b>\n\n"
        f"{child_header}"
        f"{lbl_group} <b>{html.escape(group_name)}</b>\n\n"
        + "\n\n".join(row_blocks)
        + f"\n\n{_teacher_signature(teacher_name, lang)}"
    )


async def _resolve_topic_teacher_name(
    sheets: SheetsManager,
    row_teacher_id: Any,
    fallback_name: str,
    group: Optional[dict[str, Any]],
) -> str:
    if fallback_name and fallback_name.strip():
        return fallback_name.strip()

    tid = _parse_int_chat_id(row_teacher_id)
    if tid:
        try:
            s_tch = await sheets.a_get_teacher_by_chat_id(tid)
            if s_tch and str(s_tch.get("F.I.O.", "")).strip():
                fio = str(s_tch["F.I.O."]).strip()
                if fio != "Ma'lumot kiritilmagan":
                    return fio
        except Exception:
            pass
        db_t = await get_teacher_by_telegram_id(tid)
        if db_t and str(db_t.get("full_name", "")).strip():
            return str(db_t["full_name"]).strip()
        db_u = await get_user(tid)
        if db_u and str(db_u.get("full_name", "")).strip():
            return str(db_u["full_name"]).strip()

    if group:
        g_cid = _parse_int_chat_id(group.get("Ustoz_Chat_ID"))
        if g_cid:
            db_t = await get_teacher_by_telegram_id(g_cid)
            if db_t and str(db_t.get("full_name", "")).strip():
                return str(db_t["full_name"]).strip()
            db_u = await get_user(g_cid)
            if db_u and str(db_u.get("full_name", "")).strip():
                return str(db_u["full_name"]).strip()
        g_tid = str(group.get("Ustoz_ID", "")).strip()
        if g_tid:
            try:
                t_rec = await sheets.a_get_teacher_by_id(g_tid)
                if t_rec and str(t_rec.get("F.I.O.", "")).strip():
                    return str(t_rec["F.I.O."]).strip()
            except Exception:
                pass
    return "Ustoz"


async def auto_publish_pending_topics(bot: Bot) -> None:
    try:
        async with db_connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM lesson_topics WHERE COALESCE(is_published, 0) = 0;"
            ) as cur:
                raw_rows = [dict(r) for r in await cur.fetchall()]
    except Exception as exc:
        logger.exception("Failed querying pending lesson topics: %s", exc)
        return

    if not raw_rows:
        return

    now_utc = now_tashkent().astimezone(timezone.utc)
    ready_by_group: dict[str, list[dict[str, Any]]] = {}

    for row in raw_rows:
        ts = _parse_topic_timestamp(row.get("updated_at") or row.get("created_at"))
        if ts is None:
            continue
        if (now_utc - ts).total_seconds() >= 1800:
            grp = str(row.get("group_name") or "").strip()
            if grp:
                ready_by_group.setdefault(grp, []).append(row)

    if not ready_by_group:
        return

    sheets = get_sheets_manager()
    try:
        all_groups = await asyncio.to_thread(sheets.get_all_groups)
        all_active_students = await asyncio.to_thread(
            sheets.get_all_students, None, True
        )
    except Exception as exc:
        logger.exception("Failed loading groups/students for topic auto-publish: %s", exc)
        return

    groups_by_lower = {
        g.get("Guruh_Nomi", "").strip().lower(): g
        for g in all_groups
        if g.get("Guruh_Nomi", "").strip()
    }
    students_by_group: dict[str, list[dict[str, Any]]] = {}
    for s in all_active_students:
        g_key = str(s.get("Guruh", "")).strip().lower()
        if g_key:
            students_by_group.setdefault(g_key, []).append(s)
    phone_map = _build_phone_parent_map(all_active_students)

    student_payloads: dict[int, list[dict[str, Any]]] = {}
    parent_payloads: dict[int, dict[str, dict[str, Any]]] = {}

    for group_name, topic_rows in ready_by_group.items():
        group_key = group_name.lower()
        group = groups_by_lower.get(group_key)
        canonical_name = (
            str(group.get("Guruh_Nomi", "")).strip() if group else group_name
        )
        first_row = topic_rows[0]
        teacher_name = await _resolve_topic_teacher_name(
            sheets,
            first_row.get("teacher_id"),
            str(first_row.get("teacher_name") or ""),
            group,
        )

        # 1. Group Telegram Chat (Latin)
        if group:
            if (await resolve_group_chat_id(group)) is not None:
                grp_msg = _format_topic_group_block(
                    group_name=canonical_name,
                    topic_rows=topic_rows,
                    teacher_name=teacher_name,
                    lang="latn",
                )
                topic_dates = ",".join(
                    sorted(str(r.get("lesson_date", "")).strip() for r in topic_rows)
                )
                await send_group_chat_message(
                    bot, group, grp_msg, dedupe=("topic", canonical_name, "", topic_dates)
                )

        # 2. Collect Students & Parents across all ready groups
        for stu in students_by_group.get(group_key, []):
            stu_id = str(stu.get("Talaba_ID", "")).strip()
            stu_name = str(stu.get("F.I.O.", "")).strip() or stu_id
            stu_cid = _parse_int_chat_id(stu.get("Talaba_Chat_ID"))
            parent_cids = _collect_parent_chat_ids(
                stu, exclude_chat_id=stu_cid, phone_to_parent_cids=phone_map
            )

            if stu_cid and stu_cid not in parent_cids:
                s_bucket = student_payloads.setdefault(stu_cid, [])
                if not any(x["group_key"] == group_key for x in s_bucket):
                    s_bucket.append(
                        {
                            "group_key": group_key,
                            "group_name": canonical_name,
                            "topic_rows": topic_rows,
                            "teacher_name": teacher_name,
                        }
                    )

            for p_cid in parent_cids:
                p_groups = parent_payloads.setdefault(p_cid, {})
                entry = p_groups.setdefault(
                    group_key,
                    {
                        "group_name": canonical_name,
                        "topic_rows": topic_rows,
                        "teacher_name": teacher_name,
                        "children_names": [],
                    },
                )
                if stu_name and stu_name not in entry["children_names"]:
                    entry["children_names"].append(stu_name)

        published_dates = [
            str(r.get("lesson_date", "")).strip()
            for r in topic_rows
            if str(r.get("lesson_date", "")).strip()
        ]
        await mark_topics_published(group_name, lesson_dates=published_dates)

    # Flush Student DMs
    for stu_cid, s_entries in student_payloads.items():
        s_lang = await get_user_lang(stu_cid)
        s_prefix = (
            dual_role_header("student", s_lang)
            if await has_dual_student_parent_role(stu_cid)
            else ""
        )
        s_blocks = [
            _format_topic_group_block(
                group_name=e["group_name"],
                topic_rows=e["topic_rows"],
                teacher_name=e["teacher_name"],
                lang=s_lang,
            )
            for e in s_entries
        ]
        await _safe_send_message(
            bot,
            stu_cid,
            f"{s_prefix}" + "\n\n━━━━━━━━━━━━━━\n\n".join(s_blocks),
            dedupe=("topic", "", "student", today_tashkent().isoformat()),
        )

    # Flush Parent DMs (Strictly 1 combined message per parent)
    for p_cid, grp_map in parent_payloads.items():
        p_lang = await get_user_lang(p_cid)
        p_prefix = (
            dual_role_header(
                "parent",
                p_lang,
                [n for entry in grp_map.values() for n in entry["children_names"]],
            )
            if await has_dual_student_parent_role(p_cid)
            else ""
        )
        p_blocks = [
            _format_topic_group_block(
                group_name=entry["group_name"],
                topic_rows=entry["topic_rows"],
                teacher_name=entry["teacher_name"],
                lang=p_lang,
                children_names=entry["children_names"],
            )
            for entry in grp_map.values()
        ]
        await _safe_send_message(
            bot,
            p_cid,
            f"{p_prefix}" + "\n\n━━━━━━━━━━━━━━\n\n".join(p_blocks),
            dedupe=("topic", "", "parent", today_tashkent().isoformat()),
        )


# ----------------------------------------------------------------------
# 4. 1-Day-Ahead Polite Teacher Topic Reminder (Daily at 18:00 Asia/Tashkent)
# ----------------------------------------------------------------------


async def teacher_topic_reminder(bot: Bot) -> None:
    now = now_tashkent()
    tomorrow = now.date() + timedelta(days=1)
    tomorrow_date_str = tomorrow.strftime("%d.%m")
    tomorrow_iso = tomorrow.isoformat()
    sheets = get_sheets_manager()

    try:
        groups = await asyncio.to_thread(sheets.get_all_groups)
    except Exception as exc:
        logger.exception("Failed loading groups for teacher topic reminder: %s", exc)
        return
    groups = await group_freeze.active_groups(groups)

    for group in groups:
        group_name = group.get("Guruh_Nomi", "").strip()
        if not group_name:
            continue

        lesson_days = parse_weekdays(group.get("Dars_Kunlari", ""))
        if tomorrow.weekday() not in lesson_days:
            continue

        ustoz_chat_id = _parse_int_chat_id(group.get("Ustoz_Chat_ID"))
        if not ustoz_chat_id:
            continue

        existing_topic = await get_lesson_topic(
            group_name, tomorrow_date_str
        ) or await get_lesson_topic(group_name, tomorrow_iso)
        if existing_topic and (
            existing_topic.get("topic") or existing_topic.get("topic_title")
        ):
            continue

        t_lang = await get_user_lang(ustoz_chat_id)
        teacher_rec = await sheets.a_get_teacher_by_chat_id(ustoz_chat_id)
        db_teacher = await get_teacher_by_telegram_id(ustoz_chat_id)
        db_user = await get_user(ustoz_chat_id)
        teacher_name = (
            (teacher_rec.get("F.I.O.") if teacher_rec else "")
            or (db_teacher.get("full_name") if db_teacher else "")
            or (db_user.get("full_name") if db_user else "")
            or ("Устоз" if t_lang == "cyrl" else "Ustoz")
        )

        tomorrow_formatted = format_uz_date(tomorrow_date_str, t_lang)
        if t_lang == "cyrl":
            msg_text = (
                f"Ассалому алайкум, ҳурматли <b>{html.escape(teacher_name)}</b> устоз!\n\n"
                f"Эртага ({html.escape(tomorrow_formatted)}) «<b>{html.escape(group_name)}</b>» "
                f"гуруҳида дарсингиз бор.\n"
                f"Талабалар ва ота-оналар олдиндан тайёрланишлари учун эртанги дарс "
                f"мавзуси ва режасини киритиб қўйишингизни илтимос қиламиз."
            )
        else:
            msg_text = (
                f"Assalomu alaykum, hurmatli <b>{html.escape(teacher_name)}</b> ustoz!\n\n"
                f"Ertaga ({html.escape(tomorrow_formatted)}) «<b>{html.escape(group_name)}</b>» "
                f"guruhida darsingiz bor.\n"
                f"Talabalar va ota-onalar oldindan tayyorlanishlari uchun ertangi dars "
                f"mavzusi va rejasini kiritib qo'yishingizni iltimos qilamiz."
            )

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=t("btn_enter_topic_plan", t_lang),
                        callback_data=f"enter_topic:{group_name}:{tomorrow_date_str}",
                    )
                ]
            ]
        )
        await _safe_send_message(bot, ustoz_chat_id, msg_text, reply_markup=kb)
        await asyncio.sleep(0.5)


# ----------------------------------------------------------------------
# 5. Weekly Debt Reminder (Every Monday at 10:00 Asia/Tashkent)
#    Strictly 1 Combined Message per Parent (`parent_payloads`)
# ----------------------------------------------------------------------


def _format_weekly_debt_parent_message(
    items: list[dict[str, Any]],
    lang: str,
    card_number: str,
    card_owner: str,
    has_dual_role: bool,
) -> str:
    prefix = (
        dual_role_header("parent", lang, [str(it.get("student_name") or "") for it in items])
        if has_dual_role
        else ""
    )
    currency = "сўм" if lang == "cyrl" else "so'm"
    month_unit = "ой" if lang == "cyrl" else "oy"

    grouped: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        grouped.setdefault(it["group_name"].strip().lower(), []).append(it)

    blocks: list[str] = []
    grand_total = 0

    for grp_items in grouped.values():
        group_name = grp_items[0]["group_name"]
        fee = int(grp_items[0]["fee"])
        total_months = sum(int(x["months"]) for x in grp_items)
        group_sum = sum(int(x["total"]) for x in grp_items)
        grand_total += group_sum

        seen_names: list[str] = []
        seen_debts: list[str] = []
        for x in grp_items:
            nm = str(x["student_name"]).strip()
            if nm and nm not in seen_names:
                seen_names.append(nm)
            db_str = str(x["debts"]).strip()
            if db_str and db_str not in seen_debts:
                seen_debts.append(db_str)

        names_str = ", ".join(html.escape(n) for n in seen_names)
        debts_str = ", ".join(html.escape(d) for d in seen_debts)

        if len(seen_names) > 1:
            if lang == "cyrl":
                blocks.append(
                    f"👶 Фарзандларингиз: <b>{names_str}</b>\n"
                    f"📚 Гуруҳ: <b>{html.escape(group_name)}</b>\n"
                    f"🗓 Тўланмаган ойлар: <i>{debts_str}</i>\n"
                    f"💰 Қарздорлик: <b>{total_months} {month_unit} × {_format_uzs(fee)} = {_format_uzs(group_sum)} {currency}</b>"
                )
            else:
                blocks.append(
                    f"👶 Farzandlaringiz: <b>{names_str}</b>\n"
                    f"📚 Guruh: <b>{html.escape(group_name)}</b>\n"
                    f"🗓 To‘lanmagan oylar: <i>{debts_str}</i>\n"
                    f"💰 Qarzdorlik: <b>{total_months} {month_unit} × {_format_uzs(fee)} = {_format_uzs(group_sum)} {currency}</b>"
                )
        else:
            if lang == "cyrl":
                blocks.append(
                    f"👶 Фарзандингиз: <b>{names_str}</b>\n"
                    f"📚 Гуруҳ: <b>{html.escape(group_name)}</b>\n"
                    f"🗓 Тўланмаган ойлар: <i>{debts_str}</i>\n"
                    f"💰 Қарздорлик: <b>{total_months} {month_unit} × {_format_uzs(fee)} = {_format_uzs(group_sum)} {currency}</b>"
                )
            else:
                blocks.append(
                    f"👶 Farzandingiz: <b>{names_str}</b>\n"
                    f"📚 Guruh: <b>{html.escape(group_name)}</b>\n"
                    f"🗓 To‘lanmagan oylar: <i>{debts_str}</i>\n"
                    f"💰 Qarzdorlik: <b>{total_months} {month_unit} × {_format_uzs(fee)} = {_format_uzs(group_sum)} {currency}</b>"
                )

    header = (
        "⚠️ <b>Қарздорлик эслатмаси</b>"
        if lang == "cyrl"
        else "⚠️ <b>Qarzdorlik eslatmasi</b>"
    )
    total_line = (
        (
            f"\n💵 <b>Умумий қарздорлик: {_format_uzs(grand_total)} {currency}</b>"
            if lang == "cyrl"
            else f"\n💵 <b>Umumiy qarzdorlik: {_format_uzs(grand_total)} {currency}</b>"
        )
        if len(grouped) > 1
        else ""
    )
    card_block = t(
        "payment_card_block",
        lang,
        card_number=html.escape(card_number),
        card_owner=html.escape(card_owner),
    )

    body = "\n\n━━━━━━━━━━━━━━\n\n".join(blocks)
    return (
        f"{prefix}{header}\n\n"
        f"{body}{total_line}\n\n"
        f"{card_block}\n\n"
        f"{debt_closing(lang)}"
    )


def _weekly_debt_period_text(
    child_debt: Optional[dict[str, Any]], raw_debts: str, lang: str
) -> str:
    """HTML-safe list of unpaid periods (current cycles + legacy labels)."""
    parts: list[str] = []
    if child_debt:
        overrides = child_debt.get("overrides") or {}

        def _period(raw_title: str) -> str:
            label = format_cycle_title(raw_title, lang)
            ov = overrides.get(raw_title)
            if not ov:
                return label
            remaining = int(ov.get("remaining_lessons") or 0)
            if lang == "cyrl":
                return f"{label} — қолган {remaining} та дарс"
            return f"{label} — qolgan {remaining} ta dars"

        for cyc in child_debt.get("cycles") or []:
            title = str(cyc.get("title") or "").strip()
            if title:
                parts.append(_period(title))
        for title in child_debt.get("extra_titles") or []:
            parts.append(_period(str(title).strip()))
        for leg in child_debt.get("legacy") or []:
            label = str(leg.get("label") or "").strip()
            if label and label != "—":
                parts.append(html.escape(label))
    if not parts:
        cleaned = str(raw_debts or "").strip()
        if cleaned and not cleaned.isdigit():
            parts = [
                format_cycle_title(x.strip(), lang)
                for x in cleaned.split(";")
                if x.strip() and x.strip() != "0"
            ]
    seen: list[str] = []
    for part in parts:
        if part not in seen:
            seen.append(part)
    return ", ".join(seen) if seen else "—"


async def _resolve_weekly_parent_name(
    par_chat_id: int,
    items: list[dict[str, Any]],
    students_by_id: dict[str, dict[str, Any]],
    lang: str,
) -> str:
    for it in items:
        stu = students_by_id.get(str(it.get("student_id") or "").strip()) or {}
        for cid_col, name_col in (
            ("Otasi_Chat_ID", "Otasi_FIO"),
            ("Onasi_Chat_ID", "Onasi_FIO"),
            ("OtaOna_Chat_ID", "Otasi_FIO"),
        ):
            if _parse_int_chat_id(stu.get(cid_col)) == par_chat_id:
                name = str(stu.get(name_col) or "").strip()
                if name:
                    return name
    db_user = await get_user(par_chat_id)
    if db_user and str(db_user.get("full_name") or "").strip():
        return str(db_user["full_name"]).strip()
    return "ota-ona" if lang != "cyrl" else "ота-она"


_SIGNATURE_LINES = ("Mishkat NTM Ma'muriyati", "Мишкат НТМ Маъмурияти")


def insert_before_signature(text: str, block: str) -> str:
    """Puts ``block`` above the official signature line (or at the end)."""
    if not block:
        return text
    lines = text.rstrip().split("\n")
    for idx in range(len(lines) - 1, -1, -1):
        if any(sig in lines[idx] for sig in _SIGNATURE_LINES):
            head = "\n".join(lines[:idx]).rstrip()
            return f"{head}\n\n{block}\n\n" + "\n".join(lines[idx:])
    return f"{text.rstrip()}\n\n{block}"


@delivery.reports_to_admins
async def weekly_debt_reminder(bot: Bot) -> None:
    sheets = get_sheets_manager()
    try:
        debtors = await asyncio.to_thread(sheets.get_debtors)
        groups = await asyncio.to_thread(sheets.get_all_groups)
        all_students = await asyncio.to_thread(sheets.get_all_students, None, False)
    except Exception as exc:
        logger.exception("Failed fetching debtors/groups for weekly reminder: %s", exc)
        return
    # ❄️ Frozen groups: no individual (student / parent) or group debt reminder.
    frozen_keys = await group_freeze.frozen_keys_for(groups)
    groups = [g for g in groups if group_freeze.group_key(g.get("Guruh_Nomi")) not in frozen_keys]
    debtors = [d for d in debtors if group_freeze.group_key(d.get("Guruh")) not in frozen_keys]
    all_students = [
        s for s in all_students if group_freeze.group_key(s.get("Guruh")) not in frozen_keys
    ]

    card_number, card_owner = _get_payment_card_info()
    card_esc = html.escape(card_number)
    owner_esc = html.escape(card_owner)

    groups_by_lower = {
        g.get("Guruh_Nomi", "").strip().lower(): g
        for g in groups
        if g.get("Guruh_Nomi", "").strip()
    }
    default_fee = _get_default_monthly_fee()
    group_fees = {
        k: _parse_group_fee(g) for k, g in groups_by_lower.items()
    }
    phone_map = _build_phone_parent_map(all_students)

    # Merge pre-system (legacy) debts: students owing ONLY legacy cycles are
    # reminded too, and every total combines legacy + current unpaid cycles.
    try:
        legacy_map = await get_unpaid_legacy_debts_map()
    except Exception as exc:
        logger.exception("Failed loading legacy debts for weekly reminder: %s", exc)
        legacy_map = {}
    known_sids = {str(d.get("Talaba_ID", "")).strip() for d in debtors}
    students_by_id = {str(s.get("Talaba_ID", "")).strip(): s for s in all_students}
    for l_sid in legacy_map:
        if l_sid not in known_sids and l_sid in students_by_id:
            debtors.append(dict(students_by_id[l_sid]))
            known_sids.add(l_sid)
    try:
        child_debts = await compute_children_debts(
            sheets, debtors, group_fees, default_fee, legacy_map=legacy_map
        )
    except Exception as exc:
        logger.exception("Failed computing combined debts: %s", exc)
        child_debts = []
    child_by_sid = {c["student_id"]: c for c in child_debts}

    student_payloads: dict[int, list[dict[str, Any]]] = {}
    parent_payloads: dict[int, list[dict[str, Any]]] = {}

    for student in debtors:
        debts = student.get("Qarzdor_Oylar", "").strip()
        child_debt = child_by_sid.get(str(student.get("Talaba_ID", "")).strip())
        months = (
            child_debt["total_months"] if child_debt else _count_debt_months(debts)
        )
        if months <= 0:
            continue

        stu_id = str(student.get("Talaba_ID", "")).strip()
        group_raw = student.get("Guruh", "").strip()
        student_name = student.get("F.I.O.", "").strip() or stu_id
        fee = group_fees.get(group_raw.lower(), default_fee)
        total = child_debt["total_sum"] if child_debt else months * fee
        paid = int(child_debt.get("paid_sum") or 0) if child_debt else 0
        gross = int(child_debt.get("gross_sum") or 0) if child_debt else total
        if total <= 0:
            continue

        item = {
            "student_id": stu_id,
            "student_name": student_name,
            "group_name": group_raw,
            "debts": debts,
            "months": months,
            "fee": fee,
            "total": total,
            "paid": paid,
            "gross": max(gross, total + paid),
        }

        stu_chat_id = _parse_int_chat_id(student.get("Talaba_Chat_ID"))
        parent_cids = _collect_parent_chat_ids(
            student, exclude_chat_id=stu_chat_id, phone_to_parent_cids=phone_map
        )

        if stu_chat_id and stu_chat_id not in parent_cids:
            s_bucket = student_payloads.setdefault(stu_chat_id, [])
            if not any(
                x["student_id"] == stu_id and x["group_name"].lower() == group_raw.lower()
                for x in s_bucket
            ):
                s_bucket.append(item)

        for par_chat_id in parent_cids:
            p_bucket = parent_payloads.setdefault(par_chat_id, [])
            if not any(
                x["student_id"] == stu_id and x["group_name"].lower() == group_raw.lower()
                for x in p_bucket
            ):
                p_bucket.append(item)

        # 🔗 Linked family bot users: separate, clearly titled weekly reminder.
        try:
            from app.announcements import family_debt_details
            from app.services import family_links

            if await family_links.links_for_student(stu_id):
                await family_links.notify_family_links(
                    bot,
                    stu_id,
                    "reminder",
                    student_name=student_name,
                    group=group_raw,
                    amount=int(total),
                    details=family_debt_details(child_debt or {}),
                    exclude=[stu_chat_id, *parent_cids],
                )
        except Exception:
            logger.exception("Family weekly reminder failed for %s", stu_id)

    # ⚠️ "Qolgan to'lovlar" (exact DD.MM.YYYY – DD.MM.YYYY ranges) per child.
    remaining_cache: dict[str, list[dict[str, Any]]] = {}

    async def _remaining_entries(it: dict[str, Any]) -> list[dict[str, Any]]:
        sid = str(it.get("student_id") or "")
        if sid not in remaining_cache:
            stu_row = dict(students_by_id.get(sid) or {"Talaba_ID": sid, "F.I.O.": it.get("student_name")})
            remaining_cache[sid] = await remaining_payments.student_entries(
                stu_row, str(it.get("group_name") or ""), sheets
            )
        return remaining_cache[sid]

    # 1) Student DMs (one reminder per unpaid group, upfront Lesson-1 wording)
    for stu_cid, s_items in student_payloads.items():
        s_lang = await get_user_lang(stu_cid)
        s_prefix = (
            dual_role_header("student", s_lang)
            if await has_dual_student_parent_role(stu_cid)
            else ""
        )
        for it in s_items:
            s_msg = t(
                "weekly_debt_student_dm",
                s_lang,
                student_name=html.escape(it["student_name"]),
                group_name=html.escape(it["group_name"]),
                debts=_weekly_debt_period_text(
                    child_by_sid.get(it["student_id"]), it["debts"], s_lang
                ),
                amount=_format_uzs(int(it["total"])),
                total_fee=_format_uzs(int(it["gross"])),
                paid=_format_uzs(int(it["paid"])),
                card_number=card_esc,
                card_owner=owner_esc,
            )
            s_block = remaining_payments.render_block(
                [(it["student_name"], await _remaining_entries(it))], s_lang
            )
            s_msg = insert_before_signature(s_msg, s_block)
            await _send_fee_reminder(bot, stu_cid, f"{s_prefix}{s_msg}", s_lang)
            await asyncio.sleep(0.05)

    # 2) Parent DMs (strictly 1 message per parent chat: single or combined)
    for par_chat_id, p_items in parent_payloads.items():
        p_lang = await get_user_lang(par_chat_id)
        is_dual = await has_dual_student_parent_role(par_chat_id)
        p_name = await _resolve_weekly_parent_name(
            par_chat_id, p_items, students_by_id, p_lang
        )
        p_prefix = (
            dual_role_header(
                "parent", p_lang, [str(it.get("student_name") or "") for it in p_items]
            )
            if is_dual
            else ""
        )
        if len(p_items) == 1:
            it = p_items[0]
            p_msg = t(
                "weekly_debt_parent_single_dm",
                p_lang,
                parent_name=html.escape(p_name),
                student_name=html.escape(it["student_name"]),
                group_name=html.escape(it["group_name"]),
                debts=_weekly_debt_period_text(
                    child_by_sid.get(it["student_id"]), it["debts"], p_lang
                ),
                amount=_format_uzs(int(it["total"])),
                total_fee=_format_uzs(int(it["gross"])),
                paid=_format_uzs(int(it["paid"])),
                card_number=card_esc,
                card_owner=owner_esc,
            )
        else:
            child_blocks = [
                t(
                    "weekly_debt_child_block",
                    p_lang,
                    student_name=html.escape(it["student_name"]),
                    group_name=html.escape(it["group_name"]),
                    debts=_weekly_debt_period_text(
                        child_by_sid.get(it["student_id"]), it["debts"], p_lang
                    ),
                    amount=_format_uzs(int(it["total"])),
                    total_fee=_format_uzs(int(it["gross"])),
                    paid=_format_uzs(int(it["paid"])),
                )
                for it in p_items
            ]
            p_msg = t(
                "weekly_debt_parent_multi_dm",
                p_lang,
                parent_name=html.escape(p_name),
                children_blocks="\n\n──────────────────\n\n".join(child_blocks),
                grand_total=_format_uzs(sum(int(it["total"]) for it in p_items)),
                grand_fee=_format_uzs(sum(int(it["gross"]) for it in p_items)),
                grand_paid=_format_uzs(sum(int(it["paid"]) for it in p_items)),
                card_number=card_esc,
                card_owner=owner_esc,
            )
        p_block = remaining_payments.render_block(
            [(it["student_name"], await _remaining_entries(it)) for it in p_items], p_lang
        )
        p_msg = insert_before_signature(p_msg, p_block)
        await _send_fee_reminder(bot, par_chat_id, f"{p_prefix}{p_msg}", p_lang)
        await asyncio.sleep(0.05)

    # 3) Stage 2 - Group Telegram Chat reminder: COUNT ONLY (no names / personal
    #    data). Only groups whose initial notice was already sent and that were
    #    not yet reminded this ISO week; nothing is sent once everyone has paid.
    for grp in groups:
        grp_name = str(grp.get("Guruh_Nomi", "")).strip()
        if not grp_name or not (await resolve_group_chat_id(grp)):
            continue
        if await maybe_send_group_weekly_reminder(bot, grp_name, group=grp):
            await asyncio.sleep(0.5)


async def _count_unpaid_active_students(sheets: SheetsManager, group_name: str) -> int:
    """Number of active ("O'qiyapti") students of the group who owe anything:
    unpaid cycles OR old (pre-system) months - the same rule as every
    Qarzdorlar list (Qarzdor_Oylar mirrors both via the old-debt token)."""
    from app.services.debt_raw import total_months

    students = await asyncio.to_thread(sheets.get_all_students, group_name, True)
    return sum(
        1
        for stu in students
        if total_months(str(stu.get("Qarzdor_Oylar", "") or "")) > 0
    )


async def maybe_send_group_weekly_reminder(
    bot: Bot,
    group_name: str,
    *,
    group: Optional[dict[str, Any]] = None,
    unpaid_count: Optional[int] = None,
) -> bool:
    """
    Stage 2: anonymized, count-only "Haftalik to‘lov eslatmasi" for the group's
    Telegram chat (`Guruh_TG_Chat_ID`) - never any student names.

    Sends only when the chat is linked, the initial notice was already sent
    (group_reminder_state.initial_sent == 1), the current Asia/Tashkent ISO week
    is not yet recorded in last_weekly_iso_week and at least one active student
    is still unpaid. With 0 unpaid students nothing is sent (auto-stop).
    Never raises. Returns True only when a message was actually delivered.
    """
    try:
        clean_name = str(group_name or "").strip()
        if not clean_name:
            return False
        sheets = get_sheets_manager()
        if group is None:
            group = await asyncio.to_thread(sheets.get_group, clean_name)
        if not group:
            return False
        if await group_freeze.is_group_frozen(clean_name, group):
            logger.info("[GROUP_WEEKLY] Skipped %r: group is frozen", clean_name)
            return False
        group_tg_id = (await resolve_group_chat_id(group))
        if not group_tg_id:
            logger.info("[GROUP_WEEKLY] Skipped %r: no Telegram group linked", clean_name)
            return False

        canonical_group = str(group.get("Guruh_Nomi", "")).strip() or clean_name
        iso_week = current_iso_week()
        state = await get_group_reminder_state(canonical_group)
        if (
            not state
            or int(state.get("initial_sent") or 0) != 1
            or state.get("last_weekly_iso_week") == iso_week
        ):
            return False

        if unpaid_count is None:
            unpaid_count = await _count_unpaid_active_students(sheets, canonical_group)
        if unpaid_count <= 0:
            return False

        claimed, previous_week = await claim_group_weekly_reminder(
            canonical_group, iso_week
        )
        if not claimed:
            return False

        group_msg = t(
            "group_weekly_reminder",
            "latn",
            month=html.escape(reminder_month_name("", "latn")),
            unpaid_count=unpaid_count,
        )
        delivered = await send_group_chat_message(bot, group, group_msg)
        if not delivered:
            await release_group_weekly_reminder(canonical_group, previous_week)
        return delivered
    except Exception:
        logger.exception("Group weekly reminder failed for %s", group_name)
        return False


async def send_group_initial_notice(
    bot: Bot,
    group_name: str,
    *,
    group: Optional[dict[str, Any]] = None,
) -> bool:
    """
    Stage 1: "Oylik to‘lov eslatmasi" (no unpaid count, no names), sent once
    when the 1-hour timer of group_reminder_state has elapsed, the group chat is
    linked and at least one active student is unpaid. On success it sets
    initial_sent = 1 and last_weekly_iso_week = current ISO week. Never raises.
    """
    try:
        clean_name = str(group_name or "").strip()
        if not clean_name:
            return False
        sheets = get_sheets_manager()
        if group is None:
            group = await asyncio.to_thread(sheets.get_group, clean_name)
        if not group:
            logger.warning("[INITIAL_NOTICE] Skipped %r: group not found in Guruhlar", clean_name)
            return False
        canonical_group = str(group.get("Guruh_Nomi", "")).strip() or clean_name
        raw_chat = group.get("Guruh_TG_Chat_ID")
        if not await resolve_group_chat_id(group):
            logger.warning(
                "[INITIAL_NOTICE] Skipped %r: Guruh_TG_Chat_ID missing/invalid (%r)",
                canonical_group,
                raw_chat,
            )
            return False

        unpaid = await _count_unpaid_active_students(sheets, canonical_group)
        if unpaid <= 0:
            logger.info(
                "[INITIAL_NOTICE] Skipped %r: no active unpaid students", canonical_group
            )
            return False
        if not await claim_group_initial_notice(canonical_group):
            logger.info(
                "[INITIAL_NOTICE] Skipped %r: already sent / claimed", canonical_group
            )
            return False

        card_number, card_owner = _get_payment_card_info()
        msg = t(
            "group_initial_notice",
            "latn",
            canonical_group=html.escape(canonical_group),
            card_esc=html.escape(card_number),
            owner_esc=html.escape(card_owner),
        )
        delivered = await send_group_chat_message(
            bot, group, msg, tag="[INITIAL_NOTICE]"
        )
        if delivered:
            logger.info(
                "[INITIAL_NOTICE] Sent to %r (chat %s, %d unpaid)",
                canonical_group,
                group.get("Guruh_TG_Chat_ID"),
                unpaid,
            )
        else:
            await release_group_initial_notice(canonical_group)
        return delivered
    except Exception:
        logger.exception("Group initial notice failed for %s", group_name)
        return False


# group key -> earliest time the (still unmet) initial notice is re-checked, so a
# due-but-not-sendable group (chat unlinked / everyone paid) does not hit Google
# Sheets every minute. The persistent timer in SQLite is never touched by this.
_initial_retry_after: dict[str, Any] = {}
_INITIAL_RETRY_DELAY = timedelta(minutes=10)


async def process_initial_group_notices(bot: Bot) -> None:
    """
    Runs every minute (and right after startup, so a restart never loses a
    pending 1-hour timer): sends every initial group notice whose
    initial_due_at has passed and whose initial_sent is still 0.
    """
    try:
        due_keys = await list_due_initial_group_notices()
    except Exception:
        logger.exception("Failed listing due initial group notices")
        return
    now = now_tashkent()
    pending = [
        k for k in due_keys if _initial_retry_after.get(k, now) <= now
    ]
    if not pending:
        return
    sheets = get_sheets_manager()
    try:
        groups = await asyncio.to_thread(sheets.get_all_groups)
    except Exception:
        logger.exception("Failed loading groups for initial group notices")
        return
    by_key: dict[str, dict[str, Any]] = {}
    for g in groups:
        g_name = str(g.get("Guruh_Nomi", "")).strip()
        if g_name:
            by_key[g_name.lower()] = g
            by_key.setdefault(" ".join(g_name.lower().split()), g)
    for key in pending:
        grp = by_key.get(key) or by_key.get(" ".join(str(key).split()))
        if grp is None:
            logger.warning(
                "[INITIAL_NOTICE] Pending timer for %r has no matching Guruhlar row "
                "(renamed/deleted?); retrying in %s",
                key,
                _INITIAL_RETRY_DELAY,
            )
            _initial_retry_after[key] = now + _INITIAL_RETRY_DELAY
            continue
        if await send_group_initial_notice(
            bot, str(grp.get("Guruh_Nomi", "")), group=grp
        ):
            _initial_retry_after.pop(key, None)
            await asyncio.sleep(0.5)
        else:
            _initial_retry_after[key] = now_tashkent() + _INITIAL_RETRY_DELAY


async def register_group_initial_notice(
    group_name: str, *, require_students: bool = True
) -> bool:
    """
    Starts the persistent 1-hour countdown (now_tashkent + 1h) of the initial
    group notice, unless one is already running or was already sent. Called when
    a student is added to a group and when /link_group links a group chat.
    Never raises. Returns True when a new timer was set.
    """
    try:
        clean_name = str(group_name or "").strip()
        if not clean_name:
            return False
        if require_students:
            students = await asyncio.to_thread(
                get_sheets_manager().get_all_students, clean_name, True
            )
            if not students:
                return False
        _initial_retry_after.pop(clean_name.lower(), None)
        return await ensure_group_initial_due(clean_name)
    except Exception:
        logger.exception("Could not start initial group notice timer for %s", group_name)
        return False


_group_reminder_tasks: set["asyncio.Task[Any]"] = set()
_registered_bot: Optional[Bot] = None


def schedule_group_initial_notice(bot: Optional[Bot], group_name: str) -> None:
    """
    Fire-and-forget wrapper so handlers never wait on Google Sheets reads.
    (`bot` is accepted for call-site symmetry; the timer itself is persistent
    and delivered by the scheduler.)
    """
    if not str(group_name or "").strip():
        return
    try:
        task = asyncio.get_running_loop().create_task(
            register_group_initial_notice(group_name)
        )
    except RuntimeError:
        return
    _group_reminder_tasks.add(task)
    task.add_done_callback(_group_reminder_tasks.discard)


# ----------------------------------------------------------------------
# Teacher attendance escalation (3 stages, counted from the lesson END,
# Asia/Tashkent). Runs every minute for every ACTIVE (non-frozen) group with
# a lesson today; state per group + date (YYYY-MM-DD) + session lives in the
# SQLite `attendance_escalations` table (stage1_sent / stage2_sent /
# stage3_completed / marked_manually):
#   Stage 1 (elapsed >= 90 min):  teacher DM + "📋 Yo‘qlamani o‘tkazish"
#   Stage 2 (elapsed >= 120 min): teacher DM "Diqqat! ... 30 daqiqa ..." + button
#   Stage 3 (elapsed >= 150 min): every active student = ✅ Keldi (Sheets +
#            SQLite), standard report to the group chat / students / parents,
#            teacher told the window expired, admins get "🤖 Avtomatik yo‘qlama".
# A manual attendance (buttons or AI) sets marked_manually = 1 and stops it.
# "Kelishilgan vaqtda" groups have no fixed end time and are skipped.
# ----------------------------------------------------------------------

ESCALATION_STAGE_MINUTES: dict[int, int] = {1: 90, 2: 120, 3: 150}
ESCALATION_STAGE_OFFSETS: dict[int, timedelta] = {
    stage: timedelta(minutes=minutes) for stage, minutes in ESCALATION_STAGE_MINUTES.items()
}
# A stage that became due longer ago than this (bot was offline, or the
# feature was just deployed) is skipped instead of firing late.
ESCALATION_GRACE = timedelta(hours=6)
AUTO_MARK_ACTOR_NAME = "Mishkat tizimi"


def lesson_end_datetime(
    lesson_day: date, hhmm: str, end_hhmm: Optional[str] = None
) -> Optional[datetime]:
    """
    End of one session (Asia/Tashkent): the explicit end of a range
    ("14:00 - 15:30") or start + LESSON_DURATION_MINUTES (90 by default).
    """
    start_time = _parse_lesson_time(hhmm)
    if start_time is None:
        return None
    end_time = _parse_lesson_time(end_hhmm or "") if end_hhmm else None
    if end_time is not None and end_time > start_time:
        return datetime.combine(lesson_day, end_time, tzinfo=TZ)
    start_dt = datetime.combine(lesson_day, start_time, tzinfo=TZ)
    return start_dt + timedelta(minutes=config.LESSON_DURATION_MINUTES)


def elapsed_minutes_since(now: datetime, lesson_end: datetime) -> float:
    return (now - lesson_end).total_seconds() / 60.0


def due_escalation_stage(now: datetime, lesson_end: datetime) -> int:
    """Highest stage whose threshold was reached (0 = none, or too late to act)."""
    elapsed = elapsed_minutes_since(now, lesson_end)
    stage = 0
    for number, minutes in sorted(ESCALATION_STAGE_MINUTES.items()):
        if elapsed >= minutes:
            stage = number
    if stage and now - (lesson_end + ESCALATION_STAGE_OFFSETS[stage]) > ESCALATION_GRACE:
        return 0
    return stage


def escalation_lessons_for_day(
    group: dict[str, Any], lesson_day: date
) -> list[tuple[int, str, datetime]]:
    """(session key, start label, end datetime) of every fixed-time session."""
    if lesson_day.weekday() not in parse_weekdays(str(group.get("Dars_Kunlari") or "")):
        return []
    start_date = _parse_group_start_date(group)
    if start_date is not None and lesson_day < start_date:
        return []
    dars_vaqti = str(group.get("Dars_Vaqti") or "")
    if is_agreed_lesson_time(dars_vaqti):
        return []
    sessions = get_lesson_end_times_for_weekday(
        dars_vaqti, lesson_day, config.LESSON_DURATION_MINUTES
    )
    is_double = len(sessions) > 1
    lessons: list[tuple[int, str, datetime]] = []
    for idx, (start_hhmm, end_hhmm) in enumerate(sessions, start=1):
        end_dt = lesson_end_datetime(lesson_day, start_hhmm, end_hhmm)
        if end_dt is not None:
            label = start_hhmm if is_double else f"{start_hhmm} - {end_hhmm}"
            lessons.append((idx if is_double else 0, label, end_dt))
    return lessons


_CYR_TO_LAT_NAME = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu",
    "я": "ya", "ў": "o", "қ": "q", "ғ": "g", "ҳ": "h",
})


def teacher_name_key(name: Any) -> str:
    """Latin / Cyrillic, case, spacing and apostrophe-insensitive name key:
    'Азиза  Каримова' == "Aziza Karimova" == "AZIZA KARIMOVA"."""
    text = str(name or "").casefold().translate(_CYR_TO_LAT_NAME)
    text = re.sub(r"[‘’ʻʼ`'\"]", "", text)
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text).split())


def _phone_digits_key(phone: Any) -> str:
    digits = re.sub(r"\D", "", str(phone or ""))
    return digits[-9:] if len(digits) >= 9 else ""


def _teacher_row_chat_id(row: dict[str, Any]) -> Optional[int]:
    for col in ("Chat_ID", "Telegram_Chat_ID", "Ustoz_Chat_ID", "Telegram_ID"):
        cid = _parse_int_chat_id(row.get(col))
        if cid:
            return cid
    return None


async def _group_teacher_info(
    sheets: SheetsManager, group: dict[str, Any]
) -> tuple[Optional[int], str]:
    """
    (teacher chat id, teacher name) of a group, resolved across every source:
    1. Guruhlar.Ustoz_Chat_ID;
    2. Ustozlar row by Ustoz_ID, else by the normalized (Latin / Cyrillic)
       full name in Guruhlar.Ustoz (Chat_ID / Telegram_Chat_ID columns);
    3. SQLite by the teacher's phone (users.phone vs Ustozlar.Telefon);
    4. SQLite `teachers` / `users` by the normalized full name.
    """
    teacher_cid = _parse_int_chat_id(group.get("Ustoz_Chat_ID"))
    teacher_id = str(group.get("Ustoz_ID") or "").strip()
    teacher: dict[str, Any] = {}
    if teacher_id:
        try:
            teacher = await asyncio.to_thread(sheets.get_teacher_by_id, teacher_id) or {}
        except Exception:
            logger.exception("[ATT_ESCALATION] Teacher lookup failed for %r", teacher_id)
            teacher = {}
    group_teacher_name = str(group.get("Ustoz") or group.get("Ustoz_FIO") or "").strip()
    if not teacher and group_teacher_name and hasattr(sheets, "get_all_teachers"):
        key = teacher_name_key(group_teacher_name)
        try:
            all_teachers = await asyncio.to_thread(sheets.get_all_teachers) or []
        except Exception:
            logger.exception("[ATT_ESCALATION] Ustozlar read failed")
            all_teachers = []
        teacher = next(
            (row for row in all_teachers if teacher_name_key(row.get("F.I.O.")) == key and key),
            {},
        )
    name = str(teacher.get("F.I.O.") or group_teacher_name or "").strip()
    if name == "Ma'lumot kiritilmagan":
        name = group_teacher_name
    if not teacher_cid:
        teacher_cid = _teacher_row_chat_id(teacher)
    if not teacher_cid:
        teacher_cid = await _teacher_chat_id_from_sqlite(name, teacher.get("Telefon"))
    if teacher_cid and not name:
        try:
            row = await asyncio.to_thread(sheets.get_teacher_by_chat_id, teacher_cid)
            name = str((row or {}).get("F.I.O.") or "").strip()
        except Exception:
            name = ""
    if not teacher_cid:
        logger.warning(
            "[ATT_ESCALATION] No teacher chat id for group %r (Ustoz_ID=%r, Ustoz=%r)",
            group.get("Guruh_Nomi"), teacher_id, name,
        )
    return teacher_cid, name


async def _teacher_chat_id_from_sqlite(full_name: str, phone: Any = None) -> Optional[int]:
    key = teacher_name_key(full_name)
    phone_key = _phone_digits_key(phone)
    if not key and not phone_key:
        return None
    try:
        async with db_connect(DB_PATH) as db:
            if phone_key:
                async with db.execute(
                    "SELECT telegram_id, phone FROM users WHERE phone IS NOT NULL AND phone != '';"
                ) as cursor:
                    for tid, row_phone in await cursor.fetchall():
                        if tid and _phone_digits_key(row_phone) == phone_key:
                            return int(tid)
            if not key:
                return None
            async with db.execute(
                "SELECT full_name, telegram_id FROM teachers WHERE telegram_id IS NOT NULL;"
            ) as cursor:
                for row_name, tid in await cursor.fetchall():
                    if teacher_name_key(row_name) == key and tid:
                        return int(tid)
            async with db.execute(
                "SELECT full_name, telegram_id FROM users WHERE role = 'teacher' "
                "OR roles LIKE '%teacher%';"
            ) as cursor:
                for row_name, tid in await cursor.fetchall():
                    if teacher_name_key(row_name) == key and tid:
                        return int(tid)
    except Exception:
        logger.exception("[ATT_ESCALATION] SQLite teacher lookup failed for %r", full_name)
    return None


async def _group_teacher_chat_id(
    sheets: SheetsManager, group: dict[str, Any]
) -> Optional[int]:
    return (await _group_teacher_info(sheets, group))[0]


def attendance_now_keyboard(
    group_name: str, lesson_day: date, session_key: int, lang: str
) -> InlineKeyboardMarkup:
    """Deep link straight into that lesson's attendance marking screen."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t("btn_attendance_now", lang),
                    callback_data=f"att_now:{session_key}:{lesson_day.isoformat()}:{group_name}",
                )
            ]
        ]
    )


async def _send_teacher_escalation(
    bot: Bot,
    teacher_cid: Optional[int],
    group_name: str,
    lesson_day: date,
    session_key: int,
    label: str,
    stage: int,
) -> bool:
    if not teacher_cid:
        logger.info("[ATT_ESCALATION] %r has no teacher chat; stage %s skipped", group_name, stage)
        return True
    lang = await get_user_lang(teacher_cid)
    session_line = t("attendance_alert_session_line", lang, n=session_key) if session_key else ""
    text = t(
        "att_escalation_stage1" if stage == 1 else "att_escalation_stage2",
        lang,
        guruh_nomi=html.escape(group_name),
        sana=format_uz_date_long(lesson_day, lang),
        dars_vaqti=html.escape(label),
        session_line=session_line,
    )
    return await _safe_send_message(
        bot,
        teacher_cid,
        text,
        reply_markup=attendance_now_keyboard(group_name, lesson_day, session_key, lang),
    )


async def _notify_admins_auto_attendance(
    bot: Bot,
    group_name: str,
    teacher_name: str,
    lesson_day: date,
    session: Optional[int],
    count: int,
) -> int:
    sent = 0
    for admin_id in await _all_admin_chat_ids():
        lang = await get_user_lang(admin_id)
        session_line = t("attendance_alert_session_line", lang, n=session) if session else ""
        text = t(
            "att_auto_admin_notice",
            lang,
            guruh_nomi=html.escape(group_name),
            ustoz=html.escape(teacher_name or t("attendance_no_teacher", lang)),
            sana=format_uz_date_long(lesson_day, lang),
            session_line=session_line,
            count=count,
        )
        if await _safe_send_message(bot, admin_id, text):
            sent += 1
    return sent


async def auto_mark_all_present(
    bot: Bot,
    sheets: SheetsManager,
    group_name: str,
    lesson_day: date,
    session: Optional[int],
    teacher_cid: Optional[int],
    teacher_name: str = "",
) -> dict[str, Any]:
    """
    Stage 3, four independent steps (one failing never blocks the others):
    1. every active student = ✅ Keldi in Sheets + SQLite (normal attendance
       pipeline), which also
    3. posts the standard "📋 Dars yakunlandi" summary to Guruh_TG_Chat_ID
       signed "Guruh ustozi: {real teacher name}" and DMs students / parents;
    2. the teacher is told the 30-minute window expired;
    4. every admin gets "🤖 Avtomatik yo‘qlama bajarildi".
    Steps 2-4 run only after step 1 saved the marks (otherwise the claim is
    released and the next minute retries).
    """
    from app.handlers.attendance import submit_attendance

    students = await asyncio.to_thread(sheets.get_all_students, group_name, True)
    marks = {
        str(s.get("Talaba_ID") or "").strip(): "✅"
        for s in students
        if str(s.get("Talaba_ID") or "").strip()
    }
    if not marks:
        logger.warning("[ATT_ESCALATION] %r has no active students; stage 3 skipped", group_name)
        return {"ok": False, "reason": "no_active_students"}
    lang = "latn"
    if teacher_cid:
        try:
            lang = await get_user_lang(teacher_cid)
        except Exception:
            lang = "latn"
    # Step 1 (+3): Sheets + SQLite + group chat + students / parents.
    result = await submit_attendance(
        bot,
        int(teacher_cid or 0),
        # The group-chat summary is signed with the REAL teacher name.
        teacher_name or AUTO_MARK_ACTOR_NAME,
        lang,
        group_name,
        lesson_day,
        marks,
        session=session,
        notify_admins=False,
        auto_marked=True,
    )
    result["marked_count"] = len(marks)
    if not result.get("ok", True):
        logger.error(
            "[ATT_ESCALATION] Stage 3 auto-mark failed for %r %s: %s",
            group_name, lesson_day, result.get("reason"),
        )
        return result
    logger.info("[ATT_ESCALATION] Stage 3 marked %s students Keldi in %r", len(marks), group_name)
    # Step 2: teacher notice.
    result["teacher_notified"] = False
    if teacher_cid:
        try:
            session_line = t("attendance_alert_session_line", lang, n=session) if session else ""
            result["teacher_notified"] = await _safe_send_message(
                bot,
                teacher_cid,
                t(
                    "att_escalation_auto_marked",
                    lang,
                    guruh_nomi=html.escape(group_name),
                    sana=format_uz_date_long(lesson_day, lang),
                    session_line=session_line,
                    count=len(marks),
                ),
            )
        except Exception:
            logger.exception("[ATT_ESCALATION] Stage 3 teacher notice failed for %r", group_name)
    # Step 4: admin notice "Avtomatik yo‘qlama".
    try:
        result["admins_notified"] = await _notify_admins_auto_attendance(
            bot, group_name, teacher_name, lesson_day, session, len(marks)
        )
    except Exception:
        logger.exception("[ATT_ESCALATION] Stage 3 admin notice failed for %r", group_name)
        result["admins_notified"] = 0
    return result


async def process_attendance_escalations(bot: Bot) -> None:
    """
    Every minute (Asia/Tashkent; first run 10 s after start-up as a catch-up):
    for today's and yesterday's fixed-time lessons (a late lesson's stages may
    fall after midnight) of every active, non-frozen group runs the highest
    due escalation stage once per lesson/session (SQLite flags), as long as
    the lesson is neither marked (Sheets or SQLite) nor cancelled.
    """
    now = now_tashkent()
    today = now.date()
    sheets = get_sheets_manager()
    try:
        groups = await asyncio.to_thread(sheets.get_all_groups)
    except Exception:
        logger.exception("[ATT_ESCALATION] Failed loading groups")
        return
    # ❄️ Frozen groups: no escalation stage at all (and no auto-attendance).
    groups = await group_freeze.active_groups(groups)
    today_dmy = today.strftime("%d.%m.%Y")

    for group in groups:
        group_name = str(group.get("Guruh_Nomi") or "").strip()
        if not group_name:
            continue
        try:
            await _escalate_group(bot, sheets, group, group_name, now, today, today_dmy)
        except Exception:
            # One broken group must never stop the others (or kill the job).
            logger.exception("[ATT_ESCALATION] Group %r failed", group_name)


def _parse_iso_dt(raw: Optional[str]) -> Optional[datetime]:
    try:
        value = datetime.fromisoformat(str(raw or ""))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=TZ)


async def _resync_lesson_end(
    group_name: str, day_iso: str, session_key: int, end_dt: datetime, flags: dict[str, int]
) -> dict[str, int]:
    """
    Dars_Vaqti moved the lesson end LATER than the end the sent stages were
    counted from (button / AI edit, or typed straight into Google Sheets):
    the unfinished stages start over from the new end.
    """
    if flags["marked_manually"] or flags["stage3_completed"]:
        return flags
    if not (flags["stage1_sent"] or flags["stage2_sent"]):
        return flags
    stored = _parse_iso_dt(await get_attendance_escalation_lesson_end(group_name, day_iso, session_key))
    if stored is None or end_dt <= stored:
        return flags
    await reset_attendance_escalation(group_name, day_iso, session_key, end_dt.isoformat())
    logger.info(
        "[ATT_ESCALATION] %r %s session %s: lesson end moved %s -> %s, stages re-synced",
        group_name, day_iso, session_key, stored.strftime("%H:%M"), end_dt.strftime("%H:%M"),
    )
    return await get_attendance_escalation(group_name, day_iso, session_key)


async def process_lesson_end_reminders(bot: Bot) -> int:
    """
    📋 One line to the group's Ustoz from 15 minutes before the lesson end until
    the escalation takes over; once per lesson, never when it is already marked.
    """
    now = now_tashkent()
    today = now.date()
    sheets = get_sheets_manager()
    try:
        groups = await group_freeze.active_groups(await asyncio.to_thread(sheets.get_all_groups))
    except Exception:
        logger.exception("[LESSON_END] Failed loading groups")
        return 0
    sent = 0
    for group in groups:
        name = str(group.get("Guruh_Nomi") or "").strip()
        try:
            for session_key, _label, end_dt in escalation_lessons_for_day(group, today) if name else []:
                left = (end_dt - now).total_seconds() / 60
                if not -LESSON_END_REMINDER_LATE < left <= LESSON_END_REMINDER_BEFORE:
                    continue
                sent += await _remind_lesson_end(bot, sheets, group, name, today, session_key)
        except Exception:
            logger.exception("[LESSON_END] Group %r failed", name)
    return sent


async def _remind_lesson_end(
    bot: Bot, sheets: SheetsManager, group: dict[str, Any], name: str, today: date, session_key: int
) -> int:
    day_iso = today.isoformat()
    key = f"lesson_end:{name}:{day_iso}:{session_key}"
    flags = await get_attendance_escalation(name, day_iso, session_key)
    if flags["marked_manually"] or flags["stage1_sent"] or flags["stage3_completed"]:
        return 0
    if await is_lesson_cancelled(name, day_iso, session_key or 1):
        return 0
    categorized = await asyncio.to_thread(
        sheets.get_group_lesson_dates_categorized, name, today.strftime("%d.%m.%Y"), "latn"
    )
    entry = _find_lesson_entry(categorized, today, today, session_key)
    if entry is not None and (entry.get("is_marked") or entry.get("is_cancelled")):
        return 0
    teacher_cid, _teacher = await _group_teacher_info(sheets, group)
    if not teacher_cid or await idempotency.claim(key, "lesson_end_reminder", teacher_cid):
        return 0
    lang = await get_user_lang(teacher_cid)
    ok = await _safe_send_message(
        bot,
        teacher_cid,
        LESSON_END_TEXTS[lang if lang in LESSON_END_TEXTS else "latn"]["text"].format(group=html.escape(name)),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text=LESSON_END_TEXTS[lang if lang in LESSON_END_TEXTS else "latn"]["btn"].format(group=name),
            callback_data=f"att_now:{session_key}:{day_iso}:{name}",
        )]]),
    )
    if not ok:
        logger.info("[LESSON_END] %r: teacher %s not reachable", name, teacher_cid)
    return int(bool(ok))


LESSON_END_REMINDER_BEFORE = 15  # minutes before the lesson end
LESSON_END_REMINDER_LATE = 20    # a restart may still send it a little later
LESSON_END_TEXTS = {
    "latn": {"text": "⏰ <b>{group}</b> darsi tugayapti. Yo‘qlamani belgilang.", "btn": "📋 Yo‘qlama ({group})"},
    "cyrl": {"text": "⏰ <b>{group}</b> дарси тугаяпти. Йўқламани белгиланг.", "btn": "📋 Йўқлама ({group})"},
}


def _find_lesson_entry(
    categorized: dict[str, Any], lesson_day: date, today: date, session_key: int
) -> Optional[dict[str, Any]]:
    day_iso = lesson_day.isoformat()
    if lesson_day == today:
        entries = list(categorized.get("today_lessons") or [])
    else:
        entries = [e for e in categorized.get("past_lessons") or [] if e.get("full_date") == day_iso]
    return next(
        (e for e in entries if session_key == 0 or int(e.get("session") or 1) == session_key),
        None,
    )


async def _escalate_group(
    bot: Bot,
    sheets: SheetsManager,
    group: dict[str, Any],
    group_name: str,
    now: datetime,
    today: date,
    today_dmy: str,
) -> None:
    pending: list[tuple[date, int, str, int, datetime]] = []
    for lesson_day in (today - timedelta(days=1), today):
        for session_key, label, end_dt in escalation_lessons_for_day(group, lesson_day):
            stage = due_escalation_stage(now, end_dt)
            day_iso = lesson_day.isoformat()
            flags = await get_attendance_escalation(group_name, day_iso, session_key)
            flags = await _resync_lesson_end(group_name, day_iso, session_key, end_dt, flags)
            if not stage:
                continue
            if flags["marked_manually"] or flags["stage3_completed"]:
                continue
            done = 2 if flags["stage2_sent"] else 1 if flags["stage1_sent"] else 0
            if done >= stage:
                continue
            if await is_lesson_cancelled(group_name, day_iso, session_key or 1):
                continue
            pending.append((lesson_day, session_key, label, stage, end_dt))
    if not pending:
        return

    try:
        categorized = await asyncio.to_thread(
            sheets.get_group_lesson_dates_categorized, group_name, today_dmy, "latn"
        )
    except Exception:
        logger.exception("[ATT_ESCALATION] Cycle sheet read failed for %r", group_name)
        categorized = {}
    teacher_cid, teacher_name = await _group_teacher_info(sheets, group)

    for lesson_day, session_key, label, stage, end_dt in pending:
        day_iso = lesson_day.isoformat()
        entry = _find_lesson_entry(categorized, lesson_day, today, session_key)
        if entry is not None and (entry.get("is_marked") or entry.get("is_cancelled")):
            continue  # already marked / cancelled in the sheet
        if entry is None:
            # No readable column for that date in the active cycle (odd header
            # format, cycle not created yet, ...): the weekday from
            # Dars_Kunlari decides; stage 3 saving opens the cycle if needed.
            logger.warning(
                "[ATT_ESCALATION] %r %s: no cycle column found (cycle=%r) - using weekday match",
                group_name, day_iso, categorized.get("cycle_title") or "",
            )
        if not await claim_attendance_escalation(
            group_name, day_iso, session_key, stage, lesson_end=end_dt.isoformat()
        ):
            continue
        try:
            if stage < 3:
                ok = await _send_teacher_escalation(
                    bot, teacher_cid, group_name, lesson_day, session_key, label, stage
                )
            else:
                session_value = (
                    int(entry.get("session") or 0) if entry is not None else session_key
                ) or None
                result = await auto_mark_all_present(
                    bot, sheets, group_name, lesson_day, session_value, teacher_cid, teacher_name
                )
                ok = bool(result.get("ok", True)) or result.get("reason") == "no_active_students"
        except Exception:
            logger.exception(
                "[ATT_ESCALATION] Stage %s failed for %r %s", stage, group_name, day_iso
            )
            ok = False
        if ok:
            logger.info(
                "[ATT_ESCALATION] %r %s session %s -> stage %s done",
                group_name,
                day_iso,
                session_key,
                stage,
            )
        else:
            await release_attendance_escalation(group_name, day_iso, session_key, stage)


async def resync_escalations_after_schedule_change(
    group_name: str,
    old_group: Optional[dict[str, Any]],
    new_group: Optional[dict[str, Any]] = None,
) -> int:
    """
    Called right after Dars_Vaqti / Dars_Kunlari is edited (buttons or AI):
    drops the Sheets read caches (the next scheduler run reads the new
    schedule) and, for today's / yesterday's lessons whose end moved LATER,
    resets the pending stages so they are re-counted from the new end.
    Returns the number of lesson rows reset.
    """
    sheets = get_sheets_manager()
    try:
        sheets.invalidate_all_caches()
    except Exception:
        logger.exception("[ATT_ESCALATION] Cache invalidation failed for %r", group_name)
    if new_group is None:
        try:
            new_group = await asyncio.to_thread(sheets.get_group, group_name)
        except Exception:
            logger.exception("[ATT_ESCALATION] Group re-read failed for %r", group_name)
            return 0
    if not new_group or not old_group:
        return 0
    today = now_tashkent().date()
    reset = 0
    for lesson_day in (today - timedelta(days=1), today):
        old_ends = {k: e for k, _l, e in escalation_lessons_for_day(old_group or {}, lesson_day)}
        for session_key, _label, new_end in escalation_lessons_for_day(new_group, lesson_day):
            old_end = old_ends.get(session_key)
            if old_end is not None and new_end <= old_end:
                continue
            reset += await reset_attendance_escalation(
                group_name, lesson_day.isoformat(), session_key, new_end.isoformat()
            )
    if reset:
        logger.info("[ATT_ESCALATION] %r schedule edit: %s lesson(s) re-synced", group_name, reset)
    return reset


async def escalation_status_rows(now: Optional[datetime] = None) -> list[dict[str, Any]]:
    """
    Live diagnostics for /test_escalation: one row per active (non-frozen)
    group with a fixed-time lesson today (Asia/Tashkent).
    """
    now = now or now_tashkent()
    today = now.date()
    sheets = get_sheets_manager()
    groups = await asyncio.to_thread(sheets.get_all_groups)
    groups = await group_freeze.active_groups(groups)
    rows: list[dict[str, Any]] = []
    for group in groups:
        group_name = str(group.get("Guruh_Nomi") or "").strip()
        if not group_name:
            continue
        lessons = escalation_lessons_for_day(group, today)
        if not lessons:
            continue
        try:
            categorized = await asyncio.to_thread(
                sheets.get_group_lesson_dates_categorized,
                group_name, today.strftime("%d.%m.%Y"), "latn",
            )
        except Exception:
            categorized = {}
        try:
            teacher_cid, teacher_name = await _group_teacher_info(sheets, group)
        except Exception:
            teacher_cid, teacher_name = None, ""
        group_chat = _parse_int_chat_id(group.get("Guruh_TG_Chat_ID"))
        if not group_chat:
            try:
                group_chat = _parse_int_chat_id(await get_group_tg_chat_id(group_name))
            except Exception:
                group_chat = None
        for session_key, label, end_dt in lessons:
            flags = await get_attendance_escalation(group_name, today.isoformat(), session_key)
            entry = _find_lesson_entry(categorized, today, today, session_key)
            stage_done = (
                3 if flags["stage3_completed"] else 2 if flags["stage2_sent"]
                else 1 if flags["stage1_sent"] else 0
            )
            rows.append(
                {
                    "group": group_name,
                    "days": parse_weekdays(str(group.get("Dars_Kunlari") or "")),
                    "days_raw": str(group.get("Dars_Kunlari") or ""),
                    "time_raw": str(group.get("Dars_Vaqti") or ""),
                    "session": session_key,
                    "label": label,
                    "lesson_end": end_dt,
                    "elapsed_minutes": int(elapsed_minutes_since(now, end_dt)),
                    "due_stage": due_escalation_stage(now, end_dt),
                    "teacher_chat_id": teacher_cid,
                    "teacher_name": teacher_name,
                    "group_tg_chat_id": group_chat,
                    "cycle_column": entry is not None,
                    "already_marked": bool(
                        flags["marked_manually"] or (entry or {}).get("is_marked")
                    ),
                    "cancelled": bool((entry or {}).get("is_cancelled")),
                    "stage_done": stage_done,
                    "marked_manually": bool(flags["marked_manually"]),
                }
            )
    return rows


async def _all_admin_chat_ids() -> list[int]:
    """ADMIN_IDS (.env) + every admin added via 👑 Adminlar (dynamic_admins)."""
    ids: list[int] = [int(x) for x in ADMIN_IDS]
    try:
        for row in await get_all_dynamic_admins():
            cid = _parse_int_chat_id(row.get("telegram_id"))
            if cid and cid not in ids:
                ids.append(cid)
    except Exception:
        logger.exception("[ROLLOVER] Could not load dynamic admins")
    return ids


def format_rollover_report(result: dict[str, Any]) -> str:
    """Admin-facing summary of SheetsManager.rollover_year()."""
    lines = [
        f"🔁 <b>Yil almashuvi: {result.get('old_year')} → {result.get('new_year')}</b>",
        "",
        f"📚 Yangi guruh jadvallari: <b>{len(result.get('created') or [])}</b>",
        f"♻️ Oldin yaratilgan: <b>{len(result.get('existing') or [])}</b>",
        f"🗂 Yillik jadvallar: <b>{len(result.get('annual_created') or [])}</b>",
        f"👥 O‘tkazilgan faol talabalar: <b>{int(result.get('students') or 0)}</b>",
        f"🙈 Yashirilgan {result.get('old_year')} jadvallari: <b>{len(result.get('hidden') or [])}</b>",
    ]
    errors = result.get("errors") or []
    if errors:
        lines.append("")
        lines.append(f"⚠️ Muammolar ({len(errors)}):")
        for err in errors[:10]:
            lines.append(f"• {html.escape(str(err))[:200]}")
    else:
        lines.append("")
        lines.append("✅ Hammasi muvaffaqiyatli bajarildi.")
    return "\n".join(lines)


async def run_year_rollover(
    bot: Optional[Bot] = None, new_year: Optional[int] = None, notify: bool = True
) -> dict[str, Any]:
    """Runs the Sheets rollover off the event loop and reports to every admin."""
    sheets = get_sheets_manager()
    result = await asyncio.to_thread(sheets.rollover_year, new_year, True)
    if notify and bot is not None:
        text = format_rollover_report(result)
        for admin_id in await _all_admin_chat_ids():
            await _safe_send_message(bot, admin_id, text)
    return result


async def year_end_rollover_job(bot: Bot) -> None:
    """
    Jan 1, 00:05 Asia/Tashkent: create {Group}_{Y} tabs, hide {Y-1} —
    fully automatic, no confirmation (the admin button is only a backup).
    """
    try:
        await run_year_rollover(bot, now_tashkent().year, notify=True)
    except Exception:
        logger.exception("[ROLLOVER] Year-end rollover job failed")


async def startup_year_rollover_check(bot: Optional[Bot]) -> bool:
    """
    Idempotent safety net at every bot start: if the bot was offline at
    Jan 1 00:05 (or the job failed half-way), finish the rollover now.
    True = a rollover was run.
    """
    year = now_tashkent().year
    try:
        needed = await asyncio.to_thread(get_sheets_manager().year_rollover_needed, year)
    except Exception:
        logger.exception("[ROLLOVER] Startup rollover check failed")
        return False
    if not needed:
        logger.info("[ROLLOVER] Startup check: %s sheets are ready", year)
        return False
    logger.info("[ROLLOVER] Startup check: rollover into %s is missing -> running it", year)
    try:
        await run_year_rollover(bot, year, notify=True)
    except Exception:
        logger.exception("[ROLLOVER] Startup rollover failed")
        return False
    return True


SCHEDULER_WATCHDOG_SECONDS = 120
CRITICAL_JOB_IDS = (
    "process_lesson_reminders",
    "process_attendance_escalations",
    "process_completed_cycles",
    "weekly_debt_reminder",
)


def _on_job_event(event: Any) -> None:
    """APScheduler listener: a failing / missed job is logged loudly, never silent."""
    if getattr(event, "exception", None) is not None:
        logger.error(
            "[SCHEDULER] Job %s raised: %r", event.job_id, event.exception,
            exc_info=(type(event.exception), event.exception, event.exception.__traceback__),
        )
    else:
        logger.warning("[SCHEDULER] Job %s missed its run time", event.job_id)


def ensure_scheduler_healthy(scheduler: AsyncIOScheduler, bot: Bot) -> list[str]:
    """
    (Re)starts a stopped scheduler and re-adds any critical job that vanished.
    Returns the ids of the jobs that had to be restored.
    """
    restored: list[str] = []
    if not scheduler.running:
        logger.error("[SCHEDULER] Scheduler was not running - starting it again")
        scheduler.start()
        restored.append("scheduler")
    missing = [job_id for job_id in CRITICAL_JOB_IDS if scheduler.get_job(job_id) is None]
    if missing:
        logger.error("[SCHEDULER] Missing jobs %s - re-registering", missing)
        fresh = setup_scheduler(bot)
        for job_id in missing:
            job = fresh.get_job(job_id)
            if job is not None:
                scheduler.add_job(
                    job.func,
                    trigger=job.trigger,
                    args=job.args,
                    id=job_id,
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                )
                restored.append(job_id)
    return restored


async def scheduler_watchdog(scheduler: AsyncIOScheduler, bot: Bot) -> None:
    """Background task: the scheduler can never die silently while the bot runs."""
    while True:
        await asyncio.sleep(SCHEDULER_WATCHDOG_SECONDS)
        try:
            ensure_scheduler_healthy(scheduler, bot)
        except Exception:
            logger.exception("[SCHEDULER] Watchdog check failed")


async def reconcile_held_lessons_job(bot: Bot) -> int:
    """
    Fills every held-but-blank lesson date of the active cycles (✅ for the
    enrolled students, Sheets + SQLite, silently). Up to 23:45 only past days
    count (today's lesson still belongs to the teacher / the escalation);
    the 23:50 run includes today.
    """
    from app.services.lesson_backfill import reconcile_all_groups

    now = now_tashkent()
    include_today = (now.hour, now.minute) >= (23, 45)
    filled = await reconcile_all_groups(bot, include_today=include_today, today=now.date())
    logger.info("[LESSON_BACKFILL] pass done (today=%s): %s lesson(s) filled", include_today, filled)
    return filled


def start_scheduler(bot: Bot) -> AsyncIOScheduler:
    """setup_scheduler + error/missed listener + start (used by main.py)."""
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MISSED

    scheduler = setup_scheduler(bot)
    scheduler.add_listener(_on_job_event, EVENT_JOB_ERROR | EVENT_JOB_MISSED)
    scheduler.start()
    logger.info(
        "[SCHEDULER] Started with jobs: %s",
        ", ".join(job.id for job in scheduler.get_jobs()),
    )
    return scheduler


def setup_scheduler(bot: Bot) -> AsyncIOScheduler:
    global _registered_bot
    _registered_bot = bot
    scheduler = AsyncIOScheduler(timezone=TZ)
    now_tz = now_tashkent()

    scheduler.add_job(
        process_lesson_reminders,
        trigger=IntervalTrigger(minutes=2, timezone=TZ),
        next_run_time=now_tz + timedelta(seconds=15),
        args=[bot],
        id="process_lesson_reminders",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        process_initial_group_notices,
        trigger=IntervalTrigger(minutes=1, timezone=TZ),
        next_run_time=now_tz + timedelta(seconds=20),
        args=[bot],
        id="process_initial_group_notices",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        process_attendance_escalations,
        trigger=IntervalTrigger(minutes=1, timezone=TZ),
        # Catch-up run 10 s after start-up (a restart never skips a due stage).
        next_run_time=now_tz + timedelta(seconds=10),
        args=[bot],
        id="process_attendance_escalations",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        # APScheduler's default grace is 1 s: a briefly busy event loop made
        # the minute run "missed" and silently skipped. 55 s keeps it running.
        misfire_grace_time=55,
    )
    scheduler.add_job(
        process_lesson_end_reminders,
        trigger=IntervalTrigger(minutes=1, timezone=TZ),
        next_run_time=now_tz + timedelta(seconds=25),
        args=[bot],
        id="lesson_end_reminders",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=55,
    )
    scheduler.add_job(
        auto_publish_pending_topics,
        trigger=IntervalTrigger(minutes=2, timezone=TZ),
        next_run_time=now_tz + timedelta(seconds=45),
        args=[bot],
        id="auto_publish_pending_topics",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        process_completed_cycles,
        trigger=IntervalTrigger(minutes=5, timezone=TZ),
        next_run_time=now_tz + timedelta(seconds=90),
        args=[bot],
        id="process_completed_cycles",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        teacher_topic_reminder,
        trigger=CronTrigger(hour=18, minute=0, timezone=TZ),
        args=[bot],
        id="teacher_topic_reminder",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        weekly_debt_reminder,
        trigger=CronTrigger(day_of_week="mon", hour=10, minute=0, timezone=TZ),
        args=[bot],
        id="weekly_debt_reminder",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # 📅 Held lessons are never left blank: start-up catch-up (past dates) and
    # a nightly pass that also covers today's lessons.
    scheduler.add_job(
        reconcile_held_lessons_job,
        trigger=CronTrigger(hour=23, minute=50, timezone=TZ),
        next_run_time=now_tz + timedelta(seconds=150),
        args=[bot],
        id="reconcile_held_lessons",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    # 🗄 SQLite snapshot -> gzip -> private admin chat (last 14 stay on disk).
    scheduler.add_job(
        backup.nightly,
        trigger=CronTrigger(hour=3, minute=30, timezone=TZ),
        args=[bot],
        id="nightly_backup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        year_end_rollover_job,
        trigger=CronTrigger(month=1, day=1, hour=0, minute=5, timezone=TZ),
        args=[bot],
        id="year_end_rollover",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=6 * 3600,
    )

    return scheduler