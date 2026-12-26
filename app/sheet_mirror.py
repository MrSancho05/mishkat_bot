"""
Local copy of the Google spreadsheet + durable write-behind queue.

``MirrorSpreadsheet`` / ``MirrorWorksheet`` offer the part of the gspread API
the bot uses, but answer from memory (persisted in SQLite: ``sheet_tabs`` /
``sheet_rows``). A write changes the local copy and adds a ``sync_queue`` row in
ONE SQLite transaction and returns at once; ``app/services/sheet_sync.py``
replays the queue against Google Sheets.

Every queued write is positional ("these cells of this tab"), so running it
twice leaves the same sheet: a repeated operation can never add a second row.
It also remembers who lived in the touched rows (columns A:B), so rows a person
moved by hand in Google Sheets are found again instead of being overwritten.
"""

import contextvars
import copy
import difflib
import json
import logging
import random
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

import gspread

from app.db_conn import connect_sync

logger = logging.getLogger(__name__)

STRUCTURAL = {
    "insertRange", "insertDimension", "deleteDimension", "addSheet", "deleteSheet",
    "duplicateSheet",
}
LOCAL_NOOP = {"mergeCells", "unmergeCells", "updateBorders", "appendDimension"}
MAX_ANCHOR_ROWS = 400

SCHEMA = """
CREATE TABLE IF NOT EXISTS sheet_tabs (
    sheet_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    idx INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    row_count INTEGER NOT NULL DEFAULT 200,
    col_count INTEGER NOT NULL DEFAULT 26,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_sheet_tabs_title ON sheet_tabs(title);
CREATE TABLE IF NOT EXISTS sheet_rows (
    sheet_id INTEGER NOT NULL,
    row_idx INTEGER NOT NULL,
    key1 TEXT NOT NULL DEFAULT '',
    key2 TEXT NOT NULL DEFAULT '',
    values_json TEXT NOT NULL,
    colors_json TEXT NOT NULL DEFAULT '',
    formulas_json TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (sheet_id, row_idx)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_sheet_rows_key ON sheet_rows(sheet_id, key1);
CREATE TABLE IF NOT EXISTS sync_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    entity_type TEXT NOT NULL,
    action TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    sheet_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_sync_queue_status ON sync_queue(status, id);
CREATE INDEX IF NOT EXISTS ix_sync_queue_sheet ON sync_queue(sheet_id, status);
CREATE TABLE IF NOT EXISTS sync_state (key TEXT PRIMARY KEY, value TEXT);
"""

