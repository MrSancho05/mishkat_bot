"""
🛡 Old / pre-system debt ("Avvalgi qarz") confirmation and history:

1. An old month WITHOUT dates is never confirmed: the Admin gets the
   "⚠️ ... sanalari hali kiritilmagan" warning with [📅 Sanalarni kiritish]
   [❌ Bekor qilish]; zero vague "Avvalgi qarz" confirmations are sent and
   nothing is written to the history.
2. A dated old month (22.09.2026 – 17.10.2026) is confirmed to the student,
   parent and observer as "Avvalgi qarz — Sentabr – Oktabr 2026 (... bo'lib
   o'tgan darslar uchun)" and the history names the same months / range.
3. Dates entered / edited after the month was paid re-label its
   To'lov tarixi entry at once; the clarified confirmation is sent only when
   the Admin taps "📨 Talabaga aniqlashtirilgan tasdiq yuborish".
"""

from datetime import date
from types import SimpleNamespace

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app import database
from app.services import debt_queue, payment_history
from app.services.legacy_dates import apply_legacy_dates
from tests.test_observer_dedup_clean_receipts_cycle_notice import (  # noqa: F401  (fixtures)
    OBSERVER,
    MirrorBot,
    observer_world,
    run,
)
from tests.test_payment_date_spans_and_revert_notify import (  # noqa: F401  (fixture)
    ADMIN,
    GROUP,
    _student,
    penv,
)

DATED_LABEL = (
    "Avvalgi qarz — Sentabr – Oktabr 2026 (22.09.2026 sanadan 17.10.2026 "
    "sanagacha bo'lib o'tgan darslar uchun)"
)
VAGUE = "O'quv oyi: <b>Avvalgi qarz</b>"


@pytest.fixture(autouse=True)
def _db():
    run(database.init_db())
    yield


def _old_debt(sid, name, amount=425_000):
    rows = run(database.add_legacy_debts_split(
        sid, "Avvalgi qarz", amount, months=1, student_name=name,
        group_name=GROUP, monthly_fee=425_000,
    ))
    return rows[0]


def _set_dates(sid, start="22.09.2026", end="17.10.2026", index=1):
    return run(apply_legacy_dates(sid, index, start, end, group={}))


def _buttons(markup):
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


class FakeMsg:
    def __init__(self, text=""):
        self.text = text
        self.html_text = text
        self.from_user = SimpleNamespace(id=ADMIN, full_name="Admin")
        self.sent: list[tuple[str, object]] = []

    async def edit_text(self, text, reply_markup=None, **_kw):
        self.sent.append((text, reply_markup))

    async def answer(self, text, reply_markup=None, **_kw):
        self.sent.append((text, reply_markup))


class FakeCB:
    def __init__(self, data, bot, message=None):
        self.data = data
        self.bot = bot
        self.from_user = SimpleNamespace(id=ADMIN, full_name="Admin")
        self.message = message or FakeMsg()
        self.alerts: list[str] = []

    async def answer(self, text=None, show_alert=False, **_kw):
        if text:
            self.alerts.append(text)


def _state():
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=ADMIN, user_id=ADMIN))


# ----------------------------------------------------------------------
# 1. Missing dates -> blocked, "📅 Sanalarni kiritish" offered, nothing sent
# ----------------------------------------------------------------------


def test_undated_old_debt_is_blocked_everywhere_and_sends_nothing(penv):
    sid = "LG-GUARD-1"
    stu = _student(sid, "Boboyev Dilmurod", 9_310_000)
    penv.install([stu], [])
    debt = _old_debt(sid, stu["F.I.O."])
    bot = MirrorBot()

    # Payment menu / AI FIFO settlement.
    res = run(debt_queue.settle_fifo(bot, ADMIN, "Admin", GROUP, sid, 425_000))
    assert not res["ok"] and res["reason"] == "dates_missing" and res["debt_id"] == debt["id"]
    text = debt_queue.render_settlement(res, "latn")
    assert "⚠️ Bu avvalgi qarzning sanalari (qaysi oy ekanligi) hali kiritilmagan." in text
    assert "avval sanalarni kiriting" in text

    # Student card "✅ #1 to‘landi" button.
    cb = FakeCB(f"legacy:paid:{debt['id']}:1", bot)
    run(penv.S.cb_legacy_toggle_paid(cb))
    guard_text, kb = cb.message.sent[-1]
    assert "hali kiritilmagan" in guard_text and "Boboyev Dilmurod" in guard_text
    assert _buttons(kb) == [
        ("📅 Sanalarni kiritish", f"legacy:gdates:{debt['id']}:c"),
        ("❌ Bekor qilish", f"legacy:gcancel:{debt['id']}"),
    ]

    # Direct service call (AI executor path) is refused too.
    out = run(debt_queue.close_legacy_head(ADMIN, "Admin", sid, debt["id"]))
    assert out["reason"] == "dates_missing"

    # Nothing confirmed, nothing sent, nothing in the history.
    assert int(run(database.get_legacy_debt(debt["id"]))["is_paid"]) == 0
    assert bot.requests == []
    assert run(database.list_payment_history(sid)) == []


