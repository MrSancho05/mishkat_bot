"""Phase 1: SQLite-first reads, write-behind sync_queue, reconciliation."""

import sqlite3
import threading
import time
from datetime import date

import gspread
import pytest

from app import sheets as S
from app.services import sheet_sync
from app.services.sheet_sync import SheetSync
from app.sheet_mirror import MirrorSpreadsheet, MirrorStore
from app.utils import now_tashkent
from tests.fake_google import ApiDown, FakeGoogle

YEAR = now_tashkent().year


def student(sid, name, group="Kids", **extra):
    row = {"Talaba_ID": sid, "F.I.O.": name, "Guruh": group, "Status": "O'qiyapti", **extra}
    return [row.get(h, "") for h in S.STUDENT_HEADERS]


def google(students=3):
    ids = [f"ST{i:03d}" for i in range(1, students + 1)]
    group = {"Guruh_Nomi": "Kids", "Dars_Kunlari": "Du, Chor", "Dars_Vaqti": "14:00",
             "Oylik_Dars_Soni": "8", "Oylik_Tolov_Summa": "425,000 so'm"}
    return FakeGoogle({
        "Baza_Talabalar": [S.STUDENT_HEADERS, *[student(i, f"Talaba {i}") for i in ids]],
        "Guruhlar": [S.GROUP_HEADERS, [group.get(h, "") for h in S.GROUP_HEADERS]],
        "Ustozlar": [S.TEACHER_HEADERS],
        "Qiziquvchilar_Lidlar": [S.LEAD_HEADERS],
        "Audit_Log": [S.AUDIT_HEADERS],
        f"Kids_{YEAR}": [
            [f"DEKABR {YEAR} (Sikl #1)"],
            ["Talaba_ID", "F.I.O.", "01.12", "03.12", "08.12", "To'lov"],
            *[[i, f"Talaba {i}", "✅", "", "", "To'lanmagan"] for i in ids],
        ],
    })


@pytest.fixture
def env(tmp_path, monkeypatch):
    def build(g=None):
        g = g or google()
        monkeypatch.setattr(S, "DB_PATH", tmp_path / "bot.db")
        monkeypatch.setattr(sheet_sync, "MIN_CALL_GAP", 0)
        sm = S.SheetsManager("x", "y")
        sm._get_remote_spreadsheet = lambda: g
        store = MirrorStore(tmp_path / "bot.db")
        sm.sync = SheetSync(store, sm._get_remote_spreadsheet, sm._lock, min_gap=0)
        sm.sync.on_change = sm.invalidate_all_caches
        sm._mirror = MirrorSpreadsheet(store, "x")
        sm._get_spreadsheet()
        return sm, g

    return build


def drain(sm):
    for _ in range(500):
        if not sm.sync.flush_once():
            break


def same_as_google(sm, g):
    for tab in sm._mirror.store.tabs.values():
        local = [list(r) for r in tab.grid()]
        for r in local:
            while r and r[-1] == "":
                r.pop()
        assert local == g.rows(tab.title), tab.title


def test_wal_and_pragmas(env, tmp_path):
    env()
    from app.db_conn import connect_sync

    db = connect_sync(tmp_path / "bot.db")
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert db.execute("PRAGMA synchronous").fetchone()[0] == 1
    assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_hot_reads_never_call_google_and_are_fast(env):
    sm, g = env(google(200))
    calls = (g.reads, g.writes)
    sm.get_all_students(), sm.get_all_groups()
    t = time.perf_counter()
    for _ in range(5):
        assert len(sm.get_all_students(group_name="Kids")) == 200
    assert (time.perf_counter() - t) / 5 < 0.05
    sm.get_student_by_id("ST005"), sm.get_debtors(), sm.get_student_unpaid_cycles("Kids", "ST001")
    assert (g.reads, g.writes) == calls


