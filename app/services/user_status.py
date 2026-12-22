"""
👥 Foydalanuvchilar holati (Admin): who actually connected the bot.

People come from Google Sheets (students + their parents, teachers); a person
is CONNECTED when the Telegram chat id on their record belongs to a bot user
(SQLite ``users``). ``users.last_active_at`` (any message / button) splits
connected people into ✅ active (within 7 days) and 😴 inactive (7+ days or
no activity recorded yet). Everyone else is ❌ not connected.
"""

from __future__ import annotations

import html
from datetime import datetime, timedelta
from typing import Any, Optional

from app.utils import now_tashkent

INACTIVE_AFTER = timedelta(days=7)
PAGE_SIZE = 15

ACTIVE, INACTIVE, MISSING = "active", "inactive", "missing"
ICONS = {ACTIVE: "✅", INACTIVE: "😴", MISSING: "❌"}

FILTERS = ("missing", "missing_students", "missing_parents", "active", "inactive")

TX = {
    "latn": {
        "title": "👥 <b>Foydalanuvchilar holati</b>",
        "students": "🎓 Talabalar: <b>{connected}/{total}</b> ulangan (<b>{missing}</b> ulanmagan)",
        "parents": "👨‍👩‍👧 Ota-onalar: <b>{connected}/{total}</b> ulangan (<b>{missing}</b> ulanmagan)",
        "teachers": "👨‍🏫 Ustozlar: <b>{connected}/{total}</b> ulangan",
        "legend": "✅ ulangan va faol · 😴 7+ kun nofaol · ❌ botga ulanmagan",
        "pick": "Ro‘yxatni ko‘rish uchun bo‘limni tanlang:",
        "f_missing": "❌ Ulanmaganlar (barchasi)",
        "f_missing_students": "❌ Ulanmagan talabalar",
        "f_missing_parents": "❌ Ulanmagan ota-onalar",
        "f_active": "✅ Ulangan & faol",
        "f_inactive": "😴 Nofaol (7+ kun)",
        "role_student": "Talaba",
        "role_parent": "Ota-ona",
        "role_teacher": "Ustoz",
        "page": "Sahifa {page}/{pages} · jami {count} ta",
        "empty": "Bu ro‘yxat bo‘sh. 🎉",
        "no_phone": "telefon yo‘q",
        "last": "oxirgi faollik: {when}",
        "never": "faollik hali qayd etilmagan",
        "back": "⬅️ Umumiy holat",
        "prev": "◀️",
        "next": "▶️",
        "denied": "Bu bo‘lim faqat Adminlar uchun.",
    },
    "cyrl": {
        "title": "👥 <b>Фойдаланувчилар ҳолати</b>",
        "students": "🎓 Талабалар: <b>{connected}/{total}</b> уланган (<b>{missing}</b> уланмаган)",
        "parents": "👨‍👩‍👧 Ота-оналар: <b>{connected}/{total}</b> уланган (<b>{missing}</b> уланмаган)",
        "teachers": "👨‍🏫 Устозлар: <b>{connected}/{total}</b> уланган",
        "legend": "✅ уланган ва фаол · 😴 7+ кун нофаол · ❌ ботга уланмаган",
        "pick": "Рўйхатни кўриш учун бўлимни танланг:",
        "f_missing": "❌ Уланмаганлар (барчаси)",
        "f_missing_students": "❌ Уланмаган талабалар",
        "f_missing_parents": "❌ Уланмаган ота-оналар",
        "f_active": "✅ Уланган & фаол",
        "f_inactive": "😴 Нофаол (7+ кун)",
        "role_student": "Талаба",
        "role_parent": "Ота-она",
        "role_teacher": "Устоз",
        "page": "Саҳифа {page}/{pages} · жами {count} та",
        "empty": "Бу рўйхат бўш. 🎉",
        "no_phone": "телефон йўқ",
        "last": "охирги фаоллик: {when}",
        "never": "фаоллик ҳали қайд этилмаган",
        "back": "⬅️ Умумий ҳолат",
        "prev": "◀️",
        "next": "▶️",
        "denied": "Бу бўлим фақат Админлар учун.",
    },
}


def tx(key: str, lang: str = "latn", **kw: Any) -> str:
    text = TX["cyrl" if lang == "cyrl" else "latn"][key]
    return text.format(**kw) if kw else text


