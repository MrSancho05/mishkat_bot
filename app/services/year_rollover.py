"""
Year rollover of the group tabs ('{Group}_{Y}' -> '{Group}_{Y+1}') and the
repair of new-year tabs an older version left as raw rows. Both are the same
idempotent pass: every group tab that is not a proper lesson grid is (re)built.

A new tab is a copy of last year's tab trimmed to the block still running into
the new year, so banner, merges, widths, borders, marks and colours are exactly
the old ones. When no block crosses the year, the first block of the new year is
created instead. Last year's tab is never edited; it is hidden only after the
new one has been checked.
"""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Any, Optional

import gspread

from app import sheets as S

logger = logging.getLogger(__name__)

#: A broken new-year tab is kept (hidden) under this suffix, never deleted.
BACKUP_SUFFIX = "_eski"
RETRY_DELAYS = (2.0, 5.0, 15.0)


def _system_bases() -> set[str]:
    names = (
        S.STUDENT_SHEET_NAME, S.GROUP_SHEET_NAME, S.TEACHER_SHEET_NAME, S.LEAD_SHEET_NAME,
        S.AUDIT_SHEET_NAME, "Eski_Qarzlar", "Tolov_Tarixi",
    )
    return {str(n).strip().casefold() for n in names}


def _filled(values: list[list[str]]) -> bool:
    return any(str(c).strip() for row in values for c in row)


def is_grid(values: list[list[str]]) -> bool:
    """A proper group tab starts with a month banner above its header row."""
    return bool(
        len(values) >= 2
        and values[0]
        and S.CYCLE_TITLE_RE.match(str(values[0][0]).strip())
        and "To'lov" in [str(c).strip() for c in values[1]]
    )


def _values(sm: Any, ws: Any) -> list[list[str]]:
    return sm._execute_with_retry(ws.get_all_values)


def _blocks(sm: Any, ws: Any) -> list[dict[str, Any]]:
    return sm.parse_cycle_blocks(ws) if ws is not None else []


def _last_date(sm: Any, cycle: dict[str, Any], tab_year: int) -> Optional[date]:
    return max((d for _dc, d in sm._dated_columns(cycle, tab_year)), default=None)


def _hidden(ws: Any) -> bool:
    return bool(getattr(ws, "isSheetHidden", False))


def _hide_request(ws: Any, hidden: bool) -> dict[str, Any]:
    return {"updateSheetProperties": {"properties": {"sheetId": ws.id, "hidden": hidden}, "fields": "hidden"}}


def discover(sm: Any, ss: Any, old_year: int, new_year: int) -> tuple[list[dict[str, Any]], list[Any]]:
    """
    (group entries {name, row, old_ws, new_ws}, other '*_{old_year}' tabs).
    Groups come from Guruhlar and from any other tab holding lesson blocks.
    """
    tabs = list(sm._execute_with_retry(ss.worksheets))
    entries: list[dict[str, Any]] = []
    claimed: set[int] = set()

    def _find(name: str, year: int) -> Any:
        for matcher in (S.match_group_sheet_title, S.match_group_sheet_title_loose):
            for ws in tabs:
                if ws.id not in claimed and matcher(ws.title, name) == year:
                    return ws
        return None

    for row in sm.get_all_groups():
        name = str(row.get("Guruh_Nomi") or "").strip()
        if (
            not name
            or name.casefold() == S.RESERVE_GROUP_NAME.casefold()
            or name.casefold().startswith("zaxira")
        ):
            continue
        entry = {"name": name, "row": row, "old_ws": _find(name, old_year), "new_ws": _find(name, new_year)}
        claimed.update(ws.id for ws in (entry["old_ws"], entry["new_ws"]) if ws is not None)
        entries.append(entry)

    system = _system_bases()
    orphans: dict[str, dict[str, Any]] = {}
    others: list[Any] = []
    for ws in tabs:
        year = S.tab_year_of(ws.title)
        if ws.id in claimed or year not in (old_year, new_year):
            continue
        base = ws.title[: -len(f"_{year}")]
        values = _values(sm, ws) if base.strip().casefold() not in system else []
        first = str(values[0][0]) if values and values[0] else ""
        group_like = bool(_blocks(sm, ws) if values else []) or "o'tkazma" in first
        if group_like or (year == new_year and base in orphans):
            entry = orphans.setdefault(base, {"name": base, "row": None, "old_ws": None, "new_ws": None})
            entry["old_ws" if year == old_year else "new_ws"] = ws
        elif year == old_year:
            others.append(ws)
    for base, entry in orphans.items():
        if entry["new_ws"] is None:
            entry["new_ws"] = next((w for w in tabs if w.title == f"{base}_{new_year}"), None)
        if entry["old_ws"] is None:
            entry["old_ws"] = next((w for w in others if w.title == f"{base}_{old_year}"), None)
            others = [w for w in others if w is not entry["old_ws"]]
    return entries + list(orphans.values()), others