def test_write_is_local_first_then_reaches_google(env):
    sm, g = env()
    sm.update_student("ST002", {"Talaba_Tel": "+998901112233"})
    assert sm.get_student_by_id("ST002")["Talaba_Tel"] == "+998901112233"
    assert g.writes == 0 and sm._mirror.store.counts()["pending"] > 0
    drain(sm)
    assert sm.sync.status()["state"] == "synced"
    same_as_google(sm, g)


def test_real_business_operations_replay_identically(env):
    """Every heavy operation of the bot, run locally, must leave Google Sheets
    (an independent fake) with exactly the same cells."""
    sm, g = env()
    today = now_tashkent().date()
    title = f"DEKABR {YEAR} (Sikl #1)"
    sm.ensure_master_sheets()
    sm.mark_attendance_for_date("Kids", date(YEAR, 12, 3), {"ST001": "✅", "ST002": "❌"})
    assert sm.confirm_student_payment("ST001", "Kids", title)
    assert sm.record_partial_payment("ST002", "Kids", title, 200000, 225000)
    drain(sm)
    same_as_google(sm, g)
    sm.create_group("Arab tili 1", lessons_per_month=8, lesson_days="Se, Pay", lesson_time="10:00",
                    monthly_price=425000, start_date=today)
    new = sm.add_student(full_name="Yangi Talaba", group_name="Arab tili 1")
    assert sm.get_student_by_id(new.get("Talaba_ID") or new.get("student_id"))
    sm.add_teacher(full_name="Ustoz", chat_id=55, teacher_id="U1")
    sm.transfer_or_enroll_student("ST002", "Arab tili 1", False)
    sm.add_extra_lesson_column("Kids", date(YEAR, 12, 10))
    sm.cancel_lesson_and_shift_date("Kids", date(YEAR, 12, 8))
    drain(sm)
    same_as_google(sm, g)
    sm.apply_schedule_change("Arab tili 1", 12, "Du, Chor, Jum", "11:00")
    sm.create_new_cycle("Kids", date(YEAR, 12, 21))
    sm.move_student_to_reserve("ST003")
    sm.restore_student_from_reserve("ST003", "Arab tili 1")
    sm.update_group_full_info("Kids", {"Guruh_Nomi": "Kids mishkat", "Dars_Vaqti": "15:00"})
    sm.append_lead({"lead_id": 1, "full_name": "Mehmon", "chat_id": 9, "phone": "+998901112233"})
    sm.append_audit_log("2026-12-01 10:00:00", "A", 1, "admin", "x", "y", 5, "-z")
    drain(sm)
    same_as_google(sm, g)
    sm.rollover_year(YEAR + 1)
    sm.purge_student_completely("ST001")
    sm.delete_group_completely("Arab tili 1")
    drain(sm)
    assert sm.sync.status()["state"] == "synced", sm.sync.status()
    same_as_google(sm, g)
    assert not any("Arab tili 1" in t["title"] for t in g.tabs.values())
    colours = {(r, c) for t in sm._mirror.store.tabs.values() for r, row in enumerate(t.rows) for c in row.colors}
    assert colours


def test_restart_keeps_data_and_queue(env, tmp_path):
    sm, g = env()
    sm.update_student("ST001", {"F.I.O.": "Boshqa Ism"})
    store = MirrorStore(tmp_path / "bot.db")  # a new process
    assert store.ready and store.counts()["pending"] > 0
    ws = MirrorSpreadsheet(store).worksheet("Baza_Talabalar")
    assert ws.row_values(2)[1] == "Boshqa Ism"
    sync = SheetSync(store, lambda: g, min_gap=0)
    while sync.flush_once():
        pass
    assert g.rows("Baza_Talabalar")[1][1] == "Boshqa Ism"


def test_lost_answer_never_duplicates_a_row(env):
    sm, g = env()
    ws = sm._mirror.worksheet("Audit_Log")
    ws.append_row(["01.12.2026 10:00", "A"])
    g.fail_after = [ApiDown("timeout")]  # written, but we never hear back
    assert sm.sync.flush_once() == 0
    assert sm.sync.status()["state"] == "pending"
    sm.sync.retry_failed()
    drain(sm)
    assert len(g.rows("Audit_Log")) == 2


