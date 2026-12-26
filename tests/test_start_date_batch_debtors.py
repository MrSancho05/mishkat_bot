"""
📅 Start date / full-fee recalculation (and the one-time ST026 fix), the batched
group-edit notice, and the group-by-group debtors list.
"""

import asyncio
import re
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import database
from app.handlers import groups_info as G
from app.handlers import payments as P
from app.handlers import student_start as SS
from app.services import one_time_fixes, start_date
from tests.conftest import cycle_rows, make_manager
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_receipt_direct_and_cheklar_errors import ApiBot, media
from tests.test_transfer_start_choice import SheetWS

GROUP, TITLE = "Kids mishkat", "DEKABR 2026 (Sikl #1)"
HEADERS = ["20.12", "22.12", "24.12", "27.12", "29.12", "31.12", "03.01", "05.01"]
TODAY = date(2026, 12, 23)
FULL, PRORATED = 425_000, 371_900


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def kids(monkeypatch):
    """ST026 exactly as reported: 20.12 empty, 7 of 8 lessons, 371,900 so'm."""
    run(database.init_db())
    marks = {"ST023": ["✅", "✅"], "ST025": ["✅", "✅"], "ST026": ["", "✅"]}
    ws = SheetWS(f"{GROUP}_2026", cycle_rows(TITLE, HEADERS, [(s, s, m) for s, m in marks.items()]))
    sm = make_manager([ws], {
        "Guruh_Nomi": GROUP, "Oylik_Dars_Soni": "8", "Oylik_Narx": str(FULL),
        "Otilgan_Dars_Hisoblagich": "2", "Dars_Kunlari": "Yak, Se, Pay",
    })
    students = {
        sid: {"Talaba_ID": sid, "F.I.O.": "Мухаммад Зохид" if sid == "ST026" else sid, "Guruh": GROUP,
              "Status": "O'qiyapti", "Qarzdor_Oylar": TITLE}
        for sid in marks
    }
    sm.get_all_groups = lambda *_a, **_k: [sm.get_group(GROUP)]
    sm.get_student_by_id = lambda sid: dict(students[sid]) if sid in students else None
    sm.a_get_student_by_id = AsyncMock(side_effect=lambda sid: sm.get_student_by_id(sid))
    sm.a_get_group = AsyncMock(side_effect=lambda name: sm.get_group(name))
    sm.update_student = lambda sid, up: students[sid].update(up) or True
    sm.get_all_students = lambda group_name=None, active_only=False: [dict(s) for s in students.values()]
    sm.a_get_all_students = AsyncMock(side_effect=lambda *a, **k: sm.get_all_students())
    monkeypatch.setattr("app.sheets.today_tashkent", lambda: TODAY)
    monkeypatch.setattr(start_date, "today_tashkent", lambda: TODAY)
    monkeypatch.setattr("app.sheets.get_sheets_manager", lambda: sm)

    async def _seed():
        await database.delete_cycle_override("ST026", GROUP, TITLE)
        await database.record_student_enrollment(
            "ST026", GROUP, TITLE, joined_from=date(2026, 12, 22), from_cycle_start=False
        )
        await database.set_cycle_override("ST026", GROUP, TITLE, 7, PRORATED)

    run(_seed())
    row = lambda sid: next(r for r in ws.rows if r and r[0] == sid)  # noqa: E731
    return SimpleNamespace(sm=sm, ws=ws, row=row, students=students)


def _fee():
    return int((run(database.get_cycle_override("ST026", GROUP, TITLE)) or {}).get("custom_amount") or FULL)


def test_moving_to_the_cycle_start_restores_the_full_fee(kids):
    assert database.compute_prorated_amount(FULL, 8, 7) == PRORATED == _fee()
    others = [list(kids.row(s)) for s in ("ST023", "ST025")]
    result = run(start_date.change(kids.sm, kids.students["ST026"]))
    assert result["ok"] and (result["before"]["amount"], result["after"]["amount"]) == (PRORATED, FULL)
    assert result["after"]["start"] == date(2026, 12, 20)
    assert kids.row("ST026")[2:4] == ["✅", "✅"] and _fee() == FULL
    record = run(database.get_group_enrollments(GROUP))["ST026"]
    assert record["from_cycle_start"] and record["joined_from"] == date(2026, 12, 20)
    assert [list(kids.row(s)) for s in ("ST023", "ST025")] == others
    assert sum(1 for r in kids.ws.rows if r and r[0] == "ST026") == 1
    # And back again: the same prorated amount, nothing duplicated.
    back = run(start_date.change(kids.sm, kids.students["ST026"], date(2026, 12, 21)))
    assert back["ok"] and back["after"]["start"] == date(2026, 12, 22) and _fee() == PRORATED


