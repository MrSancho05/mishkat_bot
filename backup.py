import os
import html
import sqlite3
import urllib.request
from datetime import datetime, timezone, timedelta

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# The bot checkout (with the `app` package) — this script's own folder when it
# lives inside it, otherwise the production path.
BASE_DIR = (
    _SCRIPT_DIR
    if os.path.isdir(os.path.join(_SCRIPT_DIR, "app"))
    else "/home/opc/mishkat_bot"
)
ENV_PATH = os.path.join(BASE_DIR, ".env")
BACKUP_DIR = "/home/opc/backups"

def load_env(path):
    env = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    return env

def send_to_telegram(token, chat_id, file_path, caption, thread_id=None):
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    boundary = "----MishkatBackupBoundary987654321"
    with open(file_path, "rb") as f:
        file_data = f.read()
    filename = os.path.basename(file_path)

    thread_part = ""
    if thread_id and str(thread_id).strip() and str(thread_id).strip() != "1":
        thread_part = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="message_thread_id"\r\n\r\n{str(thread_id).strip()}\r\n'
        )

    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'
        f"{thread_part}"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="document"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + file_data + f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        resp.read()

def render_table(title, headers, rows):
    if not rows:
        return f"<h2>{html.escape(title)}</h2><p class='empty'>Ma'lumot mavjud emas.</p>"
    th_html = "".join(f"<th>{html.escape(str(h))}</th>" for h in headers)
    tr_list = []
    for idx, row in enumerate(rows, 1):
        padded = list(row) + [""] * max(0, len(headers) - len(row))
        tds = "".join(f"<td>{html.escape(str(cell))}</td>" for cell in padded[:len(headers)])
        tr_list.append(f"<tr><td>{idx}</td>{tds}</tr>")
    return (
        f"<h2>{html.escape(title)} ({len(rows)} ta)</h2>"
        f"<div class='table-wrap'><table><thead><tr><th>№</th>{th_html}</tr></thead>"
        f"<tbody>{''.join(tr_list)}</tbody></table></div>"
    )


def _fmt_uzs(amount):
    return f"{int(amount or 0):,}".replace(",", " ")


def _clean(value):
    text = str(value or "").strip()
    return "" if text == "Ma'lumot kiritilmagan" else text


_LEGACY_TOKEN_PREFIXES = ("avvalgi qarz", "аввалги қарз")


def _count_debt_months(raw):
    """Cycle months of Qarzdor_Oylar; the 'Avvalgi qarz: N oy' token mirrors
    SQLite legacy_debts (added separately), so it is never counted here."""
    items = [
        x.strip()
        for x in str(raw or "").split(";")
        if x.strip() and x.strip() != "0"
        and not x.strip().lower().startswith(_LEGACY_TOKEN_PREFIXES)
    ]
    if len(items) == 1 and items[0].isdigit():
        return int(items[0])
    return len(items)


def _count_legacy_token_months(raw):
    """Months of the 'Avvalgi qarz: N oy' token (mirror of SQLite legacy_debts)."""
    for item in str(raw or "").split(";"):
        text = item.strip().lower()
        if text.startswith(_LEGACY_TOKEN_PREFIXES):
            digits = "".join(ch for ch in text if ch.isdigit())
            return int(digits) if digits else 0
    return 0