def plan(sm: Any, entry: dict[str, Any], old_year: int, new_year: int) -> str:
    """
    'ok'      the new tab is a proper grid already;
    'build'   it has to be created or rebuilt;
    'discard' it holds only raw rows and there is nothing to build from;
    'wait'    the new year has not started yet (the old month is still running);
    'none'    nothing to do.
    """
    new_ws = entry["new_ws"]
    values = _values(sm, new_ws) if new_ws is not None else []
    if is_grid(values):
        return "ok"
    old_blocks = _blocks(sm, entry["old_ws"])
    kept = _blocks(sm, new_ws)
    nothing = "discard" if _filled(values) else "none"
    if not old_blocks and not kept:
        return nothing
    if not kept:
        last = _last_date(sm, old_blocks[-1], old_year)
        crossing = last is not None and last >= date(new_year, 1, 1)
        row = entry["row"]
        if not crossing and (row is None or not S.parse_weekdays(row.get("Dars_Kunlari", ""))):
            return nothing
    if S.now_tashkent().date() < date(new_year, 1, 1):
        return "wait"
    return "build"


# ---------------------------------------------------------------------------
# building one group's tab
# ---------------------------------------------------------------------------


def _capture(sm: Any, ss: Any, ws: Any, block: dict[str, Any]) -> dict[str, Any]:
    """Values and background colours of one block, to write it elsewhere."""
    first, last = block["title_row_idx"], block["last_row_idx"]
    width = block["tolov_col_idx"] + 1
    grid = _values(sm, ws)
    rows = [(list(grid[r]) + [""] * width)[:width] for r in range(first, last + 1)]
    quoted = ws.title.replace("'", "''")
    meta = sm._execute_with_retry(
        ss.fetch_sheet_metadata,
        params={"includeGridData": True, "ranges": [f"'{quoted}'!A{first + 1}:{S._col_letter(width - 1)}{last + 1}"]},
    )
    colors: dict[tuple[int, int], dict[str, float]] = {}
    sheets_data = meta.get("sheets") or []
    data = (sheets_data[0].get("data") or []) if sheets_data else []
    for r, row in enumerate(data[0].get("rowData", []) if data else []):
        for c, cell in enumerate(row.get("values", [])[:width]):
            fmt = cell.get("effectiveFormat") or cell.get("userEnteredFormat") or {}
            color = fmt.get("backgroundColor") or (fmt.get("backgroundColorStyle") or {}).get("rgbColor")
            if color and not S._color_matches(color, S.WHITE_BG):
                colors[(r, c)] = dict(color)
    return {"title": block["title"], "rows": rows, "colors": colors, "width": width}