def test_guard_cancel_confirms_nothing(penv):
    sid = "LG-GUARD-2"
    stu = _student(sid, "Bekor 9311", 9_311_000)
    penv.install([stu], [])
    debt = _old_debt(sid, stu["F.I.O."])
    bot = MirrorBot()
    cb = FakeCB(f"legacy:gcancel:{debt['id']}", bot)
    run(penv.S.cb_legacy_guard_cancel(cb, _state()))
    assert "Bekor qilindi. To‘lov tasdiqlanmadi." in cb.message.sent[-1][0]
    assert int(run(database.get_legacy_debt(debt["id"]))["is_paid"]) == 0 and bot.requests == []


def test_guard_dates_entry_returns_to_confirmation_then_confirms_exactly(penv):
    sid = "LG-GUARD-3"
    stu = _student(sid, "Qaytish 9312", 9_312_000)
    penv.install([stu], [])
    debt = _old_debt(sid, stu["F.I.O."])
    bot = MirrorBot()
    state = _state()

    run(penv.S.cb_legacy_guard_dates(FakeCB(f"legacy:gdates:{debt['id']}:c", bot), state))
    assert run(state.get_data())["legacy_then_pay"]["debt_id"] == debt["id"]

    msg = FakeMsg("22.09.2026 - 17.10.2026")
    run(penv.S.msg_legacy_dates_period(msg, state))
    ready_text, kb = msg.sent[-1]
    assert "✅ Sanalar saqlandi: <b>Sentabr – Oktabr 2026 · 22.09.2026 – 17.10.2026</b>" in ready_text
    assert ("✅ To‘lovni tasdiqlash", "legacy:payresume") in _buttons(kb)
    assert bot.requests == []  # still nothing sent before the Admin confirms

    run(penv.S.cb_legacy_pay_resume(FakeCB("legacy:payresume", bot), state))
    assert int(run(database.get_legacy_debt(debt["id"]))["is_paid"]) == 1
    student_msgs = bot.to(9_312_001)
    assert len(student_msgs) == 1 and DATED_LABEL in student_msgs[0] and VAGUE not in student_msgs[0]


# ----------------------------------------------------------------------
# 2. Dated old month -> exact month + range in confirmation and history
# ----------------------------------------------------------------------


def test_dated_old_debt_confirmation_observer_copy_and_history(penv, observer_world):
    sid = "LG-DATED-1"
    stu = _student(sid, "Dilmurod 9313", 9_313_000)
    penv.install([stu], [])
    run(database.upsert_user(9_313_001, role="student", full_name="Dilmurod 9313", lang="latn"))
    run(database.upsert_user(9_313_002, role="parent", full_name="Otasi 9313", lang="latn"))
    debt = _old_debt(sid, stu["F.I.O."])
    _set_dates(sid)
    bot = MirrorBot()

    res = run(debt_queue.settle_fifo(bot, ADMIN, "Admin", GROUP, sid, 425_000))
    assert res["ok"] and res["old_after_count"] == 0

    for cid in (9_313_001, 9_313_002):  # student + parent
        msgs = bot.to(cid)
        assert len(msgs) == 1
        assert "✅ <b>To'lovingiz tasdiqlandi!</b>" in msgs[0]
        assert f"📅 O'quv oyi: <b>{DATED_LABEL}</b>" in msgs[0]
        assert VAGUE not in msgs[0]
    copies = bot.copies()
    assert copies and all(DATED_LABEL in c and VAGUE not in c for c in copies)

    hist = run(database.list_payment_history(sid))
    assert len(hist) == 1 and int(hist[0]["legacy_debt_id"]) == debt["id"]
    assert hist[0]["target_period_label"] == (
        "1-eski oy qarzi — Sentabr – Oktabr 2026 · 22.09.2026 – 17.10.2026"
    )
    text, _p, _n = run(payment_history.render_history(sid, stu["F.I.O."]))
    assert "Sentabr – Oktabr 2026 · 22.09.2026 – 17.10.2026" in text
    assert "22.09.2026 sanadan 17.10.2026 sanagacha bo'lib o'tgan darslar uchun" in text
    assert "— Avvalgi qarz" not in text


