import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from app.config import BOT_TOKEN, SHEETS_MIRROR
from app.services.delivery import DeliveryTrackingRequestMiddleware
from app.database import init_db
from app.errors import on_unhandled_error
from app.handlers.ai import media_router as ai_media_router
from app.handlers.hubs import router as hubs_router, search_router
from app.handlers.student_start import router as student_start_router
from app.handlers.blocked_users import router as blocked_users_router
from app.handlers.demo import DemoModeMiddleware
from app.handlers.receipt_announce import router as receipt_announce_router
from app.handlers.receipts import router as receipts_router
from app.handlers.sync_admin import alert_admins as sync_alert, router as sync_admin_router
from app.handlers.undo import router as undo_router
from app.handlers.users_status import router as users_status_router
from app.handlers.ai import router as ai_router
from app.handlers.announcements import router as announcements_router
from app.handlers.attendance import router as attendance_router
from app.handlers.groups_info import router as groups_info_router
from app.handlers.guest import router as guest_router
from app.handlers.menus import router as menus_router
from app.handlers.money import router as money_router
from app.handlers.family_history import router as family_history_router
from app.handlers.observers import router as observers_router
from app.handlers.parent_join import router as parent_join_router
from app.handlers.payments import router as payments_router
from app.handlers.schedule import router as schedule_router
from app.handlers.start import router as start_router
from app.handlers.students import router as students_router
from app.middlewares.fsm_switch import FsmSwitchMiddleware
from app.middlewares import (
    CallbackAnswerGuardRequestMiddleware,
    OutboundMessageSafetyRequestMiddleware,
    CallbackAutoAnswerMiddleware,
    CallbackDataShortenerRequestMiddleware,
    CallbackTokenResolverMiddleware,
    InFlightLockMiddleware,
    LearnerLabelsRequestMiddleware,
    LoadingFeedbackMiddleware,
    LoadingTouchTrackerRequestMiddleware,
    ObserverMirrorRequestMiddleware,
    ReachabilityMiddleware,
    ActivityTouchMiddleware,
    ObserverReadOnlyMiddleware,
    TeacherScopeMiddleware,
)
from app.scheduler import scheduler_watchdog, start_scheduler, startup_year_rollover_check
from app.services import debtors_pdf, group_freeze, one_time_fixes
from app.services.sheet_sync import SyncWorker
from app.services.hub_nav import HubBackRequestMiddleware
from app.services.deploy_notice import notify_admins_on_deploy
from app.services.keyboard_refresh import (
    KeyboardRefreshMiddleware,
    KeyboardRefreshRequestMiddleware,
    refresh_all_keyboards,
)
from app.sheets import get_sheets_manager
from app.utils import send_annual_archive_document, to_tashkent
from app.webapp import menu as webapp_menu, server as webapp_server

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)


def _tashkent_log_time(record: logging.LogRecord, datefmt: str | None = None) -> str:
    """Render log timestamps in Asia/Tashkent regardless of the server timezone."""
    from datetime import datetime, timezone

    dt = to_tashkent(datetime.fromtimestamp(record.created, tz=timezone.utc))
    return dt.strftime(datefmt or "%Y-%m-%d %H:%M:%S") if dt else ""


for _handler in logging.getLogger().handlers:
    if _handler.formatter is not None:
        _handler.formatter.formatTime = _tashkent_log_time  # type: ignore[method-assign]