_ENTITY = {
    "Baza_Talabalar": "students",
    "Guruhlar": "groups",
    "Ustozlar": "teachers",
    "Qiziquvchilar_Lidlar": "leads",
    "Audit_Log": "audit",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")


def entity_of(title: str) -> str:
    if title in _ENTITY:
        return _ENTITY[title]
    return "attendance" if re.search(r"_\d{4}$", title) else "sheet"


def col_letter(col_0: int) -> str:
    n, out = col_0 + 1, ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def quote_title(title: str) -> str:
    return "'" + title.replace("'", "''") + "'"


_CELL_RE = re.compile(r"^\$?([A-Za-z]*)\$?(\d*)$")


def _split_cell(ref: str) -> tuple[Optional[int], Optional[int]]:
    m = _CELL_RE.match(ref.strip())
    if not m or not ref.strip():
        raise ValueError(f"Bad A1 reference: {ref!r}")
    col = None
    if m.group(1):
        col = 0
        for ch in m.group(1).upper():
            col = col * 26 + ord(ch) - 64
        col -= 1
    return (int(m.group(2)) - 1 if m.group(2) else None), col


def parse_a1(a1: str) -> tuple[int, Optional[int], int, Optional[int]]:
    """'B2:D' -> (row0, row_end_exclusive | None, col0, col_end_exclusive | None)."""
    a1 = a1.rsplit("!", 1)[-1]
    first, _, last = a1.partition(":")
    r0, c0 = _split_cell(first)
    if not last:
        return r0 or 0, None if r0 is None else r0 + 1, c0 or 0, None if c0 is None else c0 + 1
    r1, c1 = _split_cell(last)
    return r0 or 0, None if r1 is None else r1 + 1, c0 or 0, None if c1 is None else c1 + 1


def shown(value: Any) -> str:
    """The text Sheets displays for a USER_ENTERED value (as far as we can know)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value)
    return text[1:] if text.startswith("'") else text


def color_tuple(bg: Optional[dict[str, Any]]) -> Optional[tuple[float, float, float]]:
    if bg is None:
        return None
    rgb = tuple(round(float(bg.get(k) or 0.0), 4) for k in ("red", "green", "blue"))
    return None if rgb == (1.0, 1.0, 1.0) else rgb  # type: ignore[return-value]


class Row:
    __slots__ = ("values", "colors", "formulas")

    def __init__(self, values: Iterable[str] = (), colors: Any = None, formulas: Any = None):
        self.values: list[str] = list(values)
        self.colors: dict[int, tuple[float, float, float]] = colors or {}
        self.formulas: dict[int, str] = formulas or {}

    def copy(self) -> "Row":
        return Row(self.values, dict(self.colors), dict(self.formulas))

    def key(self) -> list[str]:
        v = self.values
        return [v[0] if v else "", v[1] if len(v) > 1 else ""]

    def set(self, col: int, raw: Any) -> None:
        while len(self.values) <= col:
            self.values.append("")
        self.values[col] = shown(raw)
        if isinstance(raw, str) and raw.startswith("="):
            self.formulas[col] = raw
            self.values[col] = ""
        else:
            self.formulas.pop(col, None)

    def shift(self, at: int, n: int) -> None:
        """n > 0: n blank cells inserted at ``at``; n < 0: -n cells deleted."""
        if n > 0:
            if len(self.values) > at:
                self.values[at:at] = [""] * n
        else:
            del self.values[at : at - n]
        for name in ("colors", "formulas"):
            old = getattr(self, name)
            new = {}
            for c, v in old.items():
                if c < at:
                    new[c] = v
                elif n > 0 or c >= at - n:
                    new[c + n] = v
            setattr(self, name, new)

    def blank(self) -> bool:
        return not any(self.values)


class Tab:
    def __init__(self, sheet_id: int, title: str, idx: int = 0, hidden: bool = False,
                 row_count: int = 200, col_count: int = 26) -> None:
        self.sheet_id, self.title, self.idx, self.hidden = sheet_id, title, idx, hidden
        self.row_count, self.col_count = row_count, col_count
        self.rows: list[Row] = []
        self.version = 0

    def used(self) -> int:
        n = len(self.rows)
        while n and self.rows[n - 1].blank():
            n -= 1
        return n

    def row(self, r: int) -> Row:
        while len(self.rows) <= r:
            self.rows.append(Row())
        return self.rows[r]

    def key(self, r: int) -> list[str]:
        return self.rows[r].key() if 0 <= r < len(self.rows) else ["", ""]

    def window(self, r0: int, n: int) -> list[list[str]]:
        out = []
        for r in range(r0, r0 + n):
            vals = list(self.rows[r].values) if r < len(self.rows) else []
            while vals and not vals[-1]:
                vals.pop()
            out.append(vals)
        return out

    def grid(self, formulas: bool = False) -> list[list[str]]:
        n = self.used()
        width = 0
        out: list[list[str]] = []
        for row in self.rows[:n]:
            vals = list(row.values)
            if formulas:
                for c, f in row.formulas.items():
                    if c < len(vals):
                        vals[c] = f
            while vals and not vals[-1]:
                vals.pop()
            width = max(width, len(vals))
            out.append(vals)
        return [v + [""] * (width - len(v)) for v in out]


class Recorder:
    """What one user action changed (↩️ Undo): per tab the rows before its first
    write and the chain of versions its writes produced."""

    def __init__(self) -> None:
        self.open = True
        self.before: dict[int, list[Row]] = {}
        self.first: dict[int, int] = {}
        self.last: dict[int, int] = {}
        self.broken = False  # somebody else wrote in between / a tab was added


#: Follows the action into asyncio.to_thread() (contexts are copied there).
RECORDER: contextvars.ContextVar[Optional[Recorder]] = contextvars.ContextVar("sheet_recorder", default=None)


class MirrorStore:
    def __init__(self, db_path: Any) -> None:
        self.db_path = str(db_path)
        self.lock = threading.RLock()
        self.on_enqueue: Optional[Callable[[], None]] = None
        self.tabs: dict[int, Tab] = {}
        self._db = connect_sync(self.db_path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL;")
        self._db.executescript(SCHEMA)
        self._load()

    # -- persistence ---------------------------------------------------
    def _load(self, only: Optional[int] = None) -> None:
        with self.lock:
            where, args = ("", ()) if only is None else (" WHERE sheet_id = ?", (only,))
            if only is None:
                self.tabs = {}
            else:
                self.tabs.pop(only, None)
            for sid, title, idx, hidden, rc, cc in self._db.execute(
                "SELECT sheet_id, title, idx, hidden, row_count, col_count FROM sheet_tabs" + where, args
            ):
                self.tabs[sid] = Tab(sid, title, idx, bool(hidden), rc, cc)
            for sid, r, vals, colors, formulas in self._db.execute(
                "SELECT sheet_id, row_idx, values_json, colors_json, formulas_json "
                f"FROM sheet_rows{where} ORDER BY sheet_id, row_idx", args
            ):
                tab = self.tabs.get(sid)
                if tab is None:
                    continue
                tab.row(r)
                tab.rows[r] = Row(
                    json.loads(vals),
                    {int(k): tuple(v) for k, v in json.loads(colors).items()} if colors else {},
                    {int(k): v for k, v in json.loads(formulas).items()} if formulas else {},
                )

    def _save_tab_meta(self, tab: Tab) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO sheet_tabs "
            "(sheet_id, title, idx, hidden, row_count, col_count, updated_at) VALUES (?,?,?,?,?,?,?)",
            (tab.sheet_id, tab.title, tab.idx, int(tab.hidden), tab.row_count, tab.col_count, utc_now()),
        )

    def _save_rows(self, tab: Tab, rows: Iterable[int]) -> None:
        data = []
        for r in sorted(set(rows)):
            if r >= len(tab.rows):
                continue
            row = tab.rows[r]
            k = row.key()
            data.append((
                tab.sheet_id, r, k[0], k[1], json.dumps(row.values, ensure_ascii=False),
                json.dumps(row.colors) if row.colors else "",
                json.dumps(row.formulas, ensure_ascii=False) if row.formulas else "",
            ))
        self._db.executemany("INSERT OR REPLACE INTO sheet_rows VALUES (?,?,?,?,?,?,?)", data)
        self._db.execute(
            "DELETE FROM sheet_rows WHERE sheet_id = ? AND row_idx >= ?", (tab.sheet_id, len(tab.rows))
        )

    def _drop_tab(self, sheet_id: int) -> None:
        self.tabs.pop(sheet_id, None)
        self._db.execute("DELETE FROM sheet_tabs WHERE sheet_id = ?", (sheet_id,))
        self._db.execute("DELETE FROM sheet_rows WHERE sheet_id = ?", (sheet_id,))

    def transaction(self) -> "_Tx":
        return _Tx(self)

    # -- state ----------------------------------------------------------
    def get_state(self, key: str, default: str = "") -> str:
        with self.lock:
            row = self._db.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_state(self, key: str, value: str) -> None:
        with self.lock:
            self._db.execute("INSERT OR REPLACE INTO sync_state VALUES (?, ?)", (key, value))

    @property
    def ready(self) -> bool:
        return self.get_state("ready") == "1"

    # -- queue ----------------------------------------------------------
    def enqueue(self, action: str, payload: dict[str, Any], sheet_id: Optional[int],
                entity: str, operation_id: Optional[str] = None) -> bool:
        """Must run inside ``transaction()``. False = this operation_id is queued already."""
        now = utc_now()
        cur = self._db.execute(
            "INSERT OR IGNORE INTO sync_queue (operation_id, entity_type, action, payload_json, "
            "status, created_at, updated_at, sheet_id) VALUES (?,?,?,?,'pending',?,?,?)",
            (operation_id or uuid.uuid4().hex, entity, action,
             json.dumps(payload, ensure_ascii=False), now, now, sheet_id),
        )
        return cur.rowcount > 0

    def query(self, sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self.lock:
            cur = self._db.cursor()
            cur.row_factory = sqlite3.Row
            return cur.execute(sql, tuple(args)).fetchall()

    def execute(self, sql: str, args: Iterable[Any] = ()) -> int:
        with self.lock:
            return self._db.execute(sql, tuple(args)).rowcount

    def counts(self) -> dict[str, int]:
        rows = self.query("SELECT status, COUNT(*) AS n FROM sync_queue WHERE status != 'done' GROUP BY status")
        got = {r["status"]: r["n"] for r in rows}
        return {
            "pending": got.get("pending", 0) + got.get("processing", 0),
            "failed": got.get("failed", 0),
        }

    def dirty_sheets(self) -> set[int]:
        """Tabs with a write Google has not confirmed (pending, processing or failed)."""
        return {
            r["sheet_id"]
            for r in self.query("SELECT DISTINCT sheet_id FROM sync_queue WHERE status != 'done'")
            if r["sheet_id"] is not None
        }

    # -- local writes -----------------------------------------------------
    def tab(self, sheet_id: int) -> Tab:
        tab = self.tabs.get(sheet_id)
        if tab is None:
            raise gspread.WorksheetNotFound(str(sheet_id))
        return tab

    def write_values(self, sheet_id: int, blocks: list[tuple[int, int, list[list[Any]]]],
                     input_option: str = "USER_ENTERED", operation_id: Optional[str] = None) -> None:
        """blocks: (row0, col0, values). None cells are left untouched (as in the API)."""
        blocks = [b for b in blocks if b[2]]
        if not blocks:
            return
        with self.transaction() as tx:
            tab = tx.touch(sheet_id)
            rows = {r0 + i for r0, _c, vals in blocks for i in range(len(vals))}
            before = {r: tab.key(r) for r in rows}
            for r0, c0, vals in blocks:
                for i, line in enumerate(vals):
                    row = tab.row(r0 + i)
                    for j, raw in enumerate(line):
                        if raw is not None:
                            row.set(c0 + j, raw)
                    tab.col_count = max(tab.col_count, c0 + len(line))
            tab.row_count = max(tab.row_count, max(rows) + 1)
            tx.changed(tab, rows)
            payload = {
                "opt": input_option,
                "data": [{"r": r0, "c": c0, "v": vals} for r0, c0, vals in blocks],
                "rows": _anchors(before, {r: tab.key(r) for r in rows}),
            }
            self.enqueue("values", payload, sheet_id, entity_of(tab.title), operation_id)

    def apply_requests(self, requests: list[dict[str, Any]], operation_id: Optional[str] = None) -> None:
        """Runs batchUpdate requests locally and queues them: formatting in one
        item, every structural change (rows / columns / tabs) in its own."""
        if not requests:
            return
        requests = copy.deepcopy(requests)
        with self.transaction() as tx:
            plain: list[dict[str, Any]] = []
            anchors: dict[int, dict[int, list[Any]]] = {}

            def flush() -> None:
                if not plain:
                    return
                for sid in sorted({_sheet_of(q) or 0 for q in plain}):
                    part = [q for q in plain if (_sheet_of(q) or 0) == sid]
                    tab = self.tabs.get(sid)
                    self.enqueue(
                        "requests", {"requests": part, "rows": anchors.get(sid, {})},
                        sid, entity_of(tab.title if tab else ""),
                    )
                plain.clear()
                anchors.clear()

            for req in requests:
                kind = next(iter(req))
                if kind not in STRUCTURAL:
                    self._apply_plain(tx, kind, req[kind])
                    sid = _sheet_of(req)
                    tab = self.tabs.get(sid) if sid is not None else None
                    if tab is not None:
                        got = anchors.setdefault(sid, {})
                        for r in _rows_of(req, tab):
                            got.setdefault(r, [tab.key(r)])
                    plain.append(req)
                    continue
                flush()
                self._apply_structural(tx, kind, req)
            flush()

    def _apply_plain(self, tx: "_Tx", kind: str, body: dict[str, Any]) -> None:
        if kind == "repeatCell":
            fmt = ((body.get("cell") or {}).get("userEnteredFormat") or {})
            fields = str(body.get("fields") or "")
            if "backgroundColor" not in fmt or not ("backgroundColor" in fields or fields == "*"
                                                    or fields.endswith("userEnteredFormat")):
                return
            rng = body["range"]
            tab = tx.touch(rng["sheetId"])
            color = color_tuple(fmt["backgroundColor"])
            r0 = rng.get("startRowIndex", 0)
            r1 = min(rng.get("endRowIndex", tab.row_count), max(len(tab.rows), r0 + 1, rng.get("endRowIndex", 0)))
            c0, c1 = rng.get("startColumnIndex", 0), rng.get("endColumnIndex", tab.col_count)
            for r in range(r0, r1):
                row = tab.row(r)
                for c in range(c0, c1):
                    if color is None:
                        row.colors.pop(c, None)
                    else:
                        row.colors[c] = color
            tx.changed(tab, range(r0, r1))
        elif kind == "updateSheetProperties":
            props = body["properties"]
            tab = tx.touch(props["sheetId"])
            if "hidden" in props:
                tab.hidden = bool(props["hidden"])
            if "title" in props:
                tab.title = props["title"]
            size = props.get("gridProperties") or {}
            tab.row_count = size.get("rowCount", tab.row_count)
            tab.col_count = size.get("columnCount", tab.col_count)
            tx.changed(tab, ())
        elif kind not in LOCAL_NOOP:
            # Still sent to Google; the next download brings its effect back.
            logger.warning("sheet mirror: request %s has no local effect", kind)

    def _apply_structural(self, tx: "_Tx", kind: str, req: dict[str, Any]) -> None:
        body = req[kind]
        payload: dict[str, Any] = {"requests": [req], "rows": {}, "structural": kind}
        if kind == "addSheet":
            props = body["properties"]
            sid = props.setdefault("sheetId", self.new_sheet_id())
            grid = props.get("gridProperties") or {}
            tab = Tab(sid, props["title"], max((t.idx for t in self.tabs.values()), default=-1) + 1,
                      False, grid.get("rowCount", 200), grid.get("columnCount", 26))
            tx.new_tab(tab)
        elif kind == "duplicateSheet":
            src = self.tab(body["sourceSheetId"])
            sid = body.setdefault("newSheetId", self.new_sheet_id())
            tab = Tab(sid, body["newSheetName"], max(t.idx for t in self.tabs.values()) + 1,
                      src.hidden, src.row_count, src.col_count)
            tab.rows = [r.copy() for r in src.rows]
            tx.new_tab(tab)
        elif kind == "deleteSheet":
            sid = body["sheetId"]
            tab = self.tab(sid)
            tx.touch(sid)
            tx.deleted(tab)
        else:
            rng = body["range"]
            sid = rng["sheetId"]
            tab = tx.touch(sid)
            by_rows = rng.get("dimension") == "ROWS" or body.get("shiftDimension") == "ROWS"
            if kind == "insertRange":
                r0, r1 = rng["startRowIndex"], rng["endRowIndex"]
                c0, c1 = rng.get("startColumnIndex", 0), rng.get("endColumnIndex", tab.col_count)
            else:
                lo, hi = rng["startIndex"], rng["endIndex"]
                r0, r1 = (lo, hi) if by_rows else (0, len(tab.rows))
                c0, c1 = (0, tab.col_count) if by_rows else (lo, hi)
            keys = {r: [tab.key(r)] for r in range(r0, min(r1, r0 + MAX_ANCHOR_ROWS))}
            before = tab.window(r0, 4)
            grow = -1 if kind == "deleteDimension" else 1
            if by_rows:
                if kind == "deleteDimension":
                    del tab.rows[r0:r1]
                else:
                    tab.row(r0 - 1) if r0 else None
                    tab.rows[r0:r0] = [Row() for _ in range(r1 - r0)]
                    # The rows below r0 move down: they are what must be recognised.
                    keys = {r0: [before[0][:2] + [""] * (2 - len(before[0][:2]))]}
                tab.row_count = max(1, tab.row_count + grow * (r1 - r0))
                tx.changed(tab, range(r0, len(tab.rows)))
            else:
                for r in range(r0, min(r1, len(tab.rows))):
                    tab.rows[r].shift(c0, grow * (c1 - c0))
                if kind != "insertRange":
                    tab.col_count = max(1, tab.col_count + grow * (c1 - c0))
                tx.changed(tab, range(r0, min(r1, len(tab.rows))))
            payload["rows"] = keys
            payload["probe"] = {"r": r0, "before": before, "after": tab.window(r0, 4)}
        self.enqueue("structure", payload, sid, entity_of(tab.title))

    def rows_copy(self, sheet_id: int) -> Optional[list[Row]]:
        with self.lock:
            tab = self.tabs.get(sheet_id)
            return [r.copy() for r in tab.rows] if tab else None

    def restore(self, changes: dict[int, tuple[list[Row], list[Row], int]]) -> bool:
        """changes: {sheet_id: (rows before, rows after, version after)}. Puts the
        old rows back and queues that for Google. Rows other people changed in
        the meantime are kept; False (and nothing done) if these very rows were."""
        with self.lock:
            plans = []
            for sid, (old, new, version) in changes.items():
                tab = self.tabs.get(sid)
                if tab is None:
                    return False
                ops = _row_ops(old, new)
                if tab.version != version:
                    if len(tab.rows) != len(new) or any(o[0] != "set" for o in ops):
                        return False
                    if any(_content(tab.rows[o[1]]) != _content(new[o[1]]) for o in ops):
                        return False
                plans.append((sid, ops))
            for sid, ops in plans:
                self._apply_row_ops(sid, ops)
            return True

    def _apply_row_ops(self, sid: int, ops: list[tuple[str, int, Any]]) -> None:
        for op, r, row in reversed(ops):  # bottom up: indexes above stay valid
            if op == "del":
                self.apply_requests([{"deleteDimension": {"range": {
                    "sheetId": sid, "dimension": "ROWS", "startIndex": r, "endIndex": r + 1}}}])
                continue
            if op == "ins":
                self.apply_requests([{"insertDimension": {"range": {
                    "sheetId": sid, "dimension": "ROWS", "startIndex": r, "endIndex": r + 1},
                    "inheritFromBefore": False}}])
            width = max(len(row.values), len(self.tab(sid).row(r).values))
            cells = list(row.values) + [""] * (width - len(row.values))
            now = self.tab(sid).rows[r]
            # Only cells that differ are written, so untouched numbers stay numbers.
            line = [
                None if c < len(now.values) and now.values[c] == v and now.formulas.get(c) == row.formulas.get(c)
                else row.formulas.get(c) or (v if v.isdigit() or not v else "'" + v)
                for c, v in enumerate(cells)
            ]
            colors = [c for c in range(width) if row.colors.get(c) != now.colors.get(c)]
            self.write_values(sid, [(r, 0, [line])])
            self.apply_requests([{"repeatCell": {
                "range": {"sheetId": sid, "startRowIndex": r, "endRowIndex": r + 1,
                          "startColumnIndex": c, "endColumnIndex": c + 1},
                "cell": {"userEnteredFormat": {"backgroundColor": dict(zip(
                    ("red", "green", "blue"), row.colors.get(c, (1.0, 1.0, 1.0))))}},
                "fields": "userEnteredFormat.backgroundColor"}} for c in colors])

    def new_sheet_id(self) -> int:
        while True:
            sid = random.randint(10_000_000, 2_000_000_000)
            if sid not in self.tabs:
                return sid


class _Tx:
    """Memory + SQLite change together: a failed commit reloads the memory."""

    def __init__(self, store: MirrorStore) -> None:
        self.s = store
        self.touched: dict[int, int] = {}  # sheet_id -> version before
        self.dirty: dict[int, set[int]] = {}
        self.removed: list[int] = []

    def __enter__(self) -> "_Tx":
        self.s.lock.acquire()
        try:
            self.s._db.execute("BEGIN IMMEDIATE")
        except BaseException:
            self.s.lock.release()
            raise
        return self

    def touch(self, sheet_id: int) -> Tab:
        tab = self.s.tab(sheet_id)
        if sheet_id not in self.touched:
            self.touched[sheet_id] = tab.version
            rec = RECORDER.get()
            if rec is not None and rec.open and tab.title != "Audit_Log":
                if sheet_id not in rec.before:
                    rec.before[sheet_id] = [r.copy() for r in tab.rows]
                    rec.first[sheet_id] = tab.version
                elif rec.last.get(sheet_id) != tab.version:
                    rec.broken = True
                rec.last[sheet_id] = tab.version + 1
        return tab

    def changed(self, tab: Tab, rows: Iterable[int]) -> None:
        self.dirty.setdefault(tab.sheet_id, set()).update(rows)

    def new_tab(self, tab: Tab) -> None:
        self.touched.setdefault(tab.sheet_id, 0)
        rec = RECORDER.get()
        if rec is not None and rec.open:
            rec.broken = True
        self.s.tabs[tab.sheet_id] = tab
        self.changed(tab, range(len(tab.rows)))

    def deleted(self, tab: Tab) -> None:
        self.dirty.pop(tab.sheet_id, None)
        self.removed.append(tab.sheet_id)
        self.s.tabs.pop(tab.sheet_id, None)

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        s = self.s
        try:
            if exc_type is None:
                try:
                    for sid in self.removed:
                        s._drop_tab(sid)
                    for sid, rows in self.dirty.items():
                        tab = s.tabs.get(sid)
                        if tab is not None:
                            tab.version += 1
                            s._save_tab_meta(tab)
                            s._save_rows(tab, rows)
                    s._db.execute("COMMIT")
                except BaseException:
                    self._undo()
                    raise
            else:
                self._undo()
        finally:
            s.lock.release()
        if exc_type is None and s.on_enqueue is not None:
            s.on_enqueue()

    def _undo(self) -> None:
        if self.s._db.in_transaction:
            self.s._db.execute("ROLLBACK")
        for sid, version in self.touched.items():
            self.s._load(only=sid)
            if sid in self.s.tabs:
                self.s.tabs[sid].version = version + 1000


def _content(row: Row) -> tuple[Any, ...]:
    vals = list(row.values)
    while vals and not vals[-1]:
        vals.pop()
    return (tuple(vals), tuple(sorted(row.colors.items())), tuple(sorted(row.formulas.items())))


def _row_ops(old: list[Row], new: list[Row]) -> list[tuple[str, int, Any]]:
    """How to turn ``new`` back into ``old``, top to bottom, in ``new`` indexes."""
    a, b = [_content(r) for r in new], [_content(r) for r in old]
    out: list[tuple[str, int, Any]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        common = min(i2 - i1, j2 - j1)
        out += [("set", i1 + k, old[j1 + k]) for k in range(common)]
        out += [("del", i1 + k, None) for k in range(common, i2 - i1)]
        # Several inserts at one place run in reverse, so they end up in order.
        out += [("ins", i2, old[j1 + k]) for k in range(common, j2 - j1)]
    return out


def _sheet_of(req: dict[str, Any]) -> Optional[int]:
    body = req[next(iter(req))]
    for holder in (body.get("range"), body.get("properties"), body):
        if isinstance(holder, dict) and "sheetId" in holder:
            return holder["sheetId"]
    return None


def _rows_of(req: dict[str, Any], tab: Tab) -> range:
    rng = req[next(iter(req))].get("range") or {}
    if "startRowIndex" not in rng:
        return range(0)
    start = rng["startRowIndex"]
    end = min(rng.get("endRowIndex", tab.used()), tab.used(), start + MAX_ANCHOR_ROWS)
    # A whole-column format ("D2:D") does not depend on who lives in the rows.
    return range(start, end) if "endRowIndex" in rng else range(0)


def _anchors(before: dict[int, list[str]], after: dict[int, list[str]]) -> dict[int, list[list[str]]]:
    out = {}
    for r in sorted(before)[:MAX_ANCHOR_ROWS]:
        out[r] = [before[r]] + ([after[r]] if after[r] != before[r] else [])
    return out


# ----------------------------------------------------------------------
# gspread-shaped facade
# ----------------------------------------------------------------------


class MirrorWorksheet:
    def __init__(self, store: MirrorStore, sheet_id: int) -> None:
        self._s = store
        self.id = sheet_id
        self._last_title = store.tab(sheet_id).title

    @property
    def _tab(self) -> Tab:
        return self._s.tab(self.id)

    @property
    def title(self) -> str:
        """Like in gspread, a handle still knows its name after the tab is deleted."""
        tab = self._s.tabs.get(self.id)
        if tab is not None:
            self._last_title = tab.title
        return self._last_title

    row_count = property(lambda self: self._tab.row_count)
    col_count = property(lambda self: self._tab.col_count)
    isSheetHidden = property(lambda self: self._tab.hidden)
    index = property(lambda self: self._tab.idx)
    #: Changes with every write / download of this tab (cache key).
    version = property(lambda self: self._tab.version)

    def __repr__(self) -> str:
        return f"<MirrorWorksheet {self.id}>"

    def get_all_values(self, value_render_option: str = "", **_kw: Any) -> list[list[str]]:
        with self._s.lock:
            return self._tab.grid(formulas=str(value_render_option) == "FORMULA")

    def row_values(self, row: int, **_kw: Any) -> list[str]:
        with self._s.lock:
            return self._tab.window(row - 1, 1)[0]

    def col_values(self, col: int, **_kw: Any) -> list[str]:
        out = [(r[col - 1] if len(r) >= col else "") for r in self.get_all_values()]
        while out and not out[-1]:
            out.pop()
        return out

    def update(self, range_name: Any, values: Any = None, value_input_option: str = "RAW", **_kw: Any) -> Any:
        if not isinstance(range_name, str):  # gspread 6 order: (values, range_name)
            range_name, values = values or "A1", range_name
        r0, _r1, c0, _c1 = parse_a1(range_name)
        self._s.write_values(self.id, [(r0, c0, values)], str(value_input_option))
        return {}

    def batch_update(self, data: list[dict[str, Any]], value_input_option: str = "RAW", **_kw: Any) -> Any:
        blocks = []
        for item in data:
            r0, _r1, c0, _c1 = parse_a1(item["range"])
            blocks.append((r0, c0, item["values"]))
        self._s.write_values(self.id, blocks, str(value_input_option))
        return {}

    def update_cell(self, row: int, col: int, value: Any) -> Any:
        self._s.write_values(self.id, [(row - 1, col - 1, [[value]])])
        return {}

    def append_row(self, values: list[Any], value_input_option: str = "RAW", **_kw: Any) -> dict[str, Any]:
        with self._s.lock:
            r = self._tab.used()
            self._s.write_values(self.id, [(r, 0, [list(values)])], str(value_input_option))
            last = col_letter(max(len(values), 1) - 1)
            return {"updates": {"updatedRange": f"{quote_title(self.title)}!A{r + 1}:{last}{r + 1}"}}

    def insert_row(self, values: list[Any], index: int = 1, value_input_option: str = "RAW", **_kw: Any) -> Any:
        with self._s.lock:
            self._dimension("insertDimension", "ROWS", index, index)
            self._s.write_values(self.id, [(index - 1, 0, [list(values)])], str(value_input_option))
        return {}

    def _dimension(self, kind: str, dim: str, start: int, end: Optional[int]) -> None:
        body: dict[str, Any] = {
            "range": {"sheetId": self.id, "dimension": dim, "startIndex": start - 1,
                      "endIndex": end if end is not None else start}
        }
        if kind == "insertDimension":
            body["inheritFromBefore"] = False
        self._s.apply_requests([{kind: body}])

    def delete_rows(self, start_index: int, end_index: Optional[int] = None) -> Any:
        self._dimension("deleteDimension", "ROWS", start_index, end_index)
        return {}

    def delete_columns(self, start_index: int, end_index: Optional[int] = None) -> Any:
        self._dimension("deleteDimension", "COLUMNS", start_index, end_index)
        return {}

    def resize(self, rows: Optional[int] = None, cols: Optional[int] = None) -> Any:
        grid = {}
        if rows is not None:
            grid["rowCount"] = rows
        if cols is not None:
            grid["columnCount"] = cols
        self._s.apply_requests([{"updateSheetProperties": {
            "properties": {"sheetId": self.id, "gridProperties": grid},
            "fields": ",".join(f"gridProperties/{k}" for k in grid),
        }}])
        return {}

    def add_cols(self, cols: int) -> None:
        self.resize(cols=self.col_count + cols)

    def add_rows(self, rows: int) -> None:
        self.resize(rows=self.row_count + rows)

    def update_title(self, title: str) -> Any:
        self._s.apply_requests([{"updateSheetProperties": {
            "properties": {"sheetId": self.id, "title": title}, "fields": "title"}}])
        return {}

    def format(self, ranges: Any, cell_format: dict[str, Any]) -> Any:
        requests = []
        for a1 in [ranges] if isinstance(ranges, str) else ranges:
            r0, r1, c0, c1 = parse_a1(a1)
            rng: dict[str, Any] = {"sheetId": self.id, "startRowIndex": r0, "startColumnIndex": c0}
            if r1 is not None:
                rng["endRowIndex"] = r1
            if c1 is not None:
                rng["endColumnIndex"] = c1
            requests.append({"repeatCell": {
                "range": rng, "cell": {"userEnteredFormat": cell_format},
                "fields": "userEnteredFormat(" + ",".join(cell_format) + ")",
            }})
        self._s.apply_requests(requests)
        return {}

    def batch_clear(self, ranges: list[str]) -> Any:
        with self._s.lock:
            tab = self._tab
            blocks = []
            for a1 in ranges:
                r0, r1, c0, c1 = parse_a1(a1)
                r1 = min(r1 if r1 is not None else tab.used(), max(tab.used(), r0))
                c1 = c1 if c1 is not None else tab.col_count
                if r1 > r0 and c1 > c0:
                    blocks.append((r0, c0, [[""] * (c1 - c0) for _ in range(r1 - r0)]))
            self._s.write_values(self.id, blocks)
        return {}


class MirrorSpreadsheet:
    def __init__(self, store: MirrorStore, spreadsheet_id: str = "") -> None:
        self.store = store
        self.id = spreadsheet_id

    def worksheets(self, **_kw: Any) -> list[MirrorWorksheet]:
        with self.store.lock:
            tabs = sorted(self.store.tabs.values(), key=lambda t: t.idx)
            return [MirrorWorksheet(self.store, t.sheet_id) for t in tabs]

    def worksheet(self, title: str) -> MirrorWorksheet:
        with self.store.lock:
            for tab in self.store.tabs.values():
                if tab.title == title:
                    return MirrorWorksheet(self.store, tab.sheet_id)
        raise gspread.WorksheetNotFound(title)

    def _check_free(self, title: str) -> None:
        if any(t.title.casefold() == title.casefold() for t in self.store.tabs.values()):
            raise gspread.exceptions.GSpreadException(f"A sheet named {title!r} already exists")

    def add_worksheet(self, title: str, rows: int = 200, cols: int = 26, **_kw: Any) -> MirrorWorksheet:
        with self.store.lock:
            self._check_free(title)
            sid = self.store.new_sheet_id()
            self.store.apply_requests([{"addSheet": {"properties": {
                "sheetId": sid, "title": title,
                "gridProperties": {"rowCount": int(rows), "columnCount": int(cols)}}}}])
            return MirrorWorksheet(self.store, sid)

    def duplicate_sheet(self, source_sheet_id: int, insert_sheet_index: Any = None,
                        new_sheet_id: Optional[int] = None, new_sheet_name: Optional[str] = None) -> MirrorWorksheet:
        with self.store.lock:
            self._check_free(str(new_sheet_name))
            sid = new_sheet_id or self.store.new_sheet_id()
            body = {"sourceSheetId": source_sheet_id, "newSheetId": sid, "newSheetName": new_sheet_name}
            if insert_sheet_index is not None:
                body["insertSheetIndex"] = insert_sheet_index
            self.store.apply_requests([{"duplicateSheet": body}])
            return MirrorWorksheet(self.store, sid)

    def del_worksheet(self, worksheet: Any) -> Any:
        self.store.apply_requests([{"deleteSheet": {"sheetId": worksheet.id}}])
        return {}

    def batch_update(self, body: dict[str, Any]) -> Any:
        self.store.apply_requests(list(body.get("requests") or []))
        return {}

    def fetch_sheet_metadata(self, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Tab list, plus the background colours of the requested ranges."""
        params = params or {}
        with self.store.lock:
            ranges = params.get("ranges") or []
            if not ranges or not params.get("includeGridData"):
                return {"sheets": [
                    {"properties": {"sheetId": w.id, "title": w.title, "hidden": w.isSheetHidden}}
                    for w in self.worksheets()
                ]}
            sheets = []
            for a1 in ranges:
                title = a1.rsplit("!", 1)[0].strip("'").replace("''", "'")
                tab = self.worksheet(title)._tab
                r0, r1, c0, c1 = parse_a1(a1)
                row_data = []
                for r in range(r0, r1 if r1 is not None else tab.used()):
                    colors = tab.rows[r].colors if r < len(tab.rows) else {}
                    row_data.append({"values": [
                        {"effectiveFormat": {"backgroundColor": dict(zip(
                            ("red", "green", "blue"), colors.get(c, (1.0, 1.0, 1.0))))}}
                        for c in range(c0, c1 if c1 is not None else tab.col_count)
                    ]})
                sheets.append({"properties": {"sheetId": tab.sheet_id, "title": tab.title},
                               "data": [{"rowData": row_data}]})
            return {"sheets": sheets}
