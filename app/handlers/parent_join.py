"""
👨‍👩‍👧 "Ota-ona orqali qo‘shish" — parent invite link for young students
without their own phone / Telegram.

Flow (deep link ``?start=pjoin_<group_slug>``):
  1. the parent picks 👨 Otasi / 👩 Onasi and types their own F.I.O.;
  2. types one or more children's F.I.O. ("➕ Yana farzand" / "✅ Yuborish");
  3. shares their phone number (contact button);
  4. the group teacher (and admins) get ONE approval card for all children.

On approval every child becomes a student of the group whose parent
Chat_ID (Otasi_/Onasi_Chat_ID) is the parent's Telegram account, so all
attendance, homework, topic and payment notices go straight to the parent.
"""

import asyncio
import html
import json
import logging
from typing import Any, Optional

import aiosqlite
from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardRemove,
)

from app.config import ADMIN_IDS, DB_PATH
from app.services import receipt_hint
from app.database import add_user_role, get_user_lang, get_user_roles, upsert_user
from app.keyboards import enroll_choice_kb, join_share_phone_kb
from app.locales import t
from app.services import group_start
from app.sheets import SheetsManager, get_sheets_manager
from app.utils import format_clickable_person, format_clickable_phone
from app.utils import make_group_join_slug, now_tashkent

logger = logging.getLogger(__name__)

router = Router(name="parent_join")

PARENT_JOIN_PREFIX = "pjoin_"
MAX_CHILDREN = 6


class ParentJoinStates(StatesGroup):
    choosing_type = State()
    entering_parent_name = State()
    entering_child_name = State()
    confirming_children = State()
    sharing_phone = State()


TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "choose_type": (
            "👨‍👩‍👧 <b>{group}</b> guruhiga farzandingizni qo‘shish\n\n"
            "Siz farzandingizning kimisiz?"
        ),
        "btn_father": "👨 Otasi",
        "btn_mother": "👩 Onasi",
        "btn_cancel": "❌ Bekor qilish",
        "enter_parent_name": "✍️ O‘zingizning ism-familiyangizni yozing (masalan: <i>Karimov Aziz</i>):",
        "enter_child_name": "👶 Farzandingizning ism-familiyasini yozing (masalan: <i>Karimova Madina</i>):",
        "bad_name": "⚠️ Iltimos, ism va familiyani to‘liq yozing (kamida 2 so‘z).",
        "children_list": "👶 Qo‘shiladigan farzandlar:\n{children}\n\nYana farzand qo‘shasizmi?",
        "btn_more": "➕ Yana farzand",
        "btn_done": "✅ Yuborish",
        "too_many": "ℹ️ Bir so‘rovda ko‘pi bilan {n} ta farzand qo‘shiladi.",
        "share_phone": "📱 Endi pastdagi tugma orqali telefon raqamingizni yuboring:",
        "own_contact": "⚠️ Iltimos, o‘zingizning raqamingizni tugma orqali yuboring.",
        "request_sent": (
            "✅ So‘rovingiz ustozga yuborildi!\n\n"
            "📚 Guruh: <b>{group}</b>\n👶 Farzandlar: {children}\n\n"
            "Tasdiqlangach, barcha xabarlar (yo‘qlama, mavzu, uyga vazifa, to‘lov) shu Telegramga keladi."
        ),
        "approval_card": (
            "👨‍👩‍👧 <b>Ota-ona orqali qo‘shilish so‘rovi</b>\n\n"
            "📚 Guruh: <b>{group}</b>\n👤 {parent_role}: <b>{parent}</b>\n📱 {phone}\n💬 {tg}\n\n"
            "👶 Farzandlar:\n{children}"
        ),
        "btn_approve": "✅ Tasdiqlash",
        "btn_reject": "❌ Rad etish",
        "approved_admin": "✅ Tasdiqlandi: {children} — <b>{group}</b> (ota-ona: {parent}).",
        "rejected_admin": "❌ So‘rov rad etildi.",
        "approved_parent": (
            "🎉 <b>Tabriklaymiz!</b> Farzandlaringiz <b>{group}</b> guruhiga qo‘shildi:\n{children}\n\n"
            "Endi yo‘qlama, dars mavzusi, uyga vazifa va to‘lov xabarlari shu yerga keladi."
        ),
        "rejected_parent": "❌ Afsuski, so‘rovingiz tasdiqlanmadi. Savollar bo‘lsa, ustozga murojaat qiling.",
        "already_processed": "ℹ️ Bu so‘rov allaqachon ko‘rib chiqilgan.",
        "no_permission": "⛔️ Bu so‘rovni faqat guruh ustozi yoki admin tasdiqlaydi.",
        "group_not_found": "⚠️ Guruh topilmadi. Havolani ustozdan qayta so‘rang.",
        "cancelled": "❌ Bekor qilindi.",
        "role_father": "Otasi",
        "role_mother": "Onasi",
    },
    "cyrl": {
        "choose_type": (
            "👨‍👩‍👧 <b>{group}</b> гуруҳига фарзандингизни қўшиш\n\n"
            "Сиз фарзандингизнинг кимисиз?"
        ),
        "btn_father": "👨 Отаси",
        "btn_mother": "👩 Онаси",
        "btn_cancel": "❌ Бекор қилиш",
        "enter_parent_name": "✍️ Ўзингизнинг исм-фамилиянгизни ёзинг (масалан: <i>Каримов Азиз</i>):",
        "enter_child_name": "👶 Фарзандингизнинг исм-фамилиясини ёзинг (масалан: <i>Каримова Мадина</i>):",
        "bad_name": "⚠️ Илтимос, исм ва фамилияни тўлиқ ёзинг (камида 2 сўз).",
        "children_list": "👶 Қўшиладиган фарзандлар:\n{children}\n\nЯна фарзанд қўшасизми?",
        "btn_more": "➕ Яна фарзанд",
        "btn_done": "✅ Юбориш",
        "too_many": "ℹ️ Бир сўровда кўпи билан {n} та фарзанд қўшилади.",
        "share_phone": "📱 Энди пастдаги тугма орқали телефон рақамингизни юборинг:",
        "own_contact": "⚠️ Илтимос, ўзингизнинг рақамингизни тугма орқали юборинг.",
        "request_sent": (
            "✅ Сўровингиз устозга юборилди!\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n👶 Фарзандлар: {children}\n\n"
            "Тасдиқлангач, барча хабарлар (йўқлама, мавзу, уйга вазифа, тўлов) шу Telegram'га келади."
        ),
        "approval_card": (
            "👨‍👩‍👧 <b>Ота-она орқали қўшилиш сўрови</b>\n\n"
            "📚 Гуруҳ: <b>{group}</b>\n👤 {parent_role}: <b>{parent}</b>\n📱 {phone}\n💬 {tg}\n\n"
            "👶 Фарзандлар:\n{children}"
        ),
        "btn_approve": "✅ Тасдиқлаш",
        "btn_reject": "❌ Рад этиш",
        "approved_admin": "✅ Тасдиқланди: {children} — <b>{group}</b> (ота-она: {parent}).",
        "rejected_admin": "❌ Сўров рад этилди.",
        "approved_parent": (
            "🎉 <b>Табриклаймиз!</b> Фарзандларингиз <b>{group}</b> гуруҳига қўшилди:\n{children}\n\n"
            "Энди йўқлама, дарс мавзуси, уйга вазифа ва тўлов хабарлари шу ерга келади."
        ),
        "rejected_parent": "❌ Афсуски, сўровингиз тасдиқланмади. Саволлар бўлса, устозга мурожаат қилинг.",
        "already_processed": "ℹ️ Бу сўров аллақачон кўриб чиқилган.",
        "no_permission": "⛔️ Бу сўровни фақат гуруҳ устози ёки админ тасдиқлайди.",
        "group_not_found": "⚠️ Гуруҳ топилмади. Ҳаволани устоздан қайта сўранг.",
        "cancelled": "❌ Бекор қилинди.",
        "role_father": "Отаси",
        "role_mother": "Онаси",
    },
}


def pt(key: str, lang: str, **kwargs: Any) -> str:
    table = TEXTS.get(lang) or TEXTS["latn"]
    template = table.get(key) or TEXTS["latn"][key]
    return template.format(**kwargs) if kwargs else template


def parent_invite_link(bot_username: str, group_name: str) -> str:
    return f"https://t.me/{bot_username}?start={PARENT_JOIN_PREFIX}{make_group_join_slug(group_name)}"


