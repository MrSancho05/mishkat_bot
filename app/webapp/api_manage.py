"""⚙️ Boshqaruv: announcements, people and access, reports, settings."""

from __future__ import annotations

import asyncio
import csv
import io
import re
import secrets
from datetime import date
from typing import Any

from aiogram.types import BufferedInputFile, ReplyKeyboardRemove

from app import config, database
from app.services import broadcast, delivery, group_start, observers, role_switch
from app.utils import now_tashkent, today_tashkent
from app.webapp.api_home import debtor_groups, sync_state
from app.webapp.core import ApiError, Ctx, clean, cyrl, failed_people, group_row, person_view, plain, sheets, student_row

# ----------------------------------------------------------------------
# 📢 E'lonlar
# ----------------------------------------------------------------------


async def _target(ctx: Ctx) -> tuple[dict[str, list[int]], str]:
    from app.handlers import receipt_announce

    kind = ctx.body.get("kind")
    if kind == "receipt":
        return {"people": await receipt_announce.recipients(), "chats": []}, "Chek haqida e'lon"
    chats = ctx.flag("group_chats")
    if kind == "all":
        return await broadcast.audience(list(broadcast.ROLES), None, chats), "Barcha"
    if kind == "role":
        role = ctx.body.get("role")
        if role not in broadcast.ROLES:
            raise ctx.fail("Kimlarga yuborishni tanlang.")
        return await broadcast.audience([role]), {"student": "Talabalar", "parent": "Ota-onalar", "teacher": "Ustozlar"}[role]
    names = ctx.body.get("groups")
    if kind != "groups" or not isinstance(names, list) or not names:
        raise ctx.fail("Guruhlarni tanlang.")
    names = [str((await group_row(ctx, n))["Guruh_Nomi"]).strip() for n in names[:200]]
    return await broadcast.audience(["student", "parent"], names, chats), ", ".join(names)


async def announce_preview(ctx: Ctx) -> dict[str, Any]:
    """The exact message and how many chats will get it. Nothing is sent."""
    from app.handlers import receipt_announce

    target, _label = await _target(ctx)
    last = ""
    if ctx.body.get("kind") == "receipt":
        text = receipt_announce.announcement(ctx.lang)
        last = await database.get_bot_state(receipt_announce.SENT_KEY)
    else:
        text = broadcast.message(ctx.text("text", 3500, required="E‘lon matni"), ctx.lang)
    return {"count": len(target["people"]) + len(target["chats"]), "people": len(target["people"]),
            "chats": len(target["chats"]), "text": plain(text), "last": last}


async def announce_send(ctx: Ctx) -> dict[str, Any]:
    from app.handlers import receipt_announce

    if not ctx.flag("confirmed"):
        raise ctx.fail("Yuborishni tasdiqlang.")
    target, label = await _target(ctx)
    count = len(target["people"]) + len(target["chats"])
    if not count:
        raise ctx.fail("Qabul qiluvchi topilmadi.")
    if ctx.body.get("count") != count:
        # Somebody joined or left since the preview: the number is shown again.
        raise ApiError(ctx.say("Qabul qiluvchilar soni o‘zgardi: {n} ta. Qayta tekshiring.", n=count), 409, reason="count")
    if ctx.body.get("kind") == "receipt":
        if receipt_announce._SENDING.locked():
            raise ctx.fail("E‘lon hozir yuborilmoqda.", 409)
        async with receipt_announce._SENDING:
            sent, failed = await receipt_announce.send_all(ctx.bot, ctx.uid, target["people"])
    else:
        text = ctx.text("text", 3500, required="E‘lon matni")
        result = await broadcast.send(ctx.bot, ctx.uid, ctx.name, text, target, label)
        sent, failed = result["sent"], result["failed"]
    return {
        "message": ctx.say("E‘lon yuborildi: {n} ta.", n=sent), "sent": sent, "total": count,
        "failed": await failed_people(ctx, failed),
    }