def test_one_time_fix_runs_once_and_reports_before_after(kids, monkeypatch):
    key = one_time_fixes.START_FIXES[0]["key"]
    monkeypatch.setattr(one_time_fixes.delivery, "admin_ids", AsyncMock(return_value=[1]))
    run(database.set_bot_state(key, ""))
    bot = SimpleNamespace(send_message=AsyncMock())
    run(one_time_fixes.run(bot, kids.sm))
    text = bot.send_message.await_args.args[1]
    for part in ("22.12.2026 → <b>20.12.2026</b>", "bo‘sh → <b>✅</b>", "371,900 so'm → <b>425,000 so'm</b>",
                 f"{GROUP}_2026!C"):
        assert part in text
    assert text.count("so'm so'm") == 0 and kids.row("ST026")[2] == "✅" and _fee() == FULL
    run(one_time_fixes.run(bot, kids.sm))
    assert bot.send_message.await_count == 1
    run(database.set_bot_state(key, ""))


def test_one_time_fix_refuses_anyone_else(kids, monkeypatch):
    monkeypatch.setattr(one_time_fixes.delivery, "admin_ids", AsyncMock(return_value=[]))
    kids.students["ST026"]["F.I.O."] = "Karim Aliyev"
    key = one_time_fixes.START_FIXES[0]["key"]
    run(database.set_bot_state(key, ""))
    run(one_time_fixes.run(SimpleNamespace(send_message=AsyncMock()), kids.sm))
    assert kids.row("ST026")[2] == "" and _fee() == PRORATED
    run(database.set_bot_state(key, ""))