def student_invite_link(bot_username: str, group_name: str) -> str:
    return f"https://t.me/{bot_username}?start=join_{make_group_join_slug(group_name)}"


def valid_full_name(raw: str) -> Optional[str]:
    cleaned = " ".join((raw or "").strip().split())
    if not cleaned or cleaned.startswith("/") or len(cleaned) < 4 or len(cleaned) > 80:
        return None
    words = [w for w in cleaned.split(" ") if len(w) >= 2]
    return cleaned if len(words) >= 2 else None


def _children_lines(children: list[str]) -> str:
    return "\n".join(f"{i}. {html.escape(c)}" for i, c in enumerate(children, 1))


# ----------------------------------------------------------------------
# Storage (SQLite)
# ----------------------------------------------------------------------

_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS parent_join_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_telegram_id INTEGER NOT NULL,
    parent_username TEXT,
    parent_name TEXT NOT NULL,
    parent_type TEXT NOT NULL DEFAULT 'father',
    phone TEXT NOT NULL,
    group_name TEXT NOT NULL,
    children_json TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT 'latn',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    student_ids TEXT NOT NULL DEFAULT ''
);
"""


async def ensure_table() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(_CREATE_SQL)
        await db.commit()


async def create_parent_join_request(
    parent_id: int,
    username: Optional[str],
    parent_name: str,
    parent_type: str,
    phone: str,
    group_name: str,
    children: list[str],
    lang: str,
) -> int:
    await ensure_table()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO parent_join_requests (parent_telegram_id, parent_username, parent_name, "
            "parent_type, phone, group_name, children_json, lang, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?);",
            (
                int(parent_id),
                username or "",
                parent_name,
                parent_type if parent_type in {"father", "mother"} else "father",
                phone,
                group_name,
                json.dumps(children, ensure_ascii=False),
                lang,
                now_tashkent().isoformat(),
            ),
        )
        await db.commit()
        return int(cur.lastrowid)


async def get_parent_join_request(req_id: int) -> Optional[dict[str, Any]]:
    await ensure_table()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM parent_join_requests WHERE id = ?;", (int(req_id),)) as cur:
            row = await cur.fetchone()
    if not row:
        return None
    data = dict(row)
    data["children"] = json.loads(data.get("children_json") or "[]")
    return data


async def list_pending_parent_join_requests(limit: int = 30) -> list[dict[str, Any]]:
    """Parent join requests still waiting for approval (oldest first)."""
    await ensure_table()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM parent_join_requests WHERE status = 'pending' ORDER BY id LIMIT ?;",
            (int(limit),),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    for row in rows:
        row["children"] = json.loads(row.get("children_json") or "[]")
    return rows


async def claim_parent_join_request(req_id: int, status: str) -> Optional[dict[str, Any]]:
    """Atomically pending -> status. None when already processed / missing."""
    await ensure_table()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "UPDATE parent_join_requests SET status = ? WHERE id = ? AND status = 'pending';",
            (status, int(req_id)),
        )
        await db.commit()
        if cur.rowcount != 1:
            return None
    return await get_parent_join_request(req_id)


async def _store_student_ids(req_id: int, student_ids: list[str]) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE parent_join_requests SET student_ids = ? WHERE id = ?;",
            (",".join(student_ids), int(req_id)),
        )
        await db.commit()


# ----------------------------------------------------------------------
# Service: approval (shared by the button and the tests)
# ----------------------------------------------------------------------


def enroll_children_for_parent(sheets: SheetsManager, req: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Creates every child as an ACTIVE student of the group and links the
    parent's chat_id (father / mother columns), so all notices reach the parent.
    Returns [{"Talaba_ID", "F.I.O."}].
    """
    created: list[dict[str, Any]] = []
    parent_type = str(req.get("parent_type") or "father")
    for child in req.get("children") or []:
        kwargs: dict[str, Any] = {
            "full_name": child,
            "group_name": req["group_name"],
            "parent_phone": req["phone"],
            "status": "O'qiyapti",
        }
        if parent_type == "mother":
            kwargs.update(mother_name=req["parent_name"], mother_phone=req["phone"])
        else:
            kwargs.update(father_name=req["parent_name"], father_phone=req["phone"])
        student = sheets.add_student(**kwargs)
        sid = str(student["Talaba_ID"])
        sheets.link_student_chat_id(
            sid,
            req["parent_telegram_id"],
            True,
            None,
            parent_type,
            req["parent_name"],
            req["phone"],
        )
        created.append({"Talaba_ID": sid, "F.I.O.": child})
    return created


