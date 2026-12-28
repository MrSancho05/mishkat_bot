"""
Shared fakes for the Mishkat test-suite. Nothing here talks to Telegram,
Google Sheets or Gemini: a tiny in-memory worksheet replaces gspread.
"""

import os
import re
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="mishkat_tests_")
os.environ.setdefault("BOT_TOKEN", "123456:TEST")
os.environ["DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ.setdefault("ADMIN_IDS", "1")
os.environ.setdefault("ADMIN_ID", "1")
os.environ.setdefault("GEMINI_API_KEY", "")
# A developer's real card must never reach a test, and the fixed receipt dates of
# the fakes must not expire. Tests of these checks set the values themselves.
for _name in ("PAYMENT_CARD_NUMBER", "CARD_NUMBER", "PAYMENT_CARD_OWNER", "CARD_OWNER", "CARD_OWNER_NAME"):
    os.environ[_name] = ""
os.environ["MAX_RECEIPT_AGE_DAYS"] = "0"

import gspread  # noqa: E402
import pytest  # noqa: E402


def a1_to_rc(a1: str) -> tuple[int, int]:
    m = re.match(r"([A-Z]+)(\d+)", a1)
    col = 0
    for ch in m.group(1):
        col = col * 26 + ord(ch) - 64
    return int(m.group(2)) - 1, col - 1


class FakeWS:
    def __init__(self, title: str, rows: list[list[str]]):
        self.title = title
        self.id = 1
        self.rows = [list(r) for r in rows]
        self.col_count = 30
        self.row_count = 200

    def get_all_values(self):
        width = max((len(r) for r in self.rows), default=0)
        return [r + [""] * (width - len(r)) for r in self.rows]

    def _set(self, r: int, c: int, v: str) -> None:
        while len(self.rows) <= r:
            self.rows.append([])
        row = self.rows[r]
        while len(row) <= c:
            row.append("")
        row[c] = v

    def batch_update(self, updates, **_kw):
        for u in updates:
            r, c = a1_to_rc(u["range"].split(":")[0])
            for i, vals in enumerate(u["values"]):
                for j, v in enumerate(vals):
                    self._set(r + i, c + j, v)

    def row_values(self, n: int):
        return list(self.rows[n - 1]) if 0 < n <= len(self.rows) else []

    def update(self, a1, values, **_kw):
        r, c = a1_to_rc(a1.split(":")[0])
        for i, vals in enumerate(values):
            for j, v in enumerate(vals):
                self._set(r + i, c + j, v)

    def add_cols(self, n: int) -> None:
        self.col_count += n

    def resize(self, **_kw):
        return None

    def batch_clear(self, _ranges):
        return None

    def cell_text(self, r: int, c: int) -> str:
        """Value as Sheets would DISPLAY it (leading apostrophe hidden)."""
        try:
            return str(self.rows[r][c]).lstrip("'")
        except IndexError:
            return ""


class FakeSS:
    def __init__(self, sheets: list[FakeWS]):
        self.sheets = {ws.title: ws for ws in sheets}
        self.requests: list[dict] = []

    def worksheet(self, title):
        if title in self.sheets:
            return self.sheets[title]
        raise gspread.WorksheetNotFound(title)

    def worksheets(self):
        return list(self.sheets.values())

    def add_worksheet(self, title, rows=100, cols=26):
        ws = FakeWS(title, [])
        ws.id = max((w.id for w in self.sheets.values()), default=0) + 1
        ws.row_count, ws.col_count = rows, cols
        self.sheets[title] = ws
        return ws

    def batch_update(self, body):
        for req in body.get("requests", []):
            self.requests.append(req)
            props = (req.get("updateSheetProperties") or {}).get("properties")
            if props and "hidden" in props:
                for w in self.sheets.values():
                    if w.id == props["sheetId"]:
                        w.isSheetHidden = bool(props["hidden"])
            ins = req.get("insertRange")
            if ins and ins.get("shiftDimension") == "COLUMNS":
                rng = ins["range"]
                ws = next(w for w in self.sheets.values() if w.id == rng["sheetId"])
                for r in range(rng["startRowIndex"], rng["endRowIndex"]):
                    while len(ws.rows) <= r:
                        ws.rows.append([])
                    row = ws.rows[r]
                    while len(row) < rng["startColumnIndex"]:
                        row.append("")
                    for _ in range(rng["endColumnIndex"] - rng["startColumnIndex"]):
                        row.insert(rng["startColumnIndex"], "")
        return {}

    def fetch_sheet_metadata(self, params=None):
        return {"sheets": []}


def make_manager(ws_list: list[FakeWS], group: dict):
    """A SheetsManager wired to in-memory sheets (no network)."""
    from app.sheets import SheetsManager

    sm = SheetsManager.__new__(SheetsManager)
    sm._lock = threading.RLock()
    sm._execute_with_retry = lambda f, *a, **k: f(*a, **k)
    sm._retry_sheets_op = sm._execute_with_retry
    sm._cycle_snapshot_cache = {}
    sm._ws_cache = {}
    ss = FakeSS(ws_list)
    sm._get_spreadsheet = lambda: ss
    sm._fake_ss = ss
    state = {"group": dict(group), "counter": int(group.get("Otilgan_Dars_Hisoblagich") or 0)}

    def _get_group(_name):
        return dict(state["group"])

    def _update_group(_name, updates):
        state["group"].update(updates)
        return True

    def _increment(_name):
        state["counter"] += 1
        state["group"]["Otilgan_Dars_Hisoblagich"] = str(state["counter"])
        return state["counter"], int(state["group"].get("Oylik_Dars_Soni") or 12)

    sm.get_group = _get_group
    sm.update_group = _update_group
    sm.increment_group_lesson_counter = _increment
    sm.invalidate_all_caches = lambda: None
    sm._fake_state = state
    return sm


def cycle_rows(title: str, headers: list[str], students: list[tuple[str, str, list[str]]]):
    rows = [[title], ["Talaba_ID", "F.I.O.", *headers, "To'lov"]]
    for sid, name, marks in students:
        rows.append([sid, name, *marks, *[""] * (len(headers) - len(marks)), ""])
    return rows


@pytest.fixture
def kids_group() -> dict:
    return {
        "Guruh_Nomi": "Кидс 2",
        "Dars_Kunlari": "Chor, Shan",
        "Dars_Vaqti": "Chor 16:30, Shan 13:30",
        "Otilgan_Dars_Hisoblagich": "2",
        "Oylik_Dars_Soni": "8",
    }


@pytest.fixture(autouse=True)
def _frozen_period_today(monkeypatch):
    """
    Lesson-period phrases are tense-aware ("bo'lib o'tgan" once the period's
    last date is before today, "bo'lib o'tadigan" otherwise). Freeze "today"
    far in the future so existing receipt/history expectations stay
    deterministic; tense tests override it explicitly.
    """
    from datetime import date as _date

    from app.services import period_span

    monkeypatch.setattr(period_span, "today_tashkent_date", lambda: _date(2099, 1, 1))
    yield


def date_legacy_rows(student_id, start=None):
    """
    Gives every undated old-debt row of ``student_id`` a consecutive 4-week
    lesson range (an old month is never confirmed before its dates exist).
    """
    import asyncio as _asyncio
    from datetime import date as _date, timedelta as _td

    from app import database
    from app.services.period_span import spanned_months_label

    async def _go():
        cur = start or _date(2025, 9, 1)
        for row in await database.get_legacy_debts(str(student_id), include_paid=True):
            if str(row.get("period_start_date") or "").strip():
                continue
            end = cur + _td(days=25)
            await database.set_legacy_debt_period(
                int(row["id"]), cur.strftime("%d.%m.%Y"), end.strftime("%d.%m.%Y"),
                spanned_months_label(cur, end, "latn"),
            )
            cur = end + _td(days=3)

    _asyncio.run(_go())


@pytest.fixture(autouse=True)
def _no_leftover_blocked_users():
    """A chat one test made unreachable must not show up in the next one."""
    yield
    import sqlite3

    with sqlite3.connect(os.environ["DB_PATH"]) as db:
        # "operations": tests reuse the same fake message ids.
        for table in ("user_reachability", "operations"):
            try:
                db.execute(f"DELETE FROM {table};")
            except sqlite3.OperationalError:
                pass  # no test created the table yet
