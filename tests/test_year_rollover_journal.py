"""
Year rollover of every group tab into the same lesson journal, the repair of
tabs the old version left as raw rows, and attendance / payments across the
year seam. Real SheetsManager + local mirror against the fake Google API.
"""

import asyncio
from datetime import date, datetime

import pytest

import app.sheets as S
from app.services import sheet_sync, year_rollover
from app.services.sheet_sync import SheetSync
from app.sheet_mirror import MirrorSpreadsheet, MirrorStore, color_tuple
from tests.fake_google import FakeGoogle

A = "Абдуллоҳ группа грамматика"
B = "Кидс"
C = "Бўш гуруҳ"

NOV = ["19.11", "22.11", "26.11", "29.11", "03.12", "06.12", "10.12", "13.12"]
DEC = ["17.12", "20.12", "24.12", "27.12", "31.12", "03.01", "07.01", "10.01"]
KIDS = ["02.12", "07.12", "09.12", "14.12", "16.12", "21.12", "23.12", "28.12"]
STUDENTS_A = [("ST011", "Aliyev Vali", "To'langan"), ("ST012", "Karimova Nodira", "To'langan"),
              ("ST013", "Esonov Ibrohim", "To'lanmagan")]
STUDENTS_B = [("ST021", "Sobirov Anvar", "To'langan"), ("ST022", "Qodirova Lola", "To'lanmagan")]

SYSTEM_TABS = ("Baza_Talabalar", "Guruhlar", "Ustozlar", "Audit_Log", "Qiziquvchilar_Lidlar")


def _block(title, dates, students, marked):
    rows = [[title], ["Talaba_ID", "F.I.O.", *dates, "To'lov"]]
    for sid, name, status in students:
        marks = ["✅" if i % 3 else "❌" for i in range(marked)] + [""] * (len(dates) - marked)
        rows.append([sid, name, *marks, status])
    return rows


def _paint(tab, first, block):
    """Green paid rows, red unpaid ones, blue banner - as the bot colours them."""
    width = len(block[1])
    for c in range(width):
        tab["bg"][(first, c)] = S.COLOR_TITLE_BLUE
    for offset, row in enumerate(block[2:], start=2):
        color = S.GREEN_BG if row[-1] == "To'langan" else S.RED_BG
        for c in range(2, width):
            tab["bg"][(first + offset, c)] = color


def _raw_rows(name, students, title="🔄 2026 → 2027 o'tkazma"):
    return [
        [title, "", "", ""],
        ["Dars_Kunlari", "Pay, Yak", "Dars_Vaqti", "16:00"],
        ["Oylik_Dars_Soni", "8", "Kunlik_Dars_Soni", "1"],
        ["Ustoz_ID", "TCH002", "Oldingi_jadval", f"{name}_2026"],
        ["Talaba_ID", "F.I.O.", "Holat", "Qarzdor_Oylar"],
        *[[sid, fio, "O'qiyapti", "0"] for sid, fio, _s in students],
    ]


def _student(sid, fio, group, debt="0"):
    values = {"Talaba_ID": sid, "F.I.O.": fio, "Guruh": group, "Status": "O'qiyapti", "Qarzdor_Oylar": debt}
    return [values.get(h, "") for h in S.STUDENT_HEADERS]


def _group(name, days, count, done):
    values = {
        "Guruh_Nomi": name, "Dars_Kunlari": days, "Dars_Vaqti": "16:00", "Oylik_Dars_Soni": str(count),
        "Kunlik_Dars_Soni": "1", "Otilgan_Dars_Hisoblagich": str(done), "Ustoz_ID": "TCH002",
        "Holati": "Faol", "Oylik_Tolov_Summa": "425000",
    }
    return [values.get(h, "") for h in S.GROUP_HEADERS]


