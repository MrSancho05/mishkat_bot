"""
Google Sheets <-> local mirror.

push (``flush_once``)  replays ``sync_queue`` in order, one tab's writes never
                       overtaking each other; temporary errors back off,
                       permanent ones end as ``failed`` and reach the Admins.
pull (``pull``)        downloads the spreadsheet; a tab with any unconfirmed
                       write is skipped, so Google never overwrites it.
"""

import asyncio
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import gspread

from app.sheet_mirror import (
    MirrorStore, Row, Tab, col_letter, color_tuple, quote_title, utc_now,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 20          # temporary errors: ~2.5 hours with the back-off below
MAX_PERMANENT_ATTEMPTS = 3
MAX_BACKOFF = 600
BATCH = 40                 # queue rows merged into one API call at most
OFFSET_SEARCH = 300        # how far a hand-moved row is looked for
PULL_SECONDS = 60          # how often Google is asked "did anyone edit the sheet?"
FULL_PULL_SECONDS = 1800   # ... and the unconditional download
MIN_CALL_GAP = 1.1         # Google allows 60 reads + 60 writes a minute
APPEND_ONLY = {"Audit_Log"}
CHUNK = 20
DONE_KEEP_DAYS = 7


class Conflict(RuntimeError):
    """The rows this write belongs to are no longer in Google Sheets."""


class _Applied(Exception):
    pass


def _norm(key: Any) -> Any:
    """Who a row belongs to: column A (id / group / cycle title), else column B.
    Google may redisplay a date, so many-digit texts compare by their numbers."""
    for cell in (list(key) + ["", ""])[:2]:
        text = " ".join(str(cell or "").split()).casefold()
        if text:
            nums = re.findall(r"\d+", text)
            return tuple(sorted(int(n) for n in nums)) if len(nums) >= 3 else text
    return ""


def _status_of(exc: Exception) -> Optional[int]:
    if isinstance(exc, gspread.exceptions.APIError):
        code = getattr(exc, "code", None)
        if isinstance(code, int) and code > 0:
            return code
        return getattr(getattr(exc, "response", None), "status_code", None)
    return None


def is_temporary(exc: Exception) -> bool:
    if isinstance(exc, (Conflict, KeyError, TypeError, ValueError)) and not isinstance(exc, OSError):
        return False
    code = _status_of(exc)
    return code is None or code == 429 or code >= 500 or code == 408


class SheetSync:
    def __init__(self, store: MirrorStore, remote: Callable[[], Any],
                 data_lock: Any = None, min_gap: float = MIN_CALL_GAP) -> None:
        self.store = store
        self._remote = remote
        self._io = threading.RLock()       # one conversation with Google at a time
        self._data_lock = data_lock or threading.RLock()
        self._gap = min_gap
        self._last_call = 0.0
        self._pause_until = 0.0
        self.on_change: Optional[Callable[[], None]] = None
        self.need_pull = False
        self._meta: Optional[dict[int, dict[str, Any]]] = None
        # A crash in the middle of a call: positional writes are safe to repeat.
        store.execute("UPDATE sync_queue SET status = 'pending' WHERE status = 'processing'")

    # -- Google calls --------------------------------------------------
    def _call(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        wait = self._last_call + self._gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()
        return func(*args, **kwargs)

    def _remote_meta(self, refresh: bool = False) -> dict[int, dict[str, Any]]:
        if self._meta is None or refresh:
            data = self._call(self._remote().fetch_sheet_metadata)
            meta = {}
            for i, sh in enumerate(data.get("sheets") or []):
                p = sh["properties"]
                grid = p.get("gridProperties") or {}
                meta[p["sheetId"]] = {
                    "title": p["title"], "idx": p.get("index", i), "hidden": bool(p.get("hidden")),
                    "rows": grid.get("rowCount", 200), "cols": grid.get("columnCount", 26),
                }
            self._meta = meta
        return self._meta

    # -- push ------------------------------------------------------------
    def flush_once(self) -> int:
        """Sends the next batch. Returns the number of queue rows completed."""
        if time.monotonic() < self._pause_until:
            return 0
        with self._io:
            group = self._next_group()
            if not group:
                self._meta = None
                return 0
            try:
                self._run(group)
            except _Applied:
                pass
            except Exception as exc:
                if len(group) > 1 and not is_temporary(exc):
                    # One bad row must not drag the others down.
                    for done, item in enumerate(group):
                        try:
                            self._run([item])
                        except Exception as single:
                            self._failed([item], single)
                            for rest in group[done + 1:]:
                                self.store.execute(
                                    "UPDATE sync_queue SET status = 'pending' WHERE id = ?", (rest["id"],))
                            return max(done, 1)
                        self._finish([item])
                    return len(group)
                self._failed(group, exc)
                return 0
            self._finish(group)
            return len(group)

    def _next_group(self) -> list[dict[str, Any]]:
        blocked = {
            r["sheet_id"] for r in
            self.store.query("SELECT DISTINCT sheet_id FROM sync_queue WHERE status = 'failed'")
        }
        now = utc_now()
        group: list[dict[str, Any]] = []
        for r in self.store.query(
            "SELECT * FROM sync_queue WHERE status = 'pending' ORDER BY id LIMIT 500"
        ):
            if r["sheet_id"] in blocked:
                continue
            if r["next_retry_at"] and r["next_retry_at"] > now:
                blocked.add(r["sheet_id"])
                continue
            item = dict(r)
            item["payload"] = json.loads(item["payload_json"])
            if not group:
                group.append(item)
                if item["action"] == "structure":
                    break
                continue
            same = (item["action"] == group[0]["action"]
                    and item["payload"].get("opt") == group[0]["payload"].get("opt"))
            if not same or len(group) >= BATCH:
                break
            group.append(item)
        if group:
            marks = ",".join("?" * len(group))
            self.store.execute(
                f"UPDATE sync_queue SET status = 'processing', updated_at = ? WHERE id IN ({marks})",
                [now, *[g["id"] for g in group]],
            )
        return group

    def _finish(self, group: list[dict[str, Any]]) -> None:
        marks = ",".join("?" * len(group))
        self.store.execute(
            f"UPDATE sync_queue SET status = 'done', payload_json = '{{}}', last_error = NULL, "
            f"updated_at = ? WHERE id IN ({marks})",
            [utc_now(), *[g["id"] for g in group]],
        )
        self.store.set_state("last_push", utc_now())

    def _failed(self, group: list[dict[str, Any]], exc: Exception) -> None:
        self._meta = None
        temporary = is_temporary(exc)
        limit = MAX_ATTEMPTS if temporary else MAX_PERMANENT_ATTEMPTS
        if isinstance(exc, Conflict):
            limit = 1
        if _status_of(exc) == 429:
            self._pause_until = time.monotonic() + 35
        logger.warning("Sheets sync: %s row(s) not sent (%s): %s", len(group), type(exc).__name__, exc)
        for item in group:
            attempts = int(item["attempts"]) + 1
            delay = min(MAX_BACKOFF, 2 ** min(attempts, 10))
            retry = datetime.now(timezone.utc) + timedelta(seconds=delay)
            self.store.execute(
                "UPDATE sync_queue SET status = ?, attempts = ?, next_retry_at = ?, last_error = ?, "
                "updated_at = ? WHERE id = ?",
                ("failed" if attempts >= limit else "pending", attempts,
                 retry.strftime("%Y-%m-%dT%H:%M:%S.%f"), f"{type(exc).__name__}: {exc}"[:500],
                 utc_now(), item["id"]),
            )

    def _run(self, group: list[dict[str, Any]]) -> None:
        ss = self._remote()
        meta = self._remote_meta()
        if group[0]["action"] == "structure":
            self._run_structure(ss, group[0])
            return
        offsets = self._offsets(ss, group)
        if group[0]["action"] == "values":
            data, need_rows, need_cols = [], {}, {}
            for item in group:
                sid = item["sheet_id"]
                shift = offsets[sid]
                for d in item["payload"]["data"]:
                    r, c, vals = d["r"] + shift, d["c"], d["v"]
                    width = max((len(v) for v in vals), default=0)
                    if not width:
                        continue
                    data.append({
                        "range": f"{quote_title(meta[sid]['title'])}!{col_letter(c)}{r + 1}:"
                                 f"{col_letter(c + width - 1)}{r + len(vals)}",
                        "values": vals,
                    })
                    need_rows[sid] = max(need_rows.get(sid, 0), r + len(vals))
                    need_cols[sid] = max(need_cols.get(sid, 0), c + width)
            grow = []
            for sid in need_rows:
                for dim, need, have in (("ROWS", need_rows[sid], "rows"), ("COLUMNS", need_cols[sid], "cols")):
                    if need > meta[sid][have]:
                        extra = need - meta[sid][have] + (20 if dim == "ROWS" else 2)
                        grow.append({"appendDimension": {"sheetId": sid, "dimension": dim, "length": extra}})
            if grow:
                self._call(ss.batch_update, {"requests": grow})
                self._meta = None
            if data:
                self._call(ss.values_batch_update, {
                    "valueInputOption": group[0]["payload"].get("opt") or "USER_ENTERED", "data": data})
            return
        requests = []
        for item in group:
            shift = offsets.get(item["sheet_id"], 0)
            requests += [_shift(q, shift) for q in item["payload"]["requests"]]
        self._call(ss.batch_update, {"requests": requests})
        if any("updateSheetProperties" in q for q in requests):
            self._meta = None

    def _run_structure(self, ss: Any, item: dict[str, Any]) -> None:
        payload = item["payload"]
        req = payload["requests"][0]
        kind = payload["structural"]
        meta = self._remote_meta(refresh=int(item["attempts"]) > 0)
        sid = item["sheet_id"]
        if kind in ("addSheet", "duplicateSheet"):
            if sid in meta:
                raise _Applied()
        elif kind == "deleteSheet":
            if sid not in meta:
                raise _Applied()
        else:
            if sid not in meta:
                raise Conflict(f"tab {sid} is gone")
            probe = payload.get("probe") or {}
            if probe and probe["before"] != probe["after"]:
                got = self._window(ss, sid, probe["r"], len(probe["before"]))
                if _same(got, probe["after"]) and not _same(got, probe["before"]):
                    raise _Applied()  # the answer got lost, the change did not
            req = _shift(req, self._offsets(ss, [item])[sid])
        self._call(ss.batch_update, {"requests": [req]})
        self._meta = None

    def _window(self, ss: Any, sid: int, r0: int, n: int) -> list[list[str]]:
        title = quote_title(self._remote_meta()[sid]["title"])
        got = self._call(ss.values_batch_get, [f"{title}!{r0 + 1}:{r0 + n}"])
        rows = (got["valueRanges"][0].get("values") or [])
        return [[str(c) for c in r] for r in rows] + [[] for _ in range(n - len(rows))]

    def _offsets(self, ss: Any, group: list[dict[str, Any]]) -> dict[int, int]:
        """How far a person moved the rows of each tab since we last saw them."""
        meta = self._remote_meta()
        wanted: dict[int, dict[int, set[Any]]] = {}
        for item in group:
            sid = item["sheet_id"]
            if sid not in meta:
                raise Conflict(f"tab {sid} is gone")
            rows = wanted.setdefault(sid, {})
            for r, keys in (item["payload"].get("rows") or {}).items():
                rows.setdefault(int(r), set()).update(_norm(k) for k in keys)
        out = {sid: 0 for sid in wanted}
        need = [sid for sid, rows in wanted.items() if rows]
        if not need:
            return out
        got = self._call(ss.values_batch_get, [f"{quote_title(meta[s]['title'])}!A:B" for s in need])
        for sid, block in zip(need, got["valueRanges"]):
            remote = [_norm(r) for r in (block.get("values") or [])]
            blank = _norm(("", ""))
            rows = wanted[sid]

            def at(r: int) -> Any:
                return remote[r] if 0 <= r < len(remote) else blank

            def clash(d: int) -> bool:
                return any(at(r + d) not in keys and at(r + d) != blank for r, keys in rows.items())

            def exact(d: int) -> bool:
                return min(rows) + d >= 0 and all(at(r + d) in keys for r, keys in rows.items())

            if exact(0) or not clash(0):
                continue
            for d in range(1, OFFSET_SEARCH):
                hit = next((x for x in (d, -d) if exact(x)), None)
                if hit is not None:
                    out[sid] = hit
                    self.need_pull = True
                    break
            else:
                raise Conflict(f"rows moved in '{meta[sid]['title']}'")
        return out

    # -- pull --------------------------------------------------------------
    def pull(self, force_colors: bool = False) -> dict[str, Any]:
        """Downloads every tab that has no unconfirmed write."""
        with self._io:
            ss = self._remote()
            busy = self.store.dirty_sheets()
            with self.store.lock:
                versions = {sid: t.version for sid, t in self.store.tabs.items()}
            meta = dict(self._remote_meta(refresh=True))
            first = not self.store.ready
            want = [
                sid for sid, m in meta.items()
                if sid not in busy and (first or sid not in versions or m["title"] not in APPEND_ONLY)
            ]
            fresh: dict[int, list[Row]] = {}
            for i in range(0, len(want), CHUNK):
                part = want[i : i + CHUNK]
                ranges = [quote_title(meta[s]["title"]) for s in part]
                plain = self._call(ss.values_batch_get, ranges)["valueRanges"]
                forms = self._call(
                    ss.values_batch_get, ranges, params={"valueRenderOption": "FORMULA"}
                )["valueRanges"]
                for sid, a, b in zip(part, plain, forms):
                    fresh[sid] = _rows(a.get("values") or [], b.get("values") or [])
            changed = []
            with self.store.lock:
                for sid, rows in fresh.items():
                    tab = self.store.tabs.get(sid)
                    if tab is None or force_colors or first or not _equal(tab, rows, meta[sid]):
                        changed.append(sid)
            self._colors(ss, meta, [s for s in changed if re.search(r"_\d{4}$", meta[s]["title"])], fresh)
            applied = skipped = 0
            with self._data_lock, self.store.transaction() as tx:
                busy_now = self.store.dirty_sheets()
                for sid in changed:
                    tab = self.store.tabs.get(sid)
                    if sid in busy_now or (tab is not None and tab.version != versions.get(sid)):
                        skipped += 1  # written while we were downloading
                        continue
                    m = meta[sid]
                    if tab is None:
                        tab = Tab(sid, m["title"])
                        tx.new_tab(tab)
                    elif not re.search(r"_\d{4}$", m["title"]):
                        for new, old in zip(fresh[sid], tab.rows):
                            new.colors = old.colors
                    tx.touch(sid)
                    tab.title, tab.idx, tab.hidden = m["title"], m["idx"], m["hidden"]
                    tab.row_count, tab.col_count = m["rows"], m["cols"]
                    tab.rows = fresh[sid]
                    tx.changed(tab, range(len(tab.rows)))
                    applied += 1
                for sid in list(self.store.tabs):
                    if sid not in meta and sid not in busy_now and sid in versions:
                        tx.touch(sid)
                        tx.deleted(self.store.tabs[sid])
                        applied += 1
            self.store.set_state("ready", "1")
            self.store.set_state("last_pull", utc_now())
            self.need_pull = False
            if applied and self.on_change is not None:
                self.on_change()
            return {"tabs": len(meta), "updated": applied, "kept_local": len(busy) + skipped}

    def _colors(self, ss: Any, meta: dict[int, Any], sids: list[int], fresh: dict[int, list[Row]]) -> None:
        for i in range(0, len(sids), 6):
            part = [s for s in sids[i : i + 6] if fresh[s]]
            if not part:
                continue
            data = self._call(ss.fetch_sheet_metadata, params={
                "includeGridData": "true",
                "ranges": [f"{quote_title(meta[s]['title'])}!A1:{col_letter(meta[s]['cols'] - 1)}{len(fresh[s])}"
                           for s in part],
                "fields": "sheets(properties(sheetId),data(rowData(values(userEnteredFormat(backgroundColor)))))",
            })
            for sh in data.get("sheets") or []:
                rows = fresh.get(sh["properties"]["sheetId"]) or []
                for block in sh.get("data") or []:
                    for row, line in zip(rows, block.get("rowData") or []):
                        for c, cell in enumerate(line.get("values") or []):
                            fmt = cell.get("userEnteredFormat") or cell.get("effectiveFormat") or {}
                            color = color_tuple(fmt.get("backgroundColor"))
                            if color is not None:
                                row.colors[c] = color

    def pull_if_edited(self, force: bool = False) -> Optional[dict[str, Any]]:
        """Skips the download while Drive says that the file did not change."""
        self.ensure_ready()
        stamp = ""
        try:
            stamp = str(self._call(self._remote().get_lastUpdateTime) or "")
        except Exception:
            # Drive API is not enabled for this key: download every time.
            logger.debug("modifiedTime unavailable", exc_info=True)
        if stamp and not force and stamp == self.store.get_state("remote_mtime"):
            return None
        result = self.pull()
        self.store.set_state("remote_mtime", stamp)
        return result

    def ensure_ready(self) -> None:
        # data lock first, like every SheetsManager method that ends up here.
        if not self.store.ready:
            with self._data_lock, self._io:
                if not self.store.ready:
                    self.pull(force_colors=True)

    # -- admin actions --------------------------------------------------------
    def retry_failed(self) -> int:
        n = self.store.execute(
            "UPDATE sync_queue SET status = 'pending', attempts = 0, next_retry_at = NULL, updated_at = ? "
            "WHERE status = 'failed' OR (status = 'pending' AND next_retry_at IS NOT NULL)", (utc_now(),)
        )
        if self.store.on_enqueue:
            self.store.on_enqueue()
        return n

    def overwrite_remote(self) -> int:
        """For tabs that cannot be replayed: the bot's version replaces the sheet's."""
        with self._io:
            ss = self._remote()
            meta = self._remote_meta(refresh=True)
            sids = [r["sheet_id"] for r in self.store.query(
                "SELECT DISTINCT sheet_id FROM sync_queue WHERE status = 'failed'")]
            fixed = 0
            for sid in sids:
                with self.store.lock:
                    tab = self.store.tabs.get(sid)
                    top = self.store.query("SELECT MAX(id) AS m FROM sync_queue WHERE sheet_id = ?", (sid,))[0]["m"]
                    grid = tab.grid(formulas=True) if tab else []
                    size = (max(tab.row_count, len(grid)), max(tab.col_count, len(grid[0]) if grid else 1)) if tab else (0, 0)
                    title = tab.title if tab else ""
                if tab is not None:
                    if sid not in meta:
                        self._call(ss.batch_update, {"requests": [{"addSheet": {"properties": {
                            "sheetId": sid, "title": title,
                            "gridProperties": {"rowCount": size[0], "columnCount": size[1]}}}}]})
                    else:
                        size = (max(size[0], meta[sid]["rows"]), max(size[1], meta[sid]["cols"]))
                        self._call(ss.batch_update, {"requests": [{"updateSheetProperties": {
                            "properties": {"sheetId": sid, "title": title, "gridProperties": {
                                "rowCount": size[0], "columnCount": size[1]}},
                            "fields": "title,gridProperties.rowCount,gridProperties.columnCount"}}]})
                    full = [_literal(r) + [""] * (size[1] - len(r)) for r in grid]
                    full += [[""] * size[1] for _ in range(size[0] - len(full))]
                    self._call(ss.values_batch_update, {"valueInputOption": "USER_ENTERED", "data": [{
                        "range": f"{quote_title(title)}!A1:{col_letter(size[1] - 1)}{size[0]}", "values": full}]})
                self.store.execute(
                    "UPDATE sync_queue SET status = 'done', payload_json = '{}', updated_at = ? "
                    "WHERE sheet_id = ? AND id <= ? AND status != 'done'", (utc_now(), sid, top))
                fixed += 1
            self._meta = None
            return fixed

    def status(self) -> dict[str, Any]:
        counts = self.store.counts()
        last = self.store.query(
            "SELECT last_error, entity_type FROM sync_queue WHERE status = 'failed' ORDER BY id DESC LIMIT 1")
        return {
            **counts,
            "state": "failed" if counts["failed"] else "pending" if counts["pending"] else "synced",
            "last_push": self.store.get_state("last_push"),
            "last_pull": self.store.get_state("last_pull"),
            "last_error": last[0]["last_error"] if last else "",
        }

    def prune(self) -> None:
        old = (datetime.now(timezone.utc) - timedelta(days=DONE_KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
        self.store.execute("DELETE FROM sync_queue WHERE status = 'done' AND updated_at < ?", (old,))


def _literal(row: list[str]) -> list[str]:
    """Text that Sheets would re-type (dates, ids, phones, '-') stays text."""
    return [
        "'" + v if v and not v.startswith("=") and not re.fullmatch(r"\d{1,15}", v) else v for v in row
    ]


def _same(a: list[list[str]], b: list[list[str]]) -> bool:
    def clean(rows: list[list[str]]) -> list[list[str]]:
        out = []
        for r in rows:
            r = [" ".join(str(c).split()).casefold() for c in r]
            while r and not r[-1]:
                r.pop()
            out.append(r)
        return out

    return clean(a) == clean(b)


def _rows(plain: list[list[Any]], forms: list[list[Any]]) -> list[Row]:
    rows = [Row(str(c) if c is not None else "" for c in line) for line in plain]
    for r, line in enumerate(forms):
        for c, cell in enumerate(line):
            if isinstance(cell, str) and cell.startswith("="):
                while len(rows) <= r:
                    rows.append(Row())
                while len(rows[r].values) <= c:
                    rows[r].values.append("")
                rows[r].formulas[c] = cell
    return rows


def _equal(tab: Tab, rows: list[Row], m: dict[str, Any]) -> bool:
    if (tab.title, tab.hidden, tab.idx, tab.row_count, tab.col_count) != (
        m["title"], m["hidden"], m["idx"], m["rows"], m["cols"]
    ):
        return False
    n = max(tab.used(), len(rows))
    return tab.window(0, n) == _window_of(rows, n) and all(
        r.formulas == (tab.rows[i].formulas if i < len(tab.rows) else {}) for i, r in enumerate(rows)
    )


def _window_of(rows: list[Row], n: int) -> list[list[str]]:
    t = Tab(0, "")
    t.rows = rows
    return t.window(0, n)


def _shift(req: dict[str, Any], d: int) -> dict[str, Any]:
    if not d:
        return req
    kind = next(iter(req))
    body = dict(req[kind])
    rng = dict(body.get("range") or {})
    if rng.get("dimension") == "ROWS":
        rng["startIndex"] += d
        rng["endIndex"] += d
    for name in ("startRowIndex", "endRowIndex"):
        if name in rng and "dimension" not in rng:
            rng[name] += d
    if rng:
        body["range"] = rng
    return {kind: body}


# ----------------------------------------------------------------------
# Background task
# ----------------------------------------------------------------------


class SyncWorker:
    """Runs inside the bot's event loop; all Google traffic is in one thread."""

    def __init__(self, sync: SheetSync, notify: Callable[[dict[str, Any]], Any]) -> None:
        self.sync = sync
        self.notify = notify
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._wake = asyncio.Event()
        self._reported = 0
        self._last_pull = self._last_full = time.monotonic()

    def wake(self) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._wake.set)

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.sync.store.on_enqueue = self.wake
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Sheets sync tick failed")
                await asyncio.sleep(5)
            self._wake.clear()
            if self.sync.store.counts()["pending"]:
                await asyncio.sleep(1)
                continue
            try:
                await asyncio.wait_for(self._wake.wait(), 30)
            except asyncio.TimeoutError:
                pass

    async def tick(self) -> None:
        while await asyncio.to_thread(self.sync.flush_once):
            pass
        await self._report()
        now = time.monotonic()
        if self.sync.need_pull or now - self._last_pull >= PULL_SECONDS:
            self._last_pull = now
            force = self.sync.need_pull or now - self._last_full >= FULL_PULL_SECONDS
            try:
                result = await asyncio.to_thread(self.sync.pull_if_edited, force)
                if result is not None:
                    self._last_full = now
                    if result["updated"]:
                        logger.info("Sheets pull: %s", result)
            except Exception as exc:
                logger.warning("Sheets pull failed, local data stays in use: %s", exc)
            await asyncio.to_thread(self.sync.prune)

    async def _report(self) -> None:
        failed = self.sync.store.counts()["failed"]
        if failed > self._reported:
            try:
                await self.notify(self.sync.status())
            except Exception:
                logger.exception("Sheets sync alert failed")
        self._reported = failed