def compute_report_with_bot_logic(base_dir):
    """
    Uses the bot's OWN debt logic (app.debt_view.compute_children_debts:
    closed Qarzdor_Oylar cycles + prorated overrides + legacy debts) and, on
    top of it, the active-cycle unpaid check, so a newly enrolled student whose
    current cycle payment is still unconfirmed is always counted as a debtor.
    Returns the report dict, or None when the bot modules cannot be loaded.
    """
    import asyncio
    import sys

    if base_dir not in sys.path:
        sys.path.insert(0, base_dir)
    try:
        from app.database import get_cycle_overrides_for_students
        from app.debt_view import compute_children_debts, load_group_fees
        from app.sheets import get_sheets_manager
    except Exception as exc:
        print(f"Bot modules unavailable, using raw-sheet debt calculation: {exc}")
        return None

    async def _collect():
        sheets = get_sheets_manager()
        all_students = await asyncio.to_thread(sheets.get_all_students, None, False)
        groups = await asyncio.to_thread(sheets.get_all_groups)
        teachers = await asyncio.to_thread(sheets.get_all_teachers, False)
        group_fees, default_fee = await load_group_fees(sheets)
        unpaid_map = await asyncio.to_thread(
            sheets.get_unpaid_cycles_for_students, all_students
        )
        children = await compute_children_debts(
            sheets, all_students, group_fees, default_fee, unpaid_map=unpaid_map
        )
        sids = [str(s.get("Talaba_ID") or "").strip() for s in all_students]
        overrides_map = await get_cycle_overrides_for_students(sids)
        return all_students, groups, teachers, children, unpaid_map, overrides_map

    all_students, groups, teachers, children, unpaid_map, overrides_map = asyncio.run(
        _collect()
    )
    child_by_sid = {c["student_id"]: c for c in children}

    def _is_active(stu):
        return _clean(stu.get("Status")) == "O'qiyapti"

    debtors = []
    paid_active = 0
    active_count = 0
    for stu in all_students:
        sid = str(stu.get("Talaba_ID") or "").strip()
        child = child_by_sid.get(sid)
        active = _is_active(stu)
        total = int(child["total_sum"]) if child else 0
        cycle_titles = []
        if child:
            cycle_titles.extend(str(c.get("title") or "") for c in child.get("cycles") or [])
            cycle_titles.extend(str(x) for x in child.get("extra_titles") or [])
            cycle_titles.extend(
                f"Avvalgi qarz: {item['label']}" for item in child.get("legacy") or []
            )
        if active and total <= 0:
            # Active-cycle unpaid check: "To'lanmagan" row in the current cycle
            # while Qarzdor_Oylar was never charged (e.g. fresh enrollment).
            fee = int(child["fee"]) if child else 0
            ov_by_title = {
                str(o.get("cycle_title") or "").strip(): int(o.get("custom_amount") or 0)
                for o in overrides_map.get(sid, [])
            }
            for cyc in unpaid_map.get(sid, []):
                title = str(cyc.get("title") or "").strip()
                if title in cycle_titles:
                    continue
                total += ov_by_title.get(title) or fee
                cycle_titles.append(title)
        if active:
            active_count += 1
            if total <= 0:
                paid_active += 1
        if total > 0:
            debtors.append(
                {
                    "name": _clean(stu.get("F.I.O.")) or sid,
                    "group": _clean(stu.get("Guruh")) or "—",
                    "active": active,
                    "phone": _clean(stu.get("Talaba_Tel"))
                    or _clean(stu.get("Otasi_Tel"))
                    or _clean(stu.get("Onasi_Tel"))
                    or "—",
                    "cycles": [c for c in cycle_titles if c] or ["—"],
                    "amount": total,
                }
            )

    teacher_by_id = {
        _clean(tch.get("Ustoz_ID")): _clean(tch.get("F.I.O.")) for tch in teachers
    }
    teacher_by_cid = {
        _clean(tch.get("Chat_ID")): _clean(tch.get("F.I.O.")) for tch in teachers
    }
    active_by_group = {}
    for stu in all_students:
        if _is_active(stu):
            key = _clean(stu.get("Guruh")).lower()
            active_by_group[key] = active_by_group.get(key, 0) + 1
    groups_overview = []
    for grp in groups:
        name = _clean(grp.get("Guruh_Nomi"))
        if not name:
            continue
        teacher = teacher_by_id.get(_clean(grp.get("Ustoz_ID"))) or teacher_by_cid.get(
            _clean(grp.get("Ustoz_Chat_ID"))
        )
        groups_overview.append(
            {
                "name": name,
                "teacher": teacher or "",
                "done": _clean(grp.get("Otilgan_Dars_Hisoblagich")) or "0",
                "total": _clean(grp.get("Oylik_Dars_Soni")) or "12",
                "students": active_by_group.get(name.lower(), 0),
            }
        )
    debtors.sort(key=lambda d: (-d["amount"], d["group"].lower(), d["name"].lower()))
    return {
        "active_students": active_count,
        "paid_students": paid_active,
        "debtor_students": sum(1 for d in debtors if d["active"]),
        "total_debt": sum(d["amount"] for d in debtors),
        "debtors": debtors,
        "groups": groups_overview,
        "source": "bot",
    }


