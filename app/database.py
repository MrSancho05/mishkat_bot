import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import aiosqlite

from app.db_conn import connect_sync
from app.db_conn import connect as db_connect
from app.utils import now_tashkent, to_tashkent
from app.config import ADMIN_IDS, DB_PATH

VALID_LANGS = {"latn", "cyrl"}

# Initial Mishkat course catalog (seeded only when the `courses` table is empty).
# Prices are 0 ("narxi administrator orqali") until Admin sets them through
# "📚 Kurslarni boshqarish".
DEFAULT_COURSES: list[tuple[str, str, str, str]] = [
    (
        "Arab tili",
        "Arab tilini noldan o‘rganish: alifbo, o‘qish, yozish, grammatika (nahv va sarf) "
        "hamda so‘zlashuv amaliyoti.",
        "6–12 oy",
        "Haftasiga 3 marta",
    ),
    (
        "Qur'on o‘qish va Tajvid",
        "Qur'oni Karimni to‘g‘ri va chiroyli o‘qish, tajvid qoidalari, yod olish (hifz) "
        "bo‘yicha amaliy mashg‘ulotlar.",
        "6–12 oy",
        "Haftasiga 3 marta",
    ),
    (
        "Ingliz tili",
        "Beginner darajasidan IELTS / CEFR tayyorgarligigacha: grammatika, lug‘at, "
        "speaking, listening, reading va writing.",
        "3–9 oy",
        "Haftasiga 3 marta",
    ),
    (
        "Rus tili",
        "Kundalik muloqot, grammatika va so‘z boyligini oshirishga yo‘naltirilgan amaliy kurs.",
        "3–6 oy",
        "Haftasiga 3 marta",
    ),
    (
        "Matematika",
        "Maktab dasturi, olimpiada va oliy ta'limga kirish imtihonlariga tayyorgarlik.",
        "6–9 oy",
        "Haftasiga 3 marta",
    ),
    (
        "Kompyuter savodxonligi",
        "Kompyuter bilan ishlash asoslari, MS Office (Word, Excel, PowerPoint) va internet xavfsizligi.",
        "2–3 oy",
        "Haftasiga 3 marta",
    ),
]


def _parse_roles_list(
    roles_raw: Any, fallback_role: Optional[str] = None
) -> list[str]:
    parsed: list[str] = []
    if isinstance(roles_raw, list):
        candidates = roles_raw
    elif isinstance(roles_raw, str):
        stripped = roles_raw.strip()
        if stripped:
            try:
                loaded = json.loads(stripped)
                candidates = loaded if isinstance(loaded, list) else [stripped]
            except Exception:
                candidates = [stripped]
        else:
            candidates = []
    else:
        candidates = []

    for item in candidates:
        val = str(item).strip()
        if val and val not in parsed:
            parsed.append(val)

    if not parsed and fallback_role:
        fb = str(fallback_role).strip()
        if fb:
            parsed.append(fb)

    return parsed


def _normalize_user_row(row: aiosqlite.Row) -> dict[str, Any]:
    data = dict(row)
    raw_role = (data.get("role") or "").strip() or None
    roles_list = _parse_roles_list(data.get("roles"), raw_role)
    raw_active = (data.get("active_role") or "").strip() or None
    active_role = raw_active or raw_role or (roles_list[0] if roles_list else None)
    if active_role and active_role not in roles_list:
        roles_list.append(active_role)
    data["roles"] = roles_list
    data["active_role"] = active_role
    data["role"] = active_role or raw_role
    return data


def _normalize_role_change_row(row: aiosqlite.Row) -> dict[str, Any]:
    data = dict(row)
    if data.get("chat_id") is None:
        data["chat_id"] = data.get("user_id")
    if data.get("existing_role") is None:
        data["existing_role"] = data.get("current_role")
    if data.get("current_role") is None:
        data["current_role"] = data.get("existing_role")

    raw_payload = data.get("invite_payload")
    if isinstance(raw_payload, dict):
        data["invite_payload_json"] = json.dumps(raw_payload, ensure_ascii=False)
        data["invite_payload"] = raw_payload
    else:
        payload_str = (raw_payload or "{}").strip() if raw_payload is not None else "{}"
        data["invite_payload_json"] = payload_str
        try:
            loaded = json.loads(payload_str)
            if isinstance(loaded, dict):
                data["invite_payload"] = loaded
            elif loaded:
                data["invite_payload"] = {"raw": loaded}
            else:
                data["invite_payload"] = {}
        except Exception:
            data["invite_payload"] = {"raw": payload_str} if payload_str else {}
    return data


_ATTENDANCE_ESCALATIONS_SQL = """
CREATE TABLE IF NOT EXISTS attendance_escalations (
    group_id TEXT NOT NULL,
    lesson_date TEXT NOT NULL,
    session INTEGER NOT NULL DEFAULT 0,
    stage1_sent INTEGER NOT NULL DEFAULT 0,
    stage2_sent INTEGER NOT NULL DEFAULT 0,
    stage3_completed INTEGER NOT NULL DEFAULT 0,
    marked_manually INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    lesson_end TEXT,
    PRIMARY KEY (group_id, lesson_date, session)
);
"""

ESCALATION_STAGE_COLUMNS = {1: "stage1_sent", 2: "stage2_sent", 3: "stage3_completed"}


async def _migrate_attendance_escalations(db: aiosqlite.Connection) -> None:
    """Old one-row-per-stage table -> one row per lesson with stage flags."""
    async with db.execute("PRAGMA table_info(attendance_escalations);") as cursor:
        columns = {row[1] for row in await cursor.fetchall()}
    if not columns or "stage" not in columns:
        return
    await db.execute("ALTER TABLE attendance_escalations RENAME TO attendance_escalations_old;")
    await db.execute(_ATTENDANCE_ESCALATIONS_SQL)
    await db.execute(
        "INSERT OR IGNORE INTO attendance_escalations "
        "(group_id, lesson_date, session, stage1_sent, stage2_sent, stage3_completed, "
        "marked_manually, updated_at) "
        "SELECT group_name, lesson_date, session, "
        "MAX(stage >= 1), MAX(stage >= 2), MAX(stage >= 3), 0, MAX(sent_at) "
        "FROM attendance_escalations_old GROUP BY group_name, lesson_date, session;"
    )
    await db.execute("DROP TABLE attendance_escalations_old;")


async def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    async with db_connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                role TEXT,
                linked_student_id TEXT,
                full_name TEXT,
                lang TEXT NOT NULL DEFAULT 'latn',
                roles TEXT,
                active_role TEXT
            );
            """
        )
        for alter_user_sql in (
            "ALTER TABLE users ADD COLUMN roles TEXT;",
            "ALTER TABLE users ADD COLUMN active_role TEXT;",
            "ALTER TABLE users ADD COLUMN phone TEXT;",
            # 👥 Foydalanuvchilar holati: last interaction (any message / button).
            "ALTER TABLE users ADD COLUMN last_active_at TEXT;",
        ):
            try:
                await db.execute(alter_user_sql)
            except Exception:
                pass
        # lang_selected = 1 once the user has explicitly picked a language.
        # When the column is first introduced, every pre-existing user row has
        # already passed through the language picker, so they are marked as 1.
        try:
            await db.execute(
                "ALTER TABLE users ADD COLUMN lang_selected INTEGER NOT NULL DEFAULT 0;"
            )
            await db.execute(
                "UPDATE users SET lang_selected = 1 WHERE lang IN ('latn', 'cyrl');"
            )
        except Exception:
            pass

        async with db.execute(
            "SELECT telegram_id, role, roles, active_role FROM users;"
        ) as cursor:
            user_rows = await cursor.fetchall()
        for tid, raw_role, raw_roles, raw_active in user_rows:
            clean_role = (raw_role or "").strip() or None
            roles_list = _parse_roles_list(raw_roles, clean_role)
            clean_active = (raw_active or "").strip() or None
            resolved_active = clean_active or clean_role or (
                roles_list[0] if roles_list else None
            )
            if resolved_active and resolved_active not in roles_list:
                roles_list.append(resolved_active)
            expected_roles_json = json.dumps(roles_list, ensure_ascii=False)
            if raw_roles != expected_roles_json or clean_active != resolved_active:
                await db.execute(
                    """
                    UPDATE users
                    SET roles = ?, active_role = ?
                    WHERE telegram_id = ?;
                    """,
                    (expected_roles_json, resolved_active, tid),
                )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                execute_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS group_counters (
                group_name TEXT PRIMARY KEY,
                lesson_count INTEGER NOT NULL DEFAULT 0,
                last_reminded_date TEXT,
                last_1h_reminded_date TEXT
            );
            """
        )
        # Lesson start date (Boshlanish_Sanasi, "dd.mm.yyyy") of the group's
        # active cycle, mirrored from Guruhlar.
        try:
            await db.execute("ALTER TABLE group_counters ADD COLUMN start_date TEXT;")
        except Exception:
            pass
        # Group Telegram chat id (Guruh_TG_Chat_ID) mirrored from Guruhlar; also
        # updated automatically when a group chat migrates to a supergroup.
        try:
            await db.execute("ALTER TABLE group_counters ADD COLUMN tg_chat_id TEXT;")
        except Exception:
            pass
        # Kunlik_Dars_Soni (1 = one lesson per lesson day, 2 = "Juft dars").
        try:
            await db.execute(
                "ALTER TABLE group_counters ADD COLUMN daily_lessons INTEGER NOT NULL DEFAULT 1;"
            )
        except Exception:
            pass
        # Dars_Vaqti mirror ("14:00", "10:00 / 11:30", "Kelishilgan vaqtda"...).
        try:
            await db.execute("ALTER TABLE group_counters ADD COLUMN lesson_time TEXT;")
        except Exception:
            pass
        # Lessons the teacher cancelled ("🚫 Bugungi dars bo‘lmaydi"); session 0
        # = the whole day of a single-lesson group.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS cancelled_lessons (
                group_name TEXT NOT NULL,
                lesson_date TEXT NOT NULL,
                session INTEGER NOT NULL DEFAULT 0,
                cancelled_by INTEGER,
                replacement_date TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY (group_name, lesson_date, session)
            );
            """
        )
        # Teacher attendance escalation (+90 / +120 / +150 min after the lesson
        # END, Asia/Tashkent): one row per group + lesson date (YYYY-MM-DD) +
        # session with a flag per stage, so every stage runs exactly once and a
        # manual attendance (marked_manually) stops the chain for good.
        await _migrate_attendance_escalations(db)
        await db.execute(_ATTENDANCE_ESCALATIONS_SQL)
        # lesson_end (ISO, Asia/Tashkent) the stages were counted from: when
        # Dars_Vaqti later moves the lesson end, the pending stages re-sync.
        async with db.execute("PRAGMA table_info(attendance_escalations);") as cursor:
            esc_columns = {row[1] for row in await cursor.fetchall()}
        if "lesson_end" not in esc_columns:
            await db.execute("ALTER TABLE attendance_escalations ADD COLUMN lesson_end TEXT;")
        # Group freeze state (❄️ Muzlatilgan / ✅ Faol). Mirrors Guruhlar.Holat
        # so a restart never loses it and the scheduler checks it without Sheets.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS group_status (
                group_key TEXT PRIMARY KEY,
                group_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Faol',
                frozen_at TEXT,
                changed_by INTEGER,
                updated_at TEXT NOT NULL
            );
            """
        )
        # Legacy admin-alert table (no longer written; admins get no delay alerts).
        await db.execute("DROP TABLE IF EXISTS attendance_missing_alerts;")
        # Mishkat AI assistant: pending write drafts (✅ Tasdiqlash / ❌ Bekor
        # qilish). Nothing is changed in Sheets/SQLite until the creator confirms.
        # Idempotent notifications + parent invite requests (see their modules).
        from app.notify_dedupe import _CREATE_SQL as _NOTIFY_SQL

        await db.execute(_NOTIFY_SQL)
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS parent_join_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                parent_telegram_id INTEGER NOT NULL,
                parent_username TEXT,
                parent_name TEXT NOT NULL,
                parent_type TEXT NOT NULL DEFAULT 'father',
                phone TEXT NOT NULL,
                group_name TEXT NOT NULL,
                children_json TEXT NOT NULL,
                lang TEXT NOT NULL DEFAULT 'latn',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                student_ids TEXT NOT NULL DEFAULT ''
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_drafts (
                draft_id TEXT PRIMARY KEY,
                chat_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );
            """
        )
        # Batch confirm ("✅ Hammasini tasdiqlash") + voice "Tasdiq" bookkeeping.
        for ai_alter_sql in (
            "ALTER TABLE ai_drafts ADD COLUMN batch_id TEXT NOT NULL DEFAULT '';",
            "ALTER TABLE ai_drafts ADD COLUMN card_message_id INTEGER;",
        ):
            try:
                await db.execute(ai_alter_sql)
            except Exception:
                pass
        # 📚 Uyga vazifa (homework) log — sent separately from the lesson topic.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS homework (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_name TEXT NOT NULL,
                lesson_date TEXT NOT NULL DEFAULT '',
                text TEXT NOT NULL,
                created_by INTEGER,
                created_at TEXT NOT NULL
            );
            """
        )
        # One-time teacher reminder for "Kelishilgan vaqtda" groups (day before).
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS agreed_time_reminders (
                group_name TEXT NOT NULL,
                lesson_date TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (group_name, lesson_date)
            );
            """
        )
        # Inline-button payloads longer than Telegram's 64-byte callback_data
        # limit (e.g. long / multi-byte group names) are stored here and the
        # button carries only a short deterministic token ("~<hash>").
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS callback_tokens (
                token TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS teachers (
                invite_code TEXT PRIMARY KEY,
                full_name TEXT NOT NULL,
                telegram_id INTEGER,
                status TEXT NOT NULL DEFAULT 'pending'
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS join_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_telegram_id INTEGER NOT NULL,
                student_username TEXT,
                full_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                group_name TEXT NOT NULL,
                student_lang TEXT NOT NULL DEFAULT 'latn',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            );
            """
        )
        # Delivered copies of a join approval card, and who decided it.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS join_request_messages (
                kind TEXT NOT NULL,
                request_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (kind, chat_id, message_id)
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS join_request_decisions (
                kind TEXT NOT NULL,
                request_id INTEGER NOT NULL,
                actor_id INTEGER NOT NULL,
                actor_name TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                decision TEXT NOT NULL,
                decided_at TEXT NOT NULL,
                PRIMARY KEY (kind, request_id)
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS attendance_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_name TEXT NOT NULL,
                lesson_date TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS lesson_topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_name TEXT NOT NULL,
                lesson_date TEXT NOT NULL,
                topic_title TEXT NOT NULL DEFAULT '',
                lesson_details TEXT NOT NULL DEFAULT '',
                created_by INTEGER,
                updated_at TEXT NOT NULL DEFAULT '',
                topic TEXT NOT NULL DEFAULT '',
                plan TEXT NOT NULL DEFAULT '',
                teacher_id INTEGER,
                created_at TEXT NOT NULL DEFAULT '',
                is_published INTEGER NOT NULL DEFAULT 0,
                published_at TEXT NOT NULL DEFAULT '',
                edit_mode TEXT NOT NULL DEFAULT 'new',
                teacher_name TEXT NOT NULL DEFAULT '',
                UNIQUE(group_name, lesson_date)
            );
            """
        )
        for alter_sql in (
            "ALTER TABLE lesson_topics ADD COLUMN topic TEXT NOT NULL DEFAULT '';",
            "ALTER TABLE lesson_topics ADD COLUMN plan TEXT NOT NULL DEFAULT '';",
            "ALTER TABLE lesson_topics ADD COLUMN teacher_id INTEGER;",
            "ALTER TABLE lesson_topics ADD COLUMN created_at TEXT NOT NULL DEFAULT '';",
            "ALTER TABLE lesson_topics ADD COLUMN updated_at TEXT NOT NULL DEFAULT '';",
            "ALTER TABLE lesson_topics ADD COLUMN is_published INTEGER NOT NULL DEFAULT 0;",
            "ALTER TABLE lesson_topics ADD COLUMN published_at TEXT NOT NULL DEFAULT '';",
            "ALTER TABLE lesson_topics ADD COLUMN edit_mode TEXT NOT NULL DEFAULT 'new';",
            "ALTER TABLE lesson_topics ADD COLUMN teacher_name TEXT NOT NULL DEFAULT '';",
        ):
            try:
                await db.execute(alter_sql)
            except Exception:
                pass
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS role_change_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                chat_id INTEGER,
                full_name TEXT NOT NULL,
                current_role TEXT,
                existing_role TEXT,
                requested_role TEXT NOT NULL,
                invite_code TEXT NOT NULL DEFAULT '',
                invite_payload TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            );
            """
        )
        for alter_rc_sql in (
            "ALTER TABLE role_change_requests ADD COLUMN chat_id INTEGER;",
            "ALTER TABLE role_change_requests ADD COLUMN existing_role TEXT;",
            "ALTER TABLE role_change_requests ADD COLUMN invite_payload TEXT NOT NULL DEFAULT '{}';",
        ):
            try:
                await db.execute(alter_rc_sql)
            except Exception:
                pass
        await db.execute(
            """
            UPDATE role_change_requests
            SET chat_id = user_id
            WHERE chat_id IS NULL;
            """
        )
        await db.execute(
            """
            UPDATE role_change_requests
            SET existing_role = current_role
            WHERE existing_role IS NULL AND current_role IS NOT NULL;
            """
        )

        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_invites (
                code TEXT PRIMARY KEY,
                created_by INTEGER NOT NULL,
                is_used INTEGER NOT NULL DEFAULT 0,
                used_by INTEGER,
                created_at TEXT NOT NULL
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS dynamic_admins (
                telegram_id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                added_by INTEGER
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS notification_details (
                notif_id TEXT PRIMARY KEY,
                short_text TEXT NOT NULL,
                detailed_text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS debt_reminders (
                reminder_id TEXT PRIMARY KEY,
                recipient_chat_id INTEGER NOT NULL,
                lang TEXT NOT NULL DEFAULT 'latn',
                short_text TEXT NOT NULL,
                detailed_text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS parent_batch_invites (
                invite_code TEXT PRIMARY KEY,
                parent_name TEXT NOT NULL DEFAULT '',
                parent_phone TEXT NOT NULL DEFAULT '',
                student_ids_json TEXT NOT NULL DEFAULT '[]',
                is_used INTEGER NOT NULL DEFAULT 0,
                used_by INTEGER,
                created_at TEXT NOT NULL,
                parent_type TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # Migrate older databases: which parent (father/mother) the admin chose.
        async with db.execute("PRAGMA table_info(parent_batch_invites);") as cur:
            pbi_cols = {str(r[1]) for r in await cur.fetchall()}
        if "parent_type" not in pbi_cols:
            await db.execute(
                "ALTER TABLE parent_batch_invites "
                "ADD COLUMN parent_type TEXT NOT NULL DEFAULT '';"
            )
        # Pre-system (legacy) unpaid cycles recorded manually by Admin
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS legacy_debts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id TEXT NOT NULL,
                student_name TEXT NOT NULL DEFAULT '',
                group_name TEXT NOT NULL DEFAULT '',
                cycle_label TEXT NOT NULL DEFAULT '',
                lesson_dates TEXT NOT NULL DEFAULT '',
                months INTEGER NOT NULL DEFAULT 1,
                amount INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT '',
                is_paid INTEGER NOT NULL DEFAULT 0,
                paid_at TEXT NOT NULL DEFAULT '',
                created_by INTEGER,
                created_at TEXT NOT NULL
            );
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_legacy_debts_student ON legacy_debts(student_id);"
        )
        # Public course catalog for guests (managed by Admin)
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS courses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                price INTEGER NOT NULL DEFAULT 0,
                duration TEXT NOT NULL DEFAULT '',
                schedule TEXT NOT NULL DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        async with db.execute("SELECT COUNT(*) FROM courses;") as cursor:
            course_count_row = await cursor.fetchone()
        if not course_count_row or int(course_count_row[0] or 0) == 0:
            seeded_at = now_tashkent().isoformat()
            for order_idx, (c_name, c_desc, c_dur, c_sched) in enumerate(
                DEFAULT_COURSES, start=1
            ):
                await db.execute(
                    """
                    INSERT INTO courses (
                        name, description, price, duration, schedule,
                        is_active, sort_order, created_at
                    )
                    VALUES (?, ?, 0, ?, ?, 1, ?, ?);
                    """,
                    (c_name, c_desc, c_dur, c_sched, order_idx, seeded_at),
                )
        # Guest course enrollment requests (leads)
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS leads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                full_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                course_id INTEGER,
                course_name TEXT NOT NULL DEFAULT '',
                lang TEXT NOT NULL DEFAULT 'latn',
                status TEXT NOT NULL DEFAULT 'new',
                created_at TEXT NOT NULL,
                contacted_at TEXT,
                contacted_by INTEGER
            );
            """
        )
        # Migrate older databases: contacted_at / contacted_by columns.
        async with db.execute("PRAGMA table_info(leads);") as cur:
            lead_cols = {str(r[1]) for r in await cur.fetchall()}
        if "contacted_at" not in lead_cols:
            await db.execute("ALTER TABLE leads ADD COLUMN contacted_at TEXT;")
        if "contacted_by" not in lead_cols:
            await db.execute("ALTER TABLE leads ADD COLUMN contacted_by INTEGER;")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_leads_telegram_id ON leads(telegram_id);"
        )
        # Admin notification messages per lead (so every admin's copy can be edited).
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS lead_admin_messages (
                lead_id INTEGER NOT NULL,
                admin_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                PRIMARY KEY (lead_id, admin_id)
            );
            """
        )
        # Self-service profile store (used for Admin profiles, mirrors others)
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_profiles (
                telegram_id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            );
            """
        )
        # Immutable (append-only) financial / administrative audit trail.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                actor_id INTEGER,
                actor_name TEXT NOT NULL DEFAULT '',
                actor_role TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                amount INTEGER,
                details TEXT NOT NULL DEFAULT ''
            );
            """
        )
        await db.execute(
            """
            CREATE TRIGGER IF NOT EXISTS audit_logs_no_update
            BEFORE UPDATE ON audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'audit_logs is append-only');
            END;
            """
        )
        # Legacy per-group weekly reminder table (kept only to migrate its rows).
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS group_weekly_reminders (
                group_name TEXT PRIMARY KEY,
                iso_week TEXT NOT NULL
            );
            """
        )
        # Persistent two-stage group-chat payment reminder state (survives restarts):
        #   stage 1 = initial notice 1 hour after the first student joined,
        #   stage 2 = count-only weekly reminder every Monday 10:00.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS group_reminder_state (
                group_name TEXT PRIMARY KEY,
                initial_due_at TEXT,
                initial_sent INTEGER DEFAULT 0,
                last_weekly_iso_week TEXT
            );
            """
        )
        # Groups already reminded under the old single-stage logic have had their
        # initial notice: carry them over so nothing is re-sent.
        await db.execute(
            """
            INSERT OR IGNORE INTO group_reminder_state
                (group_name, initial_due_at, initial_sent, last_weekly_iso_week)
            SELECT group_name, '', 1, iso_week FROM group_weekly_reminders;
            """
        )
        # Prorated billing for students who joined in the middle of a cycle
        # ("🆕 Bugundan qo‘shildi"): one row per (student, group, cycle). The
        # override only ever applies to that exact cycle; the next cycle is billed
        # at 100% of Oylik_Tolov again.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS student_cycle_overrides (
                student_id TEXT NOT NULL,
                group_name TEXT NOT NULL,
                cycle_title TEXT NOT NULL,
                remaining_lessons INTEGER NOT NULL,
                custom_amount INTEGER NOT NULL,
                PRIMARY KEY (student_id, group_name, cycle_title)
            );
            """
        )
        # Partial payments ("🟡 Qisman to‘lov"): cumulative paid amount of one
        # student's unpaid cycle. remaining = due - paid; the row is removed once
        # the cycle is fully paid (the normal "To'langan" flow takes over).
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS partial_payments (
                student_id TEXT NOT NULL,
                group_name TEXT NOT NULL,
                cycle_title TEXT NOT NULL,
                paid_amount INTEGER NOT NULL DEFAULT 0,
                due_amount INTEGER NOT NULL DEFAULT 0,
                remaining_debt INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT,
                PRIMARY KEY (student_id, cycle_title)
            );
            """
        )
        # 👁 Kuzatuvchi (observer): read-only accounts that receive one mirrored
        # copy of every private message sent to Ustoz / Talaba / Ota-ona.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS observers (
                telegram_id INTEGER PRIMARY KEY,
                full_name TEXT NOT NULL DEFAULT '',
                username TEXT NOT NULL DEFAULT '',
                added_by INTEGER,
                created_at TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS observer_invites (
                code TEXT PRIMARY KEY,
                created_by INTEGER NOT NULL,
                used_by INTEGER,
                created_at TEXT NOT NULL
            );
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS observer_stats (
                day TEXT NOT NULL,
                observer_id INTEGER NOT NULL,
                copies INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, observer_id)
            );
            """
        )
        # FIFO legacy settlement: original_amount keeps the debt as created,
        # paid_amount accumulates partial FIFO payments (amount = remaining).
        async with db.execute("PRAGMA table_info(legacy_debts);") as cur:
            legacy_cols = {r[1] for r in await cur.fetchall()}
        if "original_amount" not in legacy_cols:
            await db.execute(
                "ALTER TABLE legacy_debts ADD COLUMN original_amount INTEGER NOT NULL DEFAULT 0;"
            )
            await db.execute(
                "UPDATE legacy_debts SET original_amount = amount WHERE original_amount = 0;"
            )
        if "paid_amount" not in legacy_cols:
            await db.execute(
                "ALTER TABLE legacy_debts ADD COLUMN paid_amount INTEGER NOT NULL DEFAULT 0;"
            )
        # Qarzdor_Oylar month released when this legacy month was paid
        # ('' none, '#' numeric -1, else the removed title) -> exact undo.
        if "sheet_released" not in legacy_cols:
            await db.execute(
                "ALTER TABLE legacy_debts ADD COLUMN sheet_released TEXT NOT NULL DEFAULT '';"
            )
        # Students whose Qarzdor_Oylar got the one-time old-debt token conversion.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS debt_raw_conversion (
                student_id TEXT PRIMARY KEY,
                converted_at TEXT NOT NULL
            );
            """
        )
        # 📜 To'lov tarixi: append-only ledger of every confirmed payment.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS payment_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id TEXT NOT NULL,
                student_name TEXT NOT NULL DEFAULT '',
                group_name TEXT NOT NULL DEFAULT '',
                amount INTEGER NOT NULL DEFAULT 0,
                target_period_label TEXT NOT NULL DEFAULT '',
                confirmed_at TEXT NOT NULL,
                confirmed_by_name TEXT NOT NULL DEFAULT '',
                confirmed_by_role TEXT NOT NULL DEFAULT '',
                created_ts TEXT NOT NULL DEFAULT ''
            );
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_payment_history_student "
            "ON payment_history(student_id);"
        )
        # 🔗 Ota–Bola: a student record (often without a bot account) linked
        # to an active bot user who sees / is notified about its debts.
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS student_family_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id TEXT NOT NULL,
                student_name TEXT NOT NULL DEFAULT '',
                group_name TEXT NOT NULL DEFAULT '',
                target_telegram_id INTEGER NOT NULL,
                relation_key TEXT NOT NULL DEFAULT 'other',
                relation_label TEXT NOT NULL DEFAULT '',
                created_by INTEGER,
                created_at TEXT NOT NULL,
                UNIQUE (student_id, target_telegram_id)
            );
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_family_links_target "
            "ON student_family_links(target_telegram_id);"
        )
        await _migrate_period_span_schema(db)
        await db.execute(
            """
            CREATE TRIGGER IF NOT EXISTS audit_logs_no_delete
            BEFORE DELETE ON audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'audit_logs is append-only');
            END;
            """
        )
        await db.commit()
    await _migrate_prorated_overrides_to_100()