def _append_block(sm: Any, ss: Any, ws: Any, block: dict[str, Any]) -> None:
    """Writes a captured block below the tab's content, one blank row apart."""
    values = _values(sm, ws)
    start = len(values) + 1 if _filled(values) else 0
    rows = [list(r) for r in block["rows"]]
    width, end = block["width"], start + len(rows)
    rows[1] = rows[1][:2] + [S.literal_header(c) for c in rows[1][2:-1]] + rows[1][-1:]
    if ws.row_count < end + 20 or ws.col_count < width:
        sm._execute_with_retry(ws.resize, rows=max(ws.row_count, end + 20), cols=max(ws.col_count, width + 5))
    sm._execute_with_retry(ws.update, f"A{start + 1}", rows, value_input_option="USER_ENTERED")
    requests: list[dict[str, Any]] = [
        {"mergeCells": {"range": {"sheetId": ws.id, "startRowIndex": start, "endRowIndex": start + 1,
                                  "startColumnIndex": 0, "endColumnIndex": width}, "mergeType": "MERGE_ALL"}},
        S._cell_bg_request(ws.id, start, start + 1, 0, width, S.COLOR_TITLE_BLUE, bold=True, h_align="CENTER"),
        S._cell_bg_request(ws.id, start + 1, start + 2, 0, width, S.COLOR_WHITE, bold=True, h_align="CENTER"),
    ]
    if len(rows) > 2:
        requests.append(S._cell_bg_request(ws.id, start + 2, end, 2, width, S.COLOR_WHITE, h_align="CENTER"))
    requests += [
        S._cell_bg_request(ws.id, start + r, start + r + 1, c, c + 1, color)
        for (r, c), color in sorted(block["colors"].items())
    ]
    requests.append(S._borders_request(ws.id, start, end, 0, width))
    sm._execute_with_retry(ss.batch_update, {"requests": requests})


def _trim(sm: Any, ws: Any, rows: Optional[int]) -> None:
    """Deletes the first `rows` rows of the copy (None = everything written)."""
    cut = len(_values(sm, ws)) if rows is None else rows
    if cut <= 0:
        return
    if cut >= ws.row_count:
        sm._execute_with_retry(ws.resize, rows=cut + 20)
    sm._execute_with_retry(ws.delete_rows, 1, cut)


def _free_title(ss: Any, wanted: str) -> str:
    taken = {w.title.casefold() for w in ss.worksheets()}
    title, n = wanted, 1
    while title.casefold() in taken:
        n += 1
        title = f"{wanted}{n}"
    return title


def _move_aside(sm: Any, ss: Any, ws: Any) -> None:
    sm._execute_with_retry(ws.update_title, _free_title(ss, ws.title + BACKUP_SUFFIX))
    sm._execute_with_retry(ss.batch_update, {"requests": [_hide_request(ws, True)]})
    sm.invalidate_all_caches()


def _snapshot(block: dict[str, Any]) -> tuple[Any, ...]:
    return (
        block["title"],
        [dc["label"] for dc in block["date_columns"]],
        [
            (r["student_id"], r["full_name"], [r["marks"][c] for c in sorted(r["marks"])], r["payment_status"])
            for r in block["student_rows"]
        ],
    )


def _verify(sm: Any, ws: Any, carried: Optional[dict[str, Any]], kept: list[dict[str, Any]]) -> None:
    blocks = sm.parse_cycle_blocks(ws)
    if not is_grid(_values(sm, ws)) or not blocks:
        raise RuntimeError("new tab has no lesson grid")
    if carried is not None and _snapshot(blocks[0]) != _snapshot(carried):
        raise RuntimeError("carried month differs from last year's tab")
    missing = {k["title"] for k in kept} - {b["title"] for b in blocks}
    if missing:
        raise RuntimeError(f"months lost: {', '.join(sorted(missing))}")