def compute_report_from_raw(sheets_data):
    """Fallback (bot modules unavailable): Qarzdor_Oylar months x group fee."""
    s_headers, s_rows = sheets_data.get("Baza_Talabalar", ([], []))
    g_headers, g_rows = sheets_data.get("Guruhlar", ([], []))
    t_headers, t_rows = sheets_data.get("Ustozlar", ([], []))

    def _rows(headers, rows):
        idx = {h.strip(): i for i, h in enumerate(headers)}
        return [
            {h: (r[i].strip() if i < len(r) else "") for h, i in idx.items()} for r in rows
        ]

    students = _rows(s_headers, s_rows)
    groups = _rows(g_headers, g_rows)
    teachers = _rows(t_headers, t_rows)
    fee_by_group = {}
    for grp in groups:
        digits = "".join(ch for ch in grp.get("Oylik_Tolov_Summa", "") if ch.isdigit())
        fee_by_group[_clean(grp.get("Guruh_Nomi")).lower()] = int(digits) if digits else 0
    debtors = []
    active_count = paid_active = 0
    active_by_group = {}
    for stu in students:
        active = _clean(stu.get("Status")) == "O'qiyapti"
        # Fallback has no SQLite amounts: old months (token) x group fee.
        months = _count_debt_months(stu.get("Qarzdor_Oylar")) + _count_legacy_token_months(
            stu.get("Qarzdor_Oylar")
        )
        group_key = _clean(stu.get("Guruh")).lower()
        amount = months * fee_by_group.get(group_key, 0)
        if active:
            active_count += 1
            active_by_group[group_key] = active_by_group.get(group_key, 0) + 1
            if months <= 0:
                paid_active += 1
        if months > 0:
            raw = _clean(stu.get("Qarzdor_Oylar"))
            debtors.append(
                {
                    "name": _clean(stu.get("F.I.O.")) or _clean(stu.get("Talaba_ID")),
                    "group": _clean(stu.get("Guruh")) or "—",
                    "active": active,
                    "phone": _clean(stu.get("Talaba_Tel")) or "—",
                    "cycles": [x.strip() for x in raw.split(";") if x.strip()] or [raw],
                    "amount": amount,
                }
            )
    teacher_by_id = {_clean(x.get("Ustoz_ID")): _clean(x.get("F.I.O.")) for x in teachers}
    teacher_by_cid = {_clean(x.get("Chat_ID")): _clean(x.get("F.I.O.")) for x in teachers}
    groups_overview = [
        {
            "name": _clean(g.get("Guruh_Nomi")),
            "teacher": teacher_by_id.get(_clean(g.get("Ustoz_ID")))
            or teacher_by_cid.get(_clean(g.get("Ustoz_Chat_ID")))
            or "",
            "done": _clean(g.get("Otilgan_Dars_Hisoblagich")) or "0",
            "total": _clean(g.get("Oylik_Dars_Soni")) or "12",
            "students": active_by_group.get(_clean(g.get("Guruh_Nomi")).lower(), 0),
        }
        for g in groups
        if _clean(g.get("Guruh_Nomi"))
    ]
    debtors.sort(key=lambda d: (-d["amount"], d["group"].lower(), d["name"].lower()))
    return {
        "active_students": active_count,
        "paid_students": paid_active,
        "debtor_students": sum(1 for d in debtors if d["active"]),
        "total_debt": sum(d["amount"] for d in debtors),
        "debtors": debtors,
        "groups": groups_overview,
        "source": "raw",
    }


def _rows_as_dicts(headers, rows):
    idx = {str(h).strip(): i for i, h in enumerate(headers) if str(h).strip()}
    return [
        {h: (str(r[i]).strip() if i < len(r) else "") for h, i in idx.items()} for r in rows
    ]


def load_payments_from_db(db_path, limit=1000):
    """Confirmed / reverted payments from the bot's append-only audit_logs table."""
    if not db_path or not os.path.exists(db_path):
        return []
    try:
        conn = sqlite3.connect(db_path)
        try:
            cur = conn.execute(
                "SELECT created_at, actor_name, action, target, amount, details "
                "FROM audit_logs WHERE action LIKE ? ORDER BY id DESC LIMIT ?;",
                ("%To'lov%", int(limit)),
            )
            rows = cur.fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return [
        {
            "date": str(r[0] or ""),
            "who": str(r[1] or ""),
            "action": str(r[2] or ""),
            "target": str(r[3] or ""),
            "amount": int(r[4] or 0),
            "details": str(r[5] or ""),
        }
        for r in rows
    ]


def _payments_from_audit_sheet(sheets_data, limit=1000):
    headers, rows = sheets_data.get("Audit_Log", ([], []))
    result = []
    for rec in reversed(_rows_as_dicts(headers, rows)):
        action = rec.get("Harakat", "")
        if "To'lov" not in action and "To‘lov" not in action:
            continue
        digits = "".join(ch for ch in rec.get("Summa", "") if ch.isdigit())
        result.append(
            {
                "date": rec.get("Sana_Vaqt", ""),
                "who": rec.get("Kim_FIO", ""),
                "action": action,
                "target": rec.get("Obyekt", ""),
                "amount": int(digits) if digits else 0,
                "details": rec.get("Batafsil", ""),
            }
        )
        if len(result) >= limit:
            break
    return result


