"""A small stand-in for the Google Sheets HTTP API (written independently of
app/sheet_mirror.py, so the two check each other)."""

import re


class ApiDown(OSError):
    pass


def _cell(ref):
    m = re.match(r"([A-Z]*)(\d*)$", ref)
    col = 0
    for ch in m.group(1):
        col = col * 26 + ord(ch) - 64
    return (int(m.group(2)) if m.group(2) else None), (col or None)


class FakeGoogle:
    def __init__(self, tabs):
        self.tabs = {}
        for i, (title, rows) in enumerate(tabs.items()):
            self.tabs[100 + i] = {"title": title, "rows": [list(map(str, r)) for r in rows],
                                  "bg": {}, "hidden": False, "rc": 200, "cc": 26}
        self.reads = self.writes = 0
        self.fail = []  # exceptions raised by the next calls
        self.fail_after = []  # applied, but the answer is lost
        self.mtime = 1

    # helpers for tests
    def by_title(self, title):
        return next(t for t in self.tabs.values() if t["title"] == title)

    def rows(self, title):
        out = [list(r) for r in self.by_title(title)["rows"]]
        for r in out:
            while r and r[-1] == "":
                r.pop()
        while out and not out[-1]:
            out.pop()
        return out

    def _maybe_fail(self):
        if self.fail:
            raise self.fail.pop(0)

    def _parse(self, rng):
        title, _, a1 = rng.rpartition("!") if "!" in rng else (rng, "", "")
        tab = self.by_title(title.strip("'").replace("''", "'"))
        if not a1:
            return tab, 0, len(tab["rows"]), 0, None
        first, _, last = a1.partition(":")
        r0, c0 = _cell(first)
        r1, c1 = _cell(last or first)
        return tab, (r0 or 1) - 1, r1 or len(tab["rows"]), (c0 or 1) - 1, c1

    # API
    def get_lastUpdateTime(self):
        return str(self.mtime)

    def fetch_sheet_metadata(self, params=None):
        self.reads += 1
        self._maybe_fail()
        if params and params.get("includeGridData"):
            out = []
            for rng in params["ranges"]:
                tab, r0, r1, c0, c1 = self._parse(rng)
                sid = next(k for k, v in self.tabs.items() if v is tab)
                out.append({"properties": {"sheetId": sid}, "data": [{"rowData": [
                    {"values": [
                        {"userEnteredFormat": {"backgroundColor": tab["bg"][(r, c)]}} if (r, c) in tab["bg"] else {}
                        for c in range(c0, c1)]} for r in range(r0, r1)]}]})
            return {"sheets": out}
        return {"sheets": [{"properties": {"sheetId": k, "title": t["title"], "index": i, "hidden": t["hidden"],
                                           "gridProperties": {"rowCount": t["rc"], "columnCount": t["cc"]}}}
                           for i, (k, t) in enumerate(self.tabs.items())]}

    def values_batch_get(self, ranges, params=None):
        self.reads += 1
        self._maybe_fail()
        out = []
        for rng in ranges:
            tab, r0, r1, c0, c1 = self._parse(rng)
            vals = []
            for row in tab["rows"][r0:r1]:
                row = list(row[c0:c1])
                while row and row[-1] == "":
                    row.pop()
                vals.append(row)
            while vals and not vals[-1]:
                vals.pop()
            out.append({"range": rng, "values": vals} if vals else {"range": rng})
        return {"valueRanges": out}

    def values_batch_update(self, body):
        self.writes += 1
        self._maybe_fail()
        for d in body["data"]:
            tab, r0, _r1, c0, _c1 = self._parse(d["range"])
            assert r0 + len(d["values"]) <= tab["rc"], "exceeds grid limits"
            for i, line in enumerate(d["values"]):
                while len(tab["rows"]) <= r0 + i:
                    tab["rows"].append([])
                row = tab["rows"][r0 + i]
                assert c0 + len(line) <= tab["cc"], "exceeds grid limits"
                for j, v in enumerate(line):
                    if v is None:
                        continue
                    while len(row) <= c0 + j:
                        row.append("")
                    v = str(v)
                    row[c0 + j] = v[1:] if v.startswith("'") else v
        self.mtime += 1
        if self.fail_after:
            raise self.fail_after.pop(0)
        return {}

    def batch_update(self, body):
        self.writes += 1
        self._maybe_fail()
        for req in body["requests"]:
            (kind, q), = req.items()
            getattr(self, "_" + kind, lambda q: None)(q)
        self.mtime += 1
        if self.fail_after:
            raise self.fail_after.pop(0)
        return {}

    def _appendDimension(self, q):
        self.tabs[q["sheetId"]]["rc" if q["dimension"] == "ROWS" else "cc"] += q["length"]

    def _addSheet(self, q):
        p = q["properties"]
        assert p["sheetId"] not in self.tabs
        g = p["gridProperties"]
        self.tabs[p["sheetId"]] = {"title": p["title"], "rows": [], "bg": {}, "hidden": False,
                                   "rc": g["rowCount"], "cc": g["columnCount"]}

    def _duplicateSheet(self, q):
        src = self.tabs[q["sourceSheetId"]]
        self.tabs[q["newSheetId"]] = {**src, "title": q["newSheetName"], "rows": [list(r) for r in src["rows"]],
                                      "bg": dict(src["bg"])}

    def _deleteSheet(self, q):
        del self.tabs[q["sheetId"]]

    def _updateSheetProperties(self, q):
        p = q["properties"]
        t = self.tabs[p["sheetId"]]
        t["title"] = p.get("title", t["title"])
        t["hidden"] = p.get("hidden", t["hidden"])
        g = p.get("gridProperties") or {}
        t["rc"], t["cc"] = g.get("rowCount", t["rc"]), g.get("columnCount", t["cc"])

    def _repeatCell(self, q):
        r, t = q["range"], self.tabs[q["range"]["sheetId"]]
        bg = q["cell"]["userEnteredFormat"].get("backgroundColor")
        if bg is not None:
            for i in range(r["startRowIndex"], r.get("endRowIndex", len(t["rows"]))):
                for j in range(r["startColumnIndex"], r["endColumnIndex"]):
                    t["bg"][(i, j)] = bg

    def _deleteDimension(self, q):
        r = q["range"]
        t = self.tabs[r["sheetId"]]
        if r["dimension"] == "ROWS":
            del t["rows"][r["startIndex"]:r["endIndex"]]
            t["rc"] -= r["endIndex"] - r["startIndex"]
        else:
            for row in t["rows"]:
                del row[r["startIndex"]:r["endIndex"]]
            t["cc"] -= r["endIndex"] - r["startIndex"]

    def _insertDimension(self, q):
        r = q["range"]
        t = self.tabs[r["sheetId"]]
        n = r["endIndex"] - r["startIndex"]
        assert r["dimension"] == "ROWS"
        t["rows"][r["startIndex"]:r["startIndex"]] = [[] for _ in range(n)]
        t["rc"] += n

    def _insertRange(self, q):
        r = q["range"]
        t = self.tabs[r["sheetId"]]
        assert q["shiftDimension"] == "COLUMNS"
        for row in t["rows"][r["startRowIndex"]:r["endRowIndex"]]:
            if len(row) > r["startColumnIndex"]:
                row[r["startColumnIndex"]:r["startColumnIndex"]] = [""] * (r["endColumnIndex"] - r["startColumnIndex"])