def build(sm: Any, ss: Any, entry: dict[str, Any], old_year: int, new_year: int) -> None:
    """Creates or rebuilds the group's new-year tab; on any error the
    spreadsheet is put back as it was."""
    name, old_ws, new_ws = entry["name"], entry["old_ws"], entry["new_ws"]
    old_blocks = _blocks(sm, old_ws)
    last = _last_date(sm, old_blocks[-1], old_year) if old_blocks else None
    carried = old_blocks[-1] if last is not None and last >= date(new_year, 1, 1) else None
    kept = [
        _capture(sm, ss, new_ws, block)
        for block in _blocks(sm, new_ws)
        if carried is None or block["title"] != carried["title"]
    ]
    title = new_ws.title if new_ws is not None else S.make_safe_sheet_title(name, str(new_year))
    source = old_ws if old_ws is not None else new_ws
    aside, was_hidden, copy = False, False, None
    try:
        if new_ws is not None and _filled(_values(sm, new_ws)):
            was_hidden = _hidden(new_ws)
            _move_aside(sm, ss, new_ws)
            aside = True
        elif new_ws is not None:
            sm._execute_with_retry(ss.del_worksheet, new_ws)
            sm.invalidate_all_caches()
            source = old_ws
        copy = sm._execute_with_retry(
            ss.duplicate_sheet, source.id,
            insert_sheet_index=len(list(ss.worksheets())), new_sheet_name=title,
        )
        sm._execute_with_retry(ss.batch_update, {"requests": [_hide_request(copy, False)]})
        _trim(sm, copy, carried["title_row_idx"] if carried is not None else None)
        for block in kept:
            _append_block(sm, ss, copy, block)
        sm.invalidate_all_caches()
        if carried is None and not kept:
            after = max(last or date(old_year, 12, 31), date(new_year, 1, 1) - timedelta(days=1))
            start = S.get_next_lesson_date_after(after, S.parse_weekdays(entry["row"].get("Dars_Kunlari", "")))
            sm.create_cycle_table(name, start, year=new_year)
        _verify(sm, copy, carried, kept)
        if carried is None and not kept:
            # A month opened here starts at lesson 0, as after a normal month end.
            sm.reset_group_lesson_counter(name)
    except Exception:
        try:
            if copy is not None:
                sm._execute_with_retry(ss.del_worksheet, copy)
            if aside:
                sm._execute_with_retry(new_ws.update_title, title)
                sm._execute_with_retry(ss.batch_update, {"requests": [_hide_request(new_ws, was_hidden)]})
        except Exception:
            logger.exception("[ROLLOVER] could not restore %s", title)
        sm.invalidate_all_caches()
        raise
    sm.invalidate_all_caches()


def _temporary(exc: Exception) -> bool:
    code = getattr(getattr(exc, "response", None), "status_code", None) or 0
    return code == 429 or code >= 500


def _with_backoff(func: Any, *args: Any) -> Any:
    for delay in RETRY_DELAYS:
        try:
            return func(*args)
        except gspread.exceptions.APIError as exc:
            if not _temporary(exc):
                raise
            logger.warning("[ROLLOVER] Google Sheets busy (%s), retrying in %ss", exc, delay)
            time.sleep(delay)
    return func(*args)


# ---------------------------------------------------------------------------
# the pass over every group
# ---------------------------------------------------------------------------


def needed(sm: Any, new_year: int) -> bool:
    """True when a pass would change something (cheap: runs at every start)."""
    old_year = new_year - 1
    ss = sm._get_spreadsheet()
    entries, others = discover(sm, ss, old_year, new_year)
    if any(not _hidden(ws) for ws in others):
        return True
    for entry in entries:
        try:
            action = plan(sm, entry, old_year, new_year)
        except Exception:
            logger.exception("[ROLLOVER] cannot check %s", entry["name"])
            return True
        old_ws = entry["old_ws"]
        if action in ("build", "discard"):
            return True
        if (action == "ok" and old_ws is not None and not _hidden(old_ws)
                and S.now_tashkent().date() >= date(new_year, 1, 1)):
            return True
    return False