def build_backup_view(sheets_data, report, payments=None):
    """Pure data for the interactive page: five sections behind five cards."""
    students = _rows_as_dicts(*sheets_data.get("Baza_Talabalar", ([], [])))
    teachers_raw = _rows_as_dicts(*sheets_data.get("Ustozlar", ([], [])))
    active_students = []
    for stu in students:
        if _clean(stu.get("Status")) != "O'qiyapti":
            continue
        parent = _clean(stu.get("Otasi_FIO")) or _clean(stu.get("Onasi_FIO"))
        parent_phone = _clean(stu.get("Otasi_Tel")) or _clean(stu.get("Onasi_Tel"))
        active_students.append(
            {
                "name": _clean(stu.get("F.I.O.")) or _clean(stu.get("Talaba_ID")) or "—",
                "group": _clean(stu.get("Guruh")) or "—",
                "phone": _clean(stu.get("Talaba_Tel")) or "—",
                "parent": parent or "—",
                "parent_phone": parent_phone or "—",
            }
        )
    active_students.sort(key=lambda x: (x["group"].lower(), x["name"].lower()))

    groups = list(report.get("groups") or [])
    groups_by_teacher = {}
    for g in groups:
        if g.get("teacher"):
            groups_by_teacher.setdefault(g["teacher"], []).append(g)
    teachers = []
    for tch in teachers_raw:
        name = _clean(tch.get("F.I.O."))
        if not name:
            continue
        own = groups_by_teacher.get(name, [])
        teachers.append(
            {
                "name": name,
                "phone": _clean(tch.get("Telefon")) or "—",
                "username": _clean(tch.get("TG_Username")) or "—",
                "groups": [g["name"] for g in own],
                "students": sum(int(g.get("students") or 0) for g in own),
            }
        )
    teachers.sort(key=lambda x: x["name"].lower())

    if payments is None:
        payments = _payments_from_audit_sheet(sheets_data)
    confirmed_total = sum(
        p["amount"] for p in payments if "tasdiq" in p["action"].lower()
    ) - sum(p["amount"] for p in payments if "qaytar" in p["action"].lower())

    return {
        "students": active_students,
        "debtors": list(report.get("debtors") or []),
        "groups": groups,
        "teachers": teachers,
        "payments": payments,
        "total_debt": int(report.get("total_debt") or 0),
        "payments_total": max(confirmed_total, 0),
    }


def _search_attr(*parts):
    return html.escape(" ".join(str(p) for p in parts if p).lower(), quote=True)


def _panel(sec_id, title, hint, head_cells, body_rows, empty_text):
    if body_rows:
        table = (
            "<div class='table-wrap'><table><thead><tr>"
            + "".join(f"<th>{html.escape(h)}</th>" for h in head_cells)
            + "</tr></thead><tbody>"
            + "".join(body_rows)
            + "</tbody></table></div>"
            + "<p class='nothing' hidden>🙈 Hech narsa topilmadi. Boshqa so‘z yozib ko‘ring.</p>"
        )
    else:
        table = f"<p class='empty'>{html.escape(empty_text)}</p>"
    return (
        f"<section class='panel' id='sec-{sec_id}' data-sec='{sec_id}'>"
        f"<div class='panel-head'><h2>{html.escape(title)}</h2>"
        f"<span class='shown' data-count-for='{sec_id}'></span></div>"
        f"<p class='hint'>{html.escape(hint)}</p>{table}</section>"
    )


def _render_students_panel(students):
    rows = [
        f"<tr data-search='{_search_attr(s['name'], s['group'], s['phone'], s['parent'], s['parent_phone'])}'>"
        f"<td>{i}</td><td><b>{html.escape(s['name'])}</b></td><td>{html.escape(s['group'])}</td>"
        f"<td>{html.escape(s['phone'])}</td><td>{html.escape(s['parent'])}</td>"
        f"<td>{html.escape(s['parent_phone'])}</td></tr>"
        for i, s in enumerate(students, 1)
    ]
    return _panel(
        "students", "👥 Faol talabalar", "Hozir o‘qiyotgan barcha talabalar va ularning ota-onasi.",
        ["№", "Ism familiya", "Guruhi", "Telefoni", "Ota-onasi", "Ota-ona telefoni"],
        rows, "Hozircha faol talaba yo‘q.",
    )