def spreadsheet(raw=False, kids_2027=None):
    nov = _block("NOYABR 2026 (Sikl #1)", NOV, [(s, n, "To'langan") for s, n, _ in STUDENTS_A], 8)
    dec = _block("DEKABR 2026 (Sikl #2)", DEC, STUDENTS_A, 5)
    kids = _block("DEKABR 2026 (Sikl #1)", KIDS, STUDENTS_B, 8)
    empty = _block("DEKABR 2026 (Sikl #1)", KIDS, [], 0)
    tabs = {
        "Baza_Talabalar": [S.STUDENT_HEADERS]
        + [_student(s, n, A, "DEKABR 2026 (Sikl #2)" if s == "ST013" else "0") for s, n, _ in STUDENTS_A]
        + [_student(s, n, B) for s, n, _ in STUDENTS_B],
        "Guruhlar": [S.GROUP_HEADERS, _group(A, "Pay, Yak", 8, 5), _group(B, "Dush, Chor", 12, 8),
                     _group(C, "Sesh, Juma", 8, 8)],
        "Ustozlar": [S.TEACHER_HEADERS],
        "Audit_Log": [S.AUDIT_HEADERS],
        "Qiziquvchilar_Lidlar": [S.LEAD_HEADERS],
        f"{A}_2026": nov + [[""]] + dec,
        f"{B}_2026": kids,
        f"{C}_2026": empty,
    }
    if raw:
        tabs[f"{A}_2027"] = _raw_rows(A, STUDENTS_A)
        tabs[f"{B}_2027"] = _raw_rows(B, STUDENTS_B, "🔁 2026 → 2027 o'tkazma") + (
            [[""]] + kids_2027 if kids_2027 else []
        )
        tabs[f"{C}_2027"] = _raw_rows(C, [])
    g = FakeGoogle(tabs)
    for tab in g.tabs.values():
        tab["rc"], tab["cc"] = 300, 30
    tab = g.by_title(f"{A}_2026")
    _paint(tab, 0, nov)
    _paint(tab, len(nov) + 1, dec)
    _paint(g.by_title(f"{B}_2026"), 0, kids)
    g.requests = []
    original = g.batch_update

    def _record(body):
        g.requests += body["requests"]
        return original(body)

    g.batch_update = _record
    return g


def at(monkeypatch, y, m, d):
    monkeypatch.setattr(S, "now_tashkent", lambda: datetime(y, m, d, 10, 0))


@pytest.fixture
def env(tmp_path, monkeypatch):
    at(monkeypatch, 2027, 1, 1)
    monkeypatch.setattr(sheet_sync, "MIN_CALL_GAP", 0)
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "bot.db")
    monkeypatch.setattr(year_rollover, "RETRY_DELAYS", (0, 0, 0))

    def build(g=None):
        g = g or spreadsheet()
        sm = S.SheetsManager("x", "y")
        sm._get_remote_spreadsheet = lambda: g
        store = MirrorStore(tmp_path / "bot.db")
        sm.sync = SheetSync(store, sm._get_remote_spreadsheet, sm._lock, min_gap=0)
        sm.sync.on_change = sm.invalidate_all_caches
        sm._mirror = MirrorSpreadsheet(store, "x")
        sm._get_spreadsheet()
        sm.archived = []
        sm._schedule_annual_archive = lambda group, year: sm.archived.append((group, year))
        return sm, g

    return build


def drain(sm):
    while sm.sync.flush_once():
        pass
    assert sm.sync.status()["state"] == "synced"


def tab(sm, title):
    return sm._get_spreadsheet().worksheet(title)


def grid(sm, title):
    rows = [list(r) for r in tab(sm, title).get_all_values()]
    for r in rows:
        while r and r[-1] == "":
            r.pop()
    return rows


def colors(sm, title):
    return [dict(row.colors) for row in tab(sm, title)._tab.rows]


def cycles(sm, title):
    return sm.parse_cycle_blocks(tab(sm, title))


