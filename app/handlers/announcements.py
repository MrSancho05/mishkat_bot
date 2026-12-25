"""
"📢 E'lon berish" and "📚 Uyga vazifa" menus (admin: any / all groups,
teacher: own groups).

📢 E'lon berish -> group -> mode:
    📢 Oddiy e'lon          — broadcast only;
    🎉 Bayram / Dars qoldirish — date -> the lesson is marked "Bayram" (never
                               counted, no debt) and one makeup lesson is
                               appended to the end of the cycle.
📚 Uyga vazifa -> group -> text -> "📚 Uyga vazifa:" broadcast.
Every send asks for ✅ Tasdiqlash first.
"""

import asyncio
import html
import logging
import re
from datetime import date, datetime
from typing import Any, Optional

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.services import delivery
from app.announcements import execute_announcement
from app.config import ADMIN_IDS
from app.database import get_user_lang, is_dynamic_admin
from app.locales import button_texts, format_uz_date_long
from app.sheets import get_sheets_manager
from app.states import AnnouncementStates
from app.utils import today_tashkent

logger = logging.getLogger(__name__)
router = Router(name="announcements")

ANNOUNCE_TEXTS = button_texts("menu_announcement")
HOMEWORK_TEXTS = button_texts("menu_homework")

T: dict[str, dict[str, str]] = {
    "latn": {
        "no_access": "⛔️ Bu bo‘lim faqat admin va ustozlar uchun.",
        "admin_only": "⛔️ E'lon berish faqat adminlar uchun.",
        "no_groups": "ℹ️ Sizga biriktirilgan guruh topilmadi.",
        "pick_group": "📚 Qaysi guruhga yuborilsin?",
        "all_groups": "🌐 Barcha guruhlar",
        "pick_mode": "📢 E'lon turini tanlang:",
        "mode_general": "📢 Oddiy e'lon",
        "mode_holiday": "🎉 Bayram / Dars qoldirish",
        "ask_date": "📅 Qaysi kungi dars qoldiriladi? Sanani kiriting (masalan: <code>08.12</code> yoki <code>08.12.2026</code>):",
        "bad_date": "❌ Sana noto‘g‘ri yoki o‘tib ketgan. Qaytadan kiriting (masalan: <code>08.12</code>):",
        "ask_text_announce": "✍️ E'lon matnini yozing:",
        "ask_text_holiday": "✍️ Sabab / e'lon matnini yozing (masalan: <i>Konstitutsiya kuni munosabati bilan</i>):",
        "ask_text_homework": "✍️ Uyga vazifa matnini yozing:",
        "empty_text": "❌ Matn bo‘sh. Qaytadan yozing:",
        "preview": "👀 <b>Tekshiring</b>\n\n📚 Guruh: <b>{groups}</b>\n🗂 Turi: <b>{mode}</b>{date_line}\n\n{text}",
        "date_line": "\n📅 Sana: <b>{date}</b>",
        "kind_homework": "📚 Uyga vazifa",
        "btn_send": "✅ Tasdiqlash",
        "btn_cancel": "❌ Bekor qilish",
        "cancelled": "❌ Bekor qilindi.",
        "sending": "⏳ Yuborilmoqda...",
        "done": "✅ Yuborildi.\n📨 Yetkazildi: <b>{count} ta</b>",
        "done_holiday_group": "• <b>{group}</b>: qo‘shimcha dars — <b>{new_date}</b>",
        "skipped": "⚠️ O‘tkazib yuborildi: {items}",
    },
    "cyrl": {
        "no_access": "⛔️ Бу бўлим фақат админ ва устозлар учун.",
        "admin_only": "⛔️ Эълон бериш фақат админлар учун.",
        "no_groups": "ℹ️ Сизга бириктирилган гуруҳ топилмади.",
        "pick_group": "📚 Қайси гуруҳга юборилсин?",
        "all_groups": "🌐 Барча гуруҳлар",
        "pick_mode": "📢 Эълон турини танланг:",
        "mode_general": "📢 Оддий эълон",
        "mode_holiday": "🎉 Байрам / Дарс қолдириш",
        "ask_date": "📅 Қайси кунги дарс қолдирилади? Санани киритинг (масалан: <code>08.12</code> ёки <code>08.12.2026</code>):",
        "bad_date": "❌ Сана нотўғри ёки ўтиб кетган. Қайтадан киритинг (масалан: <code>08.12</code>):",
        "ask_text_announce": "✍️ Эълон матнини ёзинг:",
        "ask_text_holiday": "✍️ Сабаб / эълон матнини ёзинг (масалан: <i>Конституция куни муносабати билан</i>):",
        "ask_text_homework": "✍️ Уйга вазифа матнини ёзинг:",
        "empty_text": "❌ Матн бўш. Қайтадан ёзинг:",
        "preview": "👀 <b>Текширинг</b>\n\n📚 Гуруҳ: <b>{groups}</b>\n🗂 Тури: <b>{mode}</b>{date_line}\n\n{text}",
        "date_line": "\n📅 Сана: <b>{date}</b>",
        "kind_homework": "📚 Уйга вазифа",
        "btn_send": "✅ Тасдиқлаш",
        "btn_cancel": "❌ Бекор қилиш",
        "cancelled": "❌ Бекор қилинди.",
        "sending": "⏳ Юборилмоқда...",
        "done": "✅ Юборилди.\n📨 Етказилди: <b>{count} та</b>",
        "done_holiday_group": "• <b>{group}</b>: қўшимча дарс — <b>{new_date}</b>",
        "skipped": "⚠️ Ўтказиб юборилди: {items}",
    },
}