def _render_debtors_panel(debtors, total_debt):
    rows = []
    for i, d in enumerate(debtors, 1):
        group_cell = html.escape(d["group"])
        if not d.get("active", True):
            group_cell += " <span class='badge muted'>zaxira</span>"
        cycles = "<br>".join(html.escape(str(c)) for c in d.get("cycles") or [])
        rows.append(
            f"<tr data-search='{_search_attr(d['name'], d['group'], d.get('phone'), ' '.join(map(str, d.get('cycles') or [])))}'>"
            f"<td>{i}</td><td><b>{html.escape(d['name'])}</b></td><td>{group_cell}</td>"
            f"<td>{html.escape(str(d.get('phone') or '—'))}</td><td class='wrap'>{cycles}</td>"
            f"<td class='num debt'>{_fmt_uzs(d['amount'])} so'm</td></tr>"
        )
    hint = (
        f"To‘lov qilmagan talabalar. Jami qarz: {_fmt_uzs(total_debt)} so'm."
        if debtors
        else "Qarzdorlar yo‘q."
    )
    return _panel(
        "debtors", "⚠️ Qarzdorlar", hint,
        ["№", "Ism familiya", "Guruhi", "Telefoni", "Qaysi oy(lar)", "Qarzi"],
        rows, "✅ Hamma to‘lagan — qarzdor yo‘q!",
    )


def _render_groups_panel(groups):
    rows = []
    for i, g in enumerate(groups, 1):
        teacher_cell = (
            html.escape(g["teacher"])
            if g.get("teacher")
            else "<span class='badge warn'>Ustoz yo‘q</span>"
        )
        rows.append(
            f"<tr data-search='{_search_attr(g['name'], g.get('teacher'))}'>"
            f"<td>{i}</td><td><b>{html.escape(g['name'])}</b></td><td>{teacher_cell}</td>"
            f"<td class='num'>{html.escape(str(g.get('done') or '0'))} / {html.escape(str(g.get('total') or '12'))}</td>"
            f"<td class='num'>{int(g.get('students') or 0)}</td></tr>"
        )
    return _panel(
        "groups", "📚 Guruhlar", "Har bir guruh, uning ustozi va nechta dars o‘tilgani.",
        ["№", "Guruh nomi", "Ustozi", "Darslar (o‘tildi / jami)", "Talabalar soni"],
        rows, "Hozircha guruh yo‘q.",
    )


def _render_teachers_panel(teachers):
    rows = [
        f"<tr data-search='{_search_attr(t['name'], t['phone'], t['username'], ' '.join(t['groups']))}'>"
        f"<td>{i}</td><td><b>{html.escape(t['name'])}</b></td><td>{html.escape(t['phone'])}</td>"
        f"<td>{html.escape(t['username'])}</td>"
        f"<td class='wrap'>{html.escape(', '.join(t['groups']) or '—')}</td>"
        f"<td class='num'>{int(t['students'])}</td></tr>"
        for i, t in enumerate(teachers, 1)
    ]
    return _panel(
        "teachers", "👨‍🏫 Ustozlar", "Barcha ustozlar va ular o‘qitayotgan guruhlar.",
        ["№", "Ism familiya", "Telefoni", "Telegram", "Guruhlari", "Talabalari"],
        rows, "Hozircha ustoz yo‘q.",
    )


def _render_payments_panel(payments, payments_total):
    rows = []
    for i, p in enumerate(payments, 1):
        reverted = "qaytar" in p["action"].lower()
        status = "↩️ Qaytarildi" if reverted else "✅ Qabul qilindi"
        rows.append(
            f"<tr data-search='{_search_attr(p['target'], p['who'], p['date'], p['details'])}'>"
            f"<td>{i}</td><td>{html.escape(p['date'])}</td><td><b>{html.escape(p['target'] or '—')}</b></td>"
            f"<td class='num{' debt' if reverted else ' paid'}'>{_fmt_uzs(p['amount'])} so'm</td>"
            f"<td>{status}</td><td>{html.escape(p['who'] or '—')}</td></tr>"
        )
    return _panel(
        "payments", "💳 To‘lovlar",
        f"Tasdiqlangan to‘lovlar tarixi. Jami: {_fmt_uzs(payments_total)} so'm.",
        ["№", "Qachon", "Kim uchun", "Qancha", "Holati", "Kim tasdiqladi"],
        rows, "Hozircha to‘lov yozuvi yo‘q.",
    )