def assert_journal(sm, title):
    rows = grid(sm, title)
    assert year_rollover.is_grid(tab(sm, title).get_all_values()), rows[:3]
    text = " ".join(c for r in rows for c in r)
    for word in ("o'tkazma", "Dars_Kunlari", "Oylik_Dars_Soni", "Ustoz_ID", "Oldingi_jadval", "Qarzdor_Oylar"):
        assert word not in text, (title, word)
    assert not tab(sm, title).isSheetHidden


def test_every_group_gets_the_same_journal_and_system_tabs_stay(env):
    sm, g = env()
    before = {t: g.rows(t) for t in SYSTEM_TABS + tuple(f"{n}_2026" for n in (A, B, C))}
    old_colors = colors(sm, f"{A}_2026")
    assert sm.year_rollover_needed(2027)

    result = sm.rollover_year(2027)

    assert result["errors"] == [] and result["failed"] == []
    assert sorted(result["created"]) == sorted(f"{n}_2027" for n in (A, B, C))
    for name in (A, B, C):
        assert_journal(sm, f"{name}_2027")
        assert tab(sm, f"{name}_2026").isSheetHidden

    # A: exactly the running December block, marks, statuses and colours.
    old = cycles(sm, f"{A}_2026")[-1]
    new = cycles(sm, f"{A}_2027")
    assert [c["title"] for c in new] == ["DEKABR 2026 (Sikl #2)"]
    assert grid(sm, f"{A}_2027") == grid(sm, f"{A}_2026")[-5:]
    assert new[0]["title_row_idx"] == 0
    assert colors(sm, f"{A}_2027")[:5] == old_colors[old["title_row_idx"]:old["title_row_idx"] + 5]
    # B: its December block is over -> the first 2027 block with its own days / count.
    [fresh] = cycles(sm, f"{B}_2027")
    assert fresh["title"] == "YANVAR 2027 (Sikl #1)"
    assert [d["date_str"] for d in fresh["date_columns"]][:3] == ["04.01", "06.01", "11.01"]
    assert len(fresh["date_columns"]) == 12
    assert [(r["student_id"], r["payment_status"]) for r in fresh["student_rows"]] == [
        ("ST021", "To'lanmagan"), ("ST022", "To'lanmagan")]
    # C has no students: banner and header only.
    [bare] = cycles(sm, f"{C}_2027")
    assert bare["student_rows"] == [] and len(bare["date_columns"]) == 8
    # A newly opened month counts from 0, the carried one goes on.
    done = {g_["Guruh_Nomi"]: int(g_["Otilgan_Dars_Hisoblagich"]) for g_ in sm.get_all_groups()}
    assert done == {A: 5, B: 0, C: 0}

    drain(sm)
    for title, rows in before.items():
        if title != "Guruhlar" and title != "Baza_Talabalar":
            assert g.rows(title) == rows, title
    for name in (A, B, C):
        assert g.by_title(f"{name}_2026")["hidden"] and not g.by_title(f"{name}_2027")["hidden"]
        assert g.rows(f"{name}_2027") == grid(sm, f"{name}_2027")
    merged = [q["mergeCells"]["range"] for q in g.requests if "mergeCells" in q]
    assert merged, "fresh blocks get their merged banner"
    assert sorted(sm.archived) == sorted((n, 2027) for n in (A, B, C))

    # A second run (and the startup check) change nothing.
    assert not sm.year_rollover_needed(2027)
    snapshot = {n: grid(sm, f"{n}_2027") for n in (A, B, C)}
    again = sm.rollover_year(2027)
    assert again["created"] == again["fixed"] == again["hidden"] == []
    assert len(again["existing"]) == 3
    assert {n: grid(sm, f"{n}_2027") for n in (A, B, C)} == snapshot