async def _migrate_prorated_overrides_to_100() -> None:
    """
    One-time (idempotent) migration: active-cycle prorated overrides that were
    stored with the old nearest-1 000 rounding (-3) are recalculated with the
    nearest-100 rounding (-2). A row is touched only when its amount still equals
    the old -3 result for the group's current fee / lesson count; rows whose fee
    or lesson count cannot be determined (or that were set by hand) stay intact.
    Never raises, so a Sheets outage can never block the bot's startup.
    """
    import logging

    log = logging.getLogger(__name__)
    try:
        async with db_connect(DB_PATH) as db:
            async with db.execute(
                "SELECT student_id, group_name, cycle_title, remaining_lessons, "
                "custom_amount FROM student_cycle_overrides;"
            ) as cursor:
                rows = await cursor.fetchall()
        if not rows:
            return

        from app.debt_view import _group_fee_from_row, default_monthly_fee
        from app.sheets import get_sheets_manager

        sheets = get_sheets_manager()
        default_fee = default_monthly_fee()
        all_groups = await asyncio.to_thread(sheets.get_all_groups)
        fees = {
            str(g.get("Guruh_Nomi", "")).strip().lower(): _group_fee_from_row(
                g, default_fee
            )
            for g in all_groups
        }
        active_info: dict[str, dict[str, Any]] = {}
        updates: list[tuple[int, str, str, str]] = []
        for sid, grp, title, remaining, amount in rows:
            grp_key = str(grp or "").strip().lower()
            fee = fees.get(grp_key)
            if not fee:
                continue
            if grp_key not in active_info:
                try:
                    active_info[grp_key] = (
                        await asyncio.to_thread(
                            sheets.get_active_cycle_elapsed_info, grp_key
                        )
                        or {}
                    )
                except Exception:
                    active_info[grp_key] = {}
            info = active_info[grp_key]
            if str(info.get("cycle_title") or "") != str(title):
                continue
            total = int(info.get("total_lessons") or 0)
            if total <= 0:
                continue
            rem = max(0, min(int(remaining or 0), total))
            raw = (int(fee) / total) * rem
            old_amount = max(0, int(round(raw, -3)))
            new_amount = max(0, int(round(raw, -2)))
            if int(amount or 0) == old_amount and new_amount != old_amount:
                updates.append((new_amount, str(sid), str(grp), str(title)))
        if not updates:
            return
        async with db_connect(DB_PATH) as db:
            await db.executemany(
                "UPDATE student_cycle_overrides SET custom_amount = ? "
                "WHERE student_id = ? AND group_name = ? AND cycle_title = ?;",
                updates,
            )
            await db.commit()
        log.info("Prorated overrides migrated to 100-UZS rounding: %d", len(updates))
    except Exception:
        log.exception("Prorated override rounding migration skipped")


# ----------------------------------------------------------------------
# Immutable audit log (SQLite `audit_logs` + Google Sheets `Audit_Log`)
# ----------------------------------------------------------------------

AUDIT_PAYMENT_CONFIRMED = "✅ To'lov tasdiqlandi"
AUDIT_PAYMENT_REVERTED = "↩️ To'lov qaytarildi"
AUDIT_PAYMENT_PARTIAL = "🟡 Qisman to'lov"
AUDIT_STUDENT_DELETED = "🗑 Talaba o'chirildi"
AUDIT_STUDENT_TO_RESERVE = "⏸ Zaxiraga o'tkazildi"
AUDIT_STUDENT_RESTORED = "▶️ Darsga tiklandi"
AUDIT_STUDENT_START = "📅 Boshlanish sanasi o'zgartirildi"
AUDIT_GROUP_DELETED = "🗑 Guruh o'chirildi"
AUDIT_GROUP_EDITED = "✏️ Guruh tahrirlandi"
AUDIT_GROUP_FROZEN = "❄️ Guruh muzlatildi"
AUDIT_GROUP_UNFROZEN = "✅ Guruh muzlatishdan chiqarildi"
AUDIT_TEACHER_DELETED = "🗑 Ustoz o'chirildi"
AUDIT_LEGACY_DEBT = "📜 Avvalgi qarz"
AUDIT_ATTENDANCE_CLEARED = "🧹 Yo'qlama tozalandi"
AUDIT_LEAD_DELETED = "🗑 Lid o'chirildi"
AUDIT_TOPIC_DELETED = "🗑 Dars mavzusi o'chirildi"
AUDIT_HOLIDAY = "🎉 Bayram / dars qoldirildi"
AUDIT_ANNOUNCEMENT = "📢 E'lon yuborildi"
AUDIT_DEBT_NOTICE = "🔔 Qarz eslatmasi yuborildi"
# Not money: an Admin closed a debt (or took that closing back).
AUDIT_DEBT_CLOSED = "✅ Qarz yopildi (to'lovsiz)"
AUDIT_DEBT_CLOSE_REVERTED = "↩️ Qarz yopish bekor qilindi"


async def resolve_audit_actor(
    telegram_id: Optional[int], fallback_name: str = ""
) -> tuple[str, str]:
    """Returns (actor_name, actor_role) for the audit trail; never raises."""
    name = str(fallback_name or "").strip()
    role = ""
    try:
        if telegram_id is not None:
            if telegram_id in ADMIN_IDS or await is_dynamic_admin(telegram_id):
                role = "Admin"
            elif await get_teacher_by_telegram_id(telegram_id):
                role = "Ustoz"
            db_user = await get_user(telegram_id)
            if db_user:
                if not role:
                    role = str(db_user.get("role") or "").strip().capitalize()
                if not name:
                    name = str(db_user.get("full_name") or "").strip()
            if not name:
                async with db_connect(DB_PATH) as db:
                    async with db.execute(
                        "SELECT full_name FROM user_profiles WHERE telegram_id = ?;",
                        (telegram_id,),
                    ) as cursor:
                        row = await cursor.fetchone()
                        if row and str(row[0] or "").strip():
                            name = str(row[0]).strip()
    except Exception:
        pass
    return (name or str(telegram_id or "—")), (role or "—")


async def log_audit_event(
    actor_id: Optional[int],
    action: str,
    target: str = "",
    amount: Optional[int] = None,
    details: str = "",
    actor_name: str = "",
    actor_role: str = "",
) -> None:
    """
    Appends one row to SQLite `audit_logs` and to the `Audit_Log` worksheet.
    Append-only: there is no update / delete API. Never raises, so an audit
    failure can never break the business action that triggered it.
    """
    stamp = now_tashkent().strftime("%d.%m.%Y %H:%M:%S")
    amount_val = int(amount) if amount is not None else None
    try:
        if not actor_name or not actor_role:
            r_name, r_role = await resolve_audit_actor(actor_id, actor_name)
            actor_name = actor_name or r_name
            actor_role = actor_role or r_role
        async with db_connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO audit_logs
                    (created_at, actor_id, actor_name, actor_role, action,
                     target, amount, details)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    stamp,
                    actor_id,
                    actor_name,
                    actor_role,
                    action,
                    target,
                    amount_val,
                    details,
                ),
            )
            await db.commit()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Failed writing audit_logs row")
    try:
        import asyncio

        from app.sheets import get_sheets_manager

        await asyncio.to_thread(
            get_sheets_manager().append_audit_log,
            stamp,
            actor_name,
            actor_id,
            actor_role,
            action,
            target,
            amount_val,
            details,
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Failed writing Audit_Log worksheet row")


# ----------------------------------------------------------------------
# Group payment reminder state (Asia/Tashkent): initial notice + weekly count
# ----------------------------------------------------------------------

GROUP_INITIAL_NOTICE_DELAY = timedelta(hours=1)


def current_iso_week() -> str:
    """Current Asia/Tashkent ISO week as 'YYYY-Www' (e.g. '2026-W48')."""
    iso = now_tashkent().isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _group_reminder_key(group_name: str) -> str:
    return str(group_name or "").strip().lower()


def _parse_due_at(raw: Any) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=now_tashkent().tzinfo)
    return parsed


async def get_group_reminder_state(group_name: str) -> Optional[dict[str, Any]]:
    """{'initial_due_at', 'initial_sent', 'last_weekly_iso_week'} or None."""
    key = _group_reminder_key(group_name)
    if not key:
        return None
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT initial_due_at, initial_sent, last_weekly_iso_week "
            "FROM group_reminder_state WHERE group_name = ?;",
            (key,),
        ) as cursor:
            row = await cursor.fetchone()
    if not row:
        return None
    return {
        "initial_due_at": str(row[0] or ""),
        "initial_sent": int(row[1] or 0),
        "last_weekly_iso_week": str(row[2] or "") or None,
    }


async def ensure_group_initial_due(group_name: str) -> bool:
    """
    Starts the 1-hour countdown of the initial group notice (now_tashkent + 1h)
    unless it is already running or the notice was already sent.
    Returns True only when a new timer was set.
    """
    key = _group_reminder_key(group_name)
    if not key:
        return False
    due_iso = (now_tashkent() + GROUP_INITIAL_NOTICE_DELAY).isoformat()
    async with db_connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE;")
        try:
            async with db.execute(
                "SELECT initial_due_at, initial_sent FROM group_reminder_state "
                "WHERE group_name = ?;",
                (key,),
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                await db.execute(
                    "INSERT INTO group_reminder_state "
                    "(group_name, initial_due_at, initial_sent, last_weekly_iso_week) "
                    "VALUES (?, ?, 0, NULL);",
                    (key, due_iso),
                )
                changed = True
            elif int(row[1] or 0) == 0 and not str(row[0] or "").strip():
                await db.execute(
                    "UPDATE group_reminder_state SET initial_due_at = ? "
                    "WHERE group_name = ?;",
                    (due_iso, key),
                )
                changed = True
            else:
                changed = False
            await db.commit()
            return changed
        except Exception:
            await db.execute("ROLLBACK;")
            raise


async def list_due_initial_group_notices() -> list[str]:
    """Lower-cased group keys whose 1-hour timer elapsed and notice is unsent."""
    now = now_tashkent()
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT group_name, initial_due_at FROM group_reminder_state "
            "WHERE COALESCE(initial_sent, 0) = 0 AND COALESCE(initial_due_at, '') != '';"
        ) as cursor:
            rows = await cursor.fetchall()
    due: list[str] = []
    for name, due_raw in rows:
        due_at = _parse_due_at(due_raw)
        if due_at is not None and now >= due_at:
            due.append(str(name))
    return due


async def claim_group_initial_notice(group_name: str) -> bool:
    """
    Atomically flips initial_sent 0 -> 1 and records the current ISO week as the
    last weekly week (so the same Monday never sends a second message).
    False when it was already sent / has no running timer.
    """
    key = _group_reminder_key(group_name)
    if not key:
        return False
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE group_reminder_state SET initial_sent = 1, "
            "last_weekly_iso_week = ? "
            "WHERE group_name = ? AND COALESCE(initial_sent, 0) = 0;",
            (current_iso_week(), key),
        )
        await db.commit()
        return (cursor.rowcount or 0) > 0


async def release_group_initial_notice(group_name: str) -> None:
    """Rolls the initial-notice claim back after a failed Telegram delivery."""
    key = _group_reminder_key(group_name)
    if not key:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "UPDATE group_reminder_state SET initial_sent = 0, "
            "last_weekly_iso_week = NULL WHERE group_name = ?;",
            (key,),
        )
        await db.commit()


async def claim_group_weekly_reminder(
    group_name: str, iso_week: str
) -> tuple[bool, Optional[str]]:
    """
    Atomically records `iso_week` as the last weekly reminder week of a group
    whose initial notice was already sent. Returns (claimed, previous_week);
    claimed is False when the week was already recorded or stage 1 is pending.
    """
    key = _group_reminder_key(group_name)
    if not key:
        return False, None
    async with db_connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE;")
        try:
            async with db.execute(
                "SELECT initial_sent, last_weekly_iso_week FROM group_reminder_state "
                "WHERE group_name = ?;",
                (key,),
            ) as cursor:
                row = await cursor.fetchone()
            previous = str(row[1]) if row and row[1] else None
            if row is None or int(row[0] or 0) != 1 or previous == iso_week:
                await db.execute("ROLLBACK;")
                return False, previous
            await db.execute(
                "UPDATE group_reminder_state SET last_weekly_iso_week = ? "
                "WHERE group_name = ?;",
                (iso_week, key),
            )
            await db.commit()
            return True, previous
        except Exception:
            await db.execute("ROLLBACK;")
            raise


async def release_group_weekly_reminder(
    group_name: str, previous_week: Optional[str]
) -> None:
    """Rolls a weekly claim back when the Telegram delivery failed (retry later)."""
    key = _group_reminder_key(group_name)
    if not key:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "UPDATE group_reminder_state SET last_weekly_iso_week = ? "
            "WHERE group_name = ?;",
            (previous_week, key),
        )
        await db.commit()


async def rename_group_weekly_reminder(old_name: str, new_name: str) -> None:
    """Keeps the group reminder state when a group is renamed."""
    old_key, new_key = _group_reminder_key(old_name), _group_reminder_key(new_name)
    if not old_key or not new_key or old_key == new_key:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "UPDATE OR IGNORE group_reminder_state SET group_name = ? WHERE group_name = ?;",
            (new_key, old_key),
        )
        await db.commit()


async def delete_group_reminder_state(group_name: str) -> None:
    """Forgets the reminder state of a deleted group (a re-created group restarts)."""
    key = _group_reminder_key(group_name)
    if not key:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute("DELETE FROM group_reminder_state WHERE group_name = ?;", (key,))
        await db.execute("DELETE FROM group_weekly_reminders WHERE group_name = ?;", (key,))
        await db.commit()


# ----------------------------------------------------------------------
# Prorated cycle billing overrides (student_cycle_overrides)
# ----------------------------------------------------------------------


def compute_prorated_amount(
    monthly_fee: int, total_lessons: int, remaining_lessons: int
) -> int:
    """
    prorated = round((monthly_fee / total_lessons) * remaining_lessons, -2):
    the share of the monthly fee for the remaining lessons, rounded to the
    nearest 100 UZS (never negative), so e.g. 212 500 stays 212 500.
    """
    total = max(1, int(total_lessons or 0))
    remaining = max(0, min(int(remaining_lessons or 0), total))
    raw = (int(monthly_fee or 0) / total) * remaining
    return max(0, int(round(raw, -2)))


def _override_group_key(group_name: str) -> str:
    return str(group_name or "").strip().lower()


async def set_cycle_override(
    student_id: str,
    group_name: str,
    cycle_title: str,
    remaining_lessons: int,
    custom_amount: int,
) -> None:
    """Stores / replaces the prorated amount of ONE student for ONE cycle."""
    sid = str(student_id or "").strip()
    grp = _override_group_key(group_name)
    title = str(cycle_title or "").strip()
    if not sid or not grp or not title:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO student_cycle_overrides
                (student_id, group_name, cycle_title, remaining_lessons, custom_amount)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(student_id, group_name, cycle_title) DO UPDATE SET
                remaining_lessons = excluded.remaining_lessons,
                custom_amount = excluded.custom_amount;
            """,
            (sid, grp, title, int(remaining_lessons), int(custom_amount)),
        )
        await db.commit()


async def get_cycle_overrides_for_students(
    student_ids: Optional[list[str]] = None,
) -> dict[str, list[dict[str, Any]]]:
    """
    {student_id: [{'group_name', 'cycle_title', 'remaining_lessons',
    'custom_amount'}, ...]}; every student when `student_ids` is None.
    Never raises (an unreadable table simply means 'no overrides').
    """
    try:
        query = (
            "SELECT student_id, group_name, cycle_title, remaining_lessons, "
            "custom_amount FROM student_cycle_overrides"
        )
        params: list[Any] = []
        if student_ids is not None:
            ids = [str(x or "").strip() for x in student_ids if str(x or "").strip()]
            if not ids:
                return {}
            query += " WHERE student_id IN (%s)" % ",".join("?" for _ in ids)
            params = ids
        async with db_connect(DB_PATH) as db:
            async with db.execute(query + ";", params) as cursor:
                rows = await cursor.fetchall()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Failed loading student_cycle_overrides")
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for sid, grp, title, remaining, amount in rows:
        result.setdefault(str(sid), []).append(
            {
                "group_name": str(grp),
                "cycle_title": str(title),
                "remaining_lessons": int(remaining or 0),
                "custom_amount": int(amount or 0),
            }
        )
    return result


def get_cycle_overrides_sync(student_id: str) -> list[dict[str, Any]]:
    """Blocking variant (for worker threads) of one student's prorated overrides."""
    import sqlite3

    sid = str(student_id or "").strip()
    if not sid:
        return []
    try:
        conn = connect_sync(str(DB_PATH), timeout=15)
        try:
            rows = conn.execute(
                "SELECT group_name, cycle_title, remaining_lessons, custom_amount "
                "FROM student_cycle_overrides WHERE student_id = ?;",
                (sid,),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    return [
        {
            "group_name": str(g),
            "cycle_title": str(c),
            "remaining_lessons": int(r or 0),
            "custom_amount": int(a or 0),
        }
        for g, c, r, a in rows
    ]


async def get_cycle_override(
    student_id: str, group_name: str, cycle_title: str
) -> Optional[dict[str, Any]]:
    sid = str(student_id or "").strip()
    if not sid:
        return None
    for item in (await get_cycle_overrides_for_students([sid])).get(sid, []):
        if item["group_name"] == _override_group_key(group_name) and (
            item["cycle_title"] == str(cycle_title or "").strip()
        ):
            return item
    return None


async def delete_cycle_overrides(
    student_id: Optional[str] = None, group_name: Optional[str] = None
) -> None:
    """Drops overrides of a deleted student (and/or of a deleted group)."""
    clauses: list[str] = []
    params: list[Any] = []
    if student_id:
        clauses.append("student_id = ?")
        params.append(str(student_id).strip())
    if group_name:
        clauses.append("group_name = ?")
        params.append(_override_group_key(group_name))
    if not clauses:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM student_cycle_overrides WHERE " + " AND ".join(clauses) + ";",
            params,
        )
        await db.commit()


async def delete_cycle_override(student_id: str, group_name: str, cycle_title: str) -> None:
    """This cycle is billed at the full monthly fee again."""
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM student_cycle_overrides "
            "WHERE student_id = ? AND group_name = ? AND cycle_title = ?;",
            (str(student_id).strip(), _override_group_key(group_name), str(cycle_title or "").strip()),
        )
        await db.commit()


async def rename_cycle_overrides_group(old_name: str, new_name: str) -> None:
    old_key, new_key = _override_group_key(old_name), _override_group_key(new_name)
    if not old_key or not new_key or old_key == new_key:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "UPDATE OR IGNORE student_cycle_overrides SET group_name = ? "
            "WHERE group_name = ?;",
            (new_key, old_key),
        )
        await db.commit()


# ----------------------------------------------------------------------
# Partial payments (paid_amount / remaining_debt per student cycle)
# ----------------------------------------------------------------------


def _partial_row(row: Any) -> dict[str, Any]:
    sid, grp, title, paid, due, remaining, updated = row
    return {
        "student_id": str(sid),
        "group_name": str(grp),
        "cycle_title": str(title),
        "paid_amount": int(paid or 0),
        "due_amount": int(due or 0),
        "remaining_debt": int(remaining or 0),
        "updated_at": str(updated or ""),
    }


_PARTIAL_COLUMNS = (
    "student_id, group_name, cycle_title, paid_amount, due_amount, remaining_debt, updated_at"
)


async def get_partial_payment(student_id: str, cycle_title: str) -> Optional[dict[str, Any]]:
    sid = str(student_id or "").strip()
    title = str(cycle_title or "").strip()
    if not sid or not title:
        return None
    try:
        async with db_connect(DB_PATH) as db:
            async with db.execute(
                f"SELECT {_PARTIAL_COLUMNS} FROM partial_payments "
                "WHERE student_id = ? AND cycle_title = ?;",
                (sid, title),
            ) as cur:
                row = await cur.fetchone()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Failed reading partial_payments")
        return None
    return _partial_row(row) if row else None


async def add_partial_payment(
    student_id: str,
    group_name: str,
    cycle_title: str,
    amount: int,
    due_amount: int,
) -> dict[str, Any]:
    """
    Adds `amount` to the cycle's cumulative paid sum and returns
    {"paid_amount", "due_amount", "remaining_debt"} (remaining never < 0).
    """
    sid = str(student_id or "").strip()
    title = str(cycle_title or "").strip()
    due = max(0, int(due_amount or 0))
    existing = await get_partial_payment(sid, title)
    paid = max(0, int(amount or 0)) + (existing["paid_amount"] if existing else 0)
    if existing and existing["due_amount"] > 0:
        due = existing["due_amount"] if not due else due
    remaining = max(0, due - paid)
    stamp = now_tashkent().strftime("%d.%m.%Y %H:%M:%S")
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO partial_payments "
            f"({_PARTIAL_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(student_id, cycle_title) DO UPDATE SET "
            "group_name = excluded.group_name, paid_amount = excluded.paid_amount, "
            "due_amount = excluded.due_amount, remaining_debt = excluded.remaining_debt, "
            "updated_at = excluded.updated_at;",
            (sid, str(group_name or "").strip(), title, paid, due, remaining, stamp),
        )
        await db.commit()
    return {"paid_amount": paid, "due_amount": due, "remaining_debt": remaining}


async def set_partial_payment(
    student_id: str,
    group_name: str,
    cycle_title: str,
    paid_amount: int,
    due_amount: int,
) -> dict[str, Any]:
    """
    OVERWRITES the cycle's paid sum ("✏️ Qisman to'lovni o'zgartirish"):
    remaining_debt = due_amount - paid_amount (never < 0).
    """
    sid = str(student_id or "").strip()
    title = str(cycle_title or "").strip()
    due = max(0, int(due_amount or 0))
    paid = max(0, int(paid_amount or 0))
    remaining = max(0, due - paid)
    stamp = now_tashkent().strftime("%d.%m.%Y %H:%M:%S")
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO partial_payments "
            f"({_PARTIAL_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(student_id, cycle_title) DO UPDATE SET "
            "group_name = excluded.group_name, paid_amount = excluded.paid_amount, "
            "due_amount = excluded.due_amount, remaining_debt = excluded.remaining_debt, "
            "updated_at = excluded.updated_at;",
            (sid, str(group_name or "").strip(), title, paid, due, remaining, stamp),
        )
        await db.commit()
    return {"paid_amount": paid, "due_amount": due, "remaining_debt": remaining}


async def clear_partial_payment(student_id: str, cycle_title: Optional[str] = None) -> None:
    sid = str(student_id or "").strip()
    if not sid:
        return
    async with db_connect(DB_PATH) as db:
        if cycle_title:
            await db.execute(
                "DELETE FROM partial_payments WHERE student_id = ? AND cycle_title = ?;",
                (sid, str(cycle_title).strip()),
            )
        else:
            await db.execute("DELETE FROM partial_payments WHERE student_id = ?;", (sid,))
        await db.commit()


async def get_partial_payments_for_students(
    student_ids: Optional[list[str]] = None,
) -> dict[str, list[dict[str, Any]]]:
    """{student_id: [partial rows]}; every student when `student_ids` is None. Never raises."""
    query = f"SELECT {_PARTIAL_COLUMNS} FROM partial_payments"
    params: list[Any] = []
    if student_ids is not None:
        ids = [str(x or "").strip() for x in student_ids if str(x or "").strip()]
        if not ids:
            return {}
        query += " WHERE student_id IN (%s)" % ",".join("?" for _ in ids)
        params = ids
    try:
        async with db_connect(DB_PATH) as db:
            async with db.execute(query + ";", params) as cur:
                rows = await cur.fetchall()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Failed loading partial_payments")
        return {}
    result: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        item = _partial_row(row)
        result.setdefault(item["student_id"], []).append(item)
    return result