def test_lost_answer_never_deletes_two_rows(env):
    sm, g = env()
    sm._mirror.worksheet("Baza_Talabalar").delete_rows(2)
    g.fail_after = [ApiDown("timeout")]
    sm.sync.flush_once()
    sm.sync.retry_failed()
    drain(sm)
    assert [r[0] for r in g.rows("Baza_Talabalar")] == ["Talaba_ID", "ST002", "ST003"]


def test_same_operation_id_is_queued_once(env):
    sm, _g = env()
    store = sm._mirror.store
    sid = sm._mirror.worksheet("Ustozlar").id
    for _ in range(2):
        store.write_values(sid, [(1, 0, [["U1"]])], operation_id="op-1")
    assert store.query("SELECT COUNT(*) AS n FROM sync_queue WHERE operation_id = 'op-1'")[0]["n"] == 1


def test_transient_errors_back_off_and_then_succeed(env):
    sm, g = env()
    sm._mirror.worksheet("Ustozlar").append_row(["U1", "Ustoz"])
    g.fail = [ApiDown("net"), ApiDown("net")]
    assert sm.sync.flush_once() == 0
    row = sm._mirror.store.query("SELECT * FROM sync_queue")[0]
    assert row["status"] == "pending" and row["attempts"] == 1 and row["next_retry_at"] > row["created_at"]
    assert sm.sync.flush_once() == 0 and len(g.fail) == 1  # waits for its turn
    sm.sync.retry_failed(), sm.sync.flush_once(), sm.sync.retry_failed()
    drain(sm)
    assert g.rows("Ustozlar")[1] == ["U1", "Ustoz"]


def test_exhausted_retries_become_failed_and_alert_once(env, monkeypatch):
    import asyncio

    sm, g = env()
    monkeypatch.setattr(sheet_sync, "MAX_ATTEMPTS", 1)
    sm._mirror.worksheet("Ustozlar").append_row(["U1", "Ustoz"])
    g.fail = [ApiDown("net")]
    alerts = []

    async def notify(status):
        alerts.append(status)

    async def go():
        worker = sheet_sync.SyncWorker(sm.sync, notify)
        await worker.tick()
        await worker.tick()

    asyncio.run(go())
    assert len(alerts) == 1 and alerts[0]["failed"] == 1
    # nothing is lost: users still see the data, a retry delivers it
    assert sm._mirror.worksheet("Ustozlar").row_values(2) == ["U1", "Ustoz"]
    sm.sync.retry_failed()
    drain(sm)
    assert g.rows("Ustozlar")[1] == ["U1", "Ustoz"]


def test_pull_never_overwrites_pending_rows(env):
    sm, g = env()
    sm.update_student("ST001", {"F.I.O.": "Botdagi Ism"})
    g.by_title("Baza_Talabalar")["rows"][1][1] = "Eski Ism"
    g.by_title("Guruhlar")["rows"][1][S.GROUP_HEADERS.index("Dars_Vaqti")] = "16:30"
    result = sm.sync.pull()
    assert result["kept_local"] == 2  # Baza_Talabalar + the cycle tab
    assert sm.get_student_by_id("ST001")["F.I.O."] == "Botdagi Ism"
    assert sm.get_group("Kids")["Dars_Vaqti"] == "16:30"  # a clean tab is refreshed
    # failed writes are protected as well
    sm._mirror.store.execute("UPDATE sync_queue SET status = 'failed'")
    sm.sync.pull()
    assert sm.get_student_by_id("ST001")["F.I.O."] == "Botdagi Ism"