def _t(key: str, lang: str, **kwargs: Any) -> str:
    table = T.get(lang) or T["latn"]
    template = table.get(key) or T["latn"][key]
    return template.format(**kwargs) if kwargs else template


async def resolve_actor(user_id: int) -> tuple[Optional[str], list[str], str]:
    """(role 'admin'/'teacher'/None, allowed group names, teacher name for signature)."""
    sheets = get_sheets_manager()
    is_admin = user_id in ADMIN_IDS or await is_dynamic_admin(user_id)
    groups = await asyncio.to_thread(sheets.get_groups_for_role, user_id, bool(is_admin))
    names = [str(g.get("Guruh_Nomi") or "").strip() for g in groups if str(g.get("Guruh_Nomi") or "").strip()]
    if is_admin:
        return "admin", names, ""
    if not names:
        return None, [], ""
    teacher = await asyncio.to_thread(sheets.get_teacher_by_chat_id, user_id)
    return "teacher", names, str((teacher or {}).get("F.I.O.") or "").strip()


def parse_announcement_date(raw: str) -> Optional[date]:
    text = (raw or "").strip()
    today = today_tashkent()
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})", text)
    if m:
        try:
            candidate = date(today.year, int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
        if candidate < today:
            try:
                candidate = date(today.year + 1, candidate.month, candidate.day)
            except ValueError:
                return None
        return candidate
    return None


def _groups_kb(names: list[str], lang: str, with_all: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    buttons = [
        InlineKeyboardButton(text=f"📚 {name}", callback_data=f"ann:grp:{idx}")
        for idx, name in enumerate(names)
    ]
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i : i + 2])
    if with_all and len(names) > 1:
        rows.append([InlineKeyboardButton(text=_t("all_groups", lang), callback_data="ann:grp:all")])
    rows.append([InlineKeyboardButton(text=_t("btn_cancel", lang), callback_data="ann:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _cancel_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=_t("btn_cancel", lang), callback_data="ann:cancel")]]
    )


async def _start(message: Message, state: FSMContext, kind: str) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    lang = await get_user_lang(user_id)
    role, names, _teacher = await resolve_actor(user_id)
    if role is None:
        await message.answer(_t("no_access", lang))
        return
    if kind != "homework" and role != "admin":
        # Teachers may only send homework; announcements are admin-only.
        await message.answer(_t("admin_only", lang))
        return
    if not names:
        await message.answer(_t("no_groups", lang))
        return
    await state.clear()
    await state.set_state(AnnouncementStates.choosing_group)
    await state.update_data(ann_kind=kind, ann_groups_all=names)
    await message.answer(
        _t("pick_group", lang),
        reply_markup=_groups_kb(names, lang, with_all=role == "admin"),
    )


@router.message(F.text.in_(ANNOUNCE_TEXTS))
async def menu_announcement(message: Message, state: FSMContext) -> None:
    await _start(message, state, "announce")


@router.message(F.text.in_(HOMEWORK_TEXTS))
async def menu_homework(message: Message, state: FSMContext) -> None:
    await _start(message, state, "homework")


@router.callback_query(StateFilter(AnnouncementStates), F.data == "ann:cancel")
async def cb_ann_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    lang = await get_user_lang(callback.from_user.id)
    await state.clear()
    if callback.message:
        await callback.message.edit_text(_t("cancelled", lang))
    await callback.answer()


@router.callback_query(AnnouncementStates.choosing_group, F.data.startswith("ann:grp:"))
async def cb_ann_group(callback: CallbackQuery, state: FSMContext) -> None:
    lang = await get_user_lang(callback.from_user.id)
    data = await state.get_data()
    names = list(data.get("ann_groups_all") or [])
    choice = (callback.data or "").split(":", 2)[2]
    if choice == "all":
        role, _n, _t2 = await resolve_actor(callback.from_user.id)
        if role != "admin":
            await callback.answer(_t("no_access", lang), show_alert=True)
            return
        chosen = names
    else:
        try:
            chosen = [names[int(choice)]]
        except (ValueError, IndexError):
            await callback.answer()
            return
    await state.update_data(ann_groups=chosen)
    if data.get("ann_kind") == "homework":
        await state.update_data(ann_mode="homework")
        await state.set_state(AnnouncementStates.entering_text)
        if callback.message:
            await callback.message.edit_text(_t("ask_text_homework", lang), reply_markup=_cancel_kb(lang))
    else:
        await state.set_state(AnnouncementStates.choosing_mode)
        if callback.message:
            await callback.message.edit_text(
                _t("pick_mode", lang),
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text=_t("mode_general", lang), callback_data="ann:mode:general"),
                            InlineKeyboardButton(text=_t("mode_holiday", lang), callback_data="ann:mode:holiday"),
                        ],
                        [InlineKeyboardButton(text=_t("btn_cancel", lang), callback_data="ann:cancel")],
                    ]
                ),
            )
    await callback.answer()