def get_partial_payments_sync(student_id: str) -> list[dict[str, Any]]:
    """Blocking variant (worker threads) of one student's partial payments."""
    import sqlite3

    sid = str(student_id or "").strip()
    if not sid:
        return []
    try:
        conn = connect_sync(str(DB_PATH), timeout=15)
        try:
            rows = conn.execute(
                f"SELECT {_PARTIAL_COLUMNS} FROM partial_payments WHERE student_id = ?;",
                (sid,),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    return [_partial_row(r) for r in rows]


async def get_user_lang(telegram_id: int) -> str:
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT lang FROM users WHERE telegram_id = ?;", (telegram_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0] in VALID_LANGS:
                return row[0]
            return "latn"


async def set_user_lang(telegram_id: int, lang: str) -> None:
    normalized_lang = lang if lang in VALID_LANGS else "latn"
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (telegram_id, lang, roles, lang_selected)
            VALUES (?, ?, '[]', 1)
            ON CONFLICT(telegram_id) DO UPDATE SET
                lang = excluded.lang,
                lang_selected = 1;
            """,
            (telegram_id, normalized_lang),
        )
        await db.commit()


async def has_saved_language(telegram_id: int) -> bool:
    """True when the user has already explicitly chosen a language once."""
    async with db_connect(DB_PATH) as db:
        try:
            async with db.execute(
                "SELECT lang, COALESCE(lang_selected, 0) FROM users WHERE telegram_id = ?;",
                (telegram_id,),
            ) as cursor:
                row = await cursor.fetchone()
        except Exception:
            return False
        if not row:
            return False
        return bool(row[1]) and row[0] in VALID_LANGS


async def get_user(telegram_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT telegram_id, role, linked_student_id, full_name, lang,
                   roles, active_role
            FROM users
            WHERE telegram_id = ?;
            """,
            (telegram_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return _normalize_user_row(row) if row else None


async def upsert_user(
    telegram_id: int,
    role: Optional[str] = None,
    linked_student_id: Optional[str] = None,
    full_name: Optional[str] = None,
    lang: Optional[str] = None,
    roles: Optional[list[str]] = None,
    active_role: Optional[str] = None,
) -> None:
    existing = await get_user(telegram_id)
    if existing:
        existing_roles = list(existing.get("roles") or [])
        existing_active = existing.get("active_role") or existing.get("role")
        if roles is not None:
            new_roles = _parse_roles_list(roles, role)
        elif role is not None:
            clean_role = role.strip()
            if clean_role and clean_role in existing_roles:
                new_roles = existing_roles
            elif clean_role:
                new_roles = [clean_role]
            else:
                new_roles = []
        else:
            new_roles = existing_roles

        if active_role is not None:
            new_active_role = active_role.strip() or None
        elif role is not None:
            new_active_role = role.strip() or None
        else:
            new_active_role = existing_active

        if new_active_role and new_active_role not in new_roles:
            new_roles.append(new_active_role)

        new_role = (
            new_active_role
            if new_active_role is not None
            else (role if role is not None else existing["role"])
        )
        new_linked = (
            linked_student_id
            if linked_student_id is not None
            else existing["linked_student_id"]
        )
        new_name = full_name if full_name is not None else existing["full_name"]
        new_lang = lang if (lang in VALID_LANGS) else existing["lang"]
    else:
        new_roles = _parse_roles_list(roles, role)
        if active_role is not None:
            new_active_role = active_role.strip() or None
        elif role is not None:
            new_active_role = role.strip() or None
        else:
            new_active_role = new_roles[0] if new_roles else None

        if new_active_role and new_active_role not in new_roles:
            new_roles.append(new_active_role)

        new_role = role if role is not None else new_active_role
        new_linked = linked_student_id
        new_name = full_name
        new_lang = lang if (lang in VALID_LANGS) else "latn"

    roles_json = json.dumps(new_roles, ensure_ascii=False)

    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (
                telegram_id, role, linked_student_id, full_name, lang,
                roles, active_role
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                role = excluded.role,
                linked_student_id = excluded.linked_student_id,
                full_name = excluded.full_name,
                lang = excluded.lang,
                roles = excluded.roles,
                active_role = excluded.active_role;
            """,
            (
                telegram_id,
                new_role,
                new_linked,
                new_name,
                new_lang,
                roles_json,
                new_active_role,
            ),
        )
        await db.commit()


async def reset_user_role(user_id: int) -> None:
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE users
            SET role = NULL, linked_student_id = NULL, roles = '[]', active_role = NULL
            WHERE telegram_id = ?;
            """,
            (user_id,),
        )
        await db.execute(
            "DELETE FROM teachers WHERE telegram_id = ?;",
            (user_id,),
        )
        await db.execute(
            "DELETE FROM dynamic_admins WHERE telegram_id = ?;",
            (user_id,),
        )
        try:
            await db.execute(
                "DELETE FROM teacher_meta WHERE telegram_id = ?;",
                (user_id,),
            )
        except Exception:
            pass
        await db.commit()


async def _table_exists(db: aiosqlite.Connection, table: str) -> bool:
    async with db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?;",
        (table,),
    ) as cur:
        return (await cur.fetchone()) is not None


async def _is_admin_in_db(db: aiosqlite.Connection, chat_id: int) -> bool:
    if int(chat_id) in {int(a) for a in ADMIN_IDS}:
        return True
    if await _table_exists(db, "dynamic_admins"):
        async with db.execute(
            "SELECT 1 FROM dynamic_admins WHERE telegram_id = ?;", (int(chat_id),)
        ) as cur:
            if await cur.fetchone():
                return True
    return False


async def _strip_role_or_delete_user(
    db: aiosqlite.Connection,
    chat_id: int,
    role_to_remove: str,
    student_id: Optional[str] = None,
) -> str:
    """
    Removes `role_to_remove` from the user's roles list inside an open
    connection (no commit). If the user has no other active role left (and is
    not an admin) the whole `users` row is deleted.
    Returns "deleted", "updated" or "missing".
    """
    clean_role = (role_to_remove or "").strip()
    db.row_factory = aiosqlite.Row
    async with db.execute(
        """
        SELECT telegram_id, role, linked_student_id, full_name, lang,
               roles, active_role
        FROM users WHERE telegram_id = ?;
        """,
        (int(chat_id),),
    ) as cur:
        row = await cur.fetchone()
    if not row:
        return "missing"

    user = _normalize_user_row(row)
    roles_list = [r for r in user.get("roles") or [] if r != clean_role]
    is_admin = await _is_admin_in_db(db, int(chat_id))
    if is_admin and "admin" not in roles_list:
        roles_list.append("admin")

    if not roles_list:
        await db.execute("DELETE FROM users WHERE telegram_id = ?;", (int(chat_id),))
        return "deleted"

    active = user.get("active_role")
    if active == clean_role or active not in roles_list:
        active = roles_list[0]

    linked = user.get("linked_student_id")
    if clean_role in {"student", "parent"} and (
        not student_id or str(linked or "").strip() == str(student_id).strip()
    ):
        linked = None
    if active not in {"student", "parent"} and clean_role in {"student", "parent"}:
        linked = None

    await db.execute(
        """
        UPDATE users
        SET role = ?, roles = ?, active_role = ?, linked_student_id = ?
        WHERE telegram_id = ?;
        """,
        (
            active,
            json.dumps(roles_list, ensure_ascii=False),
            active,
            linked,
            int(chat_id),
        ),
    )
    return "updated"


async def _delete_requests_for_person(
    db: aiosqlite.Connection,
    chat_id: Optional[int],
    student_id: Optional[str],
) -> None:
    """Deletes pending role-change requests (and parent_meta) tied to the person."""
    if chat_id is not None and await _table_exists(db, "role_change_requests"):
        await db.execute(
            """
            DELETE FROM role_change_requests
            WHERE status = 'pending' AND (user_id = ? OR chat_id = ?);
            """,
            (int(chat_id), int(chat_id)),
        )
    if student_id and await _table_exists(db, "role_change_requests"):
        await db.execute(
            """
            DELETE FROM role_change_requests
            WHERE status = 'pending' AND invite_payload LIKE ?;
            """,
            (f'%"{str(student_id).strip()}"%',),
        )
    if chat_id is not None and await _table_exists(db, "parent_meta"):
        await db.execute(
            "DELETE FROM parent_meta WHERE telegram_id = ?;", (int(chat_id),)
        )
    if student_id and await _table_exists(db, "parent_meta"):
        await db.execute(
            "DELETE FROM parent_meta WHERE student_id = ?;", (str(student_id).strip(),)
        )


async def purge_deleted_person_from_db(chat_id: int, role_to_remove: str) -> str:
    """
    Removes `role_to_remove` ('student' / 'parent' / 'teacher') from the user's
    roles list. If no other active role remains (not also admin / student /
    parent / teacher) the whole `users` row is deleted so the person re-enters
    the bot as a brand-new guest. Also drops their pending role-change
    requests, teacher invite rows and parent meta.
    Returns "deleted", "updated" or "missing".
    """
    clean_role = (role_to_remove or "").strip()
    if not chat_id or not clean_role:
        return "missing"
    async with db_connect(DB_PATH) as db:
        await _delete_requests_for_person(db, int(chat_id), None)
        if clean_role == "teacher":
            if await _table_exists(db, "teachers"):
                await db.execute(
                    "DELETE FROM teachers WHERE telegram_id = ?;", (int(chat_id),)
                )
            if await _table_exists(db, "teacher_meta"):
                await db.execute(
                    "DELETE FROM teacher_meta WHERE telegram_id = ?;", (int(chat_id),)
                )
        result = await _strip_role_or_delete_user(db, int(chat_id), clean_role)
        await db.commit()
        return result


async def purge_student_and_orphaned_parents(
    student_id: str,
    student_chat_id: Optional[int],
    orphaned_parent_chat_ids: list[int],
) -> dict[str, Any]:
    """
    Full SQLite cleanup after a student was permanently deleted:
    - deletes legacy_debts and pending role-change requests tied to the
      student_id / student chat id,
    - removes the 'student' role from `student_chat_id` (deleting the users row
      when no other active role is left),
    - removes the 'parent' role from every orphaned parent (deleting the users
      row when no other active role is left),
    - clears any remaining users.linked_student_id pointing at this student.
    Returns {"student_user": str, "parents": {chat_id: str}}.
    """
    clean_sid = str(student_id or "").strip()
    result: dict[str, Any] = {"student_user": "missing", "parents": {}}
    async with db_connect(DB_PATH) as db:
        if clean_sid:
            if await _table_exists(db, "legacy_debts"):
                await db.execute(
                    "DELETE FROM legacy_debts WHERE student_id = ?;", (clean_sid,)
                )
            if await _table_exists(db, "student_family_links"):
                await db.execute(
                    "DELETE FROM student_family_links WHERE student_id = ?;", (clean_sid,)
                )
            await _delete_requests_for_person(db, None, clean_sid)

        if student_chat_id:
            await _delete_requests_for_person(db, int(student_chat_id), clean_sid)
            result["student_user"] = await _strip_role_or_delete_user(
                db, int(student_chat_id), "student", clean_sid
            )

        for p_cid in orphaned_parent_chat_ids or []:
            try:
                p_int = int(p_cid)
            except (TypeError, ValueError):
                continue
            await _delete_requests_for_person(db, p_int, clean_sid)
            result["parents"][p_int] = await _strip_role_or_delete_user(
                db, p_int, "parent", clean_sid
            )

        if clean_sid:
            await db.execute(
                "UPDATE users SET linked_student_id = NULL WHERE linked_student_id = ?;",
                (clean_sid,),
            )
        await db.commit()
    return result


async def get_user_roles(chat_id: int) -> list[str]:
    user = await get_user(chat_id)
    if not user:
        return []
    return list(user.get("roles") or [])


async def get_active_role(chat_id: int) -> Optional[str]:
    user = await get_user(chat_id)
    if not user:
        return None
    return user.get("active_role") or user.get("role")


async def add_user_role(chat_id: int, new_role: str) -> list[str]:
    clean_role = (new_role or "").strip()
    existing = await get_user(chat_id)
    if existing:
        roles_list = list(existing.get("roles") or [])
        if clean_role and clean_role not in roles_list:
            roles_list.append(clean_role)
        active_role = (
            clean_role
            or existing.get("active_role")
            or existing.get("role")
            or (roles_list[0] if roles_list else None)
        )
        roles_json = json.dumps(roles_list, ensure_ascii=False)
        async with db_connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE users
                SET role = ?, roles = ?, active_role = ?
                WHERE telegram_id = ?;
                """,
                (active_role, roles_json, active_role, chat_id),
            )
            await db.commit()
        return roles_list

    roles_list = [clean_role] if clean_role else []
    active_role = clean_role or None
    roles_json = json.dumps(roles_list, ensure_ascii=False)
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (
                telegram_id, role, lang, roles, active_role
            )
            VALUES (?, ?, 'latn', ?, ?);
            """,
            (chat_id, active_role, roles_json, active_role),
        )
        await db.commit()
    return roles_list


async def replace_user_role(chat_id: int, new_role: str) -> list[str]:
    clean_role = (new_role or "").strip()
    roles_list = [clean_role] if clean_role else []
    active_role = clean_role or None
    roles_json = json.dumps(roles_list, ensure_ascii=False)
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO users (
                telegram_id, role, lang, roles, active_role
            )
            VALUES (?, ?, 'latn', ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                role = excluded.role,
                roles = excluded.roles,
                active_role = excluded.active_role;
            """,
            (chat_id, active_role, roles_json, active_role),
        )
        await db.commit()
    return roles_list


async def switch_active_role(chat_id: int) -> Optional[str]:
    user = await get_user(chat_id)
    if not user:
        return None
    roles_list = list(user.get("roles") or [])
    current_active = user.get("active_role") or user.get("role")
    if "student" in roles_list and "parent" in roles_list:
        new_active = "parent" if current_active == "student" else "student"
        async with db_connect(DB_PATH) as db:
            await db.execute(
                """
                UPDATE users
                SET active_role = ?, role = ?
                WHERE telegram_id = ?;
                """,
                (new_active, new_active, chat_id),
            )
            await db.commit()
        return new_active
    return current_active


async def has_dual_student_parent_role(chat_id: int) -> bool:
    roles_list = await get_user_roles(chat_id)
    return "student" in roles_list and "parent" in roles_list


# ----------------------------------------------------------------------
# Teachers CRUD (invite codes & active teachers)
# ----------------------------------------------------------------------


async def create_teacher_invite(invite_code: str, full_name: str) -> None:
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO teachers (invite_code, full_name, telegram_id, status)
            VALUES (?, ?, NULL, 'pending');
            """,
            (invite_code.strip(), full_name.strip()),
        )
        await db.commit()


async def get_teacher_by_invite_code(invite_code: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT invite_code, full_name, telegram_id, status
            FROM teachers
            WHERE invite_code = ?;
            """,
            (invite_code.strip(),),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def activate_teacher_invite(
    invite_code: str, telegram_id: int
) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            UPDATE teachers
            SET telegram_id = ?, status = 'active'
            WHERE invite_code = ?
              AND (status = 'pending' OR telegram_id = ?);
            """,
            (telegram_id, invite_code.strip(), telegram_id),
        )
        await db.commit()
        if cursor.rowcount == 0:
            return None
        async with db.execute(
            """
            SELECT invite_code, full_name, telegram_id, status
            FROM teachers
            WHERE invite_code = ?;
            """,
            (invite_code.strip(),),
        ) as sel:
            row = await sel.fetchone()
            return dict(row) if row else None


async def get_teacher_by_telegram_id(
    telegram_id: int,
) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT invite_code, full_name, telegram_id, status
            FROM teachers
            WHERE telegram_id = ? AND status = 'active'
            ORDER BY rowid DESC
            LIMIT 1;
            """,
            (telegram_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def get_active_teachers() -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT invite_code, full_name, telegram_id, status
            FROM teachers
            WHERE status = 'active' AND telegram_id IS NOT NULL
            ORDER BY full_name ASC;
            """
        ) as cursor:
            rows = await cursor.fetchall()
            seen_ids: set[int] = set()
            result: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                tid = int(item["telegram_id"])
                if tid not in seen_ids:
                    seen_ids.add(tid)
                    result.append(item)
            return result


# ----------------------------------------------------------------------
# Role Change & Dual-Role Conflict Requests CRUD
# ----------------------------------------------------------------------


async def create_role_change_request(
    user_id: int,
    full_name: str,
    current_role: Optional[str],
    requested_role: str,
    invite_code: str = "",
    chat_id: Optional[int] = None,
    existing_role: Optional[str] = None,
    invite_payload: Optional[dict[str, Any] | str] = None,
) -> int:
    created_at = now_tashkent().isoformat()
    resolved_chat_id = chat_id if chat_id is not None else user_id
    resolved_existing = (
        existing_role.strip()
        if existing_role
        else (current_role.strip() if current_role else None)
    )
    resolved_current = (
        current_role.strip() if current_role else resolved_existing
    )
    if isinstance(invite_payload, dict):
        payload_json = json.dumps(invite_payload, ensure_ascii=False)
    elif isinstance(invite_payload, str) and invite_payload.strip():
        try:
            loaded = json.loads(invite_payload)
            payload_json = json.dumps(loaded, ensure_ascii=False)
        except Exception:
            payload_json = json.dumps(
                {"raw": invite_payload.strip()}, ensure_ascii=False
            )
    else:
        payload_json = "{}"

    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO role_change_requests (
                user_id, chat_id, full_name, current_role, existing_role,
                requested_role, invite_code, invite_payload, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?);
            """,
            (
                user_id,
                resolved_chat_id,
                full_name.strip(),
                resolved_current,
                resolved_existing,
                requested_role.strip(),
                (invite_code or "").strip(),
                payload_json,
                created_at,
            ),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def create_role_conflict_request(
    chat_id: int,
    full_name: str,
    existing_role: Optional[str],
    requested_role: str,
    invite_payload: Optional[dict[str, Any] | str] = None,
    invite_code: str = "",
) -> int:
    return await create_role_change_request(
        user_id=chat_id,
        full_name=full_name,
        current_role=existing_role,
        requested_role=requested_role,
        invite_code=invite_code,
        chat_id=chat_id,
        existing_role=existing_role,
        invite_payload=invite_payload,
    )


async def get_role_change_request(req_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, user_id, chat_id, full_name, current_role, existing_role,
                   requested_role, invite_code, invite_payload, status, created_at
            FROM role_change_requests
            WHERE id = ?;
            """,
            (req_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return _normalize_role_change_row(row) if row else None


async def resolve_role_change_request(
    req_id: int, status: str
) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            UPDATE role_change_requests
            SET status = ?
            WHERE id = ? AND status = 'pending';
            """,
            (status.strip(), req_id),
        )
        await db.commit()
        if cursor.rowcount == 0:
            return None
        async with db.execute(
            """
            SELECT id, user_id, chat_id, full_name, current_role, existing_role,
                   requested_role, invite_code, invite_payload, status, created_at
            FROM role_change_requests
            WHERE id = ?;
            """,
            (req_id,),
        ) as sel:
            row = await sel.fetchone()
            return _normalize_role_change_row(row) if row else None


# ----------------------------------------------------------------------
# Student Group Self-Join Requests
# ----------------------------------------------------------------------


async def create_join_request(
    student_telegram_id: int,
    student_username: Optional[str],
    full_name: str,
    phone: str,
    group_name: str,
    student_lang: str = "latn",
) -> int:
    created_at = now_tashkent().isoformat()
    safe_lang = student_lang if student_lang in VALID_LANGS else "latn"
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO join_requests (
                student_telegram_id,
                student_username,
                full_name,
                phone,
                group_name,
                student_lang,
                status,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?);
            """,
            (
                student_telegram_id,
                student_username,
                full_name.strip(),
                phone.strip(),
                group_name.strip(),
                safe_lang,
                created_at,
            ),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def get_join_request(request_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, student_telegram_id, student_username, full_name, phone,
                   group_name, student_lang, status, created_at
            FROM join_requests
            WHERE id = ?;
            """,
            (request_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def record_join_decision(
    db: aiosqlite.Connection, kind: str, request_id: int, status: str, actor: tuple[int, str, str]
) -> None:
    """Who decided, written in the same transaction as the claim itself."""
    await db.execute(
        "INSERT OR REPLACE INTO join_request_decisions "
        "(kind, request_id, actor_id, actor_name, actor_role, decision, decided_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?);",
        (kind, request_id, *actor, status, now_tashkent().isoformat()),
    )


async def resolve_join_request(
    request_id: int, new_status: str, actor: Optional[tuple[int, str, str]] = None
) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            UPDATE join_requests
            SET status = ?
            WHERE id = ? AND status = 'pending';
            """,
            (new_status, request_id),
        )
        if cursor.rowcount == 1 and actor:
            await record_join_decision(db, "join", request_id, new_status, actor)
        await db.commit()
        if cursor.rowcount == 0:
            return None
        async with db.execute(
            """
            SELECT id, student_telegram_id, student_username, full_name, phone,
                   group_name, student_lang, status, created_at
            FROM join_requests
            WHERE id = ?;
            """,
            (request_id,),
        ) as sel:
            row = await sel.fetchone()
            return dict(row) if row else None


# ----------------------------------------------------------------------
# Pending Actions & Group Counters
# ----------------------------------------------------------------------


async def create_pending_action(
    action_type: str, payload: dict[str, Any], execute_at: str
) -> int:
    payload_json = json.dumps(payload, ensure_ascii=False)
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO pending_actions (action_type, payload_json, execute_at, status)
            VALUES (?, ?, ?, 'pending');
            """,
            (action_type, payload_json, execute_at),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def get_pending_action(action_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, action_type, payload_json, execute_at, status
            FROM pending_actions
            WHERE id = ?;
            """,
            (action_id,),
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            data["payload"] = json.loads(data["payload_json"])
            return data


async def get_due_pending_actions(now_iso: str) -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, action_type, payload_json, execute_at, status
            FROM pending_actions
            WHERE status = 'pending' AND execute_at <= ?
            ORDER BY id ASC;
            """,
            (now_iso,),
        ) as cursor:
            rows = await cursor.fetchall()
            results: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["payload"] = json.loads(item["payload_json"])
                results.append(item)
            return results


async def update_pending_action_status(action_id: int, status: str) -> None:
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "UPDATE pending_actions SET status = ? WHERE id = ?;",
            (status, action_id),
        )
        await db.commit()


async def update_pending_action_payload(
    action_id: int,
    payload: dict[str, Any],
    execute_at: Optional[str] = None,
) -> None:
    payload_json = json.dumps(payload, ensure_ascii=False)
    async with db_connect(DB_PATH) as db:
        if execute_at is not None:
            await db.execute(
                """
                UPDATE pending_actions
                SET payload_json = ?, execute_at = ?
                WHERE id = ?;
                """,
                (payload_json, execute_at, action_id),
            )
        else:
            await db.execute(
                """
                UPDATE pending_actions
                SET payload_json = ?
                WHERE id = ?;
                """,
                (payload_json, action_id),
            )
        await db.commit()


async def get_group_counter(group_name: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT group_name, lesson_count, last_reminded_date, last_1h_reminded_date
            FROM group_counters
            WHERE group_name = ?;
            """,
            (group_name,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def upsert_group_counter(
    group_name: str,
    lesson_count: Optional[int] = None,
    last_reminded_date: Optional[str] = None,
    last_1h_reminded_date: Optional[str] = None,
) -> None:
    existing = await get_group_counter(group_name)
    if existing:
        new_count = lesson_count if lesson_count is not None else existing["lesson_count"]
        new_reminded = (
            last_reminded_date
            if last_reminded_date is not None
            else existing["last_reminded_date"]
        )
        new_1h_reminded = (
            last_1h_reminded_date
            if last_1h_reminded_date is not None
            else existing["last_1h_reminded_date"]
        )
    else:
        new_count = lesson_count if lesson_count is not None else 0
        new_reminded = last_reminded_date
        new_1h_reminded = last_1h_reminded_date

    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO group_counters (
                group_name, lesson_count, last_reminded_date, last_1h_reminded_date
            )
            VALUES (?, ?, ?, ?)
            ON CONFLICT(group_name) DO UPDATE SET
                lesson_count = excluded.lesson_count,
                last_reminded_date = excluded.last_reminded_date,
                last_1h_reminded_date = excluded.last_1h_reminded_date;
            """,
            (group_name, new_count, new_reminded, new_1h_reminded),
        )
        await db.commit()


async def set_group_start_date(group_name: str, start_date_str: str) -> None:
    """Stores the group's lesson start date ("dd.mm.yyyy") next to its counter."""
    clean_name = (group_name or "").strip()
    if not clean_name:
        return
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE group_counters SET start_date = ? WHERE LOWER(group_name) = LOWER(?);",
            (start_date_str.strip(), clean_name),
        )
        if cursor.rowcount == 0:
            await db.execute(
                "INSERT INTO group_counters (group_name, lesson_count, start_date) "
                "VALUES (?, 0, ?);",
                (clean_name, start_date_str.strip()),
            )
        await db.commit()


async def get_group_start_date(group_name: str) -> Optional[str]:
    clean_name = (group_name or "").strip()
    if not clean_name:
        return None
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT start_date FROM group_counters WHERE LOWER(group_name) = LOWER(?);",
            (clean_name,),
        ) as cursor:
            row = await cursor.fetchone()
            return str(row[0]) if row and row[0] else None


async def set_group_tg_chat_id(group_name: str, chat_id: str) -> None:
    """Stores the group's Telegram chat id ('' clears it) next to its counter."""
    clean_name = (group_name or "").strip()
    if not clean_name:
        return
    clean_id = str(chat_id or "").strip()
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE group_counters SET tg_chat_id = ? WHERE LOWER(group_name) = LOWER(?);",
            (clean_id, clean_name),
        )
        if cursor.rowcount == 0:
            await db.execute(
                "INSERT INTO group_counters (group_name, lesson_count, tg_chat_id) "
                "VALUES (?, 0, ?);",
                (clean_name, clean_id),
            )
        await db.commit()


async def get_group_name_by_tg_chat_id(chat_id: int | str) -> Optional[str]:
    """Group linked to this Telegram chat in SQLite (group_counters.tg_chat_id)."""
    clean_id = str(chat_id or "").strip()
    if not clean_id:
        return None
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT group_name FROM group_counters WHERE TRIM(COALESCE(tg_chat_id, '')) = ? "
            "LIMIT 1;",
            (clean_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return str(row[0]) if row and row[0] else None


async def get_group_tg_chat_id(group_name: str) -> Optional[str]:
    clean_name = (group_name or "").strip()
    if not clean_name:
        return None
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT tg_chat_id FROM group_counters WHERE LOWER(group_name) = LOWER(?);",
            (clean_name,),
        ) as cursor:
            row = await cursor.fetchone()
            return str(row[0]) if row and row[0] else None


async def set_group_daily_lessons(group_name: str, daily_lessons: int) -> None:
    """Mirrors Kunlik_Dars_Soni (1 or 2) of a group into SQLite."""
    clean_name = (group_name or "").strip()
    if not clean_name:
        return
    value = 2 if int(daily_lessons or 1) >= 2 else 1
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE group_counters SET daily_lessons = ? WHERE LOWER(group_name) = LOWER(?);",
            (value, clean_name),
        )
        if cursor.rowcount == 0:
            await db.execute(
                "INSERT INTO group_counters (group_name, lesson_count, daily_lessons) "
                "VALUES (?, 0, ?);",
                (clean_name, value),
            )
        await db.commit()


async def set_group_lesson_time(group_name: str, lesson_time: str) -> None:
    """Mirrors Dars_Vaqti of a group (incl. 'Kelishilgan vaqtda') into SQLite."""
    clean_name = (group_name or "").strip()
    if not clean_name:
        return
    value = str(lesson_time or "").strip()
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE group_counters SET lesson_time = ? WHERE LOWER(group_name) = LOWER(?);",
            (value, clean_name),
        )
        if cursor.rowcount == 0:
            await db.execute(
                "INSERT INTO group_counters (group_name, lesson_count, lesson_time) "
                "VALUES (?, 0, ?);",
                (clean_name, value),
            )
        await db.commit()


def _lesson_key(group_name: str) -> str:
    return " ".join(str(group_name or "").split()).casefold()


async def record_cancelled_lesson(
    group_name: str,
    lesson_date: str,
    session: int = 0,
    cancelled_by: Optional[int] = None,
    replacement_date: str = "",
) -> bool:
    """Stores a teacher-cancelled lesson. Returns False when it was already recorded."""
    key = _lesson_key(group_name)
    if not key:
        return False
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT OR IGNORE INTO cancelled_lessons "
            "(group_name, lesson_date, session, cancelled_by, replacement_date, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?);",
            (
                key,
                str(lesson_date).strip(),
                int(session or 0),
                cancelled_by,
                str(replacement_date or ""),
                now_tashkent().isoformat(),
            ),
        )
        await db.commit()
        return cursor.rowcount > 0


async def is_lesson_cancelled(
    group_name: str, lesson_date: str, session: Optional[int] = None
) -> bool:
    """True when the lesson (or, with session=None, any session of that date) was cancelled."""
    key = _lesson_key(group_name)
    if not key:
        return False
    async with db_connect(DB_PATH) as db:
        if session is None:
            sql = "SELECT 1 FROM cancelled_lessons WHERE group_name = ? AND lesson_date = ? LIMIT 1;"
            params: tuple[Any, ...] = (key, str(lesson_date).strip())
        else:
            sql = (
                "SELECT 1 FROM cancelled_lessons WHERE group_name = ? AND lesson_date = ? "
                "AND session IN (?, 0) LIMIT 1;"
            )
            params = (key, str(lesson_date).strip(), int(session))
        async with db.execute(sql, params) as cursor:
            return await cursor.fetchone() is not None


async def _ensure_escalation_row(db: aiosqlite.Connection, key: str, day: str, session: int) -> None:
    await db.execute(
        "INSERT OR IGNORE INTO attendance_escalations "
        "(group_id, lesson_date, session, updated_at) VALUES (?, ?, ?, ?);",
        (key, day, int(session or 0), now_tashkent().isoformat()),
    )


async def claim_attendance_escalation(
    group_name: str, lesson_date: str, session: int, stage: int,
    lesson_end: Optional[str] = None,
) -> bool:
    """
    Atomically reserves one escalation stage of a lesson. True = run it now.
    Never claims once the teacher marked the lesson manually or stage 3 ran.
    `lesson_end` (ISO) records the lesson end the stage was counted from.
    """
    key = _lesson_key(group_name)
    column = ESCALATION_STAGE_COLUMNS.get(int(stage))
    if not key or not column:
        return False
    day = str(lesson_date).strip()
    async with db_connect(DB_PATH) as db:
        await _ensure_escalation_row(db, key, day, session)
        cursor = await db.execute(
            f"UPDATE attendance_escalations SET {column} = 1, updated_at = ?, "
            "lesson_end = COALESCE(?, lesson_end) "
            f"WHERE group_id = ? AND lesson_date = ? AND session = ? AND {column} = 0 "
            "AND marked_manually = 0 AND stage3_completed = 0;",
            (now_tashkent().isoformat(), lesson_end, key, day, int(session or 0)),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_attendance_escalation_lesson_end(
    group_name: str, lesson_date: str, session: int = 0
) -> Optional[str]:
    """The lesson end (ISO) the already-sent stages were counted from, if any."""
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT lesson_end FROM attendance_escalations "
            "WHERE group_id = ? AND lesson_date = ? AND session = ?;",
            (_lesson_key(group_name), str(lesson_date).strip(), int(session or 0)),
        ) as cursor:
            row = await cursor.fetchone()
    return str(row[0]) if row and row[0] else None


async def reset_attendance_escalation(
    group_name: str,
    lesson_date: str,
    session: Optional[int] = None,
    lesson_end: Optional[str] = None,
) -> int:
    """
    Dars_Vaqti / Dars_Kunlari changed: the pending (not yet finished) stages of
    that lesson start over from the new lesson end. A lesson already marked
    manually or auto-marked (stage 3) is never touched. Returns rows reset.
    """
    key = _lesson_key(group_name)
    if not key:
        return 0
    sql = (
        "UPDATE attendance_escalations SET stage1_sent = 0, stage2_sent = 0, "
        "lesson_end = ?, updated_at = ? WHERE group_id = ? AND lesson_date = ? "
        "AND marked_manually = 0 AND stage3_completed = 0"
    )
    params: list[Any] = [lesson_end, now_tashkent().isoformat(), key, str(lesson_date).strip()]
    if session is not None:
        sql += " AND session = ?"
        params.append(int(session or 0))
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(sql + ";", tuple(params))
        await db.commit()
        return int(cursor.rowcount or 0)


async def get_attendance_escalation(
    group_name: str, lesson_date: str, session: int = 0
) -> dict[str, int]:
    """The lesson's escalation flags (all 0 when nothing happened yet)."""
    empty = {"stage1_sent": 0, "stage2_sent": 0, "stage3_completed": 0, "marked_manually": 0}
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT stage1_sent, stage2_sent, stage3_completed, marked_manually "
            "FROM attendance_escalations WHERE group_id = ? AND lesson_date = ? AND session = ?;",
            (_lesson_key(group_name), str(lesson_date).strip(), int(session or 0)),
        ) as cursor:
            row = await cursor.fetchone()
    if not row:
        return empty
    return dict(zip(empty.keys(), (int(v or 0) for v in row)))


async def get_attendance_escalation_stage(
    group_name: str, lesson_date: str, session: int = 0
) -> int:
    """Highest escalation stage already done for this lesson (0 = none)."""
    flags = await get_attendance_escalation(group_name, lesson_date, session)
    for stage in (3, 2, 1):
        if flags[ESCALATION_STAGE_COLUMNS[stage]]:
            return stage
    return 0