def test_carried_month_is_one_debt_not_two(env):
    sm, _g = env()
    owed = lambda sid: [c["title"] for c in sm.get_student_unpaid_cycles(A, sid)]
    assert owed("ST013") == ["DEKABR 2026 (Sikl #2)"]
    debt = sm.get_student_by_id("ST013")["Qarzdor_Oylar"]

    sm.rollover_year(2027)

    assert owed("ST013") == ["DEKABR 2026 (Sikl #2)"]
    assert owed("ST011") == [] and owed("ST021") == []
    assert sm.get_student_by_id("ST013")["Qarzdor_Oylar"] == debt
    titles = [c["title"] for c in sm._load_all_group_cycles(A)]
    assert titles == ["NOYABR 2026 (Sikl #1)", "DEKABR 2026 (Sikl #2)"]
    # The year of each lesson comes from the banner, not from the tab name.
    iso = [d["iso"] for d in sm.get_group_active_cycle_snapshot(A)["dates"]]
    assert iso[0] == "2026-12-17" and iso[-1] == "2027-01-10"
    assert sm.heal_all_cycle_titles() == []
    history = sm.get_student_cycle_history(A, "ST013", year=2027)
    assert [(c["cycle_title"], c["cycle_year"]) for c in history] == [("DEKABR 2026 (Sikl #2)", 2026)]
    # The stored block of 2026 itself is still there.
    assert len(cycles(sm, f"{A}_2026")) == 2


def test_attendance_and_payment_across_the_year(env):
    sm, g = env()
    sm.rollover_year(2027)
    drain(sm)
    last_year = g.rows(f"{A}_2026")

    saved = sm.save_attendance_for_date(
        A, "03.01", {"ST011": "✅", "ST013": "❌"}, lesson_date=date(2027, 1, 3))
    assert saved["sheet_title"] == f"{A}_2027"
    assert (saved["lesson_count"], saved["lessons_limit"], saved["lesson_number"]) == (6, 8, 6)
    # A late mark for a December lesson goes to the carried block too.
    late = sm.save_attendance_for_date(A, "31.12", {"ST011": "❌"}, lesson_date=date(2026, 12, 31))
    assert late["sheet_title"] == f"{A}_2027"

    assert sm.confirm_student_payment("ST013", A, cycle_title="DEKABR 2026 (Sikl #2)")
    row = next(r for r in grid(sm, f"{A}_2027") if r[:1] == ["ST013"])
    assert row[-1] == "To'langan" and row[7] == "❌"
    assert sm.get_student_unpaid_cycles(A, "ST013") == []
    r_idx = grid(sm, f"{A}_2027").index(row)
    assert {colors(sm, f"{A}_2027")[r_idx][c] for c in range(2, 11)} == {color_tuple(S.GREEN_BG)}
    drain(sm)
    assert g.rows(f"{A}_2026") == last_year
    assert g.rows(f"{A}_2027") == grid(sm, f"{A}_2027")

    # The next month is appended below, one blank row apart, numbered on.
    sm.create_new_cycle(A)
    blocks = cycles(sm, f"{A}_2027")
    assert [c["title"] for c in blocks] == ["DEKABR 2026 (Sikl #2)", "YANVAR 2027 (Sikl #3)"]
    assert blocks[1]["title_row_idx"] == blocks[0]["last_row_idx"] + 2
    assert blocks[1]["date_columns"][0]["date_str"] == "14.01"