@router.callback_query(AnnouncementStates.choosing_mode, F.data.startswith("ann:mode:"))
async def cb_ann_mode(callback: CallbackQuery, state: FSMContext) -> None:
    lang = await get_user_lang(callback.from_user.id)
    mode = (callback.data or "").split(":", 2)[2]
    if mode not in {"general", "holiday"}:
        await callback.answer()
        return
    await state.update_data(ann_mode=mode)
    if callback.message:
        if mode == "holiday":
            await state.set_state(AnnouncementStates.entering_date)
            await callback.message.edit_text(_t("ask_date", lang), reply_markup=_cancel_kb(lang))
        else:
            await state.set_state(AnnouncementStates.entering_text)
            await callback.message.edit_text(_t("ask_text_announce", lang), reply_markup=_cancel_kb(lang))
    await callback.answer()


@router.message(AnnouncementStates.entering_date, F.text)
async def msg_ann_date(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    target = parse_announcement_date(message.text or "")
    if target is None or target < today_tashkent():
        await message.answer(_t("bad_date", lang), reply_markup=_cancel_kb(lang))
        return
    await state.update_data(ann_date=target.isoformat())
    await state.set_state(AnnouncementStates.entering_text)
    await message.answer(_t("ask_text_holiday", lang), reply_markup=_cancel_kb(lang))


@router.message(AnnouncementStates.entering_text, F.text)
async def msg_ann_text(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    lang = await get_user_lang(message.from_user.id)
    text = (message.text or "").strip()
    if not text:
        await message.answer(_t("empty_text", lang), reply_markup=_cancel_kb(lang))
        return
    await state.update_data(ann_text=text[:3000])
    data = await state.get_data()
    mode = str(data.get("ann_mode") or "general")
    target = data.get("ann_date")
    mode_label = {
        "general": _t("mode_general", lang),
        "holiday": _t("mode_holiday", lang),
        "homework": _t("kind_homework", lang),
    }[mode]
    await state.set_state(AnnouncementStates.confirming)
    await message.answer(
        _t(
            "preview",
            lang,
            groups=html.escape(", ".join(data.get("ann_groups") or [])),
            mode=mode_label,
            date_line=_t("date_line", lang, date=format_uz_date_long(date.fromisoformat(target), lang))
            if target
            else "",
            text=html.escape(text),
        ),
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text=_t("btn_send", lang), callback_data="ann:send"),
                    InlineKeyboardButton(text=_t("btn_cancel", lang), callback_data="ann:cancel"),
                ]
            ]
        ),
    )


@router.callback_query(AnnouncementStates.confirming, F.data == "ann:send")
async def cb_ann_send(callback: CallbackQuery, state: FSMContext) -> None:
    user_id = callback.from_user.id
    lang = await get_user_lang(user_id)
    data = await state.get_data()
    role, allowed, teacher_name = await resolve_actor(user_id)
    groups = [g for g in (data.get("ann_groups") or []) if g in allowed]
    if role == "teacher" and str(data.get("ann_mode") or "general") != "homework":
        await state.clear()
        await callback.answer(_t("admin_only", lang), show_alert=True)
        return
    if role is None or not groups:
        await state.clear()
        await callback.answer(_t("no_access", lang), show_alert=True)
        return
    await state.clear()
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(_t("sending", lang))
    await callback.answer()
    target = data.get("ann_date")
    result = await execute_announcement(
        callback.bot,
        user_id,
        callback.from_user.full_name or "",
        teacher_name if role == "teacher" else "",
        groups,
        str(data.get("ann_text") or ""),
        mode=str(data.get("ann_mode") or "general"),
        target_date=date.fromisoformat(target) if target else None,
    )
    await callback.bot.send_message(
        user_id, format_announcement_report(result, lang), parse_mode="HTML"
    )
    await delivery.report_actor(callback.bot, user_id, result.get("failed") or {})


def format_announcement_report(result: dict[str, Any], lang: str) -> str:
    lines = [_t("done", lang, count=int(result.get("delivered") or 0))]
    for item in result.get("groups") or []:
        if item.get("new_date"):
            lines.append(
                _t("done_holiday_group", lang, group=html.escape(item["group"]), new_date=item["new_date"])
            )
    if result.get("skipped"):
        lines.append(_t("skipped", lang, items=html.escape("; ".join(result["skipped"]))))
    return "\n".join(lines)
