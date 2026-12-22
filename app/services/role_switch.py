"""
🔄 Rolni almashtirish: who may switch role menus, and the bottom row itself.

* Real admins (ADMIN_IDS / main admin / 👑 Adminlar) may preview every role,
  including the 👁 Kuzatuvchi menu.
* A non-admin holding two or more of Ustoz / Talaba / Ota-ona may switch
  between exactly those roles.
* Everyone else never sees the button.
"""

from __future__ import annotations

import logging
from typing import Any

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from app import config, database
from app.keyboards import MAIN_ROLE_CHOICES
from app.locales import button_texts, t

logger = logging.getLogger(__name__)

# Roles an admin can preview.
ADMIN_ROLE_CHOICES: tuple[str, ...] = (*MAIN_ROLE_CHOICES, "observer")
# Roles a non-admin may hold and switch between.
_USER_ROLES: tuple[str, ...] = ("teacher", "student", "parent")

ROLE_SWITCH_TEXTS: set[str] = button_texts("btn_role_switch")
# One button unique to each role's HOME keyboard (sub-menus get no switch row).
_HOME_MARKER_TEXTS: set[str] = button_texts(
    "menu_admin_attendance",
    "menu_teacher_attendance",
    "menu_student_group",
    "menu_parent_schedule",
    "menu_observer_status",
)


async def is_real_admin(user_id: int) -> bool:
    uid = int(user_id)
    if uid in config.ADMIN_IDS or config.is_main_admin(uid):
        return True
    try:
        return bool(await database.is_dynamic_admin(uid))
    except Exception:
        logger.debug("dynamic admin check failed for %s", uid, exc_info=True)
        return False


async def switchable_roles(user_id: int) -> tuple[str, ...]:
    """Role menus ``user_id`` may choose between; () means no switching."""
    if await is_real_admin(user_id):
        return ADMIN_ROLE_CHOICES
    held = set(await database.get_user_roles(int(user_id)))
    own = tuple(role for role in _USER_ROLES if role in held)
    return own if len(own) > 1 else ()


async def with_role_switch_row(chat_id: Any, markup: ReplyKeyboardMarkup) -> ReplyKeyboardMarkup:
    """
    ``markup`` plus a final '🔄 Rolni almashtirish' row when it is a role home
    keyboard of a private chat whose user may switch. Idempotent.
    """
    try:
        uid = int(str(chat_id))
    except (TypeError, ValueError):
        return markup
    if uid <= 0:
        return markup
    texts = {btn.text for row in markup.keyboard for btn in row}
    if not texts & _HOME_MARKER_TEXTS or texts & ROLE_SWITCH_TEXTS:
        return markup
    if not await switchable_roles(uid):
        return markup
    lang = await database.get_user_lang(uid)
    rows = [list(row) for row in markup.keyboard]
    rows.append([KeyboardButton(text=t("btn_role_switch", lang))])
    return markup.model_copy(update={"keyboard": rows})