async def release_attendance_escalation(
    group_name: str, lesson_date: str, session: int, stage: int
) -> None:
    """Undo a claim when the stage could not be delivered (a later run retries)."""
    column = ESCALATION_STAGE_COLUMNS.get(int(stage))
    if not column:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute(
            f"UPDATE attendance_escalations SET {column} = 0, updated_at = ? "
            "WHERE group_id = ? AND lesson_date = ? AND session = ?;",
            (
                now_tashkent().isoformat(),
                _lesson_key(group_name),
                str(lesson_date).strip(),
                int(session or 0),
            ),
        )
        await db.commit()


async def mark_attendance_marked_manually(
    group_name: str, lesson_date: str, session: int = 0
) -> None:
    """A teacher / admin submitted the attendance: no further escalation stage."""
    key = _lesson_key(group_name)
    if not key:
        return
    day = str(lesson_date).strip()
    async with db_connect(DB_PATH) as db:
        await _ensure_escalation_row(db, key, day, session)
        await db.execute(
            "UPDATE attendance_escalations SET marked_manually = 1, updated_at = ? "
            "WHERE group_id = ? AND lesson_date = ? AND session = ?;",
            (now_tashkent().isoformat(), key, day, int(session or 0)),
        )
        await db.commit()


# ----------------------------------------------------------------------
# Group freeze (❄️ Muzlatilgan / ✅ Faol)
# ----------------------------------------------------------------------

GROUP_STATUS_ACTIVE = "Faol"
GROUP_STATUS_FROZEN = "Muzlatilgan"


async def set_group_status_db(
    group_name: str, frozen: bool, changed_by: Optional[int] = None, frozen_at: Optional[str] = None
) -> dict[str, Any]:
    key = _lesson_key(group_name)
    if not key:
        raise ValueError("group_name is required")
    now_iso = now_tashkent().isoformat()
    status = GROUP_STATUS_FROZEN if frozen else GROUP_STATUS_ACTIVE
    stamp = (frozen_at or now_iso) if frozen else None
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO group_status (group_key, group_name, status, frozen_at, changed_by, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(group_key) DO UPDATE SET "
            "group_name = excluded.group_name, status = excluded.status, "
            "frozen_at = excluded.frozen_at, changed_by = excluded.changed_by, "
            "updated_at = excluded.updated_at;",
            (key, str(group_name).strip(), status, stamp, changed_by, now_iso),
        )
        await db.commit()
    return {"group_name": str(group_name).strip(), "status": status, "frozen_at": stamp}


async def get_group_status_db(group_name: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT group_name, status, frozen_at, changed_by FROM group_status WHERE group_key = ?;",
            (_lesson_key(group_name),),
        ) as cursor:
            row = await cursor.fetchone()
    if not row:
        return None
    return {"group_name": row[0], "status": row[1], "frozen_at": row[2], "changed_by": row[3]}


async def get_frozen_group_keys() -> set[str]:
    """Normalized names (casefold, single spaces) of every frozen group."""
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT group_key FROM group_status WHERE status = ?;", (GROUP_STATUS_FROZEN,)
        ) as cursor:
            return {str(r[0]) for r in await cursor.fetchall()}


async def rename_group_status_db(old_name: str, new_name: str) -> None:
    old_key, new_key = _lesson_key(old_name), _lesson_key(new_name)
    if not old_key or not new_key or old_key == new_key:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute("DELETE FROM group_status WHERE group_key = ?;", (new_key,))
        await db.execute(
            "UPDATE group_status SET group_key = ?, group_name = ? WHERE group_key = ?;",
            (new_key, str(new_name).strip(), old_key),
        )
        await db.commit()


async def claim_agreed_time_reminder(group_name: str, lesson_date: str) -> bool:
    key = _lesson_key(group_name)
    if not key:
        return False
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT OR IGNORE INTO agreed_time_reminders (group_name, lesson_date, sent_at) "
            "VALUES (?, ?, ?);",
            (key, str(lesson_date).strip(), now_tashkent().isoformat()),
        )
        await db.commit()
        return cursor.rowcount > 0


async def release_agreed_time_reminder(group_name: str, lesson_date: str) -> None:
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM agreed_time_reminders WHERE group_name = ? AND lesson_date = ?;",
            (_lesson_key(group_name), str(lesson_date).strip()),
        )
        await db.commit()


async def create_ai_draft(
    draft_id: str, chat_id: int, action: str, payload: dict[str, Any], ttl_minutes: int = 10
) -> None:
    now = now_tashkent()
    async with db_connect(DB_PATH) as db:
        # Housekeeping: drop drafts that expired more than a day ago.
        await db.execute(
            "DELETE FROM ai_drafts WHERE expires_at < ?;",
            ((now - timedelta(days=1)).isoformat(),),
        )
        await db.execute(
            "INSERT INTO ai_drafts (draft_id, chat_id, action, payload_json, status, "
            "created_at, expires_at) VALUES (?, ?, ?, ?, 'pending', ?, ?);",
            (
                draft_id,
                int(chat_id),
                action,
                json.dumps(payload, ensure_ascii=False),
                now.isoformat(),
                (now + timedelta(minutes=ttl_minutes)).isoformat(),
            ),
        )
        await db.commit()


async def claim_ai_draft(draft_id: str, chat_id: int, new_status: str) -> tuple[str, Optional[dict[str, Any]]]:
    """
    Atomically moves a PENDING draft of this chat to new_status ('confirmed' /
    'cancelled'). Returns (result, draft): result is 'ok', 'not_found',
    'forbidden' (another user's draft), 'expired' or 'done' (already handled).
    """
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM ai_drafts WHERE draft_id = ?;", (draft_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            return "not_found", None
        draft = dict(row)
        draft["payload"] = json.loads(draft.get("payload_json") or "{}")
        if int(draft["chat_id"]) != int(chat_id):
            return "forbidden", draft
        if draft["status"] != "pending":
            return "done", draft
        expires = _parse_due_at(draft.get("expires_at"))
        if expires is not None and now_tashkent() > expires:
            await db.execute(
                "UPDATE ai_drafts SET status = 'expired' WHERE draft_id = ?;", (draft_id,)
            )
            await db.commit()
            return "expired", draft
        cursor = await db.execute(
            "UPDATE ai_drafts SET status = ? WHERE draft_id = ? AND status = 'pending';",
            (new_status, draft_id),
        )
        await db.commit()
        if cursor.rowcount == 0:
            return "done", draft
        return "ok", draft


async def set_ai_draft_card(draft_id: str, message_id: int) -> None:
    """Remembers the Telegram message that shows the draft card."""
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "UPDATE ai_drafts SET card_message_id = ? WHERE draft_id = ?;",
            (int(message_id), draft_id),
        )
        await db.commit()


async def set_ai_drafts_batch(draft_ids: list[str], batch_id: str) -> None:
    """Groups the draft cards of one AI turn under one batch id."""
    if not draft_ids:
        return
    async with db_connect(DB_PATH) as db:
        await db.executemany(
            "UPDATE ai_drafts SET batch_id = ? WHERE draft_id = ?;",
            [(batch_id, d) for d in draft_ids],
        )
        await db.commit()


async def list_pending_ai_drafts_by_batch(batch_id: str, chat_id: int) -> list[dict[str, Any]]:
    """Pending, not yet expired drafts of a batch that belong to this chat."""
    if not batch_id:
        return []
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM ai_drafts WHERE batch_id = ? AND chat_id = ? AND status = 'pending' "
            "ORDER BY created_at, rowid;",
            (batch_id, int(chat_id)),
        ) as cursor:
            rows = [dict(r) for r in await cursor.fetchall()]
    now = now_tashkent()
    out: list[dict[str, Any]] = []
    for row in rows:
        expires = _parse_due_at(row.get("expires_at"))
        if expires is not None and now > expires:
            continue
        row["payload"] = json.loads(row.get("payload_json") or "{}")
        out.append(row)
    return out


async def get_latest_pending_ai_draft(
    chat_id: int, exclude_actions: tuple[str, ...] = ("money_choice",)
) -> Optional[dict[str, Any]]:
    """The newest pending, unexpired draft of this chat (voice "Tasdiq" / "Bekor")."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM ai_drafts WHERE chat_id = ? AND status = 'pending' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 20;",
            (int(chat_id),),
        ) as cursor:
            rows = [dict(r) for r in await cursor.fetchall()]
    now = now_tashkent()
    for row in rows:
        if str(row.get("action") or "") in exclude_actions:
            continue
        expires = _parse_due_at(row.get("expires_at"))
        if expires is not None and now > expires:
            continue
        row["payload"] = json.loads(row.get("payload_json") or "{}")
        return row
    return None


async def list_pending_join_requests(limit: int = 30) -> list[dict[str, Any]]:
    """Student self-join requests still waiting for approval (oldest first)."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, student_telegram_id, student_username, full_name, phone,
                   group_name, student_lang, status, created_at
            FROM join_requests
            WHERE status = 'pending'
            ORDER BY id
            LIMIT ?;
            """,
            (int(limit),),
        ) as cursor:
            return [dict(r) for r in await cursor.fetchall()]


async def list_pending_role_change_requests(limit: int = 30) -> list[dict[str, Any]]:
    """Role change requests still waiting for an admin (oldest first)."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, user_id, chat_id, full_name, current_role, existing_role,
                   requested_role, invite_code, invite_payload, status, created_at
            FROM role_change_requests
            WHERE status = 'pending'
            ORDER BY id
            LIMIT ?;
            """,
            (int(limit),),
        ) as cursor:
            return [_normalize_role_change_row(r) for r in await cursor.fetchall()]


_EXCUSED_SQL = """
CREATE TABLE IF NOT EXISTS excused_absences (
    group_name TEXT NOT NULL,
    lesson_date TEXT NOT NULL,
    session INTEGER NOT NULL DEFAULT 0,
    student_id TEXT NOT NULL,
    created_by INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (group_name, lesson_date, session, student_id)
);
"""


async def set_excused(
    group_name: str, lesson_date: str, session: int, student_ids: list[str], created_by: int
) -> None:
    """Exactly who was absent with a reason in this lesson. The attendance sheet
    itself keeps ❌, so lesson counters and fees work as before."""
    async with db_connect(DB_PATH) as db:
        await db.execute(_EXCUSED_SQL)
        await db.execute(
            "DELETE FROM excused_absences WHERE group_name = ? AND lesson_date = ? AND session = ?;",
            (group_name, lesson_date, int(session or 0)),
        )
        await db.executemany(
            "INSERT INTO excused_absences VALUES (?, ?, ?, ?, ?, ?);",
            [(group_name, lesson_date, int(session or 0), sid, int(created_by), now_tashkent().isoformat())
             for sid in dict.fromkeys(student_ids)],
        )
        await db.commit()


async def get_excused(group_name: str, lesson_date: str, session: int = 0) -> set[str]:
    async with db_connect(DB_PATH) as db:
        await db.execute(_EXCUSED_SQL)
        async with db.execute(
            "SELECT student_id FROM excused_absences WHERE group_name = ? AND lesson_date = ? AND session = ?;",
            (group_name, lesson_date, int(session or 0)),
        ) as cur:
            return {str(r[0]) for r in await cur.fetchall()}


async def list_homework(group_name: str = "", limit: int = 100) -> list[dict[str, Any]]:
    """Newest first; every group when ``group_name`` is empty."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM homework WHERE ? = '' OR group_name = ? ORDER BY id DESC LIMIT ?;",
            (group_name, group_name, int(limit)),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def delete_homework(homework_id: int) -> bool:
    async with db_connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM homework WHERE id = ?;", (int(homework_id),))
        await db.commit()
        return cur.rowcount > 0


async def save_homework(
    group_name: str, lesson_date: str, text: str, created_by: Optional[int] = None
) -> int:
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO homework (group_name, lesson_date, text, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?);",
            (group_name.strip(), lesson_date.strip(), text.strip(), created_by, now_tashkent().isoformat()),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def save_callback_token(token: str, data: str) -> None:
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO callback_tokens (token, data, created_at) "
            "VALUES (?, ?, ?);",
            (token, data, now_tashkent().isoformat()),
        )
        await db.commit()


async def get_callback_token_data(token: str) -> Optional[str]:
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT data FROM callback_tokens WHERE token = ?;", (token,)
        ) as cursor:
            row = await cursor.fetchone()
            return str(row[0]) if row else None


# ----------------------------------------------------------------------
# Attendance Reports CRUD
# ----------------------------------------------------------------------


async def create_attendance_report(
    group_name: str, lesson_date: str, payload: dict[str, Any]
) -> int:
    created_at = now_tashkent().isoformat()
    payload_json = json.dumps(payload, ensure_ascii=False)
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO attendance_reports (group_name, lesson_date, payload_json, created_at)
            VALUES (?, ?, ?, ?);
            """,
            (group_name.strip(), lesson_date.strip(), payload_json, created_at),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def get_attendance_report(report_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, group_name, lesson_date, payload_json, created_at
            FROM attendance_reports
            WHERE id = ?;
            """,
            (report_id,),
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            data["payload"] = json.loads(data["payload_json"])
            return data


async def update_attendance_report(
    report_id: int, payload: dict[str, Any]
) -> bool:
    payload_json = json.dumps(payload, ensure_ascii=False)
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            UPDATE attendance_reports
            SET payload_json = ?
            WHERE id = ?;
            """,
            (payload_json, report_id),
        )
        await db.commit()
        return cursor.rowcount > 0


# ----------------------------------------------------------------------
# Lesson Topics CRUD (group_name + lesson_date)
# ----------------------------------------------------------------------


def _normalize_topic_row(row: aiosqlite.Row) -> dict[str, Any]:
    data = dict(row)
    topic_val = data.get("topic") or data.get("topic_title") or ""
    plan_val = data.get("plan") or data.get("lesson_details") or ""
    teacher_val = (
        data.get("teacher_id")
        if data.get("teacher_id") is not None
        else data.get("created_by")
    )
    created_val = data.get("created_at") or data.get("updated_at") or ""
    data["topic"] = topic_val
    data["topic_title"] = topic_val
    data["plan"] = plan_val
    data["lesson_details"] = plan_val
    data["teacher_id"] = teacher_val
    data["created_by"] = teacher_val
    data["created_at"] = created_val
    data["updated_at"] = data.get("updated_at") or created_val
    data["is_published"] = int(data.get("is_published") or 0)
    data["published_at"] = data.get("published_at") or ""
    data["edit_mode"] = data.get("edit_mode") or "new"
    data["teacher_name"] = data.get("teacher_name") or ""
    return data


async def save_lesson_topic(
    group_name: str,
    lesson_date: str,
    topic: str,
    plan: str = "",
    teacher_id: Optional[int] = None,
    teacher_name: str = "",
    edit_mode: Optional[str] = None,
    is_published: Optional[int] = None,
) -> dict[str, Any]:
    now_iso = now_tashkent().isoformat()
    clean_group = group_name.strip()
    clean_date = lesson_date.strip()
    clean_topic = topic.strip()
    clean_plan = plan.strip()
    clean_teacher_name = teacher_name.strip()

    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, group_name, lesson_date, topic_title, lesson_details,
                   created_by, updated_at, topic, plan, teacher_id, created_at,
                   is_published, published_at, edit_mode, teacher_name
            FROM lesson_topics
            WHERE group_name = ? AND lesson_date = ?;
            """,
            (clean_group, clean_date),
        ) as cur:
            existing_row = await cur.fetchone()

        existing = _normalize_topic_row(existing_row) if existing_row else None

        if existing:
            was_published = int(existing.get("is_published") or 0) == 1
            old_topic = (existing.get("topic") or "").strip()
            old_plan = (existing.get("plan") or "").strip()

            if edit_mode in {"new", "appended", "edited"}:
                resolved_edit_mode = edit_mode
            elif was_published:
                is_appended_plan = (
                    clean_topic == old_topic
                    and clean_plan != old_plan
                    and (not old_plan or clean_plan.startswith(old_plan))
                )
                is_appended_topic = (
                    clean_plan == old_plan
                    and bool(old_topic)
                    and clean_topic.startswith(old_topic)
                    and len(clean_topic) > len(old_topic)
                )
                resolved_edit_mode = (
                    "appended" if (is_appended_plan or is_appended_topic) else "edited"
                )
            else:
                resolved_edit_mode = existing.get("edit_mode") or "new"

            if is_published is not None:
                resolved_is_published = int(is_published)
            elif was_published:
                resolved_is_published = 0
            else:
                resolved_is_published = int(existing.get("is_published") or 0)

            resolved_published_at = (
                now_iso
                if resolved_is_published == 1 and not was_published
                else (existing.get("published_at") or "")
            )
            resolved_created_at = existing.get("created_at") or now_iso
            resolved_teacher_name = (
                clean_teacher_name or existing.get("teacher_name") or ""
            )
        else:
            resolved_edit_mode = (
                edit_mode if edit_mode in {"new", "appended", "edited"} else "new"
            )
            resolved_is_published = int(is_published) if is_published is not None else 0
            resolved_published_at = now_iso if resolved_is_published == 1 else ""
            resolved_created_at = now_iso
            resolved_teacher_name = clean_teacher_name

        await db.execute(
            """
            INSERT INTO lesson_topics (
                group_name, lesson_date, topic_title, lesson_details,
                created_by, updated_at, topic, plan, teacher_id, created_at,
                is_published, published_at, edit_mode, teacher_name
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(group_name, lesson_date) DO UPDATE SET
                topic_title = excluded.topic_title,
                lesson_details = excluded.lesson_details,
                created_by = COALESCE(excluded.created_by, lesson_topics.created_by),
                updated_at = excluded.updated_at,
                topic = excluded.topic,
                plan = excluded.plan,
                teacher_id = COALESCE(excluded.teacher_id, lesson_topics.teacher_id),
                created_at = COALESCE(NULLIF(lesson_topics.created_at, ''), excluded.created_at),
                is_published = excluded.is_published,
                published_at = excluded.published_at,
                edit_mode = excluded.edit_mode,
                teacher_name = COALESCE(NULLIF(excluded.teacher_name, ''), lesson_topics.teacher_name);
            """,
            (
                clean_group,
                clean_date,
                clean_topic,
                clean_plan,
                teacher_id,
                now_iso,
                clean_topic,
                clean_plan,
                teacher_id,
                resolved_created_at,
                resolved_is_published,
                resolved_published_at,
                resolved_edit_mode,
                resolved_teacher_name,
            ),
        )
        await db.commit()
        async with db.execute(
            """
            SELECT id, group_name, lesson_date, topic_title, lesson_details,
                   created_by, updated_at, topic, plan, teacher_id, created_at,
                   is_published, published_at, edit_mode, teacher_name
            FROM lesson_topics
            WHERE group_name = ? AND lesson_date = ?;
            """,
            (clean_group, clean_date),
        ) as cursor:
            row = await cursor.fetchone()
            return _normalize_topic_row(row) if row else {}


async def upsert_lesson_topic(
    group_name: str,
    lesson_date: str,
    topic_title: str,
    lesson_details: str = "",
    created_by: Optional[int] = None,
    teacher_name: str = "",
    edit_mode: Optional[str] = None,
    is_published: Optional[int] = None,
) -> dict[str, Any]:
    return await save_lesson_topic(
        group_name=group_name,
        lesson_date=lesson_date,
        topic=topic_title,
        plan=lesson_details,
        teacher_id=created_by,
        teacher_name=teacher_name,
        edit_mode=edit_mode,
        is_published=is_published,
    )


async def get_lesson_topic(
    group_name: str, lesson_date: str
) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, group_name, lesson_date, topic_title, lesson_details,
                   created_by, updated_at, topic, plan, teacher_id, created_at,
                   is_published, published_at, edit_mode, teacher_name
            FROM lesson_topics
            WHERE group_name = ? AND lesson_date = ?;
            """,
            (group_name.strip(), lesson_date.strip()),
        ) as cursor:
            row = await cursor.fetchone()
            return _normalize_topic_row(row) if row else None


async def get_group_topics_history(
    group_name: str, limit: int = 20
) -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, group_name, lesson_date, topic_title, lesson_details,
                   created_by, updated_at, topic, plan, teacher_id, created_at,
                   is_published, published_at, edit_mode, teacher_name
            FROM lesson_topics
            WHERE group_name = ?
            ORDER BY id DESC
            LIMIT ?;
            """,
            (group_name.strip(), int(limit)),
        ) as cursor:
            rows = await cursor.fetchall()
            return [_normalize_topic_row(row) for row in rows]


async def get_lesson_topics_for_group(group_name: str) -> list[dict[str, Any]]:
    return await get_group_topics_history(group_name, limit=100)


async def delete_lesson_topic(group_name: str, lesson_date: str) -> bool:
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            DELETE FROM lesson_topics
            WHERE group_name = ? AND lesson_date = ?;
            """,
            (group_name.strip(), lesson_date.strip()),
        )
        await db.commit()
        return cursor.rowcount > 0


async def mark_topics_published(
    group_name: str, lesson_dates: Optional[list[str]] = None
) -> int:
    now_iso = now_tashkent().isoformat()
    clean_group = group_name.strip()
    async with db_connect(DB_PATH) as db:
        if lesson_dates is None:
            cursor = await db.execute(
                """
                UPDATE lesson_topics
                SET is_published = 1, published_at = ?
                WHERE group_name = ? AND is_published = 0;
                """,
                (now_iso, clean_group),
            )
        else:
            clean_dates = [d.strip() for d in lesson_dates if d and d.strip()]
            if not clean_dates:
                return 0
            placeholders = ",".join("?" for _ in clean_dates)
            cursor = await db.execute(
                f"""
                UPDATE lesson_topics
                SET is_published = 1, published_at = ?
                WHERE group_name = ? AND lesson_date IN ({placeholders}) AND is_published = 0;
                """,
                [now_iso, clean_group, *clean_dates],
            )
        await db.commit()
        return int(cursor.rowcount or 0)


async def get_unpublished_topics_older_than(
    minutes: int = 30,
) -> list[dict[str, Any]]:
    cutoff = now_tashkent() - timedelta(minutes=minutes)
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT id, group_name, lesson_date, topic_title, lesson_details,
                   created_by, updated_at, topic, plan, teacher_id, created_at,
                   is_published, published_at, edit_mode, teacher_name
            FROM lesson_topics
            WHERE is_published = 0
            ORDER BY id ASC;
            """
        ) as cursor:
            rows = await cursor.fetchall()
            results: list[dict[str, Any]] = []
            for row in rows:
                item = _normalize_topic_row(row)
                ts_str = item.get("updated_at") or item.get("created_at") or ""
                if not ts_str:
                    continue
                try:
                    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if dt <= cutoff:
                        results.append(item)
                except ValueError:
                    continue
            return results


# ----------------------------------------------------------------------
# Admin Invites & Dynamic Admins CRUD
# ----------------------------------------------------------------------