def test_repair_fixes_every_raw_tab_and_isolates_a_failure(env, monkeypatch):
    kids_2027 = _block("YANVAR 2027 (Sikl #1)", ["04.01", "06.01"], STUDENTS_B, 1)
    source = spreadsheet(raw=True, kids_2027=kids_2027)
    source.by_title(f"{A}_2026")["hidden"] = True  # as the old rollover left it
    sm, g = env(source)
    # A lesson of 1 January entered while the new tab was still raw.
    tab(sm, f"{A}_2026").update("H11", [["✅"]])
    assert sm.year_rollover_needed(2027)
    real_verify = year_rollover._verify

    def _verify(manager, ws, carried, kept):
        if ws.title.startswith(C):
            raise RuntimeError("boom")
        real_verify(manager, ws, carried, kept)

    monkeypatch.setattr(year_rollover, "_verify", _verify)
    result = sm.rollover_year(2027)

    assert sorted(result["fixed"]) == sorted([f"{A}_2027", f"{B}_2027"])
    assert result["failed"] == [C] and len(result["errors"]) == 1
    for name in (A, B):
        assert_journal(sm, f"{name}_2027")
        assert tab(sm, f"{name}_2026").isSheetHidden
        assert tab(sm, f"{name}_2027_eski").isSheetHidden
    # The failed one is exactly as before, and last year's tab stays visible.
    assert grid(sm, f"{C}_2027")[0][0].startswith("🔄")
    assert not tab(sm, f"{C}_2027").isSheetHidden and not tab(sm, f"{C}_2026").isSheetHidden
    # Real 2027 marks survive, in the carried block and in an added one.
    assert cycles(sm, f"{A}_2027")[0]["student_rows"][-1]["marks"][7] == "✅"
    [month] = cycles(sm, f"{B}_2027")
    assert month["title"] == "YANVAR 2027 (Sikl #1)"
    assert [r["marks"][2] for r in month["student_rows"]] == ["❌", "❌"]
    assert [d["date_str"] for d in month["date_columns"]] == ["04.01", "06.01"]

    monkeypatch.setattr(year_rollover, "_verify", real_verify)
    before = {n: grid(sm, f"{n}_2027") for n in (A, B)}
    assert sm.year_rollover_needed(2027)
    again = sm.rollover_year(2027)
    assert again["fixed"] == [f"{C}_2027"] and again["failed"] == []
    assert sorted(again["existing"]) == sorted([f"{A}_2027", f"{B}_2027"])
    assert_journal(sm, f"{C}_2027")
    assert {n: grid(sm, f"{n}_2027") for n in (A, B)} == before
    assert not sm.year_rollover_needed(2027)
    drain(sm)
    for name in (A, B, C):
        assert g.rows(f"{name}_2027") == grid(sm, f"{name}_2027")
        assert g.by_title(f"{name}_2026")["hidden"]


def test_busy_google_is_retried(env, monkeypatch):
    sm, _g = env()
    import gspread

    class _Busy:
        status_code = 503
        text = "busy"

        def json(self):
            return {"error": {"code": 503, "message": "busy", "status": "UNAVAILABLE"}}

    real, calls = year_rollover.build, []

    def _flaky(*args):
        calls.append(args[2]["name"])
        if len(calls) == 1:
            raise gspread.exceptions.APIError(_Busy())
        return real(*args)

    monkeypatch.setattr(year_rollover, "build", _flaky)
    result = sm.rollover_year(2027)
    assert result["failed"] == [] and len(result["created"]) == 3
    assert calls[:2] == [calls[0], calls[0]]


def test_december_run_leaves_the_running_month_alone(env, monkeypatch):
    sm, _g = env()
    at(monkeypatch, 2026, 12, 20)
    result = sm.rollover_year(2027)
    assert sorted(result["waiting"]) == sorted([A, B, C])
    assert result["created"] == result["hidden"] == []
    for name in (A, B, C):
        assert not tab(sm, f"{name}_2026").isSheetHidden


def test_report_goes_to_admins_only(env, monkeypatch):
    from app import scheduler

    sm, _g = env(spreadsheet(raw=True))
    sent = []

    async def _send(_bot, chat_id, text, *a, **k):
        sent.append((chat_id, text))
        return True

    async def _admins():
        return [1]

    monkeypatch.setattr(scheduler, "_safe_send_message", _send)
    monkeypatch.setattr(scheduler, "_all_admin_chat_ids", _admins)
    monkeypatch.setattr(scheduler, "get_sheets_manager", lambda: sm)

    assert asyncio.run(scheduler.startup_year_rollover_check(object()))
    [(chat, text)] = sent
    assert chat == 1
    assert "Tuzatilgan jadvallar: <b>3</b>" in text and A in text and "Xato bo‘lgan: <b>0</b>" in text
    assert not asyncio.run(scheduler.startup_year_rollover_check(object()))
    assert len(sent) == 1