def run(sm: Any, new_year: int, hide_previous: bool = True) -> dict[str, Any]:
    old_year = new_year - 1
    result: dict[str, Any] = {
        "old_year": old_year, "new_year": new_year, "created": [], "existing": [], "fixed": [],
        "skipped": [], "waiting": [], "failed": [], "annual_created": [], "hidden": [],
        "students": 0, "errors": [],
    }
    ss = sm._get_spreadsheet()
    entries, others = discover(sm, ss, old_year, new_year)
    started = S.now_tashkent().date() >= date(new_year, 1, 1)
    to_hide: list[Any] = []

    for entry in entries:
        name, new_ws, old_ws = entry["name"], entry["new_ws"], entry["old_ws"]
        try:
            action = plan(sm, entry, old_year, new_year)
            if action == "ok":
                result["existing"].append(new_ws.title)
            elif action == "wait":
                result["waiting"].append(name)
            elif action == "discard":
                _with_backoff(_move_aside, sm, ss, new_ws)
                result["skipped"].append(name)
            elif action == "build":
                _with_backoff(build, sm, ss, entry, old_year, new_year)
                built = sm._open_group_year_ws(ss, name, new_year)
                result["fixed" if new_ws is not None else "created"].append(built.title)
                result["students"] += len(
                    {r["student_id"] for b in sm.parse_cycle_blocks(built) for r in b["student_rows"]}
                )
                if new_ws is None and old_ws is not None:
                    sm._schedule_annual_archive(name, new_year)
                if not S.SHEETS_MIRROR:
                    time.sleep(1.0)
            if action in ("ok", "build") and old_ws is not None and started:
                to_hide.append(old_ws)
        except Exception as exc:
            logger.exception("[ROLLOVER] failed for %s", name)
            result["failed"].append(name)
            result["errors"].append(f"{name}: {exc}")

    # Other yearly tabs: '*_{old_year}' -> an empty '*_{new_year}' with the same header.
    existing_titles = {w.title for w in sm._execute_with_retry(ss.worksheets)}
    suffix = f"_{old_year}"
    for ws in others:
        new_title = ws.title[: -len(suffix)] + f"_{new_year}"
        try:
            if new_title not in existing_titles:
                if not sm._clone_annual_tab(ss, ws, new_title):
                    header = sm._execute_with_retry(ws.row_values, 1)
                    sm._get_or_create_worksheet(
                        new_title,
                        headers=[str(h) for h in header] or None,
                        rows=int(getattr(ws, "row_count", 200) or 200),
                        cols=max(int(getattr(ws, "col_count", 26) or 26), 1),
                    )
                sm._created_titles.discard(new_title)
                existing_titles.add(new_title)
                result["annual_created"].append(new_title)
            to_hide.append(ws)
        except Exception as exc:
            logger.exception("[ROLLOVER] yearly tab failed for %s", ws.title)
            result["failed"].append(ws.title)
            result["errors"].append(f"{ws.title}: {exc}")

    if hide_previous:
        visible = [ws for ws in to_hide if not _hidden(ws)]
        if visible:
            try:
                titles = [ws.title for ws in visible]
                _with_backoff(
                    sm._execute_with_retry, ss.batch_update,
                    {"requests": [_hide_request(ws, True) for ws in visible]},
                )
                result["hidden"] = titles
            except Exception as exc:
                logger.exception("[ROLLOVER] hiding %s tabs failed", old_year)
                result["errors"].append(f"hide {old_year}: {exc}")

    sm._tab_list_cache = None
    sm.invalidate_all_caches()
    logger.info(
        "[ROLLOVER] %s -> %s: %s", old_year, new_year,
        " ".join(f"{k}={len(v)}" for k, v in result.items() if isinstance(v, list)),
    )
    return result


__all__ = ["BACKUP_SUFFIX", "build", "discover", "is_grid", "needed", "plan", "run"]