async def create_admin_invite(code: str, created_by: int) -> dict[str, Any]:
    created_at = now_tashkent().isoformat()
    clean_code = code.strip()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute(
            """
            INSERT INTO admin_invites (code, created_by, is_used, used_by, created_at)
            VALUES (?, ?, 0, NULL, ?);
            """,
            (clean_code, created_by, created_at),
        )
        await db.commit()
        async with db.execute(
            """
            SELECT code, created_by, is_used, used_by, created_at
            FROM admin_invites
            WHERE code = ?;
            """,
            (clean_code,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else {}


async def get_admin_invite(code: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT code, created_by, is_used, used_by, created_at
            FROM admin_invites
            WHERE code = ?;
            """,
            (code.strip(),),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def use_admin_invite(code: str, used_by: int) -> Optional[dict[str, Any]]:
    clean_code = code.strip()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            UPDATE admin_invites
            SET is_used = 1, used_by = ?
            WHERE code = ? AND is_used = 0;
            """,
            (used_by, clean_code),
        )
        await db.commit()
        if cursor.rowcount == 0:
            return None
        async with db.execute(
            """
            SELECT code, created_by, is_used, used_by, created_at
            FROM admin_invites
            WHERE code = ?;
            """,
            (clean_code,),
        ) as sel:
            row = await sel.fetchone()
            return dict(row) if row else None


async def add_dynamic_admin(
    telegram_id: int,
    full_name: str,
    phone: str = "",
    added_by: Optional[int] = None,
) -> dict[str, Any]:
    clean_name = full_name.strip()
    clean_phone = phone.strip()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute(
            """
            INSERT INTO dynamic_admins (telegram_id, full_name, phone, added_by)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                full_name = excluded.full_name,
                phone = excluded.phone,
                added_by = COALESCE(excluded.added_by, dynamic_admins.added_by);
            """,
            (telegram_id, clean_name, clean_phone, added_by),
        )
        await db.commit()
        async with db.execute(
            """
            SELECT telegram_id, full_name, phone, added_by
            FROM dynamic_admins
            WHERE telegram_id = ?;
            """,
            (telegram_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else {}


async def get_dynamic_admin(telegram_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT telegram_id, full_name, phone, added_by
            FROM dynamic_admins
            WHERE telegram_id = ?;
            """,
            (telegram_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def get_all_dynamic_admins() -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT telegram_id, full_name, phone, added_by
            FROM dynamic_admins
            ORDER BY full_name ASC;
            """
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]


async def remove_dynamic_admin(telegram_id: int) -> bool:
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM dynamic_admins WHERE telegram_id = ?;",
            (telegram_id,),
        )
        await db.commit()
        return cursor.rowcount > 0


async def is_dynamic_admin(telegram_id: int) -> bool:
    admin = await get_dynamic_admin(telegram_id)
    return admin is not None


# ----------------------------------------------------------------------
# Expandable Notification Payloads CRUD
# ----------------------------------------------------------------------


async def save_notification_details(
    notif_id: str, short_text: str, detailed_text: str
) -> None:
    created_at = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO notification_details (
                notif_id, short_text, detailed_text, created_at
            )
            VALUES (?, ?, ?, ?)
            ON CONFLICT(notif_id) DO UPDATE SET
                short_text = excluded.short_text,
                detailed_text = excluded.detailed_text,
                created_at = excluded.created_at;
            """,
            (notif_id.strip(), short_text, detailed_text, created_at),
        )
        await db.commit()


async def get_notification_details(notif_id: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT notif_id, short_text, detailed_text, created_at
            FROM notification_details
            WHERE notif_id = ?;
            """,
            (notif_id.strip(),),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def save_debt_reminder(
    reminder_id: str, recipient_chat_id: int, lang: str, short_text: str, detailed_text: str
) -> None:
    """Snapshot behind the 📄 Batafsil / 🔼 Qisqacha toggle of one reminder."""
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO debt_reminders (reminder_id, recipient_chat_id, lang, "
            "short_text, detailed_text, created_at) VALUES (?, ?, ?, ?, ?, ?);",
            (reminder_id, int(recipient_chat_id), lang, short_text, detailed_text,
             now_tashkent().isoformat()),
        )
        await db.commit()


async def get_debt_reminder(reminder_id: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM debt_reminders WHERE reminder_id = ?;", (str(reminder_id).strip(),)
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


# ----------------------------------------------------------------------
# Multi-Child Parent Batch Invites CRUD
# ----------------------------------------------------------------------


async def create_parent_batch_invite(
    invite_code: str,
    parent_name: str,
    parent_phone: str,
    student_ids: list[str],
    parent_type: str = "",
) -> dict[str, Any]:
    created_at = now_tashkent().isoformat()
    clean_code = invite_code.strip()
    clean_type = parent_type if parent_type in {"father", "mother"} else ''
    clean_name = (parent_name or "").strip()
    clean_phone = (parent_phone or "").strip()
    clean_ids: list[str] = []
    seen: set[str] = set()
    for sid in student_ids:
        s = str(sid).strip()
        if s and s not in seen:
            seen.add(s)
            clean_ids.append(s)
    student_ids_json = json.dumps(clean_ids, ensure_ascii=False)

    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute(
            """
            INSERT INTO parent_batch_invites (
                invite_code, parent_name, parent_phone, student_ids_json,
                is_used, used_by, created_at, parent_type
            )
            VALUES (?, ?, ?, ?, 0, NULL, ?, ?)
            ON CONFLICT(invite_code) DO UPDATE SET
                parent_name = excluded.parent_name,
                parent_phone = excluded.parent_phone,
                student_ids_json = excluded.student_ids_json,
                is_used = 0,
                used_by = NULL,
                created_at = excluded.created_at,
                parent_type = excluded.parent_type;
            """,
            (clean_code, clean_name, clean_phone, student_ids_json, created_at, clean_type),
        )
        await db.commit()
        async with db.execute(
            """
            SELECT invite_code, parent_name, parent_phone, student_ids_json,
                   is_used, used_by, created_at, parent_type
            FROM parent_batch_invites
            WHERE invite_code = ?;
            """,
            (clean_code,),
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return {}
            data = dict(row)
            data["student_ids"] = json.loads(data["student_ids_json"])
            return data


async def get_parent_batch_invite(invite_code: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT invite_code, parent_name, parent_phone, student_ids_json,
                   is_used, used_by, created_at, parent_type
            FROM parent_batch_invites
            WHERE invite_code = ?;
            """,
            (invite_code.strip(),),
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            try:
                data["student_ids"] = json.loads(data.get("student_ids_json") or "[]")
            except Exception:
                data["student_ids"] = []
            return data


async def mark_parent_batch_invite_used(
    invite_code: str, used_by: int
) -> Optional[dict[str, Any]]:
    clean_code = invite_code.strip()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute(
            """
            UPDATE parent_batch_invites
            SET is_used = 1, used_by = ?
            WHERE invite_code = ?;
            """,
            (used_by, clean_code),
        )
        await db.commit()
        async with db.execute(
            """
            SELECT invite_code, parent_name, parent_phone, student_ids_json,
                   is_used, used_by, created_at, parent_type
            FROM parent_batch_invites
            WHERE invite_code = ?;
            """,
            (clean_code,),
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            try:
                data["student_ids"] = json.loads(data.get("student_ids_json") or "[]")
            except Exception:
                data["student_ids"] = []
            return data

# ----------------------------------------------------------------------
# Legacy (pre-system) debts CRUD
# ----------------------------------------------------------------------


def _clean_int(val: Any, default: int = 0) -> int:
    try:
        digits = "".join(ch for ch in str(val) if ch.isdigit())
        return int(digits) if digits else default
    except Exception:
        return default


async def add_legacy_debt(
    student_id: str,
    cycle_label: str,
    amount: int,
    months: int = 1,
    lesson_dates: str = "",
    student_name: str = "",
    group_name: str = "",
    note: str = "",
    created_by: Optional[int] = None,
) -> dict[str, Any]:
    created_at = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            INSERT INTO legacy_debts (
                student_id, student_name, group_name, cycle_label, lesson_dates,
                months, amount, note, is_paid, paid_at, created_by, created_at,
                original_amount, paid_amount
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?, ?, 0);
            """,
            (
                str(student_id).strip(),
                (student_name or "").strip(),
                (group_name or "").strip(),
                (cycle_label or "").strip(),
                (lesson_dates or "").strip(),
                max(1, int(months or 1)),
                max(0, _clean_int(amount)),
                (note or "").strip(),
                created_by,
                created_at,
                max(0, _clean_int(amount)),
            ),
        )
        await db.commit()
        new_id = cursor.lastrowid
        async with db.execute(
            "SELECT * FROM legacy_debts WHERE id = ?;", (new_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {}


async def get_legacy_debt(debt_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM legacy_debts WHERE id = ?;", (int(debt_id),)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_legacy_debts(
    student_id: str, include_paid: bool = False
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM legacy_debts WHERE student_id = ?"
    if not include_paid:
        sql += " AND COALESCE(is_paid, 0) = 0"
    sql += " ORDER BY created_at ASC, id ASC;"
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, (str(student_id).strip(),)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_unpaid_legacy_debts_map(
    student_ids: Optional[list[str]] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Returns {student_id: [unpaid legacy rows...]} (all students when ids is None)."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM legacy_debts WHERE COALESCE(is_paid, 0) = 0 "
            "ORDER BY created_at ASC, id ASC;"
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    wanted = (
        {str(s).strip() for s in student_ids if str(s).strip()}
        if student_ids is not None
        else None
    )
    result: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        sid = str(row.get("student_id") or "").strip()
        if not sid or (wanted is not None and sid not in wanted):
            continue
        result.setdefault(sid, []).append(row)
    return result


async def set_legacy_debt_paid(debt_id: int, paid: bool = True) -> bool:
    """Marks a legacy debt fully paid, or reverts it to its original amount."""
    paid_at = now_tashkent().isoformat() if paid else ""
    async with db_connect(DB_PATH) as db:
        if paid:
            cursor = await db.execute(
                "UPDATE legacy_debts SET is_paid = 1, paid_at = ?, "
                "paid_amount = CASE WHEN COALESCE(original_amount, 0) > 0 "
                "THEN original_amount ELSE amount END, "
                "amount = CASE WHEN COALESCE(original_amount, 0) > 0 "
                "THEN original_amount ELSE amount END WHERE id = ?;",
                (paid_at, int(debt_id)),
            )
        else:
            cursor = await db.execute(
                "UPDATE legacy_debts SET is_paid = 0, paid_at = '', paid_amount = 0, "
                "amount = CASE WHEN COALESCE(original_amount, 0) > 0 "
                "THEN original_amount ELSE amount END WHERE id = ?;",
                (int(debt_id),),
            )
        await db.commit()
        return cursor.rowcount > 0


async def apply_legacy_debt_payment(debt_id: int, pay: int) -> Optional[dict[str, Any]]:
    """
    FIFO settlement of ONE legacy row: deducts ``pay`` from its remaining
    amount. The row is closed (is_paid=1) once nothing remains. Returns
    {applied, remaining, closed, row} or None when the row does not exist /
    is already paid.
    """
    pay = max(0, int(pay or 0))
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM legacy_debts WHERE id = ?;", (int(debt_id),)
        ) as cur:
            row = await cur.fetchone()
        if not row or int(row["is_paid"] or 0):
            return None
        remaining_before = max(0, int(row["amount"] or 0))
        original = int(row["original_amount"] or 0) or remaining_before
        applied = min(pay, remaining_before)
        remaining = remaining_before - applied
        paid_total = int(row["paid_amount"] or 0) + applied
        if remaining <= 0:
            await db.execute(
                "UPDATE legacy_debts SET is_paid = 1, paid_at = ?, amount = ?, "
                "original_amount = ?, paid_amount = ? WHERE id = ?;",
                (now_tashkent().isoformat(), original, original, paid_total, int(debt_id)),
            )
        else:
            await db.execute(
                "UPDATE legacy_debts SET amount = ?, original_amount = ?, "
                "paid_amount = ? WHERE id = ?;",
                (remaining, original, paid_total, int(debt_id)),
            )
        await db.commit()
        async with db.execute(
            "SELECT * FROM legacy_debts WHERE id = ?;", (int(debt_id),)
        ) as cur:
            fresh = await cur.fetchone()
    return {
        "applied": applied,
        "remaining": remaining,
        "closed": remaining <= 0,
        "row": dict(fresh) if fresh else dict(row),
    }


def plan_debt_split(
    monthly_fee: int,
    total_amount: Optional[int] = None,
    months: Optional[int] = None,
) -> list[int]:
    """
    Exact one-month parts (oldest first) of an old debt, by the group's fee:

    * only ``months`` (e.g. 3)            -> [fee, fee, fee]
    * ``total_amount`` (e.g. 1,275,000)   -> total // fee parts of ``fee`` each;
      a remainder becomes ONE extra (oldest, "1-eski oy") partial part, so the
      parts always add up to the total to the exact so'm.
    """
    fee = max(0, int(monthly_fee or 0))
    total = max(0, _clean_int(total_amount)) if total_amount not in (None, "") else 0
    n = max(0, int(months or 0))
    if total <= 0:
        return [fee] * max(1, n) if fee > 0 else []
    if fee <= 0:
        return [total]
    full, rem = divmod(total, fee)
    return ([rem] if rem else []) + [fee] * full


def _default_group_fee() -> int:
    from app.debt_view import default_monthly_fee

    return int(default_monthly_fee())


async def lookup_student_group_fee(
    student_id: str, group_name: str = ""
) -> tuple[int, str]:
    """
    (monthly_fee, group_name) of the student's current group (🗄 Zaxira ->
    their previous group): Oylik_Tolov_Summa, else the default fee (425,000).
    Raises only when Google Sheets itself cannot be read.
    """
    from app.debt_view import _group_fee_from_row
    from app.sheets import RESERVE_GROUP_NAME, get_sheets_manager

    sheets = get_sheets_manager()
    default_fee = _default_group_fee()
    student = await sheets.a_get_student_by_id(str(student_id).strip()) or {}
    candidates = [str(student.get("Guruh") or "").strip()]
    if candidates[0].lower() == str(RESERVE_GROUP_NAME).lower():
        candidates = [str(student.get("Sobiq_Guruh") or "").strip()]
    candidates.append(str(group_name or "").strip())
    for name in candidates:
        if not name:
            continue
        group = await sheets.a_get_group(name)
        if group:
            return _group_fee_from_row(group, default_fee), str(group.get("Guruh_Nomi") or name)
    return default_fee, next((c for c in candidates if c), "")


async def split_debt_by_group_fee(
    student_id: str,
    total_amount: Optional[int] = None,
    months: Optional[int] = None,
    *,
    monthly_fee: Optional[int] = None,
    group_name: str = "",
) -> dict[str, Any]:
    """
    Plans the individual one-month old-debt entries of a student by the
    monthly fee of their group (looked up when ``monthly_fee`` is not given;
    the 425,000 so'm default when the group has none / Sheets is down).

    Returns {"fee", "group_name", "total", "entries": [{"index", "label",
    "amount", "months": 1}, ...]} with entries oldest first
    ("1-eski oy qarzi", "2-eski oy qarzi", ...).
    """
    fee = int(monthly_fee or 0)
    group = str(group_name or "").strip()
    if fee <= 0:
        try:
            fee, group = await lookup_student_group_fee(student_id, group)
        except Exception:
            logging.getLogger(__name__).exception(
                "Group fee lookup failed for %s; using the default fee", student_id
            )
            fee = _default_group_fee()
    parts = plan_debt_split(fee, total_amount, months)
    return {
        "fee": fee,
        "group_name": group,
        "total": sum(parts),
        "entries": [
            {"index": i, "label": f"{i}-eski oy qarzi", "amount": part, "months": 1}
            for i, part in enumerate(parts, start=1)
        ],
    }


def _split_part_label(label: str, idx: int, count: int) -> str:
    label = (label or "").strip()
    if count <= 1:
        return label
    return f"{label} ({idx}/{count})" if label else f"{idx}/{count}"


async def add_legacy_debts_split(
    student_id: str,
    cycle_label: str,
    total_amount: Optional[int] = None,
    months: Optional[int] = 1,
    lesson_dates: str = "",
    student_name: str = "",
    group_name: str = "",
    note: str = "",
    created_by: Optional[int] = None,
    monthly_fee: Optional[int] = None,
) -> list[dict[str, Any]]:
    """
    The ONLY way an old debt is created: it is split by the group's monthly
    fee into separate one-month rows (never one row with months > 1 or an
    amount above the fee) so FIFO closes them one by one ("1-eski oy",
    "2-eski oy" ...). ``total_amount`` empty -> ``months`` x fee.
    """
    plan = await split_debt_by_group_fee(
        student_id, total_amount, months, monthly_fee=monthly_fee, group_name=group_name
    )
    entries = plan["entries"]
    rows: list[dict[str, Any]] = []
    for entry in entries:
        rows.append(await add_legacy_debt(
            student_id,
            _split_part_label(cycle_label, entry["index"], len(entries)),
            entry["amount"],
            1,
            lesson_dates if entry["index"] == 1 else "",
            student_name,
            group_name,
            note,
            created_by,
        ))
    return rows


async def _sheet_fee_resolver() -> Any:
    """{student_id: fee} resolver built from ONE Sheets read of students + groups."""
    from app.debt_view import _group_fee_from_row
    from app.sheets import RESERVE_GROUP_NAME, get_sheets_manager

    sheets = get_sheets_manager()
    default_fee = _default_group_fee()
    groups = await asyncio.to_thread(sheets.get_all_groups)
    students = await asyncio.to_thread(sheets.get_all_students)
    fees = {
        str(g.get("Guruh_Nomi") or "").strip().lower(): _group_fee_from_row(g, default_fee)
        for g in groups
    }
    by_id = {str(s.get("Talaba_ID") or "").strip(): s for s in students}

    async def resolve(student_id: str, group_name: str) -> int:
        stu = by_id.get(str(student_id).strip()) or {}
        grp = str(stu.get("Guruh") or "").strip()
        if grp.lower() == str(RESERVE_GROUP_NAME).lower():
            grp = str(stu.get("Sobiq_Guruh") or "").strip()
        for name in (grp, group_name):
            fee = fees.get(str(name or "").strip().lower())
            if fee:
                return fee
        return default_fee

    return resolve


async def migrate_split_lumped_legacy_debts(fee_resolver: Any = None) -> dict[str, Any]:
    """
    Idempotent startup migration: every UNPAID legacy row with months > 1 or
    an amount above the student's group monthly fee is replaced atomically by
    its one-month rows (oldest = remainder, then N x fee), keeping its
    chronological place (same created_at; the first part keeps the row id).
    ``fee_resolver(student_id, group_name) -> fee`` defaults to a Sheets
    lookup; when Sheets cannot be read nothing is changed (retried next start).
    Returns {"rows": n_rows_split, "created": n_new_rows, "students": [ids]}.
    """
    log = logging.getLogger(__name__)
    out: dict[str, Any] = {"rows": 0, "created": 0, "students": []}
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM legacy_debts WHERE COALESCE(is_paid, 0) = 0 "
            "ORDER BY created_at ASC, id ASC;"
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    if not rows:
        return out
    if fee_resolver is None:
        try:
            fee_resolver = await _sheet_fee_resolver()
        except Exception:
            log.exception("Legacy debt split migration skipped: Sheets unavailable")
            return out
    touched: list[str] = []
    async with db_connect(DB_PATH) as db:
        try:
            await db.execute("BEGIN;")
            for row in rows:
                sid = str(row.get("student_id") or "").strip()
                fee = int(await fee_resolver(sid, str(row.get("group_name") or "")) or 0)
                amount = max(0, int(row.get("amount") or 0))
                months = max(1, int(row.get("months") or 1))
                if fee <= 0 or not (months > 1 or amount > fee):
                    continue
                parts = plan_debt_split(fee, amount) if amount > 0 else [fee] * months
                paid = max(0, int(row.get("paid_amount") or 0))
                base_label = str(row.get("cycle_label") or "").strip()
                for idx, part in enumerate(parts, start=1):
                    original, part_paid = part, 0
                    # A partly paid lump keeps its paid share on the oldest
                    # (remainder) month when it fits into one fee.
                    if idx == 1 and paid and part < fee and part + paid <= fee:
                        original, part_paid = part + paid, paid
                    label = _split_part_label(base_label, idx, len(parts))
                    if idx == 1:
                        await db.execute(
                            "UPDATE legacy_debts SET cycle_label = ?, months = 1, amount = ?, "
                            "original_amount = ?, paid_amount = ? WHERE id = ?;",
                            (label, part, original, part_paid, int(row["id"])),
                        )
                        continue
                    await db.execute(
                        """
                        INSERT INTO legacy_debts (
                            student_id, student_name, group_name, cycle_label,
                            lesson_dates, months, amount, note, is_paid, paid_at,
                            created_by, created_at, original_amount, paid_amount
                        )
                        VALUES (?, ?, ?, ?, '', 1, ?, ?, 0, '', ?, ?, ?, 0);
                        """,
                        (
                            sid, row.get("student_name") or "", row.get("group_name") or "",
                            label, part, row.get("note") or "", row.get("created_by"),
                            row.get("created_at") or now_tashkent().isoformat(), part,
                        ),
                    )
                    out["created"] += 1
                out["rows"] += 1
                if sid not in touched:
                    touched.append(sid)
            await db.commit()
        except Exception:
            await db.rollback()
            log.exception("Legacy debt split migration failed; rolled back")
            return {"rows": 0, "created": 0, "students": []}
    out["students"] = touched
    if out["rows"]:
        log.info(
            "Legacy debt split migration: %s lumped row(s) -> +%s month row(s) for %s student(s)",
            out["rows"], out["created"], len(touched),
        )
    return out


# ----------------------------------------------------------------------
# 💰 Single financial source of truth for student debts
# ----------------------------------------------------------------------
#
# Cycle months come from Baza_Talabalar.Qarzdor_Oylar (its cycle part: the
# titles / count maintained by the 1st-lesson charge and the payment code)
# + the cycle sheets (dates, prorated overrides, partial payments); old
# months come from SQLite legacy_debts. compute_* combine them exactly once
# (via app.debt_view.build_child_debt), and sync_student_debt_everywhere()
# mirrors the result back into the sheet as
# "<cycle part>; Avvalgi qarz: N oy" (see app.services.debt_raw).

_DEBT_CACHE_INVALIDATORS: list[Any] = []
_DEBT_SYNC_LOCKS: dict[str, asyncio.Lock] = {}


def register_debt_cache_invalidator(func: Any) -> None:
    """Handlers with their own in-memory debt views register a clear() here."""
    if func not in _DEBT_CACHE_INVALIDATORS:
        _DEBT_CACHE_INVALIDATORS.append(func)


def invalidate_debt_caches(sheets: Any = None) -> None:
    """Drops every Sheets / student / debtor cache so the next read is exact."""
    log = logging.getLogger(__name__)
    if sheets is not None:
        for name in ("invalidate_data_caches", "invalidate_all_caches", "_invalidate_students_cache"):
            fn = getattr(sheets, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    log.debug("Sheets cache invalidation %s failed", name, exc_info=True)
                break
    for func in list(_DEBT_CACHE_INVALIDATORS):
        try:
            func()
        except Exception:
            log.debug("Debt cache invalidator failed", exc_info=True)


def _summary_from_child(child: dict[str, Any]) -> dict[str, Any]:
    labels = [str(c.get("title") or "").strip() for c in child.get("cycles") or []]
    labels += [str(t).strip() for t in child.get("extra_titles") or []]
    total_amount = int(child.get("total_sum") or 0)
    return {
        "student_id": str(child.get("student_id") or ""),
        "name": str(child.get("name") or ""),
        "group": str(child.get("group") or ""),
        "fee": int(child.get("fee") or 0),
        "legacy_unpaid_months": int(child.get("legacy_months") or 0),
        "legacy_unpaid_amount": int(child.get("legacy_sum") or 0),
        "legacy_items": list(child.get("legacy") or []),
        "cycle_unpaid_months": int(child.get("current_months") or 0),
        "cycle_unpaid_amount": int(child.get("current_sum") or 0),
        "unpaid_cycle_labels": [x for x in labels if x],
        "cycle_paid_partial": int(child.get("paid_sum") or 0),
        "total_unpaid_months": int(child.get("total_months") or 0),
        "total_debt_amount": total_amount,
        "has_debt": total_amount > 0,
        "child": child,
    }


async def compute_debt_summaries(
    students: list[dict[str, Any]], sheets: Any = None
) -> dict[str, dict[str, Any]]:
    """{student_id: summary} for many students (one Sheets read per group)."""
    if not students:
        return {}
    from app.debt_view import compute_children_debts, load_group_fees

    if sheets is None:
        from app.sheets import get_sheets_manager

        sheets = get_sheets_manager()
    group_fees, default_fee = await load_group_fees(sheets)
    children = await compute_children_debts(sheets, students, group_fees, default_fee)
    return {c["student_id"]: _summary_from_child(c) for c in children}


async def compute_student_debt_summary(
    student_id: str, sheets: Any = None, student: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    """
    THE debt of one student, used by every screen, reminder, report and AI
    tool: {legacy_unpaid_months, legacy_unpaid_amount, cycle_unpaid_months,
    cycle_unpaid_amount, unpaid_cycle_labels, total_unpaid_months,
    total_debt_amount, ...}. No double counting: cycle months never include
    the old-debt token, old months always come from SQLite.
    """
    sid = str(student_id or "").strip()
    if sheets is None:
        from app.sheets import get_sheets_manager

        sheets = get_sheets_manager()
    if student is None:
        try:
            student = await sheets.a_get_student_by_id(sid)
        except Exception:
            logging.getLogger(__name__).exception("Student lookup failed for %s", sid)
            student = None
    stu = dict(student or {"Talaba_ID": sid})
    stu.setdefault("Talaba_ID", sid)
    summaries = await compute_debt_summaries([stu], sheets)
    return summaries.get(sid) or _summary_from_child({"student_id": sid})


async def _debt_raw_converted(student_id: str) -> bool:
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM debt_raw_conversion WHERE student_id = ?;", (str(student_id),)
        ) as cur:
            return await cur.fetchone() is not None


async def _mark_debt_raw_converted(student_ids: list[str]) -> None:
    if not student_ids:
        return
    stamp = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        await db.executemany(
            "INSERT OR IGNORE INTO debt_raw_conversion (student_id, converted_at) VALUES (?, ?);",
            [(str(s), stamp) for s in student_ids],
        )
        await db.commit()


def desired_debt_raw(
    current_raw: Any,
    legacy_unpaid_months: int,
    *,
    converted: bool = True,
    legacy_total_months: int = 0,
    verified_cycle_months: Optional[int] = None,
) -> str:
    """
    The Qarzdor_Oylar value a student must have: the current cycle part +
    "Avvalgi qarz: N oy". One-time conversion of pre-token data
    (``converted`` False): a bare month count above the real unpaid cycles
    already held the old months by hand, so that excess (at most the old
    months ever recorded) leaves the cycle part instead of being billed twice.
    """
    from app.services import debt_raw

    part, token_months = debt_raw.split_debt_raw(current_raw)
    if (
        not converted
        and token_months == 0
        and part.isdigit()
        and verified_cycle_months is not None
        and legacy_total_months > 0
    ):
        excess = int(part) - max(0, int(verified_cycle_months))
        if excess > 0:
            part = str(int(part) - min(excess, int(legacy_total_months)))
    return debt_raw.compose_debt_raw(part, legacy_unpaid_months)


def _normalized_debt_raw(raw: Any) -> str:
    from app.services import debt_raw

    part, token_months = debt_raw.split_debt_raw(raw)
    return debt_raw.compose_debt_raw(part, token_months)


async def _verified_unpaid_cycles(sheets: Any, student: dict[str, Any]) -> Optional[int]:
    """Unpaid started cycles in the cycle sheets (🗄 Zaxira -> previous group)."""
    from app.sheets import RESERVE_GROUP_NAME

    probe = dict(student)
    if str(probe.get("Guruh") or "").strip().lower() == RESERVE_GROUP_NAME.lower():
        probe["Guruh"] = str(probe.get("Sobiq_Guruh") or "").strip()
    try:
        found = await asyncio.to_thread(sheets.get_unpaid_cycles_for_students, [probe])
    except Exception:
        logging.getLogger(__name__).exception(
            "Unpaid cycle check failed for %s", student.get("Talaba_ID")
        )
        return None
    return len(found.get(str(student.get("Talaba_ID") or "").strip()) or [])


async def _write_debt_raw(sheets: Any, student_id: str, value: str, attempts: int = 3) -> bool:
    log = logging.getLogger(__name__)
    for attempt in range(1, attempts + 1):
        try:
            ok = await asyncio.to_thread(sheets.update_student, student_id, {"Qarzdor_Oylar": value})
            if ok:
                return True
        except Exception:
            log.warning(
                "Qarzdor_Oylar write failed for %s (attempt %s/%s)",
                student_id, attempt, attempts, exc_info=True,
            )
        if attempt < attempts:
            await asyncio.sleep(0.5 * attempt)
    return False


async def sync_student_debt_everywhere(
    student_id: str, sheets: Any = None, reason: str = ""
) -> dict[str, Any]:
    """
    Mandatory post-mutation hook (any payment / old-debt / new-month change):
    recomputes the canonical summary, writes Baza_Talabalar.Qarzdor_Oylar
    (cycle part + "Avvalgi qarz: N oy", total = total_unpaid_months) with
    retries, and clears every Sheets / student / debtor cache so the next
    read anywhere shows the new balance. Never raises.
    """
    log = logging.getLogger(__name__)
    sid = str(student_id or "").strip()
    if not sid:
        return {}
    lock = _DEBT_SYNC_LOCKS.setdefault(sid, asyncio.Lock())
    async with lock:
        try:
            if sheets is None:
                from app.sheets import get_sheets_manager

                sheets = get_sheets_manager()
            invalidate_debt_caches(sheets)
            student = await sheets.a_get_student_by_id(sid)
            unpaid_rows = await get_legacy_debts(sid)
            legacy_months = sum(max(1, int(r.get("months") or 1)) for r in unpaid_rows)
            written = False
            if student:
                current = str(student.get("Qarzdor_Oylar") or "").strip()
                converted = await _debt_raw_converted(sid)
                verified: Optional[int] = None
                legacy_total = 0
                if not converted:
                    all_rows = await get_legacy_debts(sid, include_paid=True)
                    legacy_total = sum(max(1, int(r.get("months") or 1)) for r in all_rows)
                    from app.services import debt_raw

                    needs_check = (
                        legacy_total > 0
                        and debt_raw.cycle_raw(current).isdigit()
                        and debt_raw.legacy_months_in(current) == 0
                    )
                    if needs_check:
                        verified = await _verified_unpaid_cycles(sheets, student)
                        if verified is None:
                            # Cannot tell hand-entered old months from real cycle
                            # months yet: leave the cell, retry on the next sync.
                            invalidate_debt_caches(sheets)
                            return await compute_student_debt_summary(
                                sid, sheets=sheets, student=student
                            )
                desired = desired_debt_raw(
                    current, legacy_months, converted=converted,
                    legacy_total_months=legacy_total, verified_cycle_months=verified,
                )
                if desired != _normalized_debt_raw(current):
                    written = await _write_debt_raw(sheets, sid, desired)
                    if written:
                        student = dict(student)
                        student["Qarzdor_Oylar"] = desired
                        log.info(
                            "[DEBT_SYNC] %s Qarzdor_Oylar %r -> %r (%s)",
                            sid, current, desired, reason or "sync",
                        )
                if not converted and (written or desired == _normalized_debt_raw(current)):
                    await _mark_debt_raw_converted([sid])
            invalidate_debt_caches(sheets)
            summary = await compute_student_debt_summary(sid, sheets=sheets, student=student)
            summary["sheet_updated"] = written
            summary["sheet_value"] = str((student or {}).get("Qarzdor_Oylar") or "")
            return summary
        except Exception:
            log.exception("[DEBT_SYNC] failed for %s (%s)", sid, reason)
            return {}


async def sync_students_debt_batch(
    student_ids: list[str], sheets: Any = None, reason: str = ""
) -> int:
    """
    The same hook for many students at once (a whole group charged on its
    1st lesson): one fresh read, only mismatching Qarzdor_Oylar cells are
    written, caches cleared. Returns the number of cells written.
    """
    ids = [str(s).strip() for s in student_ids or [] if str(s).strip()]
    if not ids:
        return 0
    log = logging.getLogger(__name__)
    if sheets is None:
        from app.sheets import get_sheets_manager

        sheets = get_sheets_manager()
    written = 0
    try:
        invalidate_debt_caches(sheets)
        students = await asyncio.to_thread(sheets.get_all_students)
        by_id = {str(s.get("Talaba_ID") or "").strip(): s for s in students}
        unpaid_map = await get_unpaid_legacy_debts_map(ids)
        for sid in ids:
            stu = by_id.get(sid)
            if not stu:
                continue
            if not await _debt_raw_converted(sid) and await get_legacy_debts(sid, include_paid=True):
                await sync_student_debt_everywhere(sid, sheets=sheets, reason=reason)
                continue
            current = str(stu.get("Qarzdor_Oylar") or "").strip()
            months = sum(max(1, int(r.get("months") or 1)) for r in unpaid_map.get(sid, []))
            desired = desired_debt_raw(current, months)
            if desired != _normalized_debt_raw(current) and await _write_debt_raw(sheets, sid, desired):
                written += 1
                log.info("[DEBT_SYNC] %s Qarzdor_Oylar %r -> %r (%s)", sid, current, desired, reason)
    except Exception:
        log.exception("[DEBT_SYNC] batch failed (%s)", reason)
    finally:
        invalidate_debt_caches(sheets)
    return written


async def reconcile_all_student_debts(sheets: Any = None) -> dict[str, Any]:
    """
    Idempotent startup pass: every student's Qarzdor_Oylar is brought in line
    with the canonical summary (old-debt token = unpaid SQLite months; a
    hand-entered bare count that already held those old months is converted
    once). Clears all caches. Returns {"checked", "updated", "students"}.
    """
    log = logging.getLogger(__name__)
    out: dict[str, Any] = {"checked": 0, "updated": 0, "students": []}
    if sheets is None:
        from app.sheets import get_sheets_manager

        sheets = get_sheets_manager()
    from app.services import debt_raw

    invalidate_debt_caches(sheets)
    students = await asyncio.to_thread(sheets.get_all_students)
    unpaid_map = await get_unpaid_legacy_debts_map()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT student_id, months FROM legacy_debts;") as cur:
            all_rows = [dict(r) for r in await cur.fetchall()]
        async with db.execute("SELECT student_id FROM debt_raw_conversion;") as cur:
            converted_ids = {str(r[0]) for r in await cur.fetchall()}
    legacy_total: dict[str, int] = {}
    for row in all_rows:
        key = str(row.get("student_id") or "").strip()
        legacy_total[key] = legacy_total.get(key, 0) + max(1, int(row.get("months") or 1))

    newly_converted: list[str] = []
    for stu in students:
        sid = str(stu.get("Talaba_ID") or "").strip()
        if not sid:
            continue
        out["checked"] += 1
        current = str(stu.get("Qarzdor_Oylar") or "").strip()
        legacy_months = sum(max(1, int(r.get("months") or 1)) for r in unpaid_map.get(sid, []))
        converted = sid in converted_ids
        verified: Optional[int] = None
        if (
            not converted
            and legacy_total.get(sid)
            and debt_raw.cycle_raw(current).isdigit()
            and debt_raw.legacy_months_in(current) == 0
        ):
            verified = await _verified_unpaid_cycles(sheets, stu)
            if verified is None:
                continue  # cycle sheets unreadable: try again next start
        desired = desired_debt_raw(
            current, legacy_months, converted=converted,
            legacy_total_months=legacy_total.get(sid, 0), verified_cycle_months=verified,
        )
        if desired != _normalized_debt_raw(current):
            if not await _write_debt_raw(sheets, sid, desired):
                continue
            out["updated"] += 1
            out["students"].append(sid)
            log.info("[DEBT_RECONCILE] %s Qarzdor_Oylar %r -> %r", sid, current, desired)
        if not converted:
            newly_converted.append(sid)
    await _mark_debt_raw_converted(newly_converted)
    invalidate_debt_caches(sheets)
    log.info(
        "[DEBT_RECONCILE] checked %s student(s), updated %s", out["checked"], out["updated"]
    )
    return out


# ----------------------------------------------------------------------
# 📅 Lesson period spans (cycles, old debts, payments), new-cycle
#    announcements and payment-revert notice prompts
# ----------------------------------------------------------------------

_PERIOD_COLUMNS = ("period_start_date", "period_end_date", "spanned_months_label")
_PERIOD_SCHEMA_READY: set[str] = set()
_LEDGER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("kind", "TEXT NOT NULL DEFAULT ''"),  # "" payment/revert, waive, waive_revert, revert
    ("cycle_title", "TEXT NOT NULL DEFAULT ''"),
    ("due_amount", "INTEGER NOT NULL DEFAULT 0"),  # the month's full price when paid
    ("op_id", "TEXT NOT NULL DEFAULT ''"),  # rows of one payment share it
    ("receipt_id", "INTEGER NOT NULL DEFAULT 0"),
    ("reverted_at", "TEXT NOT NULL DEFAULT ''"),
    ("reverted_by", "TEXT NOT NULL DEFAULT ''"),
)


async def _migrate_period_span_schema(db: aiosqlite.Connection) -> None:
    """Idempotent: period_* columns on legacy_debts / payment_history (safe
    ALTER TABLE) + cycle_periods, cycle_start_announcements and
    revert_notice_prompts tables."""
    if str(DB_PATH) in _PERIOD_SCHEMA_READY:
        return
    for table in ("legacy_debts", "payment_history"):
        async with db.execute(f"PRAGMA table_info({table});") as cur:
            cols = {r[1] for r in await cur.fetchall()}
        if not cols:
            continue
        for col in _PERIOD_COLUMNS:
            if col not in cols:
                await db.execute(
                    f"ALTER TABLE {table} ADD COLUMN {col} TEXT NOT NULL DEFAULT '';"
                )
        if table == "payment_history" and "legacy_debt_id" not in cols:
            # 🔗 The old-debt row a ledger entry settled (0 = not an old debt):
            # dates entered later re-label the entry ("Avvalgi qarz" -> months).
            await db.execute(
                "ALTER TABLE payment_history ADD COLUMN legacy_debt_id INTEGER NOT NULL DEFAULT 0;"
            )
        if table == "payment_history":
            # ↩️ What the row paid, so it can be cancelled on its own.
            for col, spec in _LEDGER_COLUMNS:
                if col not in cols:
                    await db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {spec};")
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS cycle_periods (
            group_key TEXT NOT NULL,
            cycle_title TEXT NOT NULL,
            group_name TEXT NOT NULL DEFAULT '',
            cycle_number INTEGER NOT NULL DEFAULT 0,
            lesson_count INTEGER NOT NULL DEFAULT 0,
            period_start_date TEXT NOT NULL DEFAULT '',
            period_end_date TEXT NOT NULL DEFAULT '',
            spanned_months_label TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (group_key, cycle_title)
        );
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS cycle_start_announcements (
            group_key TEXT NOT NULL,
            cycle_year INTEGER NOT NULL DEFAULT 0,
            cycle_number INTEGER NOT NULL,
            cycle_title TEXT NOT NULL DEFAULT '',
            announced_at TEXT NOT NULL,
            PRIMARY KEY (group_key, cycle_year, cycle_number)
        );
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS revert_notice_prompts (
            token TEXT PRIMARY KEY,
            actor_id INTEGER NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            resolved_at TEXT NOT NULL DEFAULT ''
        );
        """
    )
    await db.commit()
    _PERIOD_SCHEMA_READY.add(str(DB_PATH))


async def ensure_period_span_schema() -> None:
    async with db_connect(DB_PATH) as db:
        await _migrate_period_span_schema(db)


async def set_legacy_debt_period(
    debt_id: int, period_start_date: str, period_end_date: str, spanned_months_label: str
) -> Optional[dict[str, Any]]:
    """Stores the exact DD.MM.YYYY range + spanned month(s) of one old-debt month."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _migrate_period_span_schema(db)
        await db.execute(
            "UPDATE legacy_debts SET period_start_date = ?, period_end_date = ?, "
            "spanned_months_label = ? WHERE id = ?;",
            (
                (period_start_date or "").strip(),
                (period_end_date or "").strip(),
                (spanned_months_label or "").strip(),
                int(debt_id),
            ),
        )
        await db.commit()
        async with db.execute("SELECT * FROM legacy_debts WHERE id = ?;", (int(debt_id),)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def upsert_cycle_period(
    group_name: str,
    cycle_title: str,
    period_start_date: str,
    period_end_date: str,
    spanned_months_label: str,
    cycle_number: int = 0,
    lesson_count: int = 0,
) -> None:
    """Active cycle record: exact lesson range + spanned month(s) of a cycle."""
    key = str(group_name or "").strip().lower()
    title = str(cycle_title or "").strip()
    if not key or not title:
        return
    async with db_connect(DB_PATH) as db:
        await _migrate_period_span_schema(db)
        await db.execute(
            """
            INSERT INTO cycle_periods (
                group_key, cycle_title, group_name, cycle_number, lesson_count,
                period_start_date, period_end_date, spanned_months_label, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(group_key, cycle_title) DO UPDATE SET
                group_name = excluded.group_name,
                cycle_number = excluded.cycle_number,
                lesson_count = excluded.lesson_count,
                period_start_date = excluded.period_start_date,
                period_end_date = excluded.period_end_date,
                spanned_months_label = excluded.spanned_months_label,
                updated_at = excluded.updated_at;
            """,
            (
                key, title, str(group_name or "").strip(), int(cycle_number or 0),
                int(lesson_count or 0), (period_start_date or "").strip(),
                (period_end_date or "").strip(), (spanned_months_label or "").strip(),
                now_tashkent().isoformat(),
            ),
        )
        await db.commit()


async def get_cycle_period(group_name: str, cycle_title: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _migrate_period_span_schema(db)
        async with db.execute(
            "SELECT * FROM cycle_periods WHERE group_key = ? AND cycle_title = ?;",
            (str(group_name or "").strip().lower(), str(cycle_title or "").strip()),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def claim_cycle_start_announcement(
    group_name: str, cycle_number: int, cycle_title: str = "", cycle_year: int = 0
) -> bool:
    """True exactly once per (group, year, cycle number): re-saved attendance
    or a second trigger never announces the same new month twice (cycle
    numbers restart every year, so the year is part of the key)."""
    key = str(group_name or "").strip().lower()
    if not key:
        return False
    year = int(cycle_year or 0)
    if not year:
        m = re.search(r"(20\d{2})", str(cycle_title or ""))
        year = int(m.group(1)) if m else now_tashkent().year
    async with db_connect(DB_PATH) as db:
        await _migrate_period_span_schema(db)
        cur = await db.execute(
            "INSERT OR IGNORE INTO cycle_start_announcements "
            "(group_key, cycle_year, cycle_number, cycle_title, announced_at) VALUES (?, ?, ?, ?, ?);",
            (key, year, int(cycle_number or 0), str(cycle_title or "").strip(), now_tashkent().isoformat()),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


async def create_revert_notice_prompt(actor_id: int, payload: dict[str, Any]) -> str:
    """Stores what a reverted payment's notice would say; returns its token."""
    import secrets

    token = secrets.token_hex(6)
    async with db_connect(DB_PATH) as db:
        await _migrate_period_span_schema(db)
        await db.execute(
            "INSERT INTO revert_notice_prompts (token, actor_id, payload, status, created_at) "
            "VALUES (?, ?, ?, 'pending', ?);",
            (token, int(actor_id), json.dumps(payload, ensure_ascii=False, default=str),
             now_tashkent().isoformat()),
        )
        await db.commit()
    return token


async def resolve_revert_notice_prompt(token: str, decision: str) -> Optional[dict[str, Any]]:
    """Atomically resolves a pending prompt ('sent' / 'silent'). Returns
    {"actor_id", "payload"} for the single winning click, None otherwise."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _migrate_period_span_schema(db)
        cur = await db.execute(
            "UPDATE revert_notice_prompts SET status = ?, resolved_at = ? "
            "WHERE token = ? AND status = 'pending';",
            (decision, now_tashkent().isoformat(), str(token)),
        )
        await db.commit()
        if (cur.rowcount or 0) <= 0:
            return None
        async with db.execute(
            "SELECT actor_id, payload FROM revert_notice_prompts WHERE token = ?;", (str(token),)
        ) as c2:
            row = await c2.fetchone()
    if not row:
        return None
    try:
        payload = json.loads(row["payload"])
    except Exception:
        payload = {}
    return {"actor_id": int(row["actor_id"]), "payload": payload}


async def get_revert_notice_prompt(token: str) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _migrate_period_span_schema(db)
        async with db.execute(
            "SELECT * FROM revert_notice_prompts WHERE token = ?;", (str(token),)
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


# ----------------------------------------------------------------------
# 📜 Payment history ledger
# ----------------------------------------------------------------------

PAYMENT_HISTORY_FMT = "%d.%m.%Y %H:%M"


async def add_payment_history(
    student_id: str,
    amount: int,
    target_period_label: str,
    confirmed_by_name: str = "",
    confirmed_by_role: str = "",
    student_name: str = "",
    group_name: str = "",
    confirmed_at: Optional[datetime] = None,
    period_start_date: str = "",
    period_end_date: str = "",
    spanned_months_label: str = "",
    legacy_debt_id: int = 0,
    kind: str = "",
    cycle_title: str = "",
    due_amount: int = 0,
    op_id: str = "",
    receipt_id: int = 0,
) -> dict[str, Any]:
    """Appends one ledger row; confirmed_at is DD.MM.YYYY HH:MM (Asia/Tashkent).
    period_* = the exact lesson range (DD.MM.YYYY) the payment covers;
    legacy_debt_id = the old-debt row it settled (0 = none)."""
    when = to_tashkent(confirmed_at) if confirmed_at else now_tashkent()
    stamp = when.strftime(PAYMENT_HISTORY_FMT)
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _migrate_period_span_schema(db)
        cursor = await db.execute(
            """
            INSERT INTO payment_history (
                student_id, student_name, group_name, amount, target_period_label,
                confirmed_at, confirmed_by_name, confirmed_by_role, created_ts,
                period_start_date, period_end_date, spanned_months_label, legacy_debt_id,
                kind, cycle_title, due_amount, op_id, receipt_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                str(student_id).strip(),
                (student_name or "").strip(),
                (group_name or "").strip(),
                int(amount or 0),
                (target_period_label or "").strip(),
                stamp,
                (confirmed_by_name or "").strip(),
                (confirmed_by_role or "").strip(),
                when.isoformat(),
                (period_start_date or "").strip(),
                (period_end_date or "").strip(),
                (spanned_months_label or "").strip(),
                int(legacy_debt_id or 0),
                str(kind or ""),
                str(cycle_title or "").strip(),
                int(due_amount or 0),
                str(op_id or ""),
                int(receipt_id or 0),
            ),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM payment_history WHERE id = ?;", (cursor.lastrowid,)
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else {}


async def list_payment_history(
    student_id: str, limit: Optional[int] = None, offset: int = 0
) -> list[dict[str, Any]]:
    """Chronological (oldest first) ledger rows of one student."""
    sql = "SELECT * FROM payment_history WHERE student_id = ? ORDER BY created_ts ASC, id ASC"
    params: list[Any] = [str(student_id).strip()]
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params += [int(limit), max(0, int(offset))]
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql + ";", params) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def mark_payment_rows_reverted(
    student_id: str,
    actor_name: str,
    *,
    row_ids: Optional[list[int]] = None,
    cycle_title: str = "",
    legacy_debt_id: int = 0,
) -> int:
    """Stamps who cancelled the payment rows and when (nothing is deleted):
    the given rows, or every row of one month / one old-debt row. Returns how
    much of them was a closed debt, not money."""
    if row_ids is not None:
        if not row_ids:
            return 0
        where = "id IN (%s)" % ",".join("?" for _ in row_ids)
        args: list[Any] = [int(i) for i in row_ids]
    elif cycle_title:
        where, args = "cycle_title = ?", [str(cycle_title).strip()]
    elif legacy_debt_id:
        where, args = "legacy_debt_id = ?", [int(legacy_debt_id)]
    else:
        return 0
    where = f"student_id = ? AND reverted_at = '' AND amount > 0 AND {where}"
    args = [str(student_id).strip(), *args]
    async with db_connect(DB_PATH) as db:
        await _migrate_period_span_schema(db)
        async with db.execute(
            f"SELECT COALESCE(SUM(amount), 0) FROM payment_history WHERE kind = 'waive' AND {where};", args
        ) as cur:
            waived = int((await cur.fetchone())[0])
        await db.execute(
            f"UPDATE payment_history SET reverted_at = ?, reverted_by = ? WHERE {where};",
            [now_tashkent().isoformat(), (actor_name or "").strip(), *args],
        )
        await db.commit()
    return waived


async def reverse_legacy_debt_payment(debt_id: int, amount: int) -> Optional[dict[str, Any]]:
    """Gives ``amount`` of a paid / partly paid old month back to the debt."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE;")
        async with db.execute("SELECT * FROM legacy_debts WHERE id = ?;", (int(debt_id),)) as cur:
            row = await cur.fetchone()
        if not row:
            await db.rollback()
            return None
        is_paid = bool(int(row["is_paid"] or 0))
        original = int(row["original_amount"] or 0) or int(row["amount"] or 0)
        paid = int(row["paid_amount"] or 0) or (original if is_paid else 0)
        back = min(max(0, int(amount or 0)), paid)
        remaining = (0 if is_paid else int(row["amount"] or 0)) + back
        await db.execute(
            "UPDATE legacy_debts SET is_paid = 0, paid_at = '', amount = ?, original_amount = ?, "
            "paid_amount = ? WHERE id = ?;",
            (remaining, original, paid - back, int(debt_id)),
        )
        await db.commit()
        async with db.execute("SELECT * FROM legacy_debts WHERE id = ?;", (int(debt_id),)) as cur:
            return dict(await cur.fetchone())


async def list_confirmed_receipts(student_id: str) -> list[dict[str, Any]]:
    """Confirmed receipts that paid (or credited advance to) this student."""
    sid = str(student_id or "").strip()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_receipt_tables(db)
        async with db.execute(
            "SELECT * FROM payment_receipts WHERE status = 'confirmed' AND "
            "(student_id = ? OR instr(COALESCE(children, ''), ?) > 0) ORDER BY id;",
            (sid, f'"{sid}"'),
        ) as cur:
            return [row for r in await cur.fetchall() if (row := _receipt_row(r))]


async def list_recent_payments(limit: int = 5000) -> list[dict[str, Any]]:
    """The newest money rows of everybody (newest first); debts an Admin closed
    without money (kind "waive") are not payments."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _migrate_period_span_schema(db)
        async with db.execute(
            "SELECT * FROM payment_history WHERE kind NOT IN ('waive', 'waive_revert') "
            "ORDER BY created_ts DESC, id DESC LIMIT ?;", (int(limit),)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def list_legacy_payment_history(debt_id: int) -> list[dict[str, Any]]:
    """Ledger rows linked to one old-debt row (payments and reverts)."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _migrate_period_span_schema(db)
        async with db.execute(
            "SELECT * FROM payment_history WHERE legacy_debt_id = ? ORDER BY created_ts ASC, id ASC;",
            (int(debt_id),),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def update_payment_history_period(
    history_id: int,
    target_period_label: str,
    period_start_date: str,
    period_end_date: str,
    spanned_months_label: str,
    legacy_debt_id: Optional[int] = None,
) -> None:
    """Re-labels one ledger row (e.g. old-debt dates entered after payment)."""
    sql = (
        "UPDATE payment_history SET target_period_label = ?, period_start_date = ?, "
        "period_end_date = ?, spanned_months_label = ?"
    )
    params: list[Any] = [
        (target_period_label or "").strip(),
        (period_start_date or "").strip(),
        (period_end_date or "").strip(),
        (spanned_months_label or "").strip(),
    ]
    if legacy_debt_id is not None:
        sql += ", legacy_debt_id = ?"
        params.append(int(legacy_debt_id))
    async with db_connect(DB_PATH) as db:
        await _migrate_period_span_schema(db)
        await db.execute(sql + " WHERE id = ?;", params + [int(history_id)])
        await db.commit()


async def count_payment_history(student_id: str) -> int:
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM payment_history WHERE student_id = ?;",
            (str(student_id).strip(),),
        ) as cur:
            row = await cur.fetchone()
    return int(row[0]) if row else 0


# ----------------------------------------------------------------------
# 🔗 Ota–Bola family links
# ----------------------------------------------------------------------


async def add_family_link(
    student_id: str,
    target_telegram_id: int,
    relation_key: str,
    relation_label: str = "",
    student_name: str = "",
    group_name: str = "",
    created_by: Optional[int] = None,
) -> dict[str, Any]:
    """Creates (or re-labels) the link student → bot user."""
    sid = str(student_id).strip()
    tid = int(target_telegram_id)
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute(
            """
            INSERT INTO student_family_links (
                student_id, student_name, group_name, target_telegram_id,
                relation_key, relation_label, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(student_id, target_telegram_id) DO UPDATE SET
                relation_key = excluded.relation_key,
                relation_label = excluded.relation_label,
                student_name = CASE WHEN excluded.student_name != ''
                    THEN excluded.student_name ELSE student_name END,
                group_name = CASE WHEN excluded.group_name != ''
                    THEN excluded.group_name ELSE group_name END;
            """,
            (
                sid, (student_name or "").strip(), (group_name or "").strip(), tid,
                (relation_key or "other").strip(), (relation_label or "").strip(),
                created_by, now_tashkent().isoformat(),
            ),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM student_family_links WHERE student_id = ? AND target_telegram_id = ?;",
            (sid, tid),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else {}


async def get_family_link(link_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM student_family_links WHERE id = ?;", (int(link_id),)
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_family_links_for_student(student_id: str) -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM student_family_links WHERE student_id = ? ORDER BY id ASC;",
            (str(student_id).strip(),),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def list_family_link_pairs(relations: tuple[str, ...]) -> list[tuple[str, int]]:
    """(student ID, linked Telegram account) of the given relations."""
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            f"SELECT student_id, target_telegram_id FROM student_family_links "
            f"WHERE relation_key IN ({', '.join('?' * len(relations))});",
            tuple(relations),
        ) as cur:
            return [(str(sid or "").strip(), int(target or 0)) for sid, target in await cur.fetchall()]


async def get_family_links_for_target(target_telegram_id: int) -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM student_family_links WHERE target_telegram_id = ? ORDER BY id ASC;",
            (int(target_telegram_id),),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def update_family_link_relation(
    link_id: int, relation_key: str, relation_label: str = ""
) -> bool:
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE student_family_links SET relation_key = ?, relation_label = ? WHERE id = ?;",
            ((relation_key or "other").strip(), (relation_label or "").strip(), int(link_id)),
        )
        await db.commit()
        return cursor.rowcount > 0


async def delete_family_link(link_id: int) -> bool:
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM student_family_links WHERE id = ?;", (int(link_id),)
        )
        await db.commit()
        return cursor.rowcount > 0


async def update_legacy_debt(debt_id: int, **fields: Any) -> bool:
    """Edits cycle_label / lesson_dates / months / amount / note of a legacy debt."""
    allowed = {"cycle_label", "lesson_dates", "months", "amount", "note"}
    clean = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not clean:
        return False
    if "months" in clean:
        clean["months"] = max(1, int(clean["months"]))
    if "amount" in clean:
        clean["amount"] = max(0, int(clean["amount"]))
    assignments = ", ".join(f"{k} = ?" for k in clean)
    values = list(clean.values())
    if "amount" in clean:
        # A manual edit sets a fresh remaining amount: keep the original in step.
        assignments += ", original_amount = ? + COALESCE(paid_amount, 0)"
        values.append(clean["amount"])
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            f"UPDATE legacy_debts SET {assignments} WHERE id = ?;",
            (*values, int(debt_id)),
        )
        await db.commit()
        return cursor.rowcount > 0


async def delete_lead(lead_id: int) -> bool:
    """Removes a lead (and its admin message copies) from SQLite."""
    async with db_connect(DB_PATH) as db:
        try:
            await db.execute("DELETE FROM lead_admin_messages WHERE lead_id = ?;", (int(lead_id),))
        except Exception:
            pass
        cursor = await db.execute("DELETE FROM leads WHERE id = ?;", (int(lead_id),))
        await db.commit()
        return cursor.rowcount > 0


async def delete_legacy_debt(debt_id: int) -> bool:
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM legacy_debts WHERE id = ?;", (int(debt_id),)
        )
        await db.commit()
        return cursor.rowcount > 0


async def update_legacy_debts_student_name(student_id: str, new_name: str) -> None:
    async with db_connect(DB_PATH) as db:
        await db.execute(
            "UPDATE legacy_debts SET student_name = ? WHERE student_id = ?;",
            ((new_name or "").strip(), str(student_id).strip()),
        )
        await db.commit()


# ----------------------------------------------------------------------
# Courses catalog CRUD (guest menu)
# ----------------------------------------------------------------------


async def get_courses(active_only: bool = True) -> list[dict[str, Any]]:
    sql = "SELECT * FROM courses"
    if active_only:
        sql += " WHERE COALESCE(is_active, 1) = 1"
    sql += " ORDER BY sort_order ASC, id ASC;"
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_course(course_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM courses WHERE id = ?;", (int(course_id),)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def add_course(
    name: str,
    description: str = "",
    price: int = 0,
    duration: str = "",
    schedule: str = "",
) -> dict[str, Any]:
    created_at = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT COALESCE(MAX(sort_order), 0) FROM courses;"
        ) as cur:
            max_row = await cur.fetchone()
        next_order = int(max_row[0] or 0) + 1 if max_row else 1
        cursor = await db.execute(
            """
            INSERT INTO courses (
                name, description, price, duration, schedule,
                is_active, sort_order, created_at
            )
            VALUES (?, ?, ?, ?, ?, 1, ?, ?);
            """,
            (
                (name or "").strip(),
                (description or "").strip(),
                max(0, _clean_int(price)),
                (duration or "").strip(),
                (schedule or "").strip(),
                next_order,
                created_at,
            ),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM courses WHERE id = ?;", (cursor.lastrowid,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {}


_COURSE_EDITABLE_FIELDS = {"name", "description", "price", "duration", "schedule", "is_active"}


async def update_course(course_id: int, updates: dict[str, Any]) -> bool:
    clean: dict[str, Any] = {}
    for key, val in (updates or {}).items():
        if key not in _COURSE_EDITABLE_FIELDS:
            continue
        if key in {"price", "is_active"}:
            clean[key] = max(0, _clean_int(val))
        else:
            clean[key] = str(val or "").strip()
    if not clean:
        return False
    set_sql = ", ".join(f"{k} = ?" for k in clean)
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            f"UPDATE courses SET {set_sql} WHERE id = ?;",
            (*clean.values(), int(course_id)),
        )
        await db.commit()
        return cursor.rowcount > 0


async def delete_course(course_id: int) -> bool:
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM courses WHERE id = ?;", (int(course_id),)
        )
        await db.commit()
        return cursor.rowcount > 0


# ----------------------------------------------------------------------
# Leads CRUD (guest enrollment requests)
# ----------------------------------------------------------------------


async def create_lead(
    telegram_id: int,
    full_name: str,
    phone: str,
    course_id: Optional[int],
    course_name: str,
    username: str = "",
    lang: str = "latn",
    sheet_max_id: int = 0,
) -> dict[str, Any]:
    """
    Inserts a lead with a strictly sequential id.

    Numbering rule: when BOTH SQLite `leads` and the Qiziquvchilar_Lidlar sheet
    (reported via ``sheet_max_id``) are empty, the AUTOINCREMENT counter in
    `sqlite_sequence` is reset and the lead gets id 1; otherwise the id is
    max(existing ids in both places) + 1, so a drifted counter never skips numbers.
    """
    created_at = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT COALESCE(MAX(id), 0) FROM leads;") as cur:
            row = await cur.fetchone()
            db_max_id = int(row[0] or 0) if row else 0
        sheet_max = max(0, int(sheet_max_id or 0))
        if db_max_id == 0 and sheet_max == 0:
            await db.execute("UPDATE sqlite_sequence SET seq = 0 WHERE name = 'leads';")
            new_id = 1
        else:
            new_id = max(db_max_id, sheet_max) + 1
        cursor = await db.execute(
            """
            INSERT INTO leads (
                id, telegram_id, username, full_name, phone, course_id, course_name,
                lang, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'new', ?);
            """,
            (
                new_id,
                int(telegram_id),
                (username or "").strip().lstrip("@"),
                (full_name or "").strip(),
                (phone or "").strip(),
                course_id,
                (course_name or "").strip(),
                lang if lang in VALID_LANGS else "latn",
                created_at,
            ),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM leads WHERE id = ?;", (cursor.lastrowid,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {}


async def sync_leads_with_sheet(
    sheet_chat_ids: set[str], grace_seconds: int = 120
) -> int:
    """
    Removes stale SQLite leads whose chat id no longer appears in the
    Qiziquvchilar_Lidlar sheet (an admin deleted the row there), so that account
    may submit a new application. Leads younger than ``grace_seconds`` are kept
    (the sheet append may still be in flight). Returns the number removed.
    """
    removed = 0
    now = now_tashkent()
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT id, telegram_id, created_at FROM leads;"
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        stale_ids: list[int] = []
        for r in rows:
            if str(r["telegram_id"]) in sheet_chat_ids:
                continue
            created = to_tashkent(r.get("created_at"))
            if created is not None and (now - created).total_seconds() < grace_seconds:
                continue
            stale_ids.append(int(r["id"]))
        for lead_id in stale_ids:
            await db.execute(
                "DELETE FROM lead_admin_messages WHERE lead_id = ?;", (lead_id,)
            )
            await db.execute("DELETE FROM leads WHERE id = ?;", (lead_id,))
            removed += 1
        if removed:
            await db.commit()
    return removed


async def get_recent_leads(limit: int = 20) -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM leads ORDER BY id DESC LIMIT ?;", (int(limit),)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def update_lead_status(lead_id: int, status: str) -> bool:
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE leads SET status = ? WHERE id = ?;",
            ((status or "new").strip(), int(lead_id)),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_lead(lead_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM leads WHERE id = ?;", (int(lead_id),)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_lead_by_telegram_id(telegram_id: int) -> Optional[dict[str, Any]]:
    """
    The account's application (1 chat_id = max 1 lead). If legacy duplicates exist,
    a contacted one wins over a pending one, then the newest.
    """
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT * FROM leads WHERE telegram_id = ?
            ORDER BY CASE WHEN status = 'contacted' THEN 0 ELSE 1 END, id DESC
            LIMIT 1;
            """,
            (int(telegram_id),),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def mark_lead_contacted(
    lead_id: int, admin_chat_id: int, contacted_at: str
) -> bool:
    """
    Marks a lead as contacted (status / contacted_at / contacted_by).
    Returns True only when this call performed the transition (not already contacted).
    """
    async with db_connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            UPDATE leads
            SET status = 'contacted', contacted_at = ?, contacted_by = ?
            WHERE id = ? AND status != 'contacted';
            """,
            (contacted_at, int(admin_chat_id), int(lead_id)),
        )
        await db.commit()
        return cursor.rowcount > 0


async def save_lead_admin_message(lead_id: int, admin_id: int, message_id: int) -> None:
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT OR REPLACE INTO lead_admin_messages (lead_id, admin_id, message_id)
            VALUES (?, ?, ?);
            """,
            (int(lead_id), int(admin_id), int(message_id)),
        )
        await db.commit()


async def get_lead_admin_messages(lead_id: int) -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT admin_id, message_id FROM lead_admin_messages WHERE lead_id = ?;",
            (int(lead_id),),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ----------------------------------------------------------------------
# Self-service profiles (👤 Shaxsiy ma'lumotlarim)
# ----------------------------------------------------------------------


async def get_user_profile(telegram_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM user_profiles WHERE telegram_id = ?;", (int(telegram_id),)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def upsert_user_profile(
    telegram_id: int,
    full_name: Optional[str] = None,
    phone: Optional[str] = None,
) -> dict[str, Any]:
    existing = await get_user_profile(telegram_id) or {}
    new_name = (
        full_name.strip() if full_name is not None else str(existing.get("full_name") or "")
    )
    new_phone = (
        phone.strip() if phone is not None else str(existing.get("phone") or "")
    )
    updated_at = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO user_profiles (telegram_id, full_name, phone, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                full_name = excluded.full_name,
                phone = excluded.phone,
                updated_at = excluded.updated_at;
            """,
            (int(telegram_id), new_name, new_phone, updated_at),
        )
        if full_name is not None:
            await db.execute(
                "UPDATE users SET full_name = ? WHERE telegram_id = ?;",
                (new_name, int(telegram_id)),
            )
            await db.execute(
                "UPDATE dynamic_admins SET full_name = ? WHERE telegram_id = ?;",
                (new_name, int(telegram_id)),
            )
            await db.execute(
                "UPDATE teachers SET full_name = ? WHERE telegram_id = ?;",
                (new_name, int(telegram_id)),
            )
        if phone is not None:
            try:
                await db.execute(
                    "UPDATE users SET phone = ? WHERE telegram_id = ?;",
                    (new_phone, int(telegram_id)),
                )
            except Exception:
                pass
            await db.execute(
                "UPDATE dynamic_admins SET phone = ? WHERE telegram_id = ?;",
                (new_phone, int(telegram_id)),
            )
        await db.commit()
    return {"telegram_id": int(telegram_id), "full_name": new_name, "phone": new_phone}


# ----------------------------------------------------------------------
# 👁 Kuzatuvchi (observer) role
# ----------------------------------------------------------------------

_OBSERVER_CACHE_TTL = 30.0
_observer_cache: dict[str, Any] = {"ids": None, "at": 0.0}


def invalidate_observer_cache() -> None:
    _observer_cache["ids"] = None
    _observer_cache["at"] = 0.0


async def _ensure_observer_tables(db: aiosqlite.Connection) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS observers (
            telegram_id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL DEFAULT '',
            username TEXT NOT NULL DEFAULT '',
            added_by INTEGER,
            created_at TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS observer_invites (
            code TEXT PRIMARY KEY,
            created_by INTEGER NOT NULL,
            used_by INTEGER,
            created_at TEXT NOT NULL
        );
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS observer_stats (
            day TEXT NOT NULL,
            observer_id INTEGER NOT NULL,
            copies INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day, observer_id)
        );
        """
    )


async def create_observer_invite(code: str, created_by: int) -> dict[str, Any]:
    clean_code = code.strip()
    created_at = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        await _ensure_observer_tables(db)
        await db.execute(
            """
            INSERT OR REPLACE INTO observer_invites (code, created_by, used_by, created_at)
            VALUES (?, ?, NULL, ?);
            """,
            (clean_code, int(created_by), created_at),
        )
        await db.commit()
    return {"code": clean_code, "created_by": int(created_by), "created_at": created_at}


async def claim_observer_invite(code: str, used_by: int) -> Optional[dict[str, Any]]:
    """Marks a one-time observer invite as used. None when unknown / already used."""
    clean_code = (code or "").strip()
    if not clean_code:
        return None
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_observer_tables(db)
        cursor = await db.execute(
            "UPDATE observer_invites SET used_by = ? WHERE code = ? AND used_by IS NULL;",
            (int(used_by), clean_code),
        )
        await db.commit()
        if cursor.rowcount == 0:
            return None
        async with db.execute(
            "SELECT code, created_by, used_by, created_at FROM observer_invites WHERE code = ?;",
            (clean_code,),
        ) as sel:
            row = await sel.fetchone()
            return dict(row) if row else None


async def add_observer(
    telegram_id: int,
    full_name: str = "",
    username: str = "",
    added_by: Optional[int] = None,
) -> dict[str, Any]:
    """Activates (or re-activates) an observer. Admin accounts are refused."""
    tid = int(telegram_id)
    if tid in ADMIN_IDS or await is_dynamic_admin(tid):
        raise ValueError("admin_cannot_be_observer")
    created_at = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        await _ensure_observer_tables(db)
        await db.execute(
            """
            INSERT INTO observers (telegram_id, full_name, username, added_by, created_at, active)
            VALUES (?, ?, ?, ?, ?, 1)
            ON CONFLICT(telegram_id) DO UPDATE SET
                full_name = CASE WHEN excluded.full_name != '' THEN excluded.full_name
                                 ELSE observers.full_name END,
                username = CASE WHEN excluded.username != '' THEN excluded.username
                                ELSE observers.username END,
                added_by = COALESCE(excluded.added_by, observers.added_by),
                active = 1;
            """,
            (tid, (full_name or "").strip(), (username or "").strip().lstrip("@"), added_by, created_at),
        )
        await db.commit()
    invalidate_observer_cache()
    return await get_observer(tid) or {"telegram_id": tid}


async def remove_observer(telegram_id: int) -> bool:
    async with db_connect(DB_PATH) as db:
        await _ensure_observer_tables(db)
        cursor = await db.execute(
            "UPDATE observers SET active = 0 WHERE telegram_id = ? AND active = 1;",
            (int(telegram_id),),
        )
        await db.commit()
        changed = cursor.rowcount > 0
    invalidate_observer_cache()
    return changed


async def get_observer(telegram_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_observer_tables(db)
        async with db.execute(
            """
            SELECT telegram_id, full_name, username, added_by, created_at, active
            FROM observers WHERE telegram_id = ?;
            """,
            (int(telegram_id),),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def list_observers(include_inactive: bool = False) -> list[dict[str, Any]]:
    query = (
        "SELECT telegram_id, full_name, username, added_by, created_at, active FROM observers"
        + ("" if include_inactive else " WHERE active = 1")
        + " ORDER BY created_at;"
    )
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_observer_tables(db)
        async with db.execute(query) as cursor:
            return [dict(r) for r in await cursor.fetchall()]


async def get_active_observer_ids() -> list[int]:
    """Active observer chat ids (cached for a few seconds; invalidated on change)."""
    import time as _time

    cached = _observer_cache.get("ids")
    if cached is not None and _time.monotonic() - float(_observer_cache["at"]) < _OBSERVER_CACHE_TTL:
        return list(cached)
    ids = [int(o["telegram_id"]) for o in await list_observers()]
    _observer_cache["ids"] = ids
    _observer_cache["at"] = _time.monotonic()
    return list(ids)


async def is_observer(telegram_id: Any) -> bool:
    try:
        tid = int(str(telegram_id))
    except (TypeError, ValueError):
        return False
    return tid in await get_active_observer_ids()


async def bump_observer_stats(observer_id: int, copies: int = 1) -> None:
    day = now_tashkent().strftime("%Y-%m-%d")
    async with db_connect(DB_PATH) as db:
        await _ensure_observer_tables(db)
        await db.execute(
            """
            INSERT INTO observer_stats (day, observer_id, copies) VALUES (?, ?, ?)
            ON CONFLICT(day, observer_id) DO UPDATE SET copies = observer_stats.copies + excluded.copies;
            """,
            (day, int(observer_id), int(copies)),
        )
        await db.commit()


async def get_observer_stats(observer_id: int) -> dict[str, int]:
    """{'today': copies today, 'total': copies overall} for one observer."""
    day = now_tashkent().strftime("%Y-%m-%d")
    async with db_connect(DB_PATH) as db:
        await _ensure_observer_tables(db)
        async with db.execute(
            "SELECT COALESCE(SUM(CASE WHEN day = ? THEN copies END), 0), COALESCE(SUM(copies), 0) "
            "FROM observer_stats WHERE observer_id = ?;",
            (day, int(observer_id)),
        ) as cursor:
            row = await cursor.fetchone()
    return {"today": int(row[0] or 0), "total": int(row[1] or 0)} if row else {"today": 0, "total": 0}


# ----------------------------------------------------------------------
# New-month (cycle) fee: charged ONLY when the cycle's 1st lesson is marked
# ----------------------------------------------------------------------
#
# cycle_fee_cycles  : one row per cycle block. pending = 1 when the cycle was
#                     created WITHOUT the old upfront charge (the fee is due on
#                     its 1st lesson); activated_at = when the 1st lesson's
#                     attendance charged it (set exactly once).
# cycle_fee_charges : one row per (cycle, student) actually charged — the
#                     idempotency ledger (a re-saved / edited 1st lesson never
#                     charges or notifies twice).

_CYCLE_FEE_TABLES_SQL = (
    """
    CREATE TABLE IF NOT EXISTS cycle_fee_cycles (
        group_key TEXT NOT NULL,
        cycle_title TEXT NOT NULL,
        pending INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        activated_at TEXT,
        PRIMARY KEY (group_key, cycle_title)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS cycle_fee_charges (
        group_key TEXT NOT NULL,
        cycle_title TEXT NOT NULL,
        student_id TEXT NOT NULL,
        amount INTEGER NOT NULL DEFAULT 0,
        charged_at TEXT NOT NULL,
        PRIMARY KEY (group_key, cycle_title, student_id)
    );
    """,
)


async def _ensure_cycle_fee_tables(db: aiosqlite.Connection) -> None:
    for sql in _CYCLE_FEE_TABLES_SQL:
        await db.execute(sql)


def record_cycle_period_sync(
    group_name: str,
    cycle_title: str,
    cycle_number: int,
    lesson_dates: list[Any],
    lesson_count: int = 0,
) -> bool:
    """Blocking (worker-thread) twin of upsert_cycle_period, written when the
    cycle table is created: first / last lesson date + spanned month(s)."""
    import sqlite3

    from app.services.period_span import fmt_date, spanned_months_label, to_date

    dates = sorted(d for d in (to_date(x) for x in lesson_dates or []) if d)
    key = str(group_name or "").strip().lower()
    title = str(cycle_title or "").strip()
    if not key or not title or not dates:
        return False
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = connect_sync(str(DB_PATH), timeout=15)
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cycle_periods (
                    group_key TEXT NOT NULL,
                    cycle_title TEXT NOT NULL,
                    group_name TEXT NOT NULL DEFAULT '',
                    cycle_number INTEGER NOT NULL DEFAULT 0,
                    lesson_count INTEGER NOT NULL DEFAULT 0,
                    period_start_date TEXT NOT NULL DEFAULT '',
                    period_end_date TEXT NOT NULL DEFAULT '',
                    spanned_months_label TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (group_key, cycle_title)
                );
                """
            )
            conn.execute(
                """
                INSERT INTO cycle_periods (
                    group_key, cycle_title, group_name, cycle_number, lesson_count,
                    period_start_date, period_end_date, spanned_months_label, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(group_key, cycle_title) DO UPDATE SET
                    cycle_number = excluded.cycle_number,
                    lesson_count = excluded.lesson_count,
                    period_start_date = excluded.period_start_date,
                    period_end_date = excluded.period_end_date,
                    spanned_months_label = excluded.spanned_months_label,
                    updated_at = excluded.updated_at;
                """,
                (
                    key, title, str(group_name).strip(), int(cycle_number or 0),
                    int(lesson_count or len(dates)), fmt_date(dates[0]), fmt_date(dates[-1]),
                    spanned_months_label(dates[0], dates[-1], "latn"),
                    now_tashkent().isoformat(),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception:
        logging.getLogger(__name__).exception(
            "Could not record cycle period for %s / %s", group_name, cycle_title
        )
        return False


def mark_cycle_fee_pending_sync(group_name: str, cycle_title: str) -> bool:
    """
    Blocking (worker-thread) marker written by SheetsManager.create_cycle_table:
    this cycle's monthly fee is charged when its 1st lesson is marked.
    """
    import sqlite3

    key = _lesson_key(group_name)
    title = str(cycle_title or "").strip()
    if not key or not title:
        return False
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = connect_sync(str(DB_PATH), timeout=15)
        try:
            for sql in _CYCLE_FEE_TABLES_SQL:
                conn.execute(sql)
            conn.execute(
                "INSERT OR IGNORE INTO cycle_fee_cycles (group_key, cycle_title, pending, created_at) "
                "VALUES (?, ?, 1, ?);",
                (key, title, now_tashkent().isoformat()),
            )
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception:
        logging.getLogger(__name__).exception(
            "Could not mark cycle fee pending for %s / %s", group_name, cycle_title
        )
        return False


async def claim_cycle_fee_activation(
    group_name: str, cycle_title: str
) -> Optional[dict[str, Any]]:
    """
    Atomically claims the one-time 1st-lesson activation of a cycle.
    Returns {"pending": bool} for the single winning call, None when the cycle
    was already activated (re-save / edit / concurrent submit).
    pending=False means the cycle was created by the legacy upfront-charge code
    (its fee is already on Qarzdor_Oylar) -> notice only, no second charge.
    """
    key = _lesson_key(group_name)
    title = str(cycle_title or "").strip()
    if not key or not title:
        return None
    now = now_tashkent().isoformat()
    async with db_connect(DB_PATH) as db:
        await _ensure_cycle_fee_tables(db)
        async with db.execute(
            "SELECT pending, activated_at FROM cycle_fee_cycles WHERE group_key = ? AND cycle_title = ?;",
            (key, title),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            cursor = await db.execute(
                "INSERT OR IGNORE INTO cycle_fee_cycles "
                "(group_key, cycle_title, pending, created_at, activated_at) VALUES (?, ?, 0, ?, ?);",
                (key, title, now, now),
            )
            await db.commit()
            return {"pending": False} if cursor.rowcount == 1 else None
        if row[1]:
            return None
        cursor = await db.execute(
            "UPDATE cycle_fee_cycles SET activated_at = ? "
            "WHERE group_key = ? AND cycle_title = ? AND activated_at IS NULL;",
            (now, key, title),
        )
        await db.commit()
        return {"pending": bool(row[0])} if cursor.rowcount == 1 else None


async def get_cycle_fee_state(group_name: str, cycle_title: str) -> Optional[dict[str, Any]]:
    key = _lesson_key(group_name)
    title = str(cycle_title or "").strip()
    async with db_connect(DB_PATH) as db:
        await _ensure_cycle_fee_tables(db)
        async with db.execute(
            "SELECT pending, created_at, activated_at FROM cycle_fee_cycles "
            "WHERE group_key = ? AND cycle_title = ?;",
            (key, title),
        ) as cursor:
            row = await cursor.fetchone()
    if row is None:
        return None
    return {"pending": bool(row[0]), "created_at": row[1], "activated_at": row[2]}


async def record_cycle_fee_charge(
    group_name: str, cycle_title: str, student_id: str, amount: int
) -> bool:
    """True only the first time this student is charged for this cycle."""
    key = _lesson_key(group_name)
    title = str(cycle_title or "").strip()
    sid = str(student_id or "").strip()
    if not key or not title or not sid:
        return False
    async with db_connect(DB_PATH) as db:
        await _ensure_cycle_fee_tables(db)
        cursor = await db.execute(
            "INSERT OR IGNORE INTO cycle_fee_charges "
            "(group_key, cycle_title, student_id, amount, charged_at) VALUES (?, ?, ?, ?, ?);",
            (key, title, sid, int(amount or 0), now_tashkent().isoformat()),
        )
        await db.commit()
        return cursor.rowcount == 1


async def get_cycle_fee_charge(group_name: str, cycle_title: str, student_id: str) -> int:
    """What the student was charged for this cycle; 0 when not recorded."""
    async with db_connect(DB_PATH) as db:
        await _ensure_cycle_fee_tables(db)
        async with db.execute(
            "SELECT amount FROM cycle_fee_charges WHERE group_key = ? AND cycle_title = ? AND student_id = ?;",
            (_lesson_key(group_name), str(cycle_title or "").strip(), str(student_id or "").strip()),
        ) as cursor:
            row = await cursor.fetchone()
    return int(row[0] or 0) if row else 0


async def has_cycle_fee_charge(group_name: str, cycle_title: str, student_id: str) -> bool:
    key = _lesson_key(group_name)
    async with db_connect(DB_PATH) as db:
        await _ensure_cycle_fee_tables(db)
        async with db.execute(
            "SELECT 1 FROM cycle_fee_charges WHERE group_key = ? AND cycle_title = ? AND student_id = ?;",
            (key, str(cycle_title or "").strip(), str(student_id or "").strip()),
        ) as cursor:
            return (await cursor.fetchone()) is not None


async def update_cycle_fee_charge(
    group_name: str, cycle_title: str, student_id: str, amount: int
) -> bool:
    """New amount of an EXISTING charge (never adds one)."""
    async with db_connect(DB_PATH) as db:
        await _ensure_cycle_fee_tables(db)
        cursor = await db.execute(
            "UPDATE cycle_fee_charges SET amount = ? "
            "WHERE group_key = ? AND cycle_title = ? AND student_id = ?;",
            (int(amount), _lesson_key(group_name), str(cycle_title or "").strip(), str(student_id).strip()),
        )
        await db.commit()
        return cursor.rowcount > 0


async def list_cycle_fee_charges(group_name: str, cycle_title: str) -> list[dict[str, Any]]:
    key = _lesson_key(group_name)
    async with db_connect(DB_PATH) as db:
        await _ensure_cycle_fee_tables(db)
        async with db.execute(
            "SELECT student_id, amount, charged_at FROM cycle_fee_charges "
            "WHERE group_key = ? AND cycle_title = ? ORDER BY student_id;",
            (key, str(cycle_title or "").strip()),
        ) as cursor:
            rows = await cursor.fetchall()
    return [{"student_id": r[0], "amount": int(r[1] or 0), "charged_at": r[2]} for r in rows]


async def list_family_link_candidates() -> list[dict[str, Any]]:
    """Registered Talaba / Ota-ona bot users (possible family-link targets)."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT telegram_id, role, linked_student_id, full_name, roles, phone
            FROM users
            WHERE telegram_id > 0
            ORDER BY full_name COLLATE NOCASE ASC;
            """
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    result: list[dict[str, Any]] = []
    for row in rows:
        raw_role = (row.get("role") or "").strip() or None
        roles = set(_parse_roles_list(row.get("roles"), raw_role))
        if raw_role:
            roles.add(raw_role)
        if roles & {"student", "parent"}:
            row["roles"] = sorted(roles)
            result.append(row)
    return result


# ----------------------------------------------------------------------
# Reply keyboard state: last main-menu keyboard signature sent per user
# ----------------------------------------------------------------------


async def _ensure_keyboard_state_table(db: Any) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_keyboard_state (
            telegram_id INTEGER PRIMARY KEY,
            last_kb_sig TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        """
    )


async def get_keyboard_sig(telegram_id: int) -> str:
    """Signature of the last main keyboard successfully delivered ('' = none)."""
    async with db_connect(DB_PATH) as db:
        await _ensure_keyboard_state_table(db)
        async with db.execute(
            "SELECT last_kb_sig FROM user_keyboard_state WHERE telegram_id = ?;", (int(telegram_id),)
        ) as cur:
            row = await cur.fetchone()
    return str(row[0] or "") if row else ""


async def set_keyboard_sig(telegram_id: int, sig: str, role: str = "") -> None:
    async with db_connect(DB_PATH) as db:
        await _ensure_keyboard_state_table(db)
        await db.execute(
            """
            INSERT INTO user_keyboard_state (telegram_id, last_kb_sig, role, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                last_kb_sig = excluded.last_kb_sig,
                role = excluded.role,
                updated_at = excluded.updated_at;
            """,
            (int(telegram_id), str(sig or ""), str(role or ""), now_tashkent().isoformat()),
        )
        await db.commit()


async def list_keyboard_user_ids() -> list[int]:
    """Every private bot user (positive telegram_id) known to the users table."""
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT telegram_id FROM users WHERE telegram_id > 0 ORDER BY telegram_id;"
        ) as cur:
            rows = await cur.fetchall()
    return [int(r[0]) for r in rows]


async def claim_cycle_event(group_name: str, cycle_title: str, event: str) -> bool:
    """
    True exactly once per (group, cycle, event) — e.g. "cycle_ended": the
    "🔔 O‘quv oyi yakunlandi!" notice is sent once per finished cycle, whichever
    path (last-lesson attendance or the scheduler fallback) gets there first.
    The cycle title carries the month, year and cycle number ("NOYABR 2026 (Sikl #1)").
    """
    gkey = " ".join(str(group_name or "").split()).casefold()
    ckey = " ".join(str(cycle_title or "").split()).casefold()
    ev = str(event or "").strip()
    if not gkey or not ckey or not ev:
        return False
    async with db_connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS cycle_events (
                group_key TEXT NOT NULL,
                cycle_key TEXT NOT NULL,
                event TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (group_key, cycle_key, event)
            );
            """
        )
        cur = await db.execute(
            "INSERT OR IGNORE INTO cycle_events (group_key, cycle_key, event, created_at) VALUES (?, ?, ?, ?);",
            (gkey, ckey, ev, now_tashkent().isoformat()),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


# ----------------------------------------------------------------------
# Bot-wide key/value state (e.g. last_notified_commit for deploy notices)
# ----------------------------------------------------------------------


async def _ensure_bot_state_table(db: Any) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS bot_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        """
    )


async def get_bot_state(key: str) -> str:
    """Stored value for ``key`` ('' when never set)."""
    async with db_connect(DB_PATH) as db:
        await _ensure_bot_state_table(db)
        async with db.execute("SELECT value FROM bot_state WHERE key = ?;", (str(key),)) as cur:
            row = await cur.fetchone()
    return str(row[0] or "") if row else ""


async def set_bot_state(key: str, value: str) -> None:
    async with db_connect(DB_PATH) as db:
        await _ensure_bot_state_table(db)
        await db.execute(
            """
            INSERT INTO bot_state (key, value, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at;
            """,
            (str(key), str(value or ""), now_tashkent().isoformat()),
        )
        await db.commit()


# ----------------------------------------------------------------------
# 🗓 Cycle title rename (start date moved to another month / year)
# ----------------------------------------------------------------------


_cycle_title_logger = logging.getLogger(__name__)


def rename_cycle_title_sync(group_name: str, old_title: str, new_title: str) -> dict[str, int]:
    """
    Moves every SQLite key of one group's cycle from ``old_title`` to
    ``new_title`` ('NOYABR 2026 (Sikl #1)' -> 'DEKABR 2026 (Sikl #1)'):
    partial payments, prorated overrides, cycle periods, fee activation /
    charge ledgers, start announcements, cycle events and the cycle part of
    payment-history labels. Rows that already exist under the new title are
    kept (UPDATE OR IGNORE). Blocking: safe to call from the Sheets thread.
    Returns {table: rows changed}.
    """
    import sqlite3

    old = str(old_title or "").strip()
    new = str(new_title or "").strip()
    group = str(group_name or "").strip()
    if not old or not new or old == new or not group:
        return {}
    lower = group.lower()
    folded = _lesson_key(group)
    ev_old = " ".join(old.split()).casefold()
    ev_new = " ".join(new.split()).casefold()
    statements: list[tuple[str, str, tuple[Any, ...]]] = [
        ("partial_payments",
         "UPDATE OR IGNORE partial_payments SET cycle_title = ? "
         "WHERE cycle_title = ? AND lower(trim(group_name)) = ?;", (new, old, lower)),
        ("student_cycle_overrides",
         "UPDATE OR IGNORE student_cycle_overrides SET cycle_title = ? "
         "WHERE cycle_title = ? AND lower(trim(group_name)) = ?;", (new, old, lower)),
        ("cycle_periods",
         "UPDATE OR IGNORE cycle_periods SET cycle_title = ? "
         "WHERE cycle_title = ? AND group_key IN (?, ?);", (new, old, lower, folded)),
        ("cycle_fee_cycles",
         "UPDATE OR IGNORE cycle_fee_cycles SET cycle_title = ? "
         "WHERE cycle_title = ? AND group_key IN (?, ?);", (new, old, lower, folded)),
        ("cycle_fee_charges",
         "UPDATE OR IGNORE cycle_fee_charges SET cycle_title = ? "
         "WHERE cycle_title = ? AND group_key IN (?, ?);", (new, old, lower, folded)),
        ("cycle_start_announcements",
         "UPDATE OR IGNORE cycle_start_announcements SET cycle_title = ? "
         "WHERE cycle_title = ? AND group_key IN (?, ?);", (new, old, lower, folded)),
        ("cycle_events",
         "UPDATE OR IGNORE cycle_events SET cycle_key = ? "
         "WHERE cycle_key = ? AND group_key IN (?, ?);", (ev_new, ev_old, lower, folded)),
        ("payment_history",
         "UPDATE payment_history SET target_period_label = REPLACE(target_period_label, ?, ?) "
         "WHERE lower(trim(group_name)) = ? AND instr(target_period_label, ?) > 0;",
         (old, new, lower, old)),
    ]
    changed: dict[str, int] = {}
    try:
        conn = connect_sync(str(DB_PATH), timeout=15)
    except Exception:
        _cycle_title_logger.exception("[CYCLE_TITLE] SQLite unavailable for %s", group)
        return {}
    try:
        existing = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")
        }
        for table, sql, params in statements:
            if table not in existing:
                continue
            try:
                cur = conn.execute(sql, params)
            except sqlite3.Error:
                _cycle_title_logger.warning("[CYCLE_TITLE] %s rename skipped", table, exc_info=True)
                continue
            if cur.rowcount:
                changed[table] = int(cur.rowcount)
        conn.commit()
    finally:
        conn.close()
    _cycle_title_logger.info("[CYCLE_TITLE] %s: '%s' -> '%s' in SQLite %s", group, old, new, changed or "{}")
    return changed


async def rename_cycle_title(group_name: str, old_title: str, new_title: str) -> dict[str, int]:
    return await asyncio.to_thread(rename_cycle_title_sync, group_name, old_title, new_title)


# ----------------------------------------------------------------------
# 🧾 Payment receipts (Cheklar topic) + 💰 advance balance
# ----------------------------------------------------------------------

_RECEIPT_TABLES_SQL = (
    """
    CREATE TABLE IF NOT EXISTS payment_receipts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id TEXT NOT NULL,
        student_name TEXT NOT NULL DEFAULT '',
        group_name TEXT NOT NULL DEFAULT '',
        amount INTEGER NOT NULL DEFAULT 0,
        detected_amount INTEGER,
        detected_date TEXT NOT NULL DEFAULT '',
        is_old_date INTEGER NOT NULL DEFAULT 0,
        receipt_file_id TEXT NOT NULL DEFAULT '',
        receipt_file_type TEXT NOT NULL DEFAULT '',
        target_items TEXT NOT NULL DEFAULT '[]',
        surplus INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        submitted_by INTEGER NOT NULL DEFAULT 0,
        submitted_by_name TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        decided_by INTEGER NOT NULL DEFAULT 0,
        decided_by_name TEXT NOT NULL DEFAULT '',
        decided_at TEXT NOT NULL DEFAULT '',
        log_chat_id INTEGER NOT NULL DEFAULT 0,
        log_message_id INTEGER NOT NULL DEFAULT 0,
        log_is_media INTEGER NOT NULL DEFAULT 0,
        result TEXT NOT NULL DEFAULT ''
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS student_advance (
        student_id TEXT PRIMARY KEY,
        advance_balance INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT ''
    );
    """,
)


# Columns added after the first release of the table (existing databases).
_RECEIPT_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("payment_code", "TEXT NOT NULL DEFAULT ''"),
    ("file_unique_id", "TEXT NOT NULL DEFAULT ''"),
    # [{student_id, student_name, group_name, amount, surplus, targets, done?}]
    ("children", "TEXT NOT NULL DEFAULT '[]'"),
    # 1 = the amount was not readable: one oldest month per student is assumed
    ("amount_assumed", "INTEGER NOT NULL DEFAULT 0"),
    # 1 = the card owner corrected the amount before deciding
    ("amount_corrected", "INTEGER NOT NULL DEFAULT 0"),
    # who pressed "❌ Pul tushmadi" and when (the row itself is always kept)
    ("rejected_by", "INTEGER NOT NULL DEFAULT 0"),
    ("rejected_at", "TEXT NOT NULL DEFAULT ''"),
    # 1 = the same payment was rejected before and has been sent again
    ("resubmitted", "INTEGER NOT NULL DEFAULT 0"),
    # 1 = the picture is unreadable, the sum was typed by the sender
    ("needs_check", "INTEGER NOT NULL DEFAULT 0"),
)

# Only these receipts block the same payment from being sent again. A rejected
# (or cancelled) one never does; the table has no UNIQUE index on purpose.
ACTIVE_RECEIPT_STATUSES = ("pending", "processing", "confirmed")


async def _ensure_receipt_tables(db: Any) -> None:
    for sql in _RECEIPT_TABLES_SQL:
        await db.execute(sql)
    async with db.execute("PRAGMA table_info(payment_receipts);") as cur:
        existing = {str(row[1]) for row in await cur.fetchall()}
    for name, ddl in _RECEIPT_EXTRA_COLUMNS:
        if name in existing:
            continue
        try:
            await db.execute(f"ALTER TABLE payment_receipts ADD COLUMN {name} {ddl};")
        except aiosqlite.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise


def _receipt_row(row: Any) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    out = dict(row)
    for key in ("target_items", "children"):
        try:
            out[key] = json.loads(out.get(key) or "[]")
        except (TypeError, ValueError):
            out[key] = []
    return out


def _receipt_student_ids(row: dict[str, Any]) -> set[str]:
    ids = {str(c.get("student_id") or "").strip().upper() for c in row.get("children") or []}
    ids.add(str(row.get("student_id") or "").strip().upper())
    return ids - {""}


async def _find_duplicate_receipt(
    db: Any,
    student_ids: list[str],
    detected_amount: Optional[int],
    detected_date: str,
    payment_code: str,
    file_unique_id: str,
    statuses: tuple[str, ...] = ACTIVE_RECEIPT_STATUSES,
) -> Optional[dict[str, Any]]:
    """A receipt in one of ``statuses`` that is the same payment: same payment
    code, same Telegram file, or — when a code is missing on either side — same
    student + amount + date."""
    code, unique = (payment_code or "").strip(), (file_unique_id or "").strip()
    amount, day = int(detected_amount or 0), (detected_date or "").strip()
    wanted = {str(s or "").strip().upper() for s in student_ids} - {""}
    async with db.execute(
        f"""
        SELECT * FROM payment_receipts
        WHERE status IN ({', '.join('?' * len(statuses))})
          AND ((? <> '' AND payment_code = ?)
            OR (? <> '' AND file_unique_id = ?)
            OR (? > 0 AND ? <> '' AND detected_amount = ? AND detected_date = ?))
        ORDER BY id;
        """,
        (*statuses, code, code, unique, unique, amount, day, amount, day),
    ) as cur:
        rows = [_receipt_row(r) or {} for r in await cur.fetchall()]
    for row in rows:
        old_code = str(row.get("payment_code") or "")
        if code and old_code == code:
            return row
        if unique and str(row.get("file_unique_id") or "") == unique:
            return row
        if code and old_code:
            continue  # two different payment codes = two real payments
        if wanted & _receipt_student_ids(row):
            return row
    return None


async def find_duplicate_receipt(
    student_ids: list[str],
    detected_amount: Optional[int] = None,
    detected_date: str = "",
    payment_code: str = "",
    file_unique_id: str = "",
) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_receipt_tables(db)
        return await _find_duplicate_receipt(
            db, student_ids, detected_amount, detected_date, payment_code, file_unique_id
        )


async def create_payment_receipt(
    student_id: str,
    amount: int,
    *,
    student_name: str = "",
    group_name: str = "",
    detected_amount: Optional[int] = None,
    detected_date: str = "",
    is_old_date: bool = False,
    receipt_file_id: str = "",
    receipt_file_type: str = "",
    target_items: Optional[list[dict[str, Any]]] = None,
    surplus: int = 0,
    submitted_by: int = 0,
    submitted_by_name: str = "",
    payment_code: str = "",
    file_unique_id: str = "",
    children: Optional[list[dict[str, Any]]] = None,
    amount_assumed: bool = False,
    needs_check: bool = False,
    reject_duplicates: bool = False,
) -> dict[str, Any]:
    """New 'pending' receipt awaiting "✅ Pul tushdi" / "❌ Pul tushmadi".
    With ``reject_duplicates`` the check and the insert are one transaction: the
    existing pending / confirmed receipt is returned with ``duplicate=True`` and
    nothing is stored. A payment that was only ever rejected is stored as a new
    row with ``resubmitted`` = 1."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_receipt_tables(db)
        await db.commit()
        resubmitted = False
        if reject_duplicates:
            await db.execute("BEGIN IMMEDIATE;")
            same = (
                [student_id, *(str(c.get("student_id") or "") for c in children or [])],
                detected_amount, detected_date, payment_code, file_unique_id,
            )
            twin = await _find_duplicate_receipt(db, *same)
            if twin is not None:
                await db.rollback()
                return {**twin, "duplicate": True}
            resubmitted = await _find_duplicate_receipt(db, *same, statuses=("rejected",)) is not None
        cur = await db.execute(
            """
            INSERT INTO payment_receipts (
                student_id, student_name, group_name, amount, detected_amount,
                detected_date, is_old_date, receipt_file_id, receipt_file_type,
                target_items, surplus, status, submitted_by, submitted_by_name, created_at,
                payment_code, file_unique_id, children, amount_assumed, resubmitted, needs_check
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                str(student_id).strip(), (student_name or "").strip(), (group_name or "").strip(),
                int(amount or 0), None if detected_amount is None else int(detected_amount),
                (detected_date or "").strip(), 1 if is_old_date else 0,
                (receipt_file_id or "").strip(), (receipt_file_type or "").strip(),
                json.dumps(target_items or [], ensure_ascii=False, default=str),
                int(surplus or 0), int(submitted_by or 0), (submitted_by_name or "").strip(),
                now_tashkent().isoformat(),
                (payment_code or "").strip(), (file_unique_id or "").strip(),
                json.dumps(children or [], ensure_ascii=False, default=str),
                1 if amount_assumed else 0, 1 if resubmitted else 0, 1 if needs_check else 0,
            ),
        )
        await db.commit()
        async with db.execute("SELECT * FROM payment_receipts WHERE id = ?;", (cur.lastrowid,)) as c2:
            return _receipt_row(await c2.fetchone()) or {}


async def get_payment_receipt(receipt_id: int) -> Optional[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_receipt_tables(db)
        async with db.execute("SELECT * FROM payment_receipts WHERE id = ?;", (int(receipt_id),)) as cur:
            return _receipt_row(await cur.fetchone())


async def list_pending_receipts(limit: int = 30) -> list[dict[str, Any]]:
    """Receipts still waiting for the card owner (oldest first)."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_receipt_tables(db)
        async with db.execute(
            "SELECT * FROM payment_receipts WHERE status = 'pending' ORDER BY id LIMIT ?;", (int(limit),)
        ) as cur:
            return [row for r in await cur.fetchall() if (row := _receipt_row(r))]


async def list_new_leads(limit: int = 30) -> list[dict[str, Any]]:
    """Course applications nobody has contacted yet (oldest first)."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM leads WHERE status = 'new' ORDER BY id LIMIT ?;", (int(limit),)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def set_receipt_log_message(receipt_id: int, chat_id: int, message_id: int, is_media: bool) -> None:
    async with db_connect(DB_PATH) as db:
        await _ensure_receipt_tables(db)
        await db.execute(
            "UPDATE payment_receipts SET log_chat_id = ?, log_message_id = ?, log_is_media = ? WHERE id = ?;",
            (int(chat_id), int(message_id), 1 if is_media else 0, int(receipt_id)),
        )
        await db.commit()


async def set_receipt_children(receipt_id: int, children: list[dict[str, Any]], expected: list[dict[str, Any]]) -> bool:
    """Replaces whom a waiting receipt pays (the sum stays); False when it was
    decided or changed since ``expected`` was read."""
    def pack(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, default=str)

    async with db_connect(DB_PATH) as db:
        await _ensure_receipt_tables(db)
        cur = await db.execute(
            "UPDATE payment_receipts SET student_id = ?, student_name = ?, group_name = ?, surplus = ?, "
            "children = ?, target_items = ? WHERE id = ? AND status = 'pending' AND children = ?;",
            (
                str(children[0]["student_id"]), ", ".join(str(c["student_name"]) for c in children),
                ", ".join(dict.fromkeys(str(c["group_name"]) for c in children)),
                sum(int(c["surplus"]) for c in children), pack(children),
                pack([t for c in children for t in c["targets"]]), int(receipt_id), pack(expected),
            ),
        )
        await db.commit()
        return cur.rowcount == 1


async def set_receipt_amount(receipt_id: int, children: list[dict[str, Any]], expected: list[dict[str, Any]]) -> bool:
    """Replaces the amount split of a receipt that nobody has decided or changed
    since ``expected`` was read; False when it was."""
    def pack(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, default=str)

    async with db_connect(DB_PATH) as db:
        await _ensure_receipt_tables(db)
        cur = await db.execute(
            "UPDATE payment_receipts SET amount = ?, surplus = ?, children = ?, target_items = ?, "
            "amount_assumed = 0, amount_corrected = 1 WHERE id = ? AND status = 'pending' AND children = ?;",
            (
                sum(int(c["amount"]) for c in children), sum(int(c["surplus"]) for c in children),
                pack(children), pack([t for c in children for t in c["targets"]]), int(receipt_id), pack(expected),
            ),
        )
        await db.commit()
        return cur.rowcount == 1


async def save_receipt_children(receipt_id: int, children: list[dict[str, Any]]) -> None:
    """Progress of a confirmation (which children are already paid)."""
    async with db_connect(DB_PATH) as db:
        await _ensure_receipt_tables(db)
        await db.execute(
            "UPDATE payment_receipts SET children = ? WHERE id = ?;",
            (json.dumps(children, ensure_ascii=False, default=str), int(receipt_id)),
        )
        await db.commit()


async def transition_receipt_status(
    receipt_id: int,
    from_status: str,
    to_status: str,
    actor_id: int = 0,
    actor_name: str = "",
    result: Optional[str] = None,
) -> bool:
    """Atomic compare-and-set (pending -> processing -> confirmed / rejected).
    True only for the ONE caller that won the transition (double clicks lose)."""
    sql = "UPDATE payment_receipts SET status = ?"
    params: list[Any] = [to_status]
    when = now_tashkent().isoformat()
    if to_status in {"confirmed", "rejected", "processing"}:
        sql += ", decided_by = ?, decided_by_name = ?, decided_at = ?"
        params += [int(actor_id or 0), (actor_name or "").strip(), when]
    if to_status == "rejected":
        sql += ", rejected_by = ?, rejected_at = ?"
        params += [int(actor_id or 0), when]
    if result is not None:
        sql += ", result = ?"
        params.append(str(result))
    sql += " WHERE id = ? AND status = ?;"
    params += [int(receipt_id), from_status]
    async with db_connect(DB_PATH) as db:
        await _ensure_receipt_tables(db)
        cur = await db.execute(sql, params)
        await db.commit()
        return cur.rowcount == 1


async def get_advance_balance(student_id: str) -> int:
    async with db_connect(DB_PATH) as db:
        await _ensure_receipt_tables(db)
        async with db.execute(
            "SELECT advance_balance FROM student_advance WHERE student_id = ?;", (str(student_id).strip(),)
        ) as cur:
            row = await cur.fetchone()
    return int(row[0] or 0) if row else 0


async def add_advance_balance(student_id: str, amount: int) -> int:
    """Credits ``amount`` (>0) to the student's advance; returns the new balance."""
    sid = str(student_id).strip()
    amount = int(amount or 0)
    async with db_connect(DB_PATH) as db:
        await _ensure_receipt_tables(db)
        if amount > 0:
            await db.execute(
                """
                INSERT INTO student_advance (student_id, advance_balance, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(student_id) DO UPDATE SET
                    advance_balance = advance_balance + excluded.advance_balance,
                    updated_at = excluded.updated_at;
                """,
                (sid, amount, now_tashkent().isoformat()),
            )
            await db.commit()
        async with db.execute(
            "SELECT advance_balance FROM student_advance WHERE student_id = ?;", (sid,)
        ) as cur:
            row = await cur.fetchone()
    return int(row[0] or 0) if row else 0


async def take_advance_balance(student_id: str, amount: int) -> Optional[int]:
    """Atomically deducts ``amount`` when the balance covers it; returns the
    remaining balance, or None (nothing deducted) when it does not."""
    sid = str(student_id).strip()
    amount = int(amount or 0)
    if amount <= 0:
        return None
    async with db_connect(DB_PATH) as db:
        await _ensure_receipt_tables(db)
        cur = await db.execute(
            "UPDATE student_advance SET advance_balance = advance_balance - ?, updated_at = ? "
            "WHERE student_id = ? AND advance_balance >= ?;",
            (amount, now_tashkent().isoformat(), sid, amount),
        )
        await db.commit()
        if cur.rowcount != 1:
            return None
        async with db.execute(
            "SELECT advance_balance FROM student_advance WHERE student_id = ?;", (sid,)
        ) as c2:
            row = await c2.fetchone()
    return int(row[0] or 0) if row else 0



# ----------------------------------------------------------------------
# 📅 Student enrollment dates (auto-attendance eligibility)
# ----------------------------------------------------------------------
# joined_from = first lesson date the student counts in; from_cycle_start = 1
# for "📚 Oy boshidan beri o‘qiydi" (every lesson of `cycle_title` counts).

_ENROLLMENT_SQL = """
CREATE TABLE IF NOT EXISTS student_enrollments (
    student_id TEXT NOT NULL,
    group_name TEXT NOT NULL,
    cycle_title TEXT NOT NULL DEFAULT '',
    joined_from TEXT NOT NULL DEFAULT '',
    from_cycle_start INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (student_id, group_name)
);
"""


async def record_student_enrollment(
    student_id: str,
    group_name: str,
    cycle_title: str = "",
    joined_from: Optional[date] = None,
    from_cycle_start: bool = False,
) -> None:
    """Upserts when a student joined a group (latest enrollment wins)."""
    sid = str(student_id or "").strip()
    key = _lesson_key(group_name)
    if not sid or not key:
        return
    async with db_connect(DB_PATH) as db:
        await db.execute(_ENROLLMENT_SQL)
        await db.execute(
            """
            INSERT INTO student_enrollments
                (student_id, group_name, cycle_title, joined_from, from_cycle_start, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(student_id, group_name) DO UPDATE SET
                cycle_title = excluded.cycle_title,
                joined_from = excluded.joined_from,
                from_cycle_start = excluded.from_cycle_start,
                created_at = excluded.created_at;
            """,
            (
                sid, key, str(cycle_title or "").strip(),
                joined_from.isoformat() if joined_from else "",
                1 if from_cycle_start else 0, now_tashkent().isoformat(),
            ),
        )
        await db.commit()


async def get_group_enrollments(group_name: str) -> dict[str, dict[str, Any]]:
    """{student_id: {"cycle_title", "joined_from": date|None, "from_cycle_start": bool}}."""
    key = _lesson_key(group_name)
    if not key:
        return {}
    async with db_connect(DB_PATH) as db:
        await db.execute(_ENROLLMENT_SQL)
        async with db.execute(
            "SELECT student_id, cycle_title, joined_from, from_cycle_start "
            "FROM student_enrollments WHERE group_name = ?;",
            (key,),
        ) as cur:
            rows = await cur.fetchall()
    out: dict[str, dict[str, Any]] = {}
    for sid, title, joined, from_start in rows:
        try:
            joined_d = date.fromisoformat(str(joined)) if joined else None
        except ValueError:
            joined_d = None
        out[str(sid)] = {
            "cycle_title": str(title or ""),
            "joined_from": joined_d,
            "from_cycle_start": bool(from_start),
        }
    return out


async def list_cancelled_lessons(group_name: str) -> set[tuple[str, int]]:
    """{(YYYY-MM-DD, session)} of the group's teacher-cancelled lessons."""
    key = _lesson_key(group_name)
    if not key:
        return set()
    async with db_connect(DB_PATH) as db:
        async with db.execute(
            "SELECT lesson_date, session FROM cancelled_lessons WHERE group_name = ?;", (key,)
        ) as cur:
            rows = await cur.fetchall()
    return {(str(d).strip(), int(s or 0)) for d, s in rows}


# ----------------------------------------------------------------------
# 👥 Foydalanuvchilar holati: activity
# ----------------------------------------------------------------------

_last_touch: dict[int, float] = {}
TOUCH_INTERVAL_SECONDS = 300


async def touch_user_activity(telegram_id: int, force: bool = False) -> bool:
    """users.last_active_at = now (Tashkent ISO). Throttled to one write per
    user per 5 minutes; True when a row was updated."""
    import time as _t

    try:
        tid = int(telegram_id)
    except (TypeError, ValueError):
        return False
    now_mono = _t.monotonic()
    if not force and now_mono - _last_touch.get(tid, -1e9) < TOUCH_INTERVAL_SECONDS:
        return False
    _last_touch[tid] = now_mono
    async with db_connect(DB_PATH) as db:
        cur = await db.execute(
            "UPDATE users SET last_active_at = ? WHERE telegram_id = ?;",
            (now_tashkent().isoformat(), tid),
        )
        await db.commit()
        return cur.rowcount > 0


async def get_users_activity() -> dict[int, dict[str, Any]]:
    """{telegram_id: {"role", "roles", "full_name", "phone", "linked_student_id", "last_active_at"}}."""
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT telegram_id, role, roles, active_role, full_name, phone, "
            "linked_student_id, last_active_at FROM users;"
        ) as cur:
            rows = await cur.fetchall()
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        item = dict(r)
        item["roles"] = _parse_roles_list(item.get("roles"), item.get("role"))
        out[int(item["telegram_id"])] = item
    return out


# ----------------------------------------------------------------------
# 📅 ✅ marks the bot wrote while enrolling / transferring a student
# ----------------------------------------------------------------------
# One row per student + lesson. provisional = 1 until the lesson is held for
# the whole group (teacher attendance or the nightly pass): such a lone ✅ must
# not make the lesson look "already marked" for everybody else.

_ENROLLMENT_MARKS_SQL = """
CREATE TABLE IF NOT EXISTS enrollment_attendance (
    group_name TEXT NOT NULL,
    student_id TEXT NOT NULL,
    lesson_date TEXT NOT NULL,
    session INTEGER NOT NULL DEFAULT 0,
    mark TEXT NOT NULL DEFAULT '✅',
    provisional INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    PRIMARY KEY (group_name, student_id, lesson_date, session)
);
"""


def save_enrollment_marks_sync(
    group_name: str, student_id: str, lessons: list[tuple[date, int]]
) -> None:
    """Blocking (Sheets thread): stores the ✅ lessons of one enrollment."""
    import sqlite3
    from contextlib import closing

    now = now_tashkent().isoformat()
    with closing(connect_sync(DB_PATH, timeout=30)) as db, db:
        db.execute(_ENROLLMENT_MARKS_SQL)
        db.executemany(
            "INSERT OR REPLACE INTO enrollment_attendance "
            "(group_name, student_id, lesson_date, session, mark, provisional, created_at) "
            "VALUES (?, ?, ?, ?, '✅', 1, ?);",
            [
                (_lesson_key(group_name), str(student_id).strip(), d.isoformat(), int(s or 0), now)
                for d, s in lessons
            ],
        )


def provisional_enrollment_marks_sync(group_name: str) -> dict[tuple[str, int], set[str]]:
    """{("DD.MM", session): {STUDENT_ID upper}} of still-provisional ✅ marks."""
    import sqlite3
    from contextlib import closing

    out: dict[tuple[str, int], set[str]] = {}
    with closing(connect_sync(DB_PATH, timeout=30)) as db, db:
        db.execute(_ENROLLMENT_MARKS_SQL)
        rows = db.execute(
            "SELECT lesson_date, session, student_id FROM enrollment_attendance "
            "WHERE group_name = ? AND provisional = 1;",
            (_lesson_key(group_name),),
        ).fetchall()
    for iso, session, sid in rows:
        key = (f"{iso[8:10]}.{iso[5:7]}", int(session or 0))
        out.setdefault(key, set()).add(str(sid).strip().upper())
    return out


def settle_enrollment_marks_sync(group_name: str, day_month: str, session: int = 0) -> None:
    """The lesson ("DD.MM") is now held for the whole group."""
    import sqlite3
    from contextlib import closing

    with closing(connect_sync(DB_PATH, timeout=30)) as db, db:
        db.execute(_ENROLLMENT_MARKS_SQL)
        db.execute(
            "UPDATE enrollment_attendance SET provisional = 0 "
            "WHERE group_name = ? AND session = ? "
            "AND substr(lesson_date, 9, 2) || '.' || substr(lesson_date, 6, 2) = ?;",
            (_lesson_key(group_name), int(session or 0), day_month),
        )


def enrollment_marks_before_sync(
    group_name: str, student_id: str, start: date
) -> set[tuple[date, int]]:
    """{(date, session)} of the bot's own joining ✅ marks before ``start``."""
    import sqlite3
    from contextlib import closing

    with closing(connect_sync(DB_PATH, timeout=30)) as db, db:
        db.execute(_ENROLLMENT_MARKS_SQL)
        rows = db.execute(
            "SELECT lesson_date, session FROM enrollment_attendance "
            "WHERE group_name = ? AND student_id = ? AND lesson_date < ?;",
            (_lesson_key(group_name), str(student_id).strip(), start.isoformat()),
        ).fetchall()
    return {(date.fromisoformat(str(d)), int(s or 0)) for d, s in rows}


def delete_enrollment_marks_sync(
    group_name: str, student_id: str, lessons: list[tuple[date, int]]
) -> None:
    import sqlite3
    from contextlib import closing

    with closing(connect_sync(DB_PATH, timeout=30)) as db, db:
        db.execute(_ENROLLMENT_MARKS_SQL)
        db.executemany(
            "DELETE FROM enrollment_attendance "
            "WHERE group_name = ? AND student_id = ? AND lesson_date = ? AND session = ?;",
            [(_lesson_key(group_name), str(student_id).strip(), d.isoformat(), int(s)) for d, s in lessons],
        )


async def get_enrollment_marks(group_name: str, student_id: str) -> list[str]:
    """ISO dates marked ✅ for the student when they joined the group."""
    async with db_connect(DB_PATH) as db:
        await db.execute(_ENROLLMENT_MARKS_SQL)
        async with db.execute(
            "SELECT lesson_date FROM enrollment_attendance "
            "WHERE group_name = ? AND student_id = ? ORDER BY lesson_date, session;",
            (_lesson_key(group_name), str(student_id).strip()),
        ) as cur:
            return [str(r[0]) for r in await cur.fetchall()]


# ----------------------------------------------------------------------
# 🚫 Delivery reachability: who the bot can no longer write to (per chat_id)
# ----------------------------------------------------------------------


async def _ensure_reachability_table(db: Any) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_reachability (
            chat_id INTEGER PRIMARY KEY,
            tg_username TEXT,
            bot_blocked INTEGER NOT NULL DEFAULT 0,
            bot_blocked_reason TEXT,
            bot_blocked_at TEXT
        );
        """
    )


async def mark_user_unreachable(chat_id: int, reason: str) -> None:
    """Keeps the first detection time while the user stays unreachable."""
    async with db_connect(DB_PATH) as db:
        await _ensure_reachability_table(db)
        await db.execute(
            """
            INSERT INTO user_reachability (chat_id, bot_blocked, bot_blocked_reason, bot_blocked_at)
            VALUES (?, 1, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                bot_blocked_at = CASE WHEN bot_blocked = 1 THEN bot_blocked_at ELSE excluded.bot_blocked_at END,
                bot_blocked = 1,
                bot_blocked_reason = excluded.bot_blocked_reason;
            """,
            (int(chat_id), str(reason or ""), now_tashkent().isoformat()),
        )
        await db.commit()


async def mark_user_active(chat_id: int, username: Optional[str] = None) -> None:
    """The user is reachable again. ``username`` (from their own update; "" =
    they have none) is remembered for the Admin's lists."""
    async with db_connect(DB_PATH) as db:
        await _ensure_reachability_table(db)
        if username is not None:
            await db.execute(
                "INSERT OR IGNORE INTO user_reachability (chat_id) VALUES (?);", (int(chat_id),)
            )
            await db.execute(
                "UPDATE user_reachability SET tg_username = ? WHERE chat_id = ?;",
                (username, int(chat_id)),
            )
        await db.execute(
            "UPDATE user_reachability SET bot_blocked = 0, bot_blocked_reason = NULL, "
            "bot_blocked_at = NULL WHERE chat_id = ? AND bot_blocked = 1;",
            (int(chat_id),),
        )
        await db.commit()


async def get_reachability_rows(only_blocked: bool = True) -> list[dict[str, Any]]:
    async with db_connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await _ensure_reachability_table(db)
        where = "WHERE bot_blocked = 1" if only_blocked else ""
        async with db.execute(
            f"SELECT * FROM user_reachability {where} ORDER BY bot_blocked_at DESC, chat_id;"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def count_unreachable_users() -> int:
    return len(await get_reachability_rows())


async def list_unreachable_users() -> list[dict[str, Any]]:
    """Unreachable users with name, role, children & groups, phone, @username,
    chat_id, reason and detection time."""
    from app.services.delivery import profiles

    rows = await get_reachability_rows()
    return await profiles(
        {int(r["chat_id"]): str(r.get("bot_blocked_reason") or "") for r in rows},
        {int(r["chat_id"]): str(r.get("bot_blocked_at") or "") for r in rows},
    )


# ----------------------------------------------------------------------
# 📢 Group edits saved but not announced yet (one batch per admin + group)
# ----------------------------------------------------------------------

_PENDING_CHANGES_SQL = """
CREATE TABLE IF NOT EXISTS group_pending_changes (
    admin_id INTEGER NOT NULL,
    group_key TEXT NOT NULL,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (admin_id, group_key)
);
"""


async def get_group_pending_changes(admin_id: int, group_name: str) -> dict[str, Any]:
    """{"items": [[field, old, new], ...], "dates": [...] | None}"""
    async with db_connect(DB_PATH) as db:
        await db.execute(_PENDING_CHANGES_SQL)
        async with db.execute(
            "SELECT payload FROM group_pending_changes WHERE admin_id = ? AND group_key = ?;",
            (int(admin_id), _lesson_key(group_name)),
        ) as cur:
            row = await cur.fetchone()
    return json.loads(row[0]) if row else {"items": [], "dates": None}


async def set_group_pending_changes(admin_id: int, group_name: str, payload: dict[str, Any]) -> None:
    async with db_connect(DB_PATH) as db:
        await db.execute(_PENDING_CHANGES_SQL)
        await db.execute(
            "INSERT OR REPLACE INTO group_pending_changes VALUES (?, ?, ?, ?);",
            (int(admin_id), _lesson_key(group_name), json.dumps(payload, ensure_ascii=False),
             now_tashkent().isoformat()),
        )
        await db.commit()


async def take_group_pending_changes(admin_id: int, group_name: str) -> dict[str, Any]:
    """Reads AND clears the batch; a second tap at the same moment gets nothing."""
    payload = await get_group_pending_changes(admin_id, group_name)
    async with db_connect(DB_PATH) as db:
        cur = await db.execute(
            "DELETE FROM group_pending_changes WHERE admin_id = ? AND group_key = ?;",
            (int(admin_id), _lesson_key(group_name)),
        )
        await db.commit()
        if not cur.rowcount:
            return {"items": [], "dates": None}
    return payload