def test_write_during_download_wins(env):
    sm, g = env()
    real = g.values_batch_get

    def racing(ranges, params=None):
        out = real(ranges, params)
        if params:
            sm.update_student("ST001", {"F.I.O.": "Tezkor"})
        return out

    g.values_batch_get = racing
    g.by_title("Baza_Talabalar")["rows"][2][1] = "Sheetsda"
    sm.sync.pull()
    assert sm.get_student_by_id("ST001")["F.I.O."] == "Tezkor"


def test_rows_moved_by_hand_are_followed(env):
    sm, g = env()
    sm.update_student("ST003", {"Talaba_Tel": "+998900000003"})
    g.by_title("Baza_Talabalar")["rows"].insert(1, student("ST900", "Qo'lda"))
    drain(sm)
    rows = {r[0]: r for r in g.rows("Baza_Talabalar")}
    tel = S.STUDENT_HEADERS.index("Talaba_Tel")
    assert rows["ST003"][tel] == "+998900000003"
    assert rows["ST900"][1] == "Qo'lda" and len(rows) == 5
    sm.sync.pull()
    assert sm.get_student_by_id("ST900") and sm.get_student_by_id("ST003")["Talaba_Tel"] == "+998900000003"


def test_vanished_row_fails_instead_of_overwriting_and_can_be_forced(env):
    sm, g = env()
    sm.update_student("ST001", {"Talaba_Tel": "+998900000001"})
    g.by_title("Baza_Talabalar")["rows"][1] = student("ST777", "Boshqa odam")
    drain(sm)
    assert sm.sync.status()["state"] == "failed"
    assert g.rows("Baza_Talabalar")[1][0] == "ST777"
    assert sm.sync.overwrite_remote() == 1
    assert g.rows("Baza_Talabalar")[1][0] == "ST001"
    assert sm.sync.status()["state"] == "synced"


def test_tabs_and_columns(env):
    sm, g = env()
    ss = sm._mirror
    ws = ss.add_worksheet("Yangi_2027", rows=5, cols=3)
    ws.update("A1", [["a", "b", "c"], ["1", "2", "3"]])
    for i in range(8):
        ws.append_row([f"r{i}"])
    ss.batch_update({"requests": [
        {"insertRange": {"range": {"sheetId": ws.id, "startRowIndex": 0, "endRowIndex": 2,
                                   "startColumnIndex": 1, "endColumnIndex": 2}, "shiftDimension": "COLUMNS"}},
        {"repeatCell": {"range": {"sheetId": ws.id, "startRowIndex": 0, "endRowIndex": 1,
                                  "startColumnIndex": 1, "endColumnIndex": 2},
                        "cell": {"userEnteredFormat": {"backgroundColor": S.YELLOW_BG}},
                        "fields": "userEnteredFormat.backgroundColor"}},
    ]})
    ws.insert_row(["ins", "x"], index=2)
    ws.delete_columns(3)
    ws.batch_clear(["A4:B4"])
    copy = ss.duplicate_sheet(ws.id, new_sheet_name="Nusxa_2028")
    ws.update_title("Boshqa_2027")
    ss.del_worksheet(copy)
    drain(sm)
    assert sm.sync.status()["state"] == "synced", sm.sync.status()
    same_as_google(sm, g)
    assert g.rows("Boshqa_2027")[0] == ["a", "", "c"]
    with pytest.raises(gspread.WorksheetNotFound):
        ss.worksheet("Nusxa_2028")


def test_colours_come_back_from_google(env):
    g = google()
    g.by_title(f"Kids_{YEAR}")["bg"] = {(1, 2): S.YELLOW_BG, (1, 3): S.RED_BG}
    sm, _ = env(g)
    ws = sm._mirror.worksheet(f"Kids_{YEAR}")
    cycle = sm.parse_cycles_from_sheet(ws)[0]
    assert sm._get_cycle_colored_columns(ws, cycle) == ({2}, {3})


def test_failed_commit_leaves_memory_as_it_was(env):
    sm, _g = env()
    ws = sm._mirror.worksheet("Ustozlar")
    store = sm._mirror.store
    real, store.enqueue = store.enqueue, lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("disk"))
    with pytest.raises(sqlite3.OperationalError):
        ws.append_row(["U1"])
    store.enqueue = real
    assert ws.row_values(2) == [] and store.counts()["pending"] == 0
    ws.append_row(["U2"])
    assert ws.row_values(2) == ["U2"]