def _chat_id(value: Any) -> Optional[int]:
    raw = str(value or "").strip()
    if raw.endswith(".0"):
        raw = raw[:-2]
    try:
        cid = int(raw)
    except ValueError:
        return None
    return cid if cid > 0 else None


def _clean(value: Any) -> str:
    text = str(value or "").strip()
    if text.lower() in {"yo'q", "yo‘q", "йўқ", "-", "—", "ma'lumot kiritilmagan", "none", "nan"}:
        return ""
    return text


def _phone_key(phone: str) -> str:
    digits = "".join(ch for ch in phone if ch.isdigit())
    return digits[-9:] if len(digits) >= 9 else digits


def _parse_dt(raw: Any) -> Optional[datetime]:
    try:
        value = datetime.fromisoformat(str(raw or ""))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=now_tashkent().tzinfo)
    return value


def classify(
    chat_id: Optional[int],
    users: dict[int, dict[str, Any]],
    now: datetime,
) -> tuple[str, Optional[datetime]]:
    """(status, last_active) of one person."""
    if chat_id is None or chat_id not in users:
        return MISSING, None
    last = _parse_dt(users[chat_id].get("last_active_at"))
    if last is not None and now - last < INACTIVE_AFTER:
        return ACTIVE, last
    return INACTIVE, last


PARENT_SLOTS = (
    ("Otasi_FIO", "Otasi_Tel", "Otasi_Chat_ID"),
    ("Onasi_FIO", "Onasi_Tel", "Onasi_Chat_ID"),
    ("OtaOna_FIO", "OtaOna_Tel", "OtaOna_Chat_ID"),
)


def build_people(
    students: list[dict[str, Any]],
    teachers: list[dict[str, Any]],
    users: dict[int, dict[str, Any]],
    now: Optional[datetime] = None,
) -> list[dict[str, Any]]:
    """[{"kind", "name", "detail", "phone", "chat_id", "status", "last_active"}]."""
    now = now or now_tashkent()
    people: list[dict[str, Any]] = []
    parents: dict[str, dict[str, Any]] = {}
    for stu in students:
        sid = str(stu.get("Talaba_ID") or "").strip()
        if not sid:
            continue
        name = _clean(stu.get("F.I.O.")) or sid
        group = _clean(stu.get("Guruh"))
        cid = _chat_id(stu.get("Talaba_Chat_ID"))
        status, last = classify(cid, users, now)
        people.append({
            "kind": "student", "name": name, "detail": group, "phone": _clean(stu.get("Talaba_Tel")),
            "chat_id": cid, "status": status, "last_active": last, "id": sid,
        })
        for name_col, phone_col, cid_col in PARENT_SLOTS:
            p_name = _clean(stu.get(name_col))
            p_phone = _clean(stu.get(phone_col))
            p_cid = _chat_id(stu.get(cid_col))
            if not (p_name or p_phone or p_cid):
                continue
            key = (
                f"c{p_cid}" if p_cid else f"p{_phone_key(p_phone)}" if _phone_key(p_phone)
                else f"n{p_name.lower()}|{sid}"
            )
            entry = parents.get(key)
            if entry is None:
                p_status, p_last = classify(p_cid, users, now)
                entry = {
                    "kind": "parent", "name": p_name or p_phone or "—", "children": [],
                    "phone": p_phone, "chat_id": p_cid, "status": p_status, "last_active": p_last,
                }
                parents[key] = entry
                people.append(entry)
            elif not entry["phone"] and p_phone:
                entry["phone"] = p_phone
            if name not in entry["children"]:
                entry["children"].append(name)
    for entry in parents.values():
        entry["detail"] = ", ".join(entry.pop("children"))
    for tch in teachers:
        cid = _chat_id(tch.get("Chat_ID") or tch.get("Ustoz_Chat_ID"))
        status, last = classify(cid, users, now)
        people.append({
            "kind": "teacher", "name": _clean(tch.get("F.I.O.")) or str(tch.get("Ustoz_ID") or "—"),
            "detail": _clean(tch.get("Guruhlar")), "phone": _clean(tch.get("Telefon")),
            "chat_id": cid, "status": status, "last_active": last,
        })
    return people