_PAGE_CSS = """
:root { --bg:#f3f6fb; --paper:#ffffff; --ink:#1f2937; --muted:#6b7280; --line:#e5e7eb;
  --blue:#2563eb; --blue-soft:#eff6ff; --red:#dc2626; --red-soft:#fef2f2; --green:#059669;
  --green-soft:#ecfdf5; --amber:#d97706; --amber-soft:#fffbeb; --violet:#7c3aed; --violet-soft:#f5f3ff;
  --head:#1e3a8a; }
@media (prefers-color-scheme: dark) { :root { --bg:#0f172a; --paper:#111827; --ink:#e5e7eb;
  --muted:#9ca3af; --line:#374151; --blue-soft:#172554; --red-soft:#3b0d0d; --green-soft:#052e2b;
  --amber-soft:#3a2504; --violet-soft:#2e1065; --head:#1e40af; } }
* { box-sizing:border-box; }
body { margin:0; padding:16px; background:var(--bg); color:var(--ink);
  font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif; }
.doc { max-width:1100px; margin:0 auto; }
header h1 { margin:0; font-size:22px; }
header p { margin:6px 0 14px; color:var(--muted); font-size:14px; }
.howto { background:var(--paper); border:1px dashed var(--line); border-radius:12px; padding:10px 14px;
  font-size:15px; margin-bottom:14px; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; }
.card { cursor:pointer; text-align:left; border:2px solid transparent; border-radius:16px; padding:16px;
  font:inherit; color:var(--ink); transition:transform .15s ease, box-shadow .15s ease, border-color .15s; }
.card:hover, .card:focus-visible { transform:translateY(-2px); box-shadow:0 6px 18px rgba(0,0,0,.12); outline:none; }
.card.active { border-color:currentColor; }
.card .ico { font-size:30px; display:block; }
.card .label { display:block; font-size:16px; font-weight:600; margin-top:6px; }
.card .num { display:block; font-size:30px; font-weight:800; margin-top:4px; }
.card .sub { display:block; font-size:13px; color:var(--muted); margin-top:2px; }
.card.c-students { background:var(--blue-soft); color:var(--blue); }
.card.c-debtors { background:var(--red-soft); color:var(--red); }
.card.c-groups { background:var(--green-soft); color:var(--green); }
.card.c-teachers { background:var(--violet-soft); color:var(--violet); }
.card.c-payments { background:var(--amber-soft); color:var(--amber); }
.toolbar { position:sticky; top:0; z-index:5; background:var(--bg); padding:12px 0; display:flex; gap:8px; }
.toolbar input { flex:1; min-width:0; font-size:17px; padding:12px 14px; border-radius:12px;
  border:2px solid var(--line); background:var(--paper); color:var(--ink); }
.toolbar input:focus { border-color:var(--blue); outline:none; }
.toolbar button { font-size:15px; padding:0 14px; border-radius:12px; border:2px solid var(--line);
  background:var(--paper); color:var(--ink); cursor:pointer; white-space:nowrap; }
.panel { background:var(--paper); border-radius:14px; padding:16px; margin-top:14px;
  box-shadow:0 2px 10px rgba(0,0,0,.06); animation:pop .2s ease; }
.panel[hidden] { display:none; }
@keyframes pop { from { opacity:0; transform:translateY(6px); } to { opacity:1; transform:none; } }
.panel-head { display:flex; justify-content:space-between; align-items:baseline; gap:8px; flex-wrap:wrap; }
.panel h2 { margin:0; font-size:19px; }
.shown { color:var(--muted); font-size:14px; }
.hint { color:var(--muted); margin:6px 0 10px; font-size:14px; }
.table-wrap { overflow-x:auto; }
table { width:100%; border-collapse:collapse; font-size:14px; }
th, td { border-bottom:1px solid var(--line); padding:9px 10px; text-align:left; vertical-align:top; white-space:nowrap; }
th { background:var(--head); color:#fff; font-weight:600; position:sticky; top:0; }
td.wrap { white-space:normal; min-width:160px; }
td.num { text-align:right; }
td.debt { color:var(--red); font-weight:700; }
td.paid { color:var(--green); font-weight:700; }
tr[hidden] { display:none; }
mark { background:#fde68a; color:#111827; border-radius:3px; }
.badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; }
.badge.warn { background:#fef3c7; color:#92400e; font-weight:600; }
.badge.muted { background:#e5e7eb; color:#374151; }
.empty, .nothing { color:var(--muted); font-size:15px; }
details { margin-top:22px; background:var(--paper); border-radius:14px; padding:12px 16px; }
summary { cursor:pointer; font-weight:600; }
details h2 { font-size:15px; }
.footer { margin:24px 0 8px; font-size:13px; color:var(--muted); text-align:center; }
@media (max-width:520px) { .card .num { font-size:24px; } .card { padding:12px; } }
"""