def test_empty_copy_is_never_used_when_google_is_down(tmp_path, monkeypatch):
    g = google()
    g.fail = [ApiDown("net")]
    monkeypatch.setattr(S, "DB_PATH", tmp_path / "bot.db")
    sm = S.SheetsManager("x", "y")
    sm._get_remote_spreadsheet = lambda: g
    with pytest.raises(ApiDown):
        sm.get_all_students()
    assert len(sm.get_all_students()) == 3  # next try


def test_concurrent_writers(env):
    sm, g = env()
    ws = sm._mirror.worksheet("Audit_Log")
    threads = [threading.Thread(target=lambda n=n: [ws.append_row([f"t{n}-{i}"]) for i in range(20)]) for n in range(5)]
    [t.start() for t in threads], [t.join() for t in threads]
    drain(sm)
    assert len(g.rows("Audit_Log")) == 101
    same_as_google(sm, g)


def test_backup_is_a_valid_gzipped_snapshot(env, tmp_path):
    import gzip

    from app.services import backup

    sm, _g = env()
    sm.update_student("ST001", {"F.I.O.": "Zaxira Ism"})
    path = backup.create(tmp_path / "bot.db", tmp_path / "b", "2026-12-26_0330")
    raw = tmp_path / "restored.db"
    raw.write_bytes(gzip.decompress(path.read_bytes()))
    db = sqlite3.connect(raw)
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert db.execute("SELECT key2 FROM sheet_rows WHERE key1 = 'ST001'").fetchone()[0] == "Zaxira Ism"
    for i in range(20):
        (tmp_path / "b" / f"mishkat_2026-01-{i + 1:02d}_0330.db.gz").write_bytes(b"x")
    backup.rotate(tmp_path / "b")
    left = sorted(p.name for p in (tmp_path / "b").iterdir())
    assert len(left) == 14 and path.name in left


def test_nightly_backup_goes_to_the_private_chat(monkeypatch, tmp_path):
    import asyncio

    from app import config
    from app.services import backup

    db = tmp_path / "bot.db"
    sqlite3.connect(db).execute("CREATE TABLE x (a)")
    monkeypatch.setattr(config, "DB_PATH", db)
    monkeypatch.setattr(config, "BACKUP_CHAT_ID", -100777)
    sent = []

    class Bot:
        async def send_document(self, **kw):
            sent.append(kw)

    path = asyncio.run(backup.nightly(Bot()))
    assert path.exists() and sent[0]["chat_id"] == -100777 and sent[0]["document"].filename.endswith(".db.gz")


def test_operation_runs_once():
    import asyncio
    import uuid

    from app.services import idempotency as op

    async def go():
        key = uuid.uuid4().hex
        first = await asyncio.gather(*[op.claim(key, "t") for _ in range(5)])
        assert first.count(None) == 1
        await op.finish(key, {"ok": 1})
        assert (await op.claim(key, "t")) == {"status": "done", "result": {"ok": 1}}
        await op.release(key)
        assert await op.claim(key, "t") is None

    asyncio.run(go())


def test_sync_texts_have_no_latin_in_cyrillic():
    import re

    from app.handlers import sync_admin

    for state in ("synced", "pending", "failed"):
        st = {"state": state, "pending": 2, "failed": 1, "last_error": "Conflict: x", "last_push": "", "last_pull": ""}
        text = sync_admin.status_text(st, "cyrl") + "".join(
            b.text for r in sync_admin.status_kb(st, "cyrl").inline_keyboard for b in r)
        assert not re.search("[A-Za-z]", re.sub(r"</?b>|Google Sheets|Sheets", "", text)), text
        assert "Conflict" not in sync_admin.status_text(st, "latn")
