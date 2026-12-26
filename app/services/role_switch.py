"""
🔄 Rolni almashtirish (inside ⚙️ Boshqaruv / 👤 Profil / 👥 Guruhlarim): who may
switch role menus.

* Real admins (ADMIN_IDS / main admin / 👑 Adminlar) may preview every role,
  including the 👁 Kuzatuvchi menu.
* A non-admin holding two or more of Ustoz / Talaba / Ota-ona may switch
  between exactly those roles.
* Everyone else never sees the button.
"""

from __future__ import annotations

import logging
from app import config, database
from app.keyboards import MAIN_ROLE_CHOICES

logger = logging.getLogger(__name__)

# Roles an admin can preview.
ADMIN_ROLE_CHOICES: tuple[str, ...] = (*MAIN_ROLE_CHOICES, "observer")
# Roles a non-admin may hold and switch between.
_USER_ROLES: tuple[str, ...] = ("teacher", "student", "parent")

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
