"""
Seamless flow switching: a half-finished form (FSM state) never blocks the
menu.

* A ReplyKeyboard menu button of ANY role (latn / cyrl / legacy labels) or a
  slash command pressed while a form is open silently clears that form and is
  handled by the newly chosen operation in the very same update.
* "❌ Bekor qilish" / "/cancel": flows with their own cancel handler keep it;
  every other flow is cancelled here and the user's role menu is shown.
* Free-form text that is not a menu button goes to the active step as usual
  (its own validation prompt), so normal form entry is untouched.
* Inline buttons: top-level navigation / another feature's button clears the
  stale form and runs; the active flow's own buttons (calendar ◀️ / ▶️ and day
  picks, pagination, back, cancel, confirmations, "000" money answers) keep
  the state.
* Voice / audio / video notes keep going to the AI agent router, which clears
  the form itself.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Awaitable, Callable, Optional

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.locales import button_texts, t

logger = logging.getLogger(__name__)

# Every ReplyKeyboard menu button of Admin, Ustoz, Talaba, Ota-ona,
# Kuzatuvchi and Guest (sub-menus included).
_MAIN_MENU_KEYS = (
    # Bottom tab bars
    "tab_admin_today",
    "tab_admin_pay",
    "tab_admin_study",
    "tab_admin_manage",
    "tab_family_pay",
    "tab_family_study",
    "tab_profile",
    "tab_teacher_attendance",
    "tab_teacher_tasks",
    "tab_teacher_groups",
    "tab_observer_today",
    "tab_observer_reports",
    # Admin home + sub-menus
    "menu_admin_attendance",
    "menu_admin_students",
    "menu_admin_groups",
    "menu_admin_money",
    "btn_attach_receipt",
    "menu_admin_manage_teachers",
    "menu_admin_reports",
    "menu_admin_manage_admins",
    "menu_admin_admins",
    "menu_admins",
    "menu_admin_schedule",
    "menu_admin_cancel_lesson",
    "menu_admin_payments",
    "menu_admin_debtors",
    "menu_admin_courses",
    "menu_announcement",
    "menu_receipt_announce",
    "menu_blocked_users",
    "menu_homework",
    "menu_more",
    "menu_year_rollover",
    "btn_admin_observers",
    "btn_archive_group",
    "btn_delete_group",
    # Ustoz (4 buttons + legacy labels)
    "menu_teacher_attendance",
    "menu_teacher_topic",
    "menu_lesson_topic",
    "menu_teacher_payments",
    "menu_teacher_groups",
    "menu_teacher_schedule",
    "menu_teacher_cancel_lesson",
    "menu_teacher_add_student",
    "menu_teacher_debtors",
    "menu_teacher_salary",
    # Talaba / Ota-ona
    "menu_student_group",
    "menu_student_schedule",
    "menu_student_payments",
    "menu_parent_schedule",
    "menu_parent_payments",
    "btn_switch_to_parent",
    "btn_switch_to_student",
    # Kuzatuvchi / Guest
    "menu_observer_status",
    "menu_guest_courses",
    "menu_guest_enroll",
    "menu_guest_contact",
    # Shared
    "menu_admin_users_status",
    "menu_general_settings",
    "menu_profile",
    "btn_change_lang",
    "btn_role_switch",
    "btn_home",
)

# Current labels plus legacy ones (older reply keyboards may still be on screen).
MAIN_MENU_BUTTONS: set[str] = button_texts(*_MAIN_MENU_KEYS)

CANCEL_TEXTS: set[str] = button_texts("btn_cancel") | {"/cancel"}

DEEP_LINK_START_RE = re.compile(r"^/start(?:@\w+)?\s+\S+")
_CANCEL_COMMAND_RE = re.compile(r"^/cancel(?:@\w+)?$", re.IGNORECASE)

# Flows whose own "❌ Bekor qilish" text handler does a flow-specific cleanup:
# their cancel text is passed through untouched.
DEDICATED_CANCEL_STATE_GROUPS: frozenset[str] = frozenset(
    {
        "AttendanceStates",
        "_FallbackAttendanceStates",
        "TeacherManageStates",
        "GroupAddStates",
        "GroupEditStates",
        "_FallbackGroupEditStates",
        "FullGroupEditStates",
        "TopicStates",
        "StudentAddStates",
        "StudentManageStates",
        "_FallbackAttachDeviceStates",
        "GuestLeadStates",
        "ParentJoinStates",
        "AdminSelfRegStates",
        "_FallbackAdminSelfRegStates",
        "TeacherSelfRegStates",
        "StudentLinkRegStates",
        "ParentRegStates",
        "GroupJoinStates",
        "ProfileEditStates",
        "ObserverManageStates",
    }
)

# Flows whose inline buttons are known exactly: any other inline button is
# another feature -> the stale form is cleared before it runs.
FLOW_CALLBACK_PREFIXES: dict[str, tuple[str, ...]] = {
    # "money:" = the "Oxiriga 000 qo'shilsinmi?" answer of the fee step.
    "GroupAddStates": ("grp_add:", "grp_cal:", "money:"),
    "TeacherAddStates": ("tch_add:",),
    "GroupJoinStates": (),
}

# Top-level navigation / cross-feature buttons: never part of a form.
NAVIGATION_CALLBACK_PREFIXES: tuple[str, ...] = (
    "main_menu",
    "hub:",
    "qs:",
    "main_role:",
    "groups_info:",
    "set_lang:",
    "stu_pay_toggle:",
)

# In-flow buttons that must NEVER clear the active form.
_IN_FLOW_CALLBACK_RE = re.compile(
    r"(?:^|[:_])(?:cal|calendar|month|day|page|pg|nav|prev|next|back|cancel|"
    r"confirm|save|yes|no|skip|noop|ignore)(?:[:_]|$)",
    re.IGNORECASE,
)


def is_menu_button(text: str) -> bool:
    # "🚫 Bloklaganlar (3)": the live count is not part of the label.
    return re.sub(r" \(\d+\)$", "", text) in MAIN_MENU_BUTTONS


def is_cancel_text(text: str) -> bool:
    return text in CANCEL_TEXTS or bool(_CANCEL_COMMAND_RE.match(text))


def is_in_flow_callback(data: str) -> bool:
    """Calendar ◀️ / ▶️ / day picks, pagination, back, cancel, confirmations."""
    if not data:
        return True
    if data == "global_cancel_fsm" or data.startswith(("money:", "grp_cal:")):
        return True
    return bool(_IN_FLOW_CALLBACK_RE.search(data))


def callback_leaves_flow(state_group: str, data: str) -> bool:
    """True when this inline button belongs to another feature than the form."""
    if data.startswith(NAVIGATION_CALLBACK_PREFIXES):
        return True
    if is_in_flow_callback(data):
        return False
    own = FLOW_CALLBACK_PREFIXES.get(state_group)
    if own is None:
        return False
    return not any(data.startswith(p) for p in own)


async def _clear(state: FSMContext, data: dict[str, Any], reason: str, user_id: Optional[int]) -> None:
    previous = await state.get_state()
    await state.clear()
    # StateFilter reads raw_state (computed before this middleware ran):
    # the new handler must see "no active form" in this very update.
    data["raw_state"] = None
    logger.info("[FSM_SWITCH] user=%s cleared %s (%s)", user_id, previous, reason)


async def global_cancel(message: Message, state: FSMContext, data: dict[str, Any]) -> None:
    """'❌ Bekor qilish' of a flow without its own handler: clear + role menu."""
    from app.database import get_user_lang
    from app.handlers.start import _send_welcome_or_unregistered
    from app.sheets import get_sheets_manager

    user_id = message.from_user.id if message.from_user else None
    await _clear(state, data, "cancel", user_id)
    if user_id is None:
        return
    lang = await get_user_lang(user_id)
    await message.answer(t("fsm_cancelled", lang), parse_mode="HTML")
    await _send_welcome_or_unregistered(
        message,
        user_id,
        message.from_user.full_name or "Foydalanuvchi",
        lang,
        data.get("sheets") or get_sheets_manager(),
    )


class FsmSwitchMiddleware(BaseMiddleware):
    """Clears a stale form when the user switches to another operation."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state: Optional[FSMContext] = data.get("state")
        if state is None:
            return await handler(event, data)
        current_state = await state.get_state()
        if current_state is None:
            return await handler(event, data)
        state_group = current_state.split(":", 1)[0]

        if isinstance(event, Message):
            text = (event.text or "").strip()
            user_id = event.from_user.id if event.from_user else None
            if not text or DEEP_LINK_START_RE.match(text):
                # Voice / media (AI router clears the form) and invite links.
                return await handler(event, data)
            if is_cancel_text(text):
                if state_group in DEDICATED_CANCEL_STATE_GROUPS:
                    return await handler(event, data)
                await global_cancel(event, state, data)
                return None
            if text.startswith("/") or is_menu_button(text):
                await _clear(state, data, f"switch to {text!r}", user_id)
            return await handler(event, data)

        if isinstance(event, CallbackQuery):
            cb_data = event.data or ""
            if callback_leaves_flow(state_group, cb_data):
                user_id = event.from_user.id if event.from_user else None
                await _clear(state, data, f"callback {cb_data!r}", user_id)
            return await handler(event, data)

        return await handler(event, data)