def test_edit_menu_offers_both_buttons_and_shows_old_and_new_amount(kids, monkeypatch):
    from app.keyboards import student_edit_fields_kb

    shown = {b.text: b.callback_data for row in student_edit_fields_kb("ST026", "latn").inline_keyboard for b in row}
    assert shown["📅 Boshlanish sanasini o‘zgartirish"] == "stu_start:pick:ST026"
    assert shown["🔄 Sikl boshidan hisoblash"] == "stu_start:cycle:ST026"
    monkeypatch.setattr(SS, "get_sheets_manager", lambda: kids.sm)
    monkeypatch.setattr(SS, "_is_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(SS, "get_user_lang", AsyncMock(return_value="latn"))
    from aiogram.types import CallbackQuery, User

    bot, state = ApiBot(), FakeState()
    run(SS.router.propagate_event("callback_query", CallbackQuery(
        id="1", from_user=User(id=1, is_bot=False, first_name="A"), chat_instance="1", data="stu_start:cycle:ST026",
        message=media(bot, 1, text="x")).as_(bot), state=state, raw_state=None, bot=bot))
    text = re.sub(r"<[^>]+>", "", " ".join(str(getattr(m, "text", "") or "") for m in bot.calls))
    assert "371,900 so'm" in text and "425,000 so'm" in text and text.index("371,900") < text.index("425,000")


# ------------------------------------------------------------ 3. one notice per batch


@pytest.fixture
def edits(monkeypatch):
    run(database.init_db())
    broadcast = AsyncMock(return_value=4)
    monkeypatch.setattr(G, "_broadcast_group_update", broadcast)
    monkeypatch.setattr(G, "_is_admin", AsyncMock(return_value=True))
    monkeypatch.setattr(G, "get_user_lang", AsyncMock(return_value="latn"))
    monkeypatch.setattr(G, "get_sheets_manager", lambda: SimpleNamespace())
    run(database.take_group_pending_changes(1, "Kids"))
    shown = []

    async def edit_text(text, reply_markup=None, **_k):
        shown.append((text, reply_markup))

    message = SimpleNamespace(edit_text=edit_text, answer=edit_text)

    def save(*items):
        run(G._queue_group_changes(message, FakeState(), 1, "Kids", "latn", list(items)))

    def press(action):
        run(G.cb_group_pending(SimpleNamespace(
            data=f"grp_pend:{action}:Kids", from_user=SimpleNamespace(id=1), message=message, bot=None,
            answer=AsyncMock()), FakeState()))

    return SimpleNamespace(save=save, press=press, shown=shown, broadcast=broadcast)


def _edit_session(edits):
    edits.save(("Dars_Vaqti", "Kelishilgan vaqtda", "09:00"))
    edits.save(("Boshlanish_Sana", "01.12.2026", "20.12.2026"))
    edits.save(("Dars_Vaqti", "09:00", "09:30"))
    edits.save(("Oylik_Narx", "400000", "425000"))


def test_batch_is_deduplicated_and_sent_as_one_message(edits):
    _edit_session(edits)
    edits.broadcast.assert_not_awaited()
    text, kb = edits.shown[-1]
    assert "3 ta o'zgarish" in re.sub(r"<[^>]+>", "", text).replace("‘", "'").replace("’", "'")
    assert [b.callback_data for row in kb.inline_keyboard for b in row] == [
        "grp_pend:more:Kids", "grp_pend:send:Kids", "grp_pend:quiet:Kids",
    ]
    assert "📢 Guruhga yuborish (3)" in [b.text for row in kb.inline_keyboard for b in row]
    edits.press("send")
    edits.broadcast.assert_awaited_once()
    assert edits.broadcast.await_args.kwargs["change_items"] == [
        ("Dars_Vaqti", "Kelishilgan vaqtda", "09:30"), ("Boshlanish_Sana", "01.12.2026", "20.12.2026"),
        ("Oylik_Narx", "400000", "425000"),
    ]
    edits.press("send")  # a second tap has nothing left to send
    assert edits.broadcast.await_count == 1


def test_quiet_finish_sends_nothing(edits):
    _edit_session(edits)
    edits.press("quiet")
    edits.press("send")
    edits.broadcast.assert_not_awaited()


def test_a_field_put_back_leaves_the_batch():
    assert G.merge_group_changes([["Oylik_Narx", "1", "2"]], [("Oylik_Narx", "2", "1")]) == []


# ------------------------------------------------------------ 4. debtors by group


def _entry(i, group, amount=425_000):
    return {"sid": f"S{i}", "name": f"Talaba {i}", "group": group, "period": TITLE, "amount": amount,
            "phone": "+998901112233", "detailed": f"• Talaba {i} — " + "batafsil " * 12}


INTERLEAVED = [_entry(i, ("Kids mishkat", "Arab tili", "Zakovat")[i % 3]) for i in range(1, 100)]


@pytest.mark.parametrize("mode", ["compact", "detailed"])
def test_all_debtors_are_strictly_group_by_group(mode):
    pages = (P.build_debtor_card_pages if mode == "compact" else P._build_detailed_pages)(INTERLEAVED, "latn")
    assert len(pages) > 1 and all(len(p) < 4096 for p in pages)
    text = "\n".join(pages)
    group_of = {e["name"]: e["group"] for e in INTERLEAVED}
    order = [group_of[n] for n in re.findall(r"Talaba \d+", text)]
    assert len(order) == len(INTERLEAVED)
    blocks = [g for i, g in enumerate(order) if i == 0 or order[i - 1] != g]
    assert blocks == sorted(set(order), key=str.casefold)  # each group once: zero interleaving
    for name in blocks:
        assert re.search(rf"📚 (?:<b>)?{name}(?:</b>)? · Jami qarz: (?:<b>)?14,025,000 so'm", text)


def test_single_group_filter_and_buttons():
    groups = P.group_debtor_entries(INTERLEAVED)
    views = {"compact": P.build_debtor_card_pages(INTERLEAVED, "latn"), "detailed": [], "groups": groups}
    kb = P._debtors_view_kb("compact", 0, 3, "latn", groups, "", True)
    top = [b.text for row in kb.inline_keyboard for b in row]
    assert top[0] == "📄 PDF yuklab olish" and "Hammasi (guruhma-guruh)" in top[1] and "📚 Kids mishkat (33)" in top
    key = P.debtor_group_key("Kids mishkat")
    text = "\n".join(P._view_pages(views, "compact", key, "latn"))
    assert "Arab tili" not in text and "Zakovat" not in text and text.count("👤") == 33
    one = P._debtors_view_kb("compact", 0, 1, "latn", groups, key, True)
    shown = {b.text: b.callback_data for row in one.inline_keyboard for b in row}
    assert shown["⬅️ Barcha guruhlar"].startswith("debt_view:") and "qs:stu:S3" in shown.values()
    assert any(str(d).startswith("debt_remind_all") for d in shown.values())
    assert P._view_pages(views, "compact", "nope", "latn") == []
