import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _resolve_path(env_key: str, default_relative: str) -> Path:
    raw_value = os.getenv(env_key, default_relative).strip()
    path = Path(raw_value)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def _parse_admin_ids(raw: str) -> list[int]:
    admin_ids: list[int] = []
    for item in raw.split(","):
        cleaned = item.strip()
        if cleaned:
            try:
                admin_ids.append(int(cleaned))
            except ValueError:
                continue
    return admin_ids


BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()

# Payment card shown in payment reminders ("💳 To‘lov uchun karta" / "👤 Karta
# egasi"). Either name works in .env; when empty those lines are omitted.
PAYMENT_CARD_NUMBER: str = (
    os.getenv("PAYMENT_CARD_NUMBER", "").strip() or os.getenv("CARD_NUMBER", "").strip()
)
PAYMENT_CARD_OWNER: str = (
    os.getenv("PAYMENT_CARD_OWNER", "").strip() or os.getenv("CARD_OWNER", "").strip()
)


def get_payment_card() -> tuple[str, str]:
    """(card_number, card_owner) from config/env at call time ('' when unset)."""
    number = (
        os.getenv("PAYMENT_CARD_NUMBER", "").strip()
        or os.getenv("CARD_NUMBER", "").strip()
        or PAYMENT_CARD_NUMBER
    )
    owner = (
        os.getenv("PAYMENT_CARD_OWNER", "").strip()
        or os.getenv("CARD_OWNER", "").strip()
        or PAYMENT_CARD_OWNER
    )
    return number, owner
SPREADSHEET_ID: str = os.getenv("SPREADSHEET_ID", "").strip()
ADMIN_IDS: list[int] = _parse_admin_ids(os.getenv("ADMIN_IDS", ""))

# Main (primary) admin: ADMIN_ID from .env, otherwise the first of ADMIN_IDS.
# Only this account may use "🔄 Rolni almashtirish" (Admin / Ustoz / Talaba /
# Ota-ona menu switcher); secondary admins (👑 Adminlar) never see it.
_MAIN_ADMIN_RAW = os.getenv("ADMIN_ID", "").strip()
try:
    MAIN_ADMIN_ID: int | None = int(_MAIN_ADMIN_RAW) if _MAIN_ADMIN_RAW else None
except ValueError:
    MAIN_ADMIN_ID = None
if MAIN_ADMIN_ID is None and ADMIN_IDS:
    MAIN_ADMIN_ID = ADMIN_IDS[0]
if MAIN_ADMIN_ID is not None and MAIN_ADMIN_ID not in ADMIN_IDS:
    ADMIN_IDS.insert(0, MAIN_ADMIN_ID)



# ----------------------------------------------------------------------
# 🧾 Payment receipts -> admin group "Cheklar" topic (all optional)
# ----------------------------------------------------------------------