logger = logging.getLogger(__name__)


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing in environment / .env file.")

    await init_db()
    try:
        await asyncio.to_thread(get_sheets_manager().ensure_master_sheets)
    except Exception:
        # A temporary Google Sheets outage must not keep the bot (and its
        # scheduler) from starting; every job retries on its next tick.
        logger.exception("ensure_master_sheets failed at startup; continuing")

    try:
        # Silent, idempotent: groups without a fee get 425,000 (no messages sent).
        await asyncio.to_thread(get_sheets_manager().backfill_default_group_fees)
    except Exception:
        logger.exception("Default group fee backfill failed; continuing")

    try:
        # Idempotent: lumped old debts ("3 oy, 1,275,000 so'm") become separate
        # one-month rows by the group's monthly fee (1-eski oy, 2-eski oy ...).
        from app.database import migrate_split_lumped_legacy_debts
        from app.services import debt_queue

        split = await migrate_split_lumped_legacy_debts()
        for sid in split.get("students") or []:
            await debt_queue.sync_legacy_sheet(sid)
    except Exception:
        logger.exception("Legacy debt split migration failed; continuing")

    try:
        # Idempotent: every student's Qarzdor_Oylar is brought in line with the
        # single debt engine (unpaid cycles + "Avvalgi qarz: N oy" mirror of the
        # SQLite old months) and every Sheets / debtor cache is dropped, so all
        # screens, reminders, reports and AI tools start from the same numbers.
        from app.database import reconcile_all_student_debts

        reconciled = await asyncio.wait_for(reconcile_all_student_debts(), timeout=300)
        logger.info(
            "Debt reconciliation: checked=%s updated=%s",
            reconciled.get("checked"),
            reconciled.get("updated"),
        )
    except Exception:
        logger.exception("Debt reconciliation failed; continuing")

    # PDF fonts are parsed once, here, not during somebody's first report.
    await asyncio.to_thread(debtors_pdf._register_fonts)

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    # Outermost: cycle numbers never reach students / parents.
    bot.session.middleware(LearnerLabelsRequestMiddleware())
    # After a message is delivered, private messages of Ustoz /
    # Talaba / Ota-ona are mirrored once to every 👁 Kuzatuvchi (background).
    bot.session.middleware(ObserverMirrorRequestMiddleware())
    # 🚫 Final outcome of every send: blocked / unknown chats are remembered.
    bot.session.middleware(DeliveryTrackingRequestMiddleware())
    # 🔄 Records every delivered main keyboard and gives stale users the fresh one.
    bot.session.middleware(KeyboardRefreshRequestMiddleware())
    bot.session.middleware(CallbackDataShortenerRequestMiddleware())
    bot.session.middleware(CallbackAnswerGuardRequestMiddleware())
    # ⬅️ An edited hub card never loses its way back.
    bot.session.middleware(HubBackRequestMiddleware())
    # Notes when a slow-button handler edited its own "⏳ Yuklanmoqda..." message.
    bot.session.middleware(LoadingTouchTrackerRequestMiddleware())
    # Innermost: logging, flood retries, HTML fallback, long-text split.
    bot.session.middleware(OutboundMessageSafetyRequestMiddleware())
    dp = Dispatcher(storage=MemoryStorage())

    # A menu button / command pressed during a half-finished form clears
    # that form and runs the new operation at once (no dead-end warning).
    fsm_switch = FsmSwitchMiddleware()
    in_flight = InFlightLockMiddleware()
    observer_guard = ObserverReadOnlyMiddleware()
    # 👥 users.last_active_at (Admin «Foydalanuvchilar holati»), every role.
    activity_touch = ActivityTouchMiddleware()
    reachability = ReachabilityMiddleware()
    # 🧪 FIRST: an Admin in demo mode never reaches a real handler or a write.
    demo_mode = DemoModeMiddleware()
    dp.message.outer_middleware(demo_mode)
    dp.callback_query.outer_middleware(demo_mode)
    dp.message.outer_middleware(reachability)
    dp.callback_query.outer_middleware(reachability)
    dp.message.outer_middleware(activity_touch)
    # 👁 Kuzatuvchi accounts are strictly read-only (their two tabs + language only).
    dp.message.outer_middleware(observer_guard)
    # 👨‍🏫 Ustoz: only the 4 core sections (admins are never restricted).
    teacher_scope = TeacherScopeMiddleware()
    dp.message.outer_middleware(teacher_scope)
    # Anti-double-click layer 1: an identical message sent again while the
    # first one is still being processed is ignored (all roles).
    dp.message.outer_middleware(in_flight)
    dp.message.outer_middleware(fsm_switch)
    # 🔄 Stale bottom keyboard (deploy changed the buttons): the next plain
    # reply carries the current role's keyboard — no /start needed.
    keyboard_refresh_mw = KeyboardRefreshMiddleware()
    dp.message.outer_middleware(keyboard_refresh_mw)
    # Token resolver must run BEFORE the flow switch so it sees real payloads.
    # Buttons never spin: answered within 0.3 s even while Sheets is busy.
    dp.callback_query.outer_middleware(CallbackAutoAnswerMiddleware())
    dp.callback_query.outer_middleware(CallbackTokenResolverMiddleware())
    dp.callback_query.outer_middleware(observer_guard)
    dp.callback_query.outer_middleware(teacher_scope)
    # Layer 1: one running button action per user, extra taps -> "⏳".
    dp.callback_query.outer_middleware(in_flight)
    dp.callback_query.outer_middleware(fsm_switch)
    dp.callback_query.outer_middleware(keyboard_refresh_mw)
    # Layer 2: slow buttons answer "⏳ Ma'lumotlar yuklanmoqda..." at once and
    # swap their keyboard for "⏳ Yuklanmoqda..." (restored if left untouched).
    dp.callback_query.outer_middleware(LoadingFeedbackMiddleware())
    dp.callback_query.outer_middleware(activity_touch)

    # FIRST: voice / audio / video notes of AI users (Admin, Ustoz, Talaba,
    # Ota-ona). A voice command clears any half-finished form (FSM) and runs;
    # everyone else falls through untouched (SkipHandler).
    # 🧾 Payment receipts: the file step (photo / PDF) must win over the AI
    # media router; pay_ok / pay_no come from the admin «Cheklar» topic.
    dp.include_router(receipts_router)
    dp.include_router(receipt_announce_router)
    dp.include_router(blocked_users_router)
    dp.include_router(sync_admin_router)
    dp.include_router(undo_router)
    dp.include_router(ai_media_router)
    # 📱 Bottom tabs and their inline hubs (before the older menu buttons:
    # some new tab labels equal old ones).
    dp.include_router(hubs_router)
    dp.include_router(start_router)
    # 👁 Kuzatuvchi: observer status + admin «👁 Kuzatuvchilar» panel.
    dp.include_router(observers_router)
    # "Oxiriga 000 qo'shilsinmi?" answers of every money input (payments, fees, AI).
    dp.include_router(money_router)
    # 📜 To'lov tarixi + 🔗 Ota–Bola family links (own callbacks / FSM states).
    dp.include_router(family_history_router)
    dp.include_router(menus_router)
    # 👥 Foydalanuvchilar holati (Admin): connected / inactive / not connected.
    dp.include_router(users_status_router)
    dp.include_router(parent_join_router)
    dp.include_router(guest_router)
    dp.include_router(schedule_router)
    dp.include_router(student_start_router)
    dp.include_router(students_router)
    dp.include_router(attendance_router)
    dp.include_router(payments_router)
    dp.include_router(announcements_router)
    dp.include_router(groups_info_router)
    # 🔎 Idle admin text that IS a student / phone / group / keyword.
    dp.include_router(search_router)
    # MUST stay last: the AI assistant only gets private text that no command,
    # menu button, callback or active FSM state handled above.
    dp.include_router(ai_router)
    # Never leave a user with silence or a raw error text.
    dp.errors.register(on_unhandled_error)

    loop = asyncio.get_running_loop()

    def _archive_sender(filename: str, content: bytes, caption: str) -> None:
        asyncio.run_coroutine_threadsafe(
            send_annual_archive_document(bot, filename, content, caption), loop
        ).result(timeout=120)

    get_sheets_manager().set_archive_sender(_archive_sender)

    # 🔄 Local writes -> Google Sheets, and edits made in the sheet -> bot.
    sync_task = None
    if SHEETS_MIRROR:
        sync_task = asyncio.create_task(_run_sheet_sync(bot))

    scheduler = start_scheduler(bot)
    logger.info("Bot and APScheduler started.")
    # The scheduler can never die silently: restarted / jobs re-added if needed.
    watchdog = asyncio.create_task(scheduler_watchdog(scheduler, bot))
    # Idempotent Jan 1 safety net: finishes a missed / half-done year rollover
    # in the background (no confirmation; the admin button is only a backup).
    rollover_check = asyncio.create_task(startup_year_rollover_check(bot))
    # ❄️ Guruhlar.Holat <-> SQLite group_status (frozen groups survive restarts).
    freeze_sync = asyncio.create_task(group_freeze.sync_group_status_from_sheets())
    # 🔄 One silent message with the new bottom keyboard, only to users whose
    # stored keyboard signature differs (unchanged restarts send nothing).
    keyboard_sync = asyncio.create_task(refresh_all_keyboards(bot))
    # ✅ Admins only: one "Bot muvaffaqiyatli yangilandi!" per new commit.
    deploy_notice = asyncio.create_task(notify_admins_on_deploy(bot))
    # 🗓 Row 1 cycle banners follow the first lesson date (e.g. a stale
    # 'NOYABR 2026 (Sikl #1)' above 13.12 … becomes 'DEKABR 2026 (Sikl #1)').
    cycle_title_heal = asyncio.create_task(_heal_and_fix(bot))

    # 📱 Admin Mini App (only with WEBAPP_URL). Also takes the button away from
    # former Admins, or from everybody when the app was switched off.
    webapp = await webapp_server.start(bot)
    webapp_buttons = asyncio.create_task(webapp_menu.keep_synced(bot))

    try:
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        logger.info("Shutting down scheduler and bot session...")
        watchdog.cancel()
        if sync_task is not None:
            sync_task.cancel()
        scheduler.shutdown(wait=False)
        await webapp_server.stop(webapp)
        for task in (webapp_buttons, rollover_check, freeze_sync, keyboard_sync, deploy_notice, cycle_title_heal):
            if not task.done():
                task.cancel()
        await bot.session.close()


async def _run_sheet_sync(bot: Bot) -> None:
    manager = get_sheets_manager()
    while True:
        try:
            await asyncio.to_thread(manager._get_spreadsheet)
            break
        except Exception as exc:
            logger.warning("First Google Sheets download failed, retrying: %s", exc)
            await asyncio.sleep(20)
    await SyncWorker(manager.sync, lambda status: sync_alert(bot, status)).run()


async def _heal_and_fix(bot: Bot) -> None:
    # In this order: a one-time fix must see the final cycle titles.
    await _heal_cycle_titles()
    await one_time_fixes.run(bot, get_sheets_manager())


async def _heal_cycle_titles() -> None:
    try:
        fixed = await get_sheets_manager().a_heal_all_cycle_titles()
    except Exception:
        logger.exception("Cycle title startup check failed")
        return
    for item in fixed:
        logger.info(
            "Cycle banner fixed: %s '%s' -> '%s'", item["group"], item["old"], item["title"]
        )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped.")