# ----------------------------------------------------------------------
# 👥 Odamlar va ruxsatlar
# ----------------------------------------------------------------------


async def requests(ctx: Ctx) -> dict[str, Any]:
    from app.handlers import hubs
    from app.locales import t

    items = []
    starts: dict[str, bool] = {}
    for kind, row in await hubs.pending_requests():
        group = str(row.get("group_name") or "").strip()
        if group and group not in starts:
            starts[group] = group_start.needs_start_choice(await group_start.load_start_info(sheets(), group))
        username = str(row.get("student_username") or row.get("parent_username") or row.get("username") or "").lstrip("@")
        item = {
            "kind": kind, "id": int(row["id"]), "name": row.get("full_name") or row.get("parent_name") or "",
            "phone": clean(row.get("phone")), "username": username, "group": group, "ask_start": starts.get(group, False),
            "chat_id": row.get("student_telegram_id") or row.get("parent_telegram_id") or row.get("user_id") or row.get("telegram_id"),
            "when": str(row.get("created_at") or "")[:16].replace("T", " "), "detail": "", "dual": False,
        }
        if kind == "join":
            item["detail"] = ctx.say("Guruhga qo‘shilish")
        elif kind == "pjoin":
            who = ctx.say("Onasi" if row.get("parent_type") == "mother" else "Otasi")
            item["detail"] = f"{who}: {', '.join(row['children'])}"
        elif kind == "role":
            roles = [row.get("existing_role") or row.get("current_role"), row.get("requested_role")]
            item["detail"] = " → ".join(plain(t(f"role_{role}", ctx.lang)) for role in roles if role)
            item["dual"] = bool(row.get("invite_payload"))
        else:
            course = str(row.get("course_name") or "—")
            item["detail"] = ctx.say("Kursga yozilgan") + f": {cyrl(course) if ctx.lang == 'cyrl' else course}"
        items.append(item)
    return {"items": items}


async def request_decide(ctx: Ctx) -> dict[str, Any]:
    from app.handlers import hubs
    from app.services import ai_extra_actions as actions

    kind, req_id, decision = ctx.path["kind"], ctx.number(ctx.path["id"]), ctx.body.get("decision")
    row = next((r for k, r in await hubs.pending_requests() if k == kind and int(r["id"]) == req_id), None)
    if row is None:
        raise ctx.fail("Bu so‘rov allaqachon ko‘rib chiqilgan.", 409)
    if kind == "lead":
        if decision != "approve":
            raise ctx.fail("Bu so‘rovni faqat «Bog‘landim» deb belgilash mumkin.")
        when = now_tashkent().strftime("%d.%m.%Y %H:%M:%S")
        if await database.mark_lead_contacted(req_id, ctx.uid, when):
            await sheets().a_mark_lead_contacted(str(req_id), row.get("telegram_id"))
        return {"message": ctx.say("Belgilandi.")}
    if kind == "role" and row.get("invite_payload"):
        from app.handlers.start import cb_dual_role_decision

        action = {"approve": "keep_both", "replace": "replace", "reject": "reject"}.get(str(decision))
        if not action:
            raise ctx.fail("Qarorni tanlang.")
        texts = await actions.run_callback_handler(
            cb_dual_role_decision, ctx.bot, ctx.uid, ctx.name, f"dual_role:{action}:{req_id}"
        )
        text = "\n".join(texts)
    else:
        if decision not in {"approve", "reject"}:
            raise ctx.fail("Qarorni tanlang.")
        text = await actions.exec_request_decision(ctx.bot, ctx.uid, ctx.name, {
            "kind": {"join": "join", "pjoin": "parent_join", "role": "role_change"}[kind], "request_id": req_id,
            "decision": decision, "enroll_mode": ctx.body.get("mode"),
        }, ctx.lang)
    if any(k == kind and int(r["id"]) == req_id for k, r in await hubs.pending_requests()):
        raise ApiError(plain(text) or ctx.say("So‘rov bajarilmadi."), 409)
    return {"message": plain(text)}