def _optional_int(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on", "ha"}


# Private admin group (-100...) and its "Cheklar" topic (message_thread_id).
PAYMENT_LOG_CHAT_ID: int | None = _optional_int("PAYMENT_LOG_CHAT_ID")
PAYMENT_LOG_THREAD_ID: int | None = _optional_int("PAYMENT_LOG_THREAD_ID")
# The person who sees the card balance and presses "✅ Pul tushdi".
CARD_OWNER_ID: int | None = _optional_int("CARD_OWNER_ID")
CARD_OWNER_NAME: str = os.getenv("CARD_OWNER_NAME", "").strip() or "Karta egasi"
# A bank receipt dated more than this many days ago is not accepted (0 = no limit).
_MAX_AGE = _optional_int("MAX_RECEIPT_AGE_DAYS")
MAX_RECEIPT_AGE_DAYS: int = 45 if _MAX_AGE is None else max(0, _MAX_AGE)
# Post every submitted / attached receipt to the topic automatically.
PAYMENT_LOG_AUTO_SEND: bool = _env_bool("PAYMENT_LOG_AUTO_SEND", True)

# ----------------------------------------------------------------------
# Mishkat AI Assistant (Google Gemini via the google-genai SDK)
# ----------------------------------------------------------------------
# Without GEMINI_API_KEY the assistant is simply OFF: no client is created,
# nothing is sent to Google and every existing menu keeps working unchanged.
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
# Primary model (GEMINI_PRIMARY_MODEL, else a legacy GEMINI_MODEL, else
# gemini-3.5-flash). When it is rate-limited / unavailable / unknown (429, 503,
# 404) the SAME request is retried immediately on the fallback model.
GEMINI_PRIMARY_MODEL: str = (
    os.getenv("GEMINI_PRIMARY_MODEL", "").strip()
    or os.getenv("GEMINI_MODEL", "").strip()
    or "gemini-3.5-flash"
)
GEMINI_FALLBACK_MODEL: str = (
    os.getenv("GEMINI_FALLBACK_MODEL", "").strip() or "gemini-3.5-flash-lite"
)
# Typed (text-only) requests go to the light, fast model first and move to the
# primary one when it is unavailable. Voice and receipt photos / PDFs always use
# the accurate primary model.
GEMINI_TEXT_MODEL: str = os.getenv("GEMINI_TEXT_MODEL", "").strip() or GEMINI_FALLBACK_MODEL
# Backwards-compatible alias (older code / logs refer to GEMINI_MODEL).
GEMINI_MODEL: str = GEMINI_PRIMARY_MODEL
AI_ENABLED: bool = bool(GEMINI_API_KEY)


# ----------------------------------------------------------------------
# 📱 Admin Mini App (all optional). Without a valid https WEBAPP_URL nothing is
# served and no button is shown.
# ----------------------------------------------------------------------


def _webapp_url(raw: str) -> str:
    from urllib.parse import urlsplit

    parts = urlsplit(raw.strip())
    if parts.scheme != "https" or not parts.hostname:
        return ""
    path = parts.path.rstrip("/") or "/app"
    return f"https://{parts.netloc}{path}/"


WEBAPP_URL: str = _webapp_url(os.getenv("WEBAPP_URL", ""))
WEBAPP_HOST: str = os.getenv("WEBAPP_HOST", "").strip() or "127.0.0.1"
WEBAPP_PORT: int = _optional_int("WEBAPP_PORT") or 8088


# 👁 Kuzatuvchi (observer): a read-only role managed by admins. Observers get
# one mirrored copy of every private message sent to Ustoz / Talaba / Ota-ona
# (never Admin messages, never group chats). They have no write actions and no AI.
OBSERVER_ROLE: str = "observer"
OBSERVER_MIRRORED_ROLES: tuple[str, ...] = ("teacher", "student", "parent")


def is_main_admin(user_id: object) -> bool:
    try:
        return MAIN_ADMIN_ID is not None and int(str(user_id)) == MAIN_ADMIN_ID
    except (TypeError, ValueError):
        return False


def _parse_optional_int(raw: str) -> int | None:
    try:
        return int(raw.strip()) if raw and raw.strip() else None
    except ValueError:
        return None


# Annual archive reports (Mishkat_Yillik_Hisobot_*.html) are delivered here;
# falls back to ADMIN_IDS[0] when BACKUP_CHAT_ID is not set.
BACKUP_CHAT_ID: int | None = _parse_optional_int(os.getenv("BACKUP_CHAT_ID", ""))
BACKUP_THREAD_ID: int | None = _parse_optional_int(os.getenv("BACKUP_THREAD_ID", ""))

CREDENTIALS_PATH: Path = _resolve_path("CREDENTIALS_PATH", "credentials.json")
DB_PATH: Path = _resolve_path("DB_PATH", "data/bot.db")

# SQLite-first: Google Sheets is read from a local copy and written through the
# durable sync_queue. SHEETS_MIRROR=0 is the emergency switch back to live Sheets.
SHEETS_MIRROR: bool = _env_bool("SHEETS_MIRROR", True)

TIMEZONE_NAME: str = "Asia/Tashkent"
TZ: ZoneInfo = ZoneInfo(TIMEZONE_NAME)

STUDENT_SHEET_NAME: str = "Baza_Talabalar"
GROUP_SHEET_NAME: str = "Guruhlar"

PENDING_ACTION_DELAY_SECONDS: int = 300

# Length of one lesson (session) in minutes. The teacher attendance escalation
# counts 1.5h / 2.5h / 3h from the lesson END = start time + this duration.
LESSON_DURATION_MINUTES: int = max(
    1, _parse_optional_int(os.getenv("LESSON_DURATION_MINUTES", "")) or 90
)
# ----------------------------------------------------------------------
# Public centre info for the Guest menu ("📍 Manzil va aloqa").
# Set these in .env; empty values are hidden from the message.
# ----------------------------------------------------------------------
# Monthly fee (so'm) given to every group that has none configured: the startup
# backfill (silent, no Telegram messages) and every newly created group.
DEFAULT_GROUP_FEE: int = 425000
CENTER_NAME: str = os.getenv("CENTER_NAME", "Mishkat NTM").strip()
CENTER_ADDRESS: str = os.getenv("CENTER_ADDRESS", "").strip()
CENTER_LANDMARK: str = os.getenv("CENTER_LANDMARK", "").strip()
CENTER_PHONE: str = os.getenv("CENTER_PHONE", "").strip()
CENTER_PHONE_2: str = os.getenv("CENTER_PHONE_2", "").strip()
# Official contact number reused for leads that were already contacted. It is the
# same number shown in "📍 Manzil va aloqa" (first configured centre phone).
SUPPORT_PHONE: str = CENTER_PHONE or CENTER_PHONE_2
CENTER_TELEGRAM: str = os.getenv("CENTER_TELEGRAM", "").strip()
CENTER_INSTAGRAM: str = os.getenv("CENTER_INSTAGRAM", "").strip()
CENTER_WORKING_HOURS: str = os.getenv("CENTER_WORKING_HOURS", "").strip()
CENTER_MAP_URL: str = os.getenv("CENTER_MAP_URL", "").strip()


def _parse_float(raw: str) -> float | None:
    try:
        return float(raw.strip()) if raw and raw.strip() else None
    except ValueError:
        return None


CENTER_LATITUDE: float | None = _parse_float(os.getenv("CENTER_LATITUDE", ""))
CENTER_LONGITUDE: float | None = _parse_float(os.getenv("CENTER_LONGITUDE", ""))