def summary(people: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for kind in ("student", "parent", "teacher"):
        group = [p for p in people if p["kind"] == kind]
        connected = sum(1 for p in group if p["status"] != MISSING)
        out[kind] = {"total": len(group), "connected": connected, "missing": len(group) - connected}
    return out


def filter_people(people: list[dict[str, Any]], flt: str) -> list[dict[str, Any]]:
    if flt == "missing":
        picked = [p for p in people if p["status"] == MISSING and p["kind"] in {"student", "parent"}]
    elif flt == "missing_students":
        picked = [p for p in people if p["status"] == MISSING and p["kind"] == "student"]
    elif flt == "missing_parents":
        picked = [p for p in people if p["status"] == MISSING and p["kind"] == "parent"]
    elif flt == "active":
        picked = [p for p in people if p["status"] == ACTIVE]
    elif flt == "inactive":
        picked = [p for p in people if p["status"] == INACTIVE]
    else:
        picked = []
    order = {"student": 0, "parent": 1, "teacher": 2}
    return sorted(picked, key=lambda p: (order[p["kind"]], str(p.get("detail") or ""), p["name"].lower()))


def summary_text(people: list[dict[str, Any]], lang: str = "latn") -> str:
    s = summary(people)
    return "\n".join([
        tx("title", lang),
        "",
        tx("students", lang, **s["student"]),
        tx("parents", lang, **s["parent"]),
        tx("teachers", lang, connected=s["teacher"]["connected"], total=s["teacher"]["total"]),
        "",
        tx("legend", lang),
        tx("pick", lang),
    ])


def person_line(p: dict[str, Any], lang: str = "latn") -> str:
    role = tx(f"role_{p['kind']}", lang)
    detail = html.escape(str(p.get("detail") or ""))
    if detail:
        detail = (" · 📚 " if p["kind"] != "parent" else " · 👶 ") + detail
    phone = f"<code>{html.escape(p['phone'])}</code>" if p.get("phone") else f"<i>{tx('no_phone', lang)}</i>"
    tail = ""
    if p["status"] != MISSING:
        last = p.get("last_active")
        tail = " · 🕒 " + (tx("last", lang, when=last.strftime("%d.%m.%Y")) if last else tx("never", lang))
    return (
        f"{ICONS[p['status']]} <b>{html.escape(p['name'])}</b> — {role}{detail}\n"
        f"    📞 {phone}{tail}"
    )


def page_text(people: list[dict[str, Any]], flt: str, page: int, lang: str = "latn") -> tuple[str, int, int]:
    """(text, page, pages) of one filtered list page."""
    items = filter_people(people, flt)
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(0, int(page)), pages - 1)
    chunk = items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    lines = [f"<b>{tx('f_' + flt, lang)}</b>", ""]
    if not chunk:
        lines.append(tx("empty", lang))
    else:
        start = page * PAGE_SIZE
        lines += [f"{start + i}. {person_line(p, lang)}" for i, p in enumerate(chunk, start=1)]
        lines += ["", tx("page", lang, page=page + 1, pages=pages, count=len(items))]
    return "\n".join(lines), page, pages


def tabs_kb(lang: str = "latn", flt: str = "", page: int = 0, pages: int = 1) -> Any:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    rows: list[list[InlineKeyboardButton]] = []
    if flt and pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text=tx("prev", lang), callback_data=f"ustat:{flt}:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="ustat:noop"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text=tx("next", lang), callback_data=f"ustat:{flt}:{page + 1}"))
        rows.append(nav)
    for key in FILTERS:
        label = tx(f"f_{key}", lang)
        if key == flt:
            label = f"• {label}"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"ustat:{key}:0")])
    if flt:
        rows.append([InlineKeyboardButton(text=tx("back", lang), callback_data="ustat:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def load_people() -> list[dict[str, Any]]:
    import asyncio

    from app import database
    from app.sheets import get_sheets_manager

    sheets = get_sheets_manager()
    students = await asyncio.to_thread(sheets.get_all_students, None, True)
    try:
        teachers = await asyncio.to_thread(sheets.get_all_teachers, True)
    except Exception:
        teachers = []
    users = await database.get_users_activity()
    return build_people(students, teachers, users)