# ----------------------------------------------------------------------
# 3. Dates added / edited later -> history refreshed immediately
# ----------------------------------------------------------------------


def test_dates_added_after_payment_relabel_history_and_clarify_on_request(penv):
    """The real case: confirmed first (old code / no dates), dates entered later."""
    sid = "LG-LATER-1"
    stu = _student(sid, "Boboyev 9314", 9_314_000)
    penv.install([stu], [])
    debt = _old_debt(sid, stu["F.I.O."])
    bot = MirrorBot()
    # What the bot did before this fix: closed without dates, unlinked history row.
    run(database.apply_legacy_debt_payment(debt["id"], 425_000))
    run(database.add_payment_history(sid, 425_000, "1-eski oy qarzi — Avvalgi qarz",
                                     confirmed_by_name="Admin", confirmed_by_role="Admin",
                                     student_name=stu["F.I.O."], group_name=GROUP))
    before, _p, _n = run(payment_history.render_history(sid, stu["F.I.O."]))
    assert "1-eski oy qarzi — Avvalgi qarz" in before

    updated = _set_dates(sid)
    assert updated[0]["history_synced"] == 1
    hist = run(database.list_payment_history(sid))
    assert hist[0]["target_period_label"] == (
        "1-eski oy qarzi — Sentabr – Oktabr 2026 · 22.09.2026 – 17.10.2026"
    )
    assert int(hist[0]["legacy_debt_id"]) == debt["id"]
    after, _p, _n = run(payment_history.render_history(sid, stu["F.I.O."]))
    assert "Avvalgi qarz" not in after
    assert "22.09.2026 sanadan 17.10.2026 sanagacha bo'lib o'tgan darslar uchun" in after
    assert bot.requests == []  # no automatic message on a date edit

    # The single optional button sends one clarified confirmation per chat.
    cb = FakeCB(f"legacy:clarify:{debt['id']}", bot)
    run(penv.S.cb_legacy_send_clarified(cb))
    assert "📨 Aniqlashtirilgan tasdiq yuborildi (2 ta)." in cb.message.sent[-1][0]
    for cid in (9_314_001, 9_314_002):
        msgs = bot.to(cid)
        assert len(msgs) == 1 and DATED_LABEL in msgs[0]


def test_editing_dates_of_a_paid_old_month_updates_linked_history(penv):
    sid = "LG-LATER-2"
    stu = _student(sid, "Tahrir 9315", 9_315_000)
    penv.install([stu], [])
    _old_debt(sid, stu["F.I.O."])
    _set_dates(sid, "01.09.2026", "26.09.2026")
    run(debt_queue.settle_fifo(MirrorBot(), ADMIN, "Admin", GROUP, sid, 425_000))
    assert run(database.list_payment_history(sid))[0]["target_period_label"].endswith(
        "01.09.2026 – 26.09.2026"
    )

    updated = _set_dates(sid)  # corrected to 22.09.2026 – 17.10.2026
    assert updated[0]["history_synced"] == 1
    row = run(database.list_payment_history(sid))[0]
    assert row["target_period_label"] == "1-eski oy qarzi — Sentabr – Oktabr 2026 · 22.09.2026 – 17.10.2026"
    assert (row["period_start_date"], row["period_end_date"]) == ("22.09.2026", "17.10.2026")


def test_ongoing_period_uses_future_phrase(monkeypatch):
    from app.services import period_span

    monkeypatch.setattr(period_span, "today_tashkent_date", lambda: date(2026, 10, 1))
    row = {"id": 1, "cycle_label": "Avvalgi qarz", "period_start_date": "22.09.2026", "period_end_date": "17.10.2026"}
    assert debt_queue.legacy_confirm_label(row) == (
        "Avvalgi qarz — Sentabr – Oktabr 2026 (22.09.2026 sanadan 17.10.2026 "
        "sanagacha bo'lib o'tadigan darslar uchun)"
    )
    assert debt_queue.legacy_confirm_label(row, "cyrl").startswith("Аввалги қарз — Сентябр – Октябр 2026")