_PAGE_JS = """
(function () {
  var cards = Array.prototype.slice.call(document.querySelectorAll('.card'));
  var panels = Array.prototype.slice.call(document.querySelectorAll('.panel'));
  var search = document.getElementById('q');
  var current = 'all';
  function rowsOf(panel) { return Array.prototype.slice.call(panel.querySelectorAll('tbody tr')); }
  function apply() {
    var q = (search.value || '').trim().toLowerCase();
    panels.forEach(function (panel) {
      var sec = panel.getAttribute('data-sec');
      var visibleSection = current === 'all' || current === sec;
      var shown = 0, rows = rowsOf(panel);
      rows.forEach(function (tr) {
        var hit = !q || (tr.getAttribute('data-search') || '').indexOf(q) !== -1;
        tr.hidden = !hit;
        if (hit) { shown++; }
      });
      var nothing = panel.querySelector('.nothing');
      if (nothing) { nothing.hidden = shown !== 0; }
      var counter = panel.querySelector('[data-count-for]');
      if (counter) { counter.textContent = rows.length ? (shown + ' / ' + rows.length + ' ta') : ''; }
      panel.hidden = !visibleSection || (q && current === 'all' && shown === 0 && rows.length > 0);
    });
  }
  function open(sec) {
    current = sec;
    cards.forEach(function (c) { c.classList.toggle('active', c.getAttribute('data-target') === sec); });
    apply();
    var target = document.getElementById('sec-' + sec);
    if (target) { target.scrollIntoView({ behavior: 'smooth', block: 'start' }); }
  }
  cards.forEach(function (card) {
    card.addEventListener('click', function () {
      var sec = card.getAttribute('data-target');
      open(current === sec ? 'all' : sec);
    });
  });
  search.addEventListener('input', apply);
  document.getElementById('show-all').addEventListener('click', function () {
    search.value = ''; open('all'); window.scrollTo({ top: 0, behavior: 'smooth' });
  });
  apply();
})();
"""


def build_html_report(sheets_data, now_human, report=None, payments=None):
    """
    Single self-contained, offline HTML page ("10-year-old friendly"):
    five big clickable cards (👥 Faol talabalar, ⚠️ Qarzdorlar, 📚 Guruhlar,
    👨‍🏫 Ustozlar, 💳 To‘lovlar) — a tap opens exactly that list — plus one
    instant search box that filters every list while typing.
    """
    report = report or compute_report_from_raw(sheets_data)
    view = build_backup_view(sheets_data, report, payments)

    cards_spec = [
        ("students", "👥", "Faol talabalar", len(view["students"]), "hozir o‘qiyapti"),
        ("debtors", "⚠️", "Qarzdorlar", len(view["debtors"]),
         f"{_fmt_uzs(view['total_debt'])} so'm qarz"),
        ("groups", "📚", "Guruhlar", len(view["groups"]), "barcha guruhlar"),
        ("teachers", "👨‍🏫", "Ustozlar", len(view["teachers"]), "dars beradi"),
        ("payments", "💳", "To‘lovlar", len(view["payments"]),
         f"{_fmt_uzs(view['payments_total'])} so'm"),
    ]
    cards = "".join(
        f"<button type='button' class='card c-{sec}' data-target='{sec}' aria-controls='sec-{sec}'>"
        f"<span class='ico'>{ico}</span><span class='label'>{html.escape(label)}</span>"
        f"<span class='num'>{num}</span><span class='sub'>{html.escape(sub)}</span></button>"
        for sec, ico, label, num, sub in cards_spec
    )
    panels = (
        _render_students_panel(view["students"])
        + _render_debtors_panel(view["debtors"], view["total_debt"])
        + _render_groups_panel(view["groups"])
        + _render_teachers_panel(view["teachers"])
        + _render_payments_panel(view["payments"], view["payments_total"])
    )

    order = ["Baza_Talabalar", "Ustozlar", "Guruhlar", "Qiziquvchilar_Lidlar"]
    titles = {
        "Baza_Talabalar": "Barcha talabalar va ota-onalar bazasi",
        "Ustozlar": "Ustozlar ro'yxati",
        "Guruhlar": "Guruhlar jadvali (to‘liq)",
        "Qiziquvchilar_Lidlar": "Qiziquvchi lidlar (Arizalar)",
    }
    raw_sections = []
    for tab in order:
        if tab in sheets_data:
            h, r = sheets_data[tab]
            raw_sections.append(render_table(titles.get(tab, tab), h, r))
    for tab, (h, r) in sheets_data.items():
        if tab not in order:
            raw_sections.append(render_table(f"Dars va to'lov jurnali: {tab}", h, r))

    return f"""<!DOCTYPE html>
<html lang="uz">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Mishkat NTM — Kunlik hisobot ({html.escape(now_human)})</title>
<style>{_PAGE_CSS}</style>
</head>
<body>
<div class="doc">
  <header>
    <h1>🕌 Mishkat NTM — kunlik hisobot</h1>
    <p>📅 {html.escape(now_human)} (Toshkent vaqti)</p>
  </header>
  <div class="howto">👆 Kartochkani bosing — kerakli ro‘yxat ochiladi. 🔎 Pastdagi qutiga ism yoki guruh yozing — darhol topiladi.</div>
  <nav class="cards">{cards}</nav>
  <div class="toolbar">
    <input id="q" type="search" placeholder="🔎 Ism, guruh yoki telefon yozing..." autocomplete="off" aria-label="Qidirish">
    <button type="button" id="show-all">🏠 Hammasi</button>
  </div>
  <main>{panels}</main>
  <details>
    <summary>📂 To‘liq zaxira jadvallari (barcha varaqlar)</summary>
    {''.join(raw_sections)}
  </details>
  <div class="footer">Mishkat NTM Ma'muriyati</div>
</div>
<script>{_PAGE_JS}</script>
</body>
</html>"""

