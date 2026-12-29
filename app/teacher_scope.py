"""
👨‍🏫 Ustoz scope: a teacher may use the 4 sections below, plus adding students
to their own groups from 👥 Guruhlarim (ownership is checked by the handlers).

    📋 Yo‘qlama · 📝 Dars mavzusi · 📚 Uyga vazifa · 💳 To‘lovni tasdiqlash

They sit on 3 tabs: 📋 Yo'qlama, 📚 Vazifa (mavzu + vazifa) and 👥 Guruhlarim
(own groups, read-only, + to‘lovni tasdiqlash).

➕ Talaba qo'shish (invite links, phone-less / multi-child parent batch) and
join approvals are open for own groups only.

Everything that used to live in the teacher «➕ Boshqa» sub-menu (Oylik /
Darslarim, Jadvalim, Mening guruhlarim, Talaba qo‘shish, Ma'lumotlarim, Til,
Qarz eslatmasi ...) and the student edit / transfer / zaxira / device
link panels are closed for teachers — both the reply buttons (also when the
label is typed by hand or an old keyboard is still on screen) and the inline
callbacks of those panels, plus their half-finished FSM forms.

Admins are never restricted: an admin (including the main admin switched into
the Ustoz role) keeps full access, and admin endpoints stay admin-gated by
their own handlers exactly as before. Talaba, Ota-ona, Kuzatuvchi and Guest
are untouched (their active role is never "teacher").
"""

from __future__ import annotations

import logging
from typing import Optional

from app.database import get_user
from app.keyboards import TEACHER_MENU_KEYS
from app.locales import button_texts

logger = logging.getLogger(__name__)

# The main-menu sections of the Ustoz role (+ navigation that is always fine).
TEACHER_ALLOWED_TEXTS: set[str] = button_texts(
    *TEACHER_MENU_KEYS,
    "menu_teacher_attendance",
    "menu_teacher_topic",
    "menu_homework",
    "menu_teacher_payments",
    "menu_lesson_topic",
    "btn_home",
    "btn_back",
    "btn_cancel",
    "btn_role_switch",
)

# Reply-keyboard sections a teacher must never open.
TEACHER_BLOCKED_MENU_KEYS: tuple[str, ...] = (
    # former teacher «➕ Boshqa» and its contents
    "menu_more",
    "menu_teacher_groups",
    "menu_teacher_salary",
    "menu_teacher_add_student",
    "menu_teacher_schedule",
    "menu_teacher_debtors",
    "menu_teacher_cancel_lesson",
    "menu_profile",
    "btn_change_lang",
    # admin sections (also admin-gated in their handlers)
    "menu_admin_groups",
    "menu_admin_students",
    "menu_admin_schedule",
    "menu_admin_cancel_lesson",
    "menu_admin_debtors",
    "menu_admin_money",
    "tab_admin_today",
    "tab_admin_pay",
    "tab_admin_study",
    "tab_admin_manage",
    "menu_admin_reports",
    "menu_admin_courses",
    "menu_admin_manage_teachers",
    "menu_admin_manage_admins",
    "menu_announcement",
    "menu_receipt_announce",
    "menu_blocked_users",
    "menu_year_rollover",
    "btn_archive_group",
    "btn_admin_observers",
    # student / parent sections
    "menu_student_group",
    "menu_student_schedule",
    "menu_student_payments",
    "menu_parent_schedule",
    "menu_parent_payments",
)

TEACHER_BLOCKED_TEXTS: set[str] = (
    button_texts(*TEACHER_BLOCKED_MENU_KEYS) - TEACHER_ALLOWED_TEXTS
)

# Inline panels of the removed features (student edit / transfer /
# zaxira / device link, my-groups panel, profile, debt notices).
TEACHER_BLOCKED_CALLBACK_PREFIXES: tuple[str, ...] = (
    "groups_info:",
    "stu_menu:",
    "stu_mng",
    "stu_sel",
    "stu_act:",
    "stu_field",
    "stu_edit",
    "stu_start:",
    "qs:",
    "stu_del",
    "stu_new_grp",
    "transfer_keep",
    "transfer_start",
    "res_",
    "attach_stu_",
    "legacy:",
    "profile_edit:",
    "profile_role",
    "req_role_change:",
    "debt_view:",
    "debt_pdf:",
    "debt_remind_all",
    "debt_rep_toggle:",
    "stu_pay_toggle:",
    # 🔗 Ota–Bola family links and the 📜 To'lov tarixi viewer (admin / family only)
    "fam:",
    "phist:",
    "prev:",
    "stu_card:",
)

# Half-finished forms of the removed features.
TEACHER_BLOCKED_STATE_GROUPS: tuple[str, ...] = (
    "StudentManageStates:",
    "ProfileEditStates:",
    "LegacyDebtStates:",
    "_FallbackAttachDeviceStates:",
    "FamilyLinkStates:",
)


def is_teacher_blocked_text(text: Optional[str]) -> bool:
    return (text or "").strip() in TEACHER_BLOCKED_TEXTS


def is_teacher_blocked_callback(data: Optional[str]) -> bool:
    raw = str(data or "")
    if raw.startswith(TEACHER_BLOCKED_CALLBACK_PREFIXES):
        return True
    # 🌐 Til: only the in-menu language switch is removed; the very first
    # language choice of /start (mode "init") keeps working.
    if raw.startswith("set_lang:") and raw.endswith(":switch"):
        return True
    return False


def is_teacher_blocked_state(state_name: Optional[str]) -> bool:
    return bool(state_name) and str(state_name).startswith(TEACHER_BLOCKED_STATE_GROUPS)


async def is_restricted_teacher(user_id: int) -> bool:
    """True for a plain Ustoz (active role 'teacher') who is NOT an admin."""
    try:
        db_user = await get_user(user_id)
    except Exception:
        logger.debug("teacher scope: user lookup failed", exc_info=True)
        return False
    if not db_user:
        return False
    role = str(db_user.get("active_role") or db_user.get("role") or "")
    if role != "teacher":
        return False
    from app.handlers.attendance import _is_admin

    try:
        return not await _is_admin(user_id)
    except Exception:
        logger.debug("teacher scope: admin check failed", exc_info=True)
        return True