async def people(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.groups_info import _list_all_admins
    from app.services import user_status

    tab = ctx.query.get("tab", "users")
    if tab == "blocked":
        return {"items": [person_view(ctx, p) for p in await database.list_unreachable_users()]}
    if tab == "admins":
        static, dynamic = await _list_all_admins()
        users = await database.get_users_activity()
        return {"items": [
            {"chat_id": a["telegram_id"], "name": str(a["full_name"]),
             "phone": clean((users.get(int(a["telegram_id"])) or {}).get("phone")),
             "main": config.is_main_admin(a["telegram_id"]), "fixed": fixed, "me": int(a["telegram_id"]) == ctx.uid}
            for fixed, rows in ((True, static), (False, dynamic)) for a in rows
        ]}
    if tab == "observers":
        return {"items": [
            {"chat_id": o["telegram_id"], "name": o.get("full_name") or str(o["telegram_id"]),
             "username": str(o.get("username") or "").lstrip("@"), "when": str(o.get("created_at") or "")[:10]}
            for o in await database.list_observers()
        ]}
    usernames = {int(r["chat_id"]): str(r.get("tg_username") or "") for r in await database.get_reachability_rows(False)}
    return {"items": [
        {
            "role": delivery.tx(p["kind"], ctx.lang), "kind": p["kind"], "name": p["name"], "detail": p["detail"],
            "phone": p["phone"], "chat_id": p["chat_id"], "username": usernames.get(p["chat_id"] or 0, "").lstrip("@"),
            "status": p["status"], "student": p.get("id", ""),
            "last": p["last_active"].strftime("%d.%m.%Y %H:%M") if p["last_active"] else "",
        }
        for p in await user_status.load_people()
    ]}


async def admin_invite(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.groups_info import _create_admin_invite_record

    code = secrets.token_hex(4).upper()
    await _create_admin_invite_record(code, ctx.uid)
    return {"link": f"https://t.me/{(await ctx.bot.me()).username}?start=adm_{code}"}


async def admin_remove(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.groups_info import _lt, _remove_dynamic_admin_record
    from app.webapp import menu

    target = ctx.number(ctx.path["id"])
    if target in config.ADMIN_IDS or target == ctx.uid:
        raise ctx.fail("Bu adminni o‘chirib bo‘lmaydi.", 403)
    if not await database.is_dynamic_admin(target):
        raise ctx.fail("Admin topilmadi.", 404)
    await _remove_dynamic_admin_record(target)
    await menu.sync_buttons(ctx.bot)
    try:
        await ctx.bot.send_message(
            target, _lt("admins_removed_notify", await database.get_user_lang(target)),
            reply_markup=ReplyKeyboardRemove(), parse_mode="HTML",
        )
    except Exception:
        return {"message": ctx.say("Admin o‘chirildi. Unga xabar yetmadi.")}
    return {"message": ctx.say("Admin o‘chirildi.")}


async def observer_invite(ctx: Ctx) -> dict[str, Any]:
    return {"link": await observers.create_invite_link(ctx.bot, ctx.uid)}


async def observer_remove(ctx: Ctx) -> dict[str, Any]:
    from app.locales import t

    ok, key, _name = await observers.remove_observer(ctx.bot, ctx.uid, ctx.number(ctx.path["id"]))
    if not ok:
        raise ApiError(plain(t(key, ctx.lang)), 409)
    return {"message": ctx.say("Kuzatuvchi o‘chirildi.")}


async def link_candidates(ctx: Ctx) -> dict[str, Any]:
    from app.services import family_links
    from app.services.fin_texts import RELATION_ORDER, relation_label

    query = ctx.query.get("q", "").strip()[:60]
    found = await family_links.search_bot_users(query, 12) if query else []
    return {
        "relations": [{"key": k, "name": relation_label(k, "", ctx.lang)} for k in RELATION_ORDER],
        "items": [
            {"chat_id": int(u["telegram_id"]), "name": u.get("full_name") or str(u["telegram_id"]), "phone": clean(u.get("phone"))}
            for u in found
        ],
    }


async def family_link(ctx: Ctx) -> dict[str, Any]:
    from app.services.ai_extra_actions import exec_family_link
    from app.services.fin_texts import RELATIONS

    row = await student_row(ctx, ctx.path["id"])
    target, relation = ctx.number(ctx.body.get("target")), ctx.body.get("relation")
    if relation not in RELATIONS:
        raise ctx.fail("Kim ekanini tanlang.")
    if target not in {int(u["telegram_id"]) for u in await database.list_family_link_candidates()}:
        raise ctx.fail("Bu odam botda topilmadi.", 404)
    text = await exec_family_link(ctx.bot, ctx.uid, ctx.name, {
        "student_id": str(row["Talaba_ID"]).strip(), "target_id": target, "mode": "link", "relation_key": relation,
    }, ctx.lang)
    return {"message": plain(text)}


async def family_unlink(ctx: Ctx) -> dict[str, Any]:
    if not await database.delete_family_link(ctx.number(ctx.path["id"])):
        raise ctx.fail("Bog‘lanish topilmadi.", 404)
    return {"message": ctx.say("Bog‘lanish uzildi.")}


# ----------------------------------------------------------------------
# 📊 Hisobotlar
# ----------------------------------------------------------------------


def _month(ctx: Ctx, value: Any) -> date:
    if not value:
        return today_tashkent().replace(day=1)
    if not re.fullmatch(r"\d{4}-\d{2}", str(value)):
        raise ctx.fail("Oy noto‘g‘ri.")
    return ctx.day(f"{value}-01")


def _month_of(row: dict[str, Any]) -> str:
    stamp = str(row.get("confirmed_at") or "")  # DD.MM.YYYY HH:MM
    return f"{stamp[6:10]}-{stamp[3:5]}"


async def _report(ctx: Ctx, month: date) -> dict[str, Any]:
    from app.debt_view import load_group_fees
    from app.services.period_span import month_name
    from app.sheets import RESERVE_GROUP_NAME

    rows = await database.list_recent_payments(100_000)
    key = f"{month:%Y-%m}"
    months = []
    for back in range(5, -1, -1):
        index = month.year * 12 + month.month - 1 - back
        months.append(f"{index // 12}-{index % 12 + 1:02d}")
    by_month = dict.fromkeys(months, 0)
    got: dict[str, int] = {}
    for row in rows:
        m, amount = _month_of(row), int(row["amount"] or 0)  # a reverted payment is negative
        if m in by_month:
            by_month[m] += amount
        if m == key:
            group = str(row["group_name"] or "").strip()
            got[group] = got.get(group, 0) + amount
    current = key == f"{today_tashkent():%Y-%m}"
    groups: dict[str, dict[str, Any]] = {
        name: {"name": name, "collected": total, "plan": 0, "students": 0, "debt": 0} for name, total in got.items()
    }
    if current:
        fees, default = await load_group_fees(sheets())
        for student in await asyncio.to_thread(sheets().get_all_students, None, True):
            name = str(student.get("Guruh") or "").strip()
            if not name or name.lower() == RESERVE_GROUP_NAME.lower():
                continue
            item = groups.setdefault(name, {"name": name, "collected": 0, "plan": 0, "students": 0, "debt": 0})
            item["students"] += 1
            item["plan"] += fees.get(name.lower(), default)
        for group in await debtor_groups(ctx):
            if group["name"] in groups:
                groups[group["name"]]["debt"] = group["total"]
    items = sorted(groups.values(), key=lambda g: g["name"].casefold())
    collected, plan = by_month[key], sum(g["plan"] for g in items)
    return {
        "month": key, "title": f"{month_name(month.month, ctx.lang)} {month.year}", "current": current,
        "collected": collected, "plan": plan, "rate": round(100 * collected / plan) if plan else None,
        "months": [{"month": m, "name": month_name(int(m[5:]), ctx.lang), "amount": a} for m, a in by_month.items()],
        "groups": items,
    }


async def report(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.menus import today_report_text

    data = await _report(ctx, _month(ctx, ctx.query.get("month")))
    if data["current"]:
        data["today"] = plain(await today_report_text(ctx.lang))
    return data


async def report_export(ctx: Ctx) -> dict[str, Any]:
    """The month as a PDF summary or a CSV list of payments, into the Admin's chat."""
    month = _month(ctx, ctx.body.get("month"))
    data = await _report(ctx, month)
    if ctx.path["kind"] == "pdf":
        from app.services import report_pdf

        content = await asyncio.to_thread(report_pdf.render, data, when=now_tashkent(), lang=ctx.lang)
    else:
        out = io.StringIO()
        writer = csv.writer(out, delimiter=";")
        writer.writerow([ctx.say(h) for h in ("Sana", "Talaba", "ID", "Guruh", "Summa", "Qaysi oy uchun", "Kim tasdiqladi")])
        for row in reversed(await database.list_recent_payments(100_000)):
            if _month_of(row) == data["month"]:
                writer.writerow([_cell(row[c]) for c in (
                    "confirmed_at", "student_name", "student_id", "group_name", "amount", "target_period_label", "confirmed_by_name",
                )])
        content = out.getvalue().encode("utf-8-sig")  # Excel reads the letters right
    name = f"Mishkat_Hisobot_{data['month']}.{ctx.path['kind']}"
    await ctx.bot.send_document(
        ctx.uid, BufferedInputFile(content, filename=name), caption=f"📊 {data['title']}", parse_mode=None
    )
    return {"message": ctx.say("Hujjat bot chatiga yuborildi.")}


def _cell(value: Any) -> Any:
    """A name like "=1+1" stays text when the file is opened in Excel."""
    return f"'{value}" if isinstance(value, str) and value[:1] in tuple("=+-@\t\r") else value


# ----------------------------------------------------------------------
# ⚙️ Sozlamalar
# ----------------------------------------------------------------------


async def settings(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.menus import rollover_target_year

    groups_count = len(await asyncio.to_thread(sheets().get_all_groups))
    return {
        "sync": sync_state(), "year": rollover_target_year(today_tashkent()), "fee": config.DEFAULT_GROUP_FEE,
        "groups": groups_count, "card_owner": config.CARD_OWNER_NAME if config.CARD_OWNER_ID else "",
        "receipt_log": bool(config.PAYMENT_LOG_CHAT_ID), "ai": config.AI_ENABLED,
    }


async def set_lang(ctx: Ctx) -> dict[str, Any]:
    lang = ctx.body.get("lang")
    if lang not in {"latn", "cyrl"}:
        raise ctx.fail("Tilni tanlang.")
    await database.set_user_lang(ctx.uid, lang)
    return {}


async def set_role(ctx: Ctx) -> dict[str, Any]:
    """The same switch as in the bot; the new keyboard arrives in the chat."""
    from app.services.ai_extra_actions import exec_main_role_switch

    role = ctx.body.get("role")
    if not config.is_main_admin(ctx.uid) or role not in await role_switch.switchable_roles(ctx.uid):
        raise ctx.fail("Rolni faqat asosiy admin almashtira oladi.", 403)
    text = await exec_main_role_switch(ctx.bot, ctx.uid, ctx.name, {"target_role": role}, ctx.lang)
    return {"message": plain(text)}


async def rollover(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.menus import rollover_target_year
    from app.services.ai_extra_actions import exec_year_rollover

    year = rollover_target_year(today_tashkent())
    if ctx.text("confirm", 10) != str(year):
        raise ctx.fail("Tasdiqlash uchun {year} deb yozing.", year=year)
    return {"message": plain(await exec_year_rollover(ctx.bot, ctx.uid, ctx.name, {"year": year}, ctx.lang))}