def main():
    env = load_env(ENV_PATH)
    token = env.get("BOT_TOKEN", "")
    admin_ids = env.get("ADMIN_IDS", "").split(",")
    fallback_chat = admin_ids[0].strip() if admin_ids and admin_ids[0].strip() else ""
    target_chat = env.get("BACKUP_CHAT_ID", "").strip() or fallback_chat
    target_thread = env.get("BACKUP_THREAD_ID", "").strip()
    spreadsheet_id = env.get("SPREADSHEET_ID", "")
    creds_rel = env.get("CREDENTIALS_PATH", "credentials.json")
    db_rel = env.get("DB_PATH", "data/bot.db")

    creds_path = creds_rel if os.path.isabs(creds_rel) else os.path.join(BASE_DIR, creds_rel)
    db_path = db_rel if os.path.isabs(db_rel) else os.path.join(BASE_DIR, db_rel)
    if not os.path.exists(db_path) and os.path.exists(os.path.join(BASE_DIR, "bot.db")):
        db_path = os.path.join(BASE_DIR, "bot.db")

    os.makedirs(BACKUP_DIR, exist_ok=True)
    tz_tashkent = timezone(timedelta(hours=5))
    now_dt = datetime.now(tz_tashkent)
    now_file = now_dt.strftime("%Y-%m-%d_%H-%M")
    now_human = now_dt.strftime("%d.%m.%Y %H:%M")

    # 1. SQLite bazadan jonli nusxa olish
    db_backup_file = os.path.join(BACKUP_DIR, f"bot_{now_file}.db")
    if os.path.exists(db_path):
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(db_backup_file)
        with dst:
            src.backup(dst)
        dst.close()
        src.close()

    # 2. Google Sheets barcha varaqlarni o'qib, sodda rasmiy HTML hujjat yaratish
    sheets_data = {}
    if spreadsheet_id and os.path.exists(creds_path):
        import gspread

        gc = gspread.service_account(filename=creds_path)
        sh = gc.open_by_key(spreadsheet_id)
        for ws in sh.worksheets():
            values = ws.get_all_values()
            if values:
                sheets_data[ws.title] = (values[0], values[1:])
            else:
                sheets_data[ws.title] = ([], [])

    report = None
    if spreadsheet_id and os.path.exists(creds_path):
        try:
            report = compute_report_with_bot_logic(BASE_DIR)
        except Exception as exc:
            print(f"Bot debt logic failed, using raw-sheet calculation: {exc}")
            report = None

    payments = load_payments_from_db(db_path) or None

    html_backup_file = os.path.join(BACKUP_DIR, f"Mishkat_Hisobot_{now_file}.html")
    with open(html_backup_file, "w", encoding="utf-8") as f:
        f.write(build_html_report(sheets_data, now_human, report, payments))

    # 14 kundan eski lokal nusxalarni tozalash
    cutoff = datetime.now().timestamp() - (14 * 86400)
    for fname in os.listdir(BACKUP_DIR):
        fpath = os.path.join(BACKUP_DIR, fname)
        if os.path.isfile(fpath) and os.path.getmtime(fpath) < cutoff:
            os.remove(fpath)

    # 3. Ikkala faylni ham Telegram'ga yuborish
    if token and target_chat:
        if os.path.exists(db_backup_file):
            send_to_telegram(
                token, target_chat, db_backup_file,
                f"🗄 1/2. Texnik baza nusxasi (tizimni tiklash uchun)\n📅 {now_human} (Toshkent)",
                target_thread
            )
        send_to_telegram(
            token, target_chat, html_backup_file,
            f"📄 2/2. Mishkat NTM — To'liq rasmiy hisobot (Qarzdorlar, Talabalar, Ota-onalar, Ustozlar)\n📅 {now_human} (Toshkent)\n💡 Telefonda ustiga bosib brauzerda ochishingiz mumkin.",
            target_thread
        )
        print("Ikkala zaxira fayl ham muvaffaqiyatli yuborildi!")

if __name__ == "__main__":
    main()