async def approve_parent_join(
    bot: Any, req: dict[str, Any], sheets: SheetsManager, start_mode: Optional[str] = None
) -> list[dict[str, Any]]:
    created = await asyncio.to_thread(enroll_children_for_parent, sheets, req)
    for child in created:
        try:
            await sheets.a_enroll_student_in_active_cycle(
                req["group_name"], child["Talaba_ID"], child["F.I.O."], start_mode
            )
        except Exception:
            logger.exception("Active-cycle enrollment failed for %s", child["Talaba_ID"])
    await _store_student_ids(int(req["id"]), [c["Talaba_ID"] for c in created])
    parent_id = int(req["parent_telegram_id"])
    roles = await get_user_roles(parent_id)
    if "parent" not in roles:
        roles.append("parent")
    await upsert_user(
        parent_id,
        role="parent",
        linked_student_id=created[0]["Talaba_ID"] if created else None,
        full_name=req["parent_name"],
        lang=req.get("lang") or "latn",
        roles=roles,
        active_role="parent",
    )
    try:
        await add_user_role(parent_id, "parent")
    except Exception:
        logger.debug("add_user_role failed", exc_info=True)
    try:
        sheets.invalidate_all_caches()
    except Exception:
        logger.debug("cache invalidation failed", exc_info=True)
    return created


# ----------------------------------------------------------------------
# Deep-link entry + FSM
# ----------------------------------------------------------------------


def _type_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=pt("btn_father", lang), callback_data="pj_type:father"),
                InlineKeyboardButton(text=pt("btn_mother", lang), callback_data="pj_type:mother"),
            ],
            [InlineKeyboardButton(text=pt("btn_cancel", lang), callback_data="pj_type:cancel")],
        ]
    )


def _more_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=pt("btn_more", lang), callback_data="pj_kids:more"),
                InlineKeyboardButton(text=pt("btn_done", lang), callback_data="pj_kids:done"),
            ],
            [InlineKeyboardButton(text=pt("btn_cancel", lang), callback_data="pj_kids:cancel")],
        ]
    )


def approval_kb(req_id: int, lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=pt("btn_approve", lang), callback_data=f"pjoin_ok:{req_id}"),
                InlineKeyboardButton(text=pt("btn_reject", lang), callback_data=f"pjoin_no:{req_id}"),
            ]
        ]
    )


async def start_parent_join(
    message: Message, user_id: int, lang: str, slug: str, state: FSMContext, sheets: SheetsManager
) -> None:
    from app.handlers.start import _find_group_by_join_slug

    group = await asyncio.to_thread(_find_group_by_join_slug, sheets, slug)
    if not group:
        await message.answer(pt("group_not_found", lang))
        return
    group_name = str(group["Guruh_Nomi"]).strip()
    await state.clear()
    await state.set_state(ParentJoinStates.choosing_type)
    await state.update_data(pj_group=group_name, pj_children=[])
    await message.answer(
        pt("choose_type", lang, group=html.escape(group_name)),
        reply_markup=_type_kb(lang),
        parse_mode="HTML",
    )


_CANCEL_WORDS = {"❌ Bekor qilish", "❌ Бекор қилиш"}


@router.message(StateFilter(ParentJoinStates), F.text.in_(_CANCEL_WORDS))
async def msg_pj_cancel(message: Message, state: FSMContext) -> None:
    lang = await get_user_lang(message.from_user.id)
    await state.clear()
    await message.answer(pt("cancelled", lang), reply_markup=ReplyKeyboardRemove())


