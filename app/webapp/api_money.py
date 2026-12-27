"""💰 To'lovlar: receipts, debtors, manual payments and their history."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime
from typing import Any

from aiogram.types import BufferedInputFile
from aiohttp import web

from app import config, database
from app.services import debt_queue, receipt_ocr, undo
from app.services import payment_receipts as R
from app.services.quick_search import fold
from app.webapp.api_home import debtor_groups
from app.webapp.core import ApiError, Ctx, clean, failed_people, home_group, plain, student_row

# ----------------------------------------------------------------------
# 🧾 Cheklar
# ----------------------------------------------------------------------

_FILES: "OrderedDict[str, bytes]" = OrderedDict()  # the last few opened receipts
_FILES_KEPT = 8


def _when(iso: Any) -> str:
    try:
        return datetime.fromisoformat(str(iso)).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return str(iso or "")


async def _receipt_view(ctx: Ctx, receipt: dict[str, Any]) -> dict[str, Any]:
    children = []
    for child in R.receipt_children(receipt):
        # The debt of this very moment, not of the day the receipt was sent.
        queue = await debt_queue.load_queue(child["group_name"], child["student_id"])
        owed = sum(int(i.get("due") or 0) for i in queue["items"])
        pays = 0 if "applied" in child else (await R._current_targets(child))[1]
        children.append({
            "id": child["student_id"], "name": child["student_name"] or child["student_id"], "group": child["group_name"],
            "amount": int(child.get("amount") or 0), "surplus": int(child.get("surplus") or 0),
            "months": [plain(R.script_label(t.get("label"), ctx.lang)) for t in child.get("targets") or []],
            "debt": owed, "after": max(0, owed - min(int(child.get("amount") or 0), pays)),
        })
    return {
        "id": receipt["id"], "created": _when(receipt.get("created_at")), "sender": receipt.get("submitted_by_name") or "",
        "amount": int(receipt.get("amount") or 0), "detected": int(receipt.get("detected_amount") or 0),
        "assumed": bool(receipt.get("amount_assumed")), "corrected": bool(receipt.get("amount_corrected")),
        "date": receipt.get("detected_date") or "", "old_date": bool(receipt.get("is_old_date")),
        "code": receipt.get("payment_code") or "", "file": bool(receipt.get("receipt_file_id")), "children": children,
    }


async def receipts(ctx: Ctx) -> dict[str, Any]:
    rows = await database.list_pending_receipts(100)
    return {
        "items": [await _receipt_view(ctx, r) for r in rows], "can_decide": R.can_decide(ctx.uid),
        "card_owner": config.CARD_OWNER_NAME if config.CARD_OWNER_ID else "",
    }


async def receipt_file(ctx: Ctx) -> web.Response:
    """The photo itself, or one page of a PDF as a picture. Only for a verified
    Admin; there is no public address for it."""
    receipt = await database.get_payment_receipt(ctx.number(ctx.path["id"])) or {}
    file_id = str(receipt.get("receipt_file_id") or "")
    data = _FILES.get(file_id) if file_id else None
    if data is None and file_id:
        data = await receipt_ocr._download(ctx.bot, file_id)
        if data:
            _FILES[file_id] = data
            while len(_FILES) > _FILES_KEPT:
                _FILES.popitem(last=False)
    if not data:
        raise ctx.fail("Chek fayli ochilmadi.", 404)
    pages = 1
    if data[:1024].lstrip().startswith(b"%PDF"):
        pages = await asyncio.to_thread(receipt_ocr.pdf_pages, data)
        page = ctx.number(ctx.query.get("page", "0"))
        data = await asyncio.to_thread(receipt_ocr.pdf_page_png, data, page) if 0 <= page < pages else None
        if not data:
            raise ctx.fail("Chek fayli ochilmadi.", 404)
    kind = next(
        (mime for head, mime in ((b"\x89PNG", "image/png"), (b"\xff\xd8", "image/jpeg"), (b"RIFF", "image/webp"))
         if data.startswith(head)), "",
    )
    if not kind:
        raise ctx.fail("Bu turdagi faylni bu yerda ochib bo‘lmaydi.", 415)
    return web.Response(body=data, content_type=kind, headers={"X-Pages": str(pages)})


def _decision_error(ctx: Ctx, reason: str) -> ApiError:
    if reason == "denied":
        text = "Karta egasi sozlanmagan." if not config.CARD_OWNER_ID else "Chekni faqat karta egasi tasdiqlaydi yoki rad etadi."
        return ctx.fail(text, 403)
    return ctx.fail({
        "already": "Bu chek allaqachon ko‘rib chiqilgan.",
        "dates_missing": "Eski qarzning sanalari kiritilmagan. Avval botda sanalarini kiriting.",
        "partial": "Bu chekning bir qismi to‘langan. Rad etib bo‘lmaydi, tasdiqlashni davom ettiring.",
    }.get(reason, "To‘lov yozilmadi. Chek navbatda qoldi, qayta urinib ko‘ring."), 409)


async def receipt_confirm(ctx: Ctx) -> dict[str, Any]:
    # A Mini App admin who is not the card owner is refused inside, like in the bot.
    result = await R.confirm_receipt(ctx.bot, ctx.number(ctx.path["id"]), ctx.uid, ctx.name)
    if not result.get("ok"):
        raise _decision_error(ctx, str(result.get("reason") or ""))
    return {"message": ctx.say("To‘lov tasdiqlandi."), "applied": result["applied"], "surplus": result["surplus"]}


async def receipt_reject(ctx: Ctx) -> dict[str, Any]:
    result = await R.reject_receipt(ctx.bot, ctx.number(ctx.path["id"]), ctx.uid, ctx.name)
    if not result.get("ok"):
        raise _decision_error(ctx, str(result.get("reason") or ""))
    return {"message": ctx.say("Chek rad etildi.")}


async def receipt_amount(ctx: Ctx) -> dict[str, Any]:
    result = await R.change_amount(ctx.bot, ctx.number(ctx.path["id"]), ctx.money("amount"), ctx.uid)
    if not result["ok"]:
        if result["reason"] == "too_big":
            raise ctx.fail("Bu summa juda katta. Chekdagi aniq summani kiriting.")
        raise _decision_error(ctx, result["reason"])
    return {"message": ctx.say("Summa o‘zgartirildi."), "receipt": await _receipt_view(ctx, result["receipt"])}


# ----------------------------------------------------------------------
# ⚠️ Qarzdorlar
# ----------------------------------------------------------------------


async def debtors(ctx: Ctx) -> dict[str, Any]:
    groups = await debtor_groups(ctx, refresh=ctx.query.get("refresh") == "1")
    return {
        "count": sum(g["count"] for g in groups), "total": sum(g["total"] for g in groups),
        "groups": [
            {
                "key": g["key"], "name": g["name"], "count": g["count"], "total": g["total"],
                "people": [
                    {
                        "id": e["sid"], "name": e["name"], "months": e["months_text"], "amount": int(e["amount"]),
                        "paid": int(e.get("paid") or 0), "phone": e.get("phone_text") or "",
                    }
                    for e in g["entries"]
                ],
            }
            for g in groups
        ],
    }


async def debtors_pdf(ctx: Ctx) -> dict[str, Any]:
    from app.services import debtors_report

    built = await debtors_report.build_pdf(ctx.uid, ctx.lang, ctx.text("group", 40))
    if built is None:
        raise ctx.fail("Qarzdorlar yo‘q.")
    data, name, caption = built
    await ctx.bot.send_document(ctx.uid, BufferedInputFile(data, filename=name), caption=caption, parse_mode=None)
    return {"message": ctx.say("Hujjat bot chatiga yuborildi.")}


async def debtors_remind(ctx: Ctx) -> dict[str, Any]:
    from app.announcements import send_targeted_debt_notices

    ids = ctx.body.get("students")
    owing = {e["sid"] for g in await debtor_groups(ctx) for e in g["entries"]}
    chosen = [str(sid) for sid in ids if str(sid) in owing] if isinstance(ids, list) else []
    if not chosen:
        raise ctx.fail("Bu talabaning qarzi yo‘q.")
    result = await send_targeted_debt_notices(ctx.bot, ctx.uid, ctx.name, "", chosen)
    sent = int(result["students_notified"]) + int(result["parents_notified"])
    return {
        "message": ctx.say("Eslatma yuborildi: {n} ta.", n=sent) if sent
        else ctx.say("Hech kimga yetmadi: talaba va ota-onasi botga ulanmagan."),
        "sent": sent, "failed": await failed_people(ctx, result.get("failed") or {}),
    }


# ----------------------------------------------------------------------
# 💵 To'lov kiritish va tarix
# ----------------------------------------------------------------------


async def payment_form(ctx: Ctx) -> dict[str, Any]:
    student = await student_row(ctx, ctx.query.get("student"))
    sid, group = str(student["Talaba_ID"]).strip(), home_group(student)
    queue = await debt_queue.load_queue(group, sid, lang=ctx.lang)
    items = [
        {"label": plain(R.script_label(R.target_view(i)["label"], ctx.lang)), "due": int(i["due"])}
        for i in queue["items"] if int(i.get("due") or 0) > 0
    ]
    return {
        "id": sid, "name": clean(student.get("F.I.O.")) or sid, "group": group, "items": items,
        "total": sum(i["due"] for i in items), "advance": await database.get_advance_balance(sid),
    }


async def payment_add(ctx: Ctx) -> dict[str, Any]:
    from app.handlers.payments import payment_undo_token

    student = await student_row(ctx, ctx.body.get("student"))
    sid, group, amount = str(student["Talaba_ID"]).strip(), home_group(student), ctx.money("amount")
    owed = sum(int(i.get("due") or 0) for i in (await debt_queue.load_queue(group, sid))["items"])
    if not owed:
        raise ctx.fail("Bu talabaning qarzi yo‘q.")
    if amount > owed:
        raise ctx.fail("Summa qarzdan ko‘p. Qarz: {sum}", sum=debt_queue.money(owed, ctx.lang))
    async with undo.capture(student_id=sid) as cap:
        result = await debt_queue.settle_fifo(ctx.bot, ctx.uid, ctx.name, group, sid, amount)
    if not result.get("ok"):
        raise ApiError(plain(debt_queue.render_settlement(result, ctx.lang)), 409)
    name = clean(student.get("F.I.O.")) or sid
    paid = int(result.get("applied") or 0)
    return {
        "message": ctx.say(
            "To‘lov saqlandi: {sum}. Qolgan qarz: {rest}",
            sum=debt_queue.money(paid, ctx.lang), rest=debt_queue.money(max(0, owed - paid), ctx.lang),
        ),
        "undo": payment_undo_token(cap, ctx.uid, result, sid, name, group),
    }


HISTORY_PAGE = 50


async def payment_history(ctx: Ctx) -> dict[str, Any]:
    words = fold(ctx.query.get("q", "")[:60]).split()
    offset = max(0, ctx.number(ctx.query.get("offset", "0")))
    rows = await database.list_recent_payments()
    if words:
        rows = [
            r for r in rows
            if all(w in fold(f"{r['student_name']} {r['student_id']} {r['group_name']}") for w in words)
        ]
    return {
        "total": len(rows), "undo": undo.active(ctx.uid, "payment"),
        "items": [
            {
                "id": r["id"], "student": r["student_id"], "name": r["student_name"], "group": r["group_name"],
                "amount": int(r["amount"] or 0), "when": r["confirmed_at"], "by": r["confirmed_by_name"],
                "months": plain(R.script_label(r.get("spanned_months_label") or r["target_period_label"], ctx.lang)),
            }
            for r in rows[offset:offset + HISTORY_PAGE]
        ],
    }
