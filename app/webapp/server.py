"""The web server: every /api/ request must carry Telegram's valid signature of a
current Admin; the page itself holds no data."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

from aiohttp import web

from app import config, database
from app.webapp import api_home as home, api_manage as manage, api_money as money, api_study as study
from app.webapp.auth import verify_init_data
from app.webapp.core import BOT, ApiError, Ctx, Handler, finish_running, operation, respond, run_once

logger = logging.getLogger(__name__)

HEADER = "X-Telegram-Init-Data"
API = "/api/admin"
MAX_BODY = 256 * 1024

READS: dict[str, Handler] = {
    "/me": home.me, "/dashboard": home.dashboard, "/search": home.search, "/op/{id}": operation,
    "/receipts": money.receipts, "/receipts/{id}/file": money.receipt_file, "/debtors": money.debtors,
    "/payments/form": money.payment_form, "/payments/history": money.payment_history,
    "/lessons": study.lessons, "/attendance": study.attendance, "/students": study.students,
    "/students/{id}": study.student, "/students/{id}/start": study.student_start_preview,
    "/groups": study.groups, "/groups/start-info": study.group_start_info, "/courses": study.courses,
    "/teachers": study.teachers, "/homework": study.homework, "/requests": manage.requests, "/people": manage.people,
    "/links": manage.link_candidates, "/reports": manage.report, "/settings": manage.settings,
}
WRITES: dict[tuple[str, str], Handler] = {
    ("POST", "/sync/retry"): home.sync_retry, ("POST", "/sync/refresh"): home.sync_refresh, ("POST", "/undo"): home.run_undo,
    ("POST", "/receipts/{id}/confirm"): money.receipt_confirm, ("POST", "/receipts/{id}/reject"): money.receipt_reject,
    ("PUT", "/receipts/{id}/amount"): money.receipt_amount, ("POST", "/debtors/pdf"): money.debtors_pdf,
    ("POST", "/debtors/remind"): money.debtors_remind, ("POST", "/payments"): money.payment_add,
    ("POST", "/attendance"): study.attendance_save, ("POST", "/students"): study.student_add,
    ("PUT", "/students/{id}"): study.student_save, ("DELETE", "/students/{id}"): study.student_delete,
    ("POST", "/students/{id}/start"): study.student_start_save, ("POST", "/students/{id}/transfer"): study.student_transfer,
    ("POST", "/students/{id}/reserve"): study.student_reserve, ("POST", "/students/{id}/restore"): study.student_restore,
    ("POST", "/students/{id}/links"): manage.family_link, ("DELETE", "/links/{id}"): manage.family_unlink,
    ("POST", "/groups"): study.group_add, ("PUT", "/groups"): study.group_save, ("DELETE", "/groups"): study.group_delete,
    ("POST", "/groups/freeze"): study.group_freeze_set, ("POST", "/courses"): study.course_add,
    ("PUT", "/courses/{id}"): study.course_save, ("DELETE", "/courses/{id}"): study.course_delete,
    ("PUT", "/teachers/{id}"): study.teacher_save, ("DELETE", "/teachers/{id}"): study.teacher_delete,
    ("POST", "/teachers/{id}/assign"): study.teacher_assign, ("POST", "/teachers/invite"): study.teacher_invite,
    ("POST", "/homework"): study.homework_add, ("DELETE", "/homework/{id}"): study.homework_delete,
    ("POST", "/announce/preview"): manage.announce_preview, ("POST", "/announce/send"): manage.announce_send,
    ("POST", "/requests/{kind:join|pjoin|role|lead}/{id}"): manage.request_decide,
    ("POST", "/admins/invite"): manage.admin_invite, ("DELETE", "/admins/{id}"): manage.admin_remove,
    ("POST", "/observers/invite"): manage.observer_invite, ("DELETE", "/observers/{id}"): manage.observer_remove,
    ("POST", "/reports/{kind:pdf|csv}"): manage.report_export, ("PUT", "/settings/lang"): manage.set_lang,
    ("PUT", "/settings/role"): manage.set_role, ("POST", "/settings/rollover"): manage.rollover,
}

_PAGE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' blob: data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors https://web.telegram.org https://*.telegram.org"
    ),
}
_FILES = {"index.html": "text/html", "app.css": "text/css", "ui.js": "text/javascript", "app.js": "text/javascript"}


async def _caller(request: web.Request) -> Ctx:
    """401 without a valid fresh signature, 403 when it is not an Admin's."""
    from app.handlers.payments import _is_admin

    user = verify_init_data(request.headers.get(HEADER, ""), config.BOT_TOKEN)
    if user is None:
        raise ApiError("Ruxsat yo‘q. Ilovani bot ichidan qayta oching.", 401)
    uid = user["id"]
    if not await _is_admin(uid):
        logger.warning("[WEBAPP] refused: %s is not an admin", uid)
        raise ApiError("Bu bo‘lim faqat Adminlar uchun.", 403)
    name = " ".join(str(user.get(k) or "").strip() for k in ("first_name", "last_name")).strip()
    return Ctx(
        bot=request.app[BOT], uid=uid, name=name or str(uid), lang=await database.get_user_lang(uid),
        query=dict(request.query), path=dict(request.match_info),
    )