@router.callback_query(ParentJoinStates.choosing_type, F.data.startswith("pj_type:"))
async def cb_pj_type(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    choice = (callback.data or "").split(":", 1)[1]
    if choice == "cancel":
        await state.clear()
        await callback.message.edit_text(pt("cancelled", lang))
        return
    await state.update_data(pj_type=choice if choice in {"father", "mother"} else "father")
    await state.set_state(ParentJoinStates.entering_parent_name)
    await callback.message.edit_text(pt("enter_parent_name", lang), parse_mode="HTML")


@router.message(ParentJoinStates.entering_parent_name, F.chat.type == ChatType.PRIVATE, F.text)
async def msg_pj_parent_name(message: Message, state: FSMContext) -> None:
    lang = await get_user_lang(message.from_user.id)
    name = valid_full_name(message.text or "")
    if not name:
        await message.answer(pt("bad_name", lang))
        return
    await state.update_data(pj_parent_name=name)
    await state.set_state(ParentJoinStates.entering_child_name)
    await message.answer(pt("enter_child_name", lang), parse_mode="HTML")


@router.message(ParentJoinStates.entering_child_name, F.chat.type == ChatType.PRIVATE, F.text)
async def msg_pj_child_name(message: Message, state: FSMContext) -> None:
    lang = await get_user_lang(message.from_user.id)
    name = valid_full_name(message.text or "")
    if not name:
        await message.answer(pt("bad_name", lang))
        return
    data = await state.get_data()
    children = list(data.get("pj_children") or [])
    if name not in children:
        children.append(name)
    await state.update_data(pj_children=children)
    await state.set_state(ParentJoinStates.confirming_children)
    await message.answer(
        pt("children_list", lang, children=_children_lines(children)),
        reply_markup=_more_kb(lang),
        parse_mode="HTML",
    )


@router.callback_query(ParentJoinStates.confirming_children, F.data.startswith("pj_kids:"))
async def cb_pj_kids(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if not callback.from_user or not callback.message:
        return
    lang = await get_user_lang(callback.from_user.id)
    choice = (callback.data or "").split(":", 1)[1]
    data = await state.get_data()
    if choice == "cancel":
        await state.clear()
        await callback.message.edit_text(pt("cancelled", lang))
        return
    if choice == "more":
        if len(data.get("pj_children") or []) >= MAX_CHILDREN:
            await callback.message.answer(pt("too_many", lang, n=MAX_CHILDREN))
            return
        await state.set_state(ParentJoinStates.entering_child_name)
        await callback.message.edit_text(pt("enter_child_name", lang), parse_mode="HTML")
        return
    await state.set_state(ParentJoinStates.sharing_phone)
    await callback.message.answer(pt("share_phone", lang), reply_markup=join_share_phone_kb(lang))


@router.message(ParentJoinStates.sharing_phone, F.contact)
async def msg_pj_contact(message: Message, state: FSMContext) -> None:
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    if message.contact.user_id and message.contact.user_id != user_id:
        await message.answer(pt("own_contact", lang), reply_markup=join_share_phone_kb(lang))
        return
    data = await state.get_data()
    await state.clear()
    phone = "".join(ch for ch in message.contact.phone_number if ch.isdigit() or ch == "+")
    if phone and not phone.startswith("+"):
        phone = f"+{phone}"
    group_name = str(data.get("pj_group") or "")
    children = list(data.get("pj_children") or [])
    parent_name = str(data.get("pj_parent_name") or message.from_user.full_name or "")
    parent_type = str(data.get("pj_type") or "father")
    req_id = await create_parent_join_request(
        user_id, message.from_user.username, parent_name, parent_type, phone, group_name, children, lang
    )
    children_inline = ", ".join(html.escape(c) for c in children)
    await message.answer(
        pt("request_sent", lang, group=html.escape(group_name), children=children_inline),
        reply_markup=ReplyKeyboardRemove(),
        parse_mode="HTML",
    )
    group = await get_sheets_manager().a_get_group(group_name)
    recipients: list[int] = []
    raw_tid = str((group or {}).get("Ustoz_Chat_ID") or "").strip()
    if raw_tid.lstrip("-").isdigit():
        recipients.append(int(raw_tid))
    for admin_id in ADMIN_IDS:
        if admin_id not in recipients:
            recipients.append(admin_id)
    tg = f"@{html.escape(message.from_user.username)}" if message.from_user.username else f"<code>{user_id}</code>"
    for rec in recipients:
        rec_lang = await get_user_lang(rec)
        try:
            await message.bot.send_message(
                rec,
                pt(
                    "approval_card",
                    rec_lang,
                    group=html.escape(group_name),
                    parent_role=pt("role_mother" if parent_type == "mother" else "role_father", rec_lang),
                    parent=format_clickable_person(parent_name, message.from_user.id),
                    phone=format_clickable_phone(phone, rec_lang, fallback="—"),
                    tg=tg,
                    children=_children_lines(children),
                ),
                reply_markup=approval_kb(req_id, rec_lang),
                parse_mode="HTML",
            )
        except Exception:
            logger.debug("parent join card not delivered to %s", rec, exc_info=True)


@router.message(ParentJoinStates.sharing_phone, F.text)
async def msg_pj_phone_text(message: Message, state: FSMContext) -> None:
    lang = await get_user_lang(message.from_user.id)
    if (message.text or "").strip() in {t("btn_cancel", "latn"), t("btn_cancel", "cyrl")}:
        await state.clear()
        await message.answer(pt("cancelled", lang), reply_markup=ReplyKeyboardRemove())
        return
    await message.answer(pt("share_phone", lang), reply_markup=join_share_phone_kb(lang))


async def _can_process(user_id: int, group_name: str) -> bool:
    from app.handlers.start import _can_process_join_request

    return await _can_process_join_request(user_id, group_name, get_sheets_manager())


@router.callback_query(F.data.startswith("pjoin_ok:") | F.data.startswith("pjoin_no:"))
async def cb_pjoin_decision(callback: CallbackQuery) -> None:
    await callback.answer()
    if not callback.from_user or not callback.message:
        return
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    kind, _, rest = (callback.data or "").partition(":")
    raw_id, _, raw_mode = rest.partition(":")
    start_mode = raw_mode if raw_mode in {"full", "new"} else None
    try:
        req_id = int(raw_id)
    except ValueError:
        return
    req = await get_parent_join_request(req_id)
    if not req:
        await callback.message.answer(pt("already_processed", lang))
        return
    if not await _can_process(user_id, str(req["group_name"])):
        await callback.message.answer(pt("no_permission", lang))
        return
    approve = kind == "pjoin_ok"
    if approve and start_mode is None and str(req.get("status") or "") == "pending":
        # 📅 Oy boshidan / 🆕 Bugundan first; nothing is saved yet.
        info = await group_start.load_start_info(get_sheets_manager(), str(req["group_name"]))
        if group_start.needs_start_choice(info):
            children = ", ".join(str(c) for c in req.get("children") or [])
            await callback.message.edit_text(
                group_start.start_choice_text(info, str(req["group_name"]), children or "—", lang),
                reply_markup=enroll_choice_kb(
                    f"pjoin_ok:{req_id}:full",
                    f"pjoin_ok:{req_id}:new",
                    lang,
                    extra_row=(t("join_btn_reject", lang), f"pjoin_no:{req_id}"),
                ),
                parse_mode="HTML",
            )
            return
    claimed = await claim_parent_join_request(req_id, "approved" if approve else "rejected")
    if not claimed:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(pt("already_processed", lang))
        return
    parent_id = int(claimed["parent_telegram_id"])
    parent_lang = str(claimed.get("lang") or "latn")
    if not approve:
        await callback.message.edit_text(pt("rejected_admin", lang))
        try:
            await callback.bot.send_message(parent_id, pt("rejected_parent", parent_lang))
        except Exception:
            logger.debug("reject notice failed", exc_info=True)
        return
    try:
        created = await approve_parent_join(
            callback.bot, claimed, get_sheets_manager(), start_mode
        )
    except Exception:
        logger.exception("Parent join approval failed for request %s", req_id)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE parent_join_requests SET status = 'pending' WHERE id = ?;", (req_id,)
            )
            await db.commit()
        await callback.message.answer(t("error_friendly", lang))
        return
    names = _children_lines([c["F.I.O."] for c in created])
    await callback.message.edit_text(
        pt(
            "approved_admin",
            lang,
            children=", ".join(html.escape(c["F.I.O."]) for c in created),
            group=html.escape(str(claimed["group_name"])),
            parent=html.escape(str(claimed["parent_name"])),
        ),
        parse_mode="HTML",
    )
    from app.handlers.start import build_main_menu

    try:
        await callback.bot.send_message(
            parent_id,
            pt("approved_parent", parent_lang, group=html.escape(str(claimed["group_name"])), children=names)
            + "\n\n" + receipt_hint.text("welcome", parent_lang),
            reply_markup=build_main_menu("parent", parent_lang),
            parse_mode="HTML",
        )
    except Exception:
        logger.debug("parent approval notice failed", exc_info=True)