@web.middleware
async def guard(request: web.Request, handler: Any) -> web.StreamResponse:
    if not request.path.startswith("/api/"):
        response = await handler(request)
        response.headers.update(_PAGE_HEADERS)
        return response
    try:
        # Checked before the route, so an unknown path tells a stranger nothing.
        request["ctx"] = await _caller(request)
        response = await handler(request)
    except ApiError as exc:
        response = respond({"error": exc.message, **exc.extra}, exc.status)
    except web.HTTPException as exc:
        response = respond({"error": exc.reason}, exc.status)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("[WEBAPP] %s %s failed", request.method, request.path)
        response = respond({"error": "Xatolik yuz berdi. Qayta urinib ko‘ring."}, 500)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _read(handler: Handler) -> Any:
    async def endpoint(request: web.Request) -> web.StreamResponse:
        result = await handler(request["ctx"])
        return result if isinstance(result, web.StreamResponse) else respond(result)

    return endpoint


def _write(kind: str, handler: Handler) -> Any:
    async def endpoint(request: web.Request) -> web.StreamResponse:
        ctx: Ctx = request["ctx"]
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            raise ctx.fail("So‘rov noto‘g‘ri.")
        ctx.body = body
        return await run_once(ctx, kind, handler)

    return endpoint


async def _page(request: web.Request) -> web.StreamResponse:
    name = request.match_info.get("file") or "index.html"
    if name not in _FILES:
        raise web.HTTPNotFound()
    return web.FileResponse(home.PAGE / name, headers={"Content-Type": f"{_FILES[name]}; charset=utf-8", "Cache-Control": "no-cache"})


async def _to_page(_request: web.Request) -> web.StreamResponse:
    raise web.HTTPFound("/app/")


def create_app(bot: Any) -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=MAX_BODY)
    app[BOT] = bot
    for path, handler in READS.items():
        app.router.add_get(API + path, _read(handler))
    for (method, path), handler in WRITES.items():
        app.router.add_route(method, API + path, _write(f"{method} {path}", handler))
    app.router.add_get("/app", _to_page)
    app.router.add_get("/app/{file:[a-z.]*}", _page)
    return app


async def start(bot: Any) -> Optional[web.AppRunner]:
    """None when switched off or the port is taken: the bot works without it."""
    if not config.WEBAPP_URL:
        logger.info("[WEBAPP] off: WEBAPP_URL is not set")
        return None
    runner = web.AppRunner(create_app(bot), access_log=None)
    try:
        await runner.setup()
        await web.TCPSite(runner, config.WEBAPP_HOST, config.WEBAPP_PORT).start()
    except Exception:
        logger.exception("[WEBAPP] could not start on %s:%s", config.WEBAPP_HOST, config.WEBAPP_PORT)
        await runner.cleanup()
        return None
    logger.info("[WEBAPP] %s on %s:%s", config.WEBAPP_URL, config.WEBAPP_HOST, config.WEBAPP_PORT)
    return runner


async def stop(runner: Optional[web.AppRunner]) -> None:
    if runner is not None:
        await finish_running()
        await runner.cleanup()
