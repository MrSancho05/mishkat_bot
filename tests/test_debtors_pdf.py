"""📄 Debtors PDF, its buttons, and the «show the debtors» text / voice commands."""

from datetime import datetime
from types import SimpleNamespace

import pypdfium2
import pytest

from app import ai_assistant as ai
from app.handlers import hubs
from app.handlers import payments as P
from app.services import debtors_pdf, debtors_report
from tests.test_app_navigation import (  # noqa: F401
    ADMIN, STUDENTS, TEACHER, ApiBot, FakeState, app_env, run, tap,
)
from tests.test_receipt_direct_and_cheklar_errors import datas, last_kb, media

WHEN = datetime(2026, 12, 26, 15, 30)
PARENT = 9_400_111
GROUPS = ["Kids mishkat", "Kattalar", "Arab tili 2"]


def pdf_text(data):
    doc = pypdfium2.PdfDocument(data)
    text = "\n".join(page.get_textpage().get_text_bounded() for page in doc)
    pages = len(doc)
    doc.close()
    return " ".join(text.split()), pages


def group(name, people, amount=425_000):
    return {
        "name": name, "count": len(people), "total": amount * len(people),
        "entries": [
            {"name": n, "months_text": "Oktabr, Noyabr (2 oy)", "amount": amount, "phone_text": "+998901234567"}
            for n in people
        ],
    }


# ---------------------------------------------------------------- the document


def test_pdf_is_grouped_with_cyrillic_latin_subtotals_and_grand_total():
    a = group("Arab tili", ["Мухаммад Зохид", "G‘ani O‘ktamov"])
    b = group("Kids mishkat", ["Ali Valiyev 🌟", "Ўғилой Қодирова"], 500_000)
    data = debtors_pdf.render([a, b], when=WHEN)
    assert data.startswith(b"%PDF")
    text, pages = pdf_text(data)
    order = ["Arab tili", "Мухаммад Зохид", "G‘ani O‘ktamov", "Jami (Arab tili)", "Kids mishkat",
             "Ali Valiyev", "Ўғилой Қодирова", "Jami (Kids mishkat)", "UMUMIY JAMI QARZ"]
    assert [text.index(x) for x in order] == sorted(text.index(x) for x in order), text
    assert "Jami qarzdorlar: 4 ta" in text and "Guruhlar: 2 ta" in text and "1,850,000 so'm" in text
    assert "850,000 so'm" in text and "1,000,000 so'm" in text and "Oktabr, Noyabr (2 oy)" in text
    assert "26.12.2026 15:30" in text and "1 / 1" in text and pages == 1 and "🌟" not in text


def test_every_character_of_both_scripts_has_a_glyph():
    sample = "Мухаммад Зохид Ўқғҳ O‘g‘il o'ylar ʻʼ’ №"
    assert debtors_pdf.printable(sample) == sample


def test_long_report_repeats_headers_and_numbers_pages():
    data = debtors_pdf.render([group("Katta guruh", [f"Talaba {i}" for i in range(70)])], when=WHEN, single="Katta guruh")
    text, pages = pdf_text(data)
    assert pages > 1 and f"{pages} / {pages}" in text and text.count("Talaba (F.I.O.)") == pages
    assert "UMUMIY" not in text


def test_no_debtors_means_no_document():
    with pytest.raises(ValueError):
        debtors_pdf.render([], when=WHEN)


def test_month_names_and_counts():
    child = {"total_months": 3, "cycles": [{"title": "NOYABR 2026 (Sikl #2)"}, {"title": "DEKABR 2026 (Sikl #3)"}]}
    legacy = [{"cycle_label": "Oktabr 2026"}]
    assert debtors_report.months_text(child, legacy, "latn") == "Oktabr, Noyabr, Dekabr (3 oy)"
    assert debtors_report.months_text(child, legacy, "cyrl") == "Октябр, Ноябр, Декабр (3 ой)"
    unnamed = debtors_report.months_text({"total_months": 1}, [{"cycle_label": "1-oy"}], "latn")
    assert unnamed == "avvalgi qarz (1 oy)"
    assert debtors_report.phone_text("", "-", "+998901112233") == "+998901112233"
    assert debtors_pdf.filename(WHEN) == "Mishkat_Qarzdorlar_2026-12-26.pdf"
    assert debtors_pdf.filename(WHEN, "Kids mishkat") == "Mishkat_Qarzdorlar_Kids_mishkat_2026-12-26.pdf"


# ---------------------------------------------------------------- intent


@pytest.mark.parametrize("text,pdf,group_name", [
    ("qarzdorlarni ro'yxatini tashlab ber", False, None),
    ("qarzdorlar ro‘yxati", False, None),
    ("Kimlar qarzdor?", False, None),
    ("qarzdorlarni ko'rsat", False, None),
    ("қарздорлар", False, None),
    ("список должников", False, None),
    ("qarzdorlarni PDF qilib ber", True, None),
    ("qarzdorlar PDF ro'yxatini shakllantirib ber", True, None),
    ("qarzdorlar PDF hujjatini shakllantirib ber", True, None),
    ("qarzdorlarni PDF tashlab ber", True, None),
    ("должники в PDF", True, None),
    ("Kids mishkat qarzdorlarini tashlab ber", False, "Kids mishkat"),
    ("Kids mishkat qarzdorlarini PDF qilib ber", True, "Kids mishkat"),
    ("kids mishkatning qarzdorlari", False, "Kids mishkat"),
    ("kattalar guruhi qarzdorlari pdf", True, "Kattalar"),
    ("kids miskat qarzdorlari", False, "Kids mishkat"),
])
def test_intent(text, pdf, group_name):
    assert debtors_report.parse_intent(text, GROUPS) == {"pdf": pdf, "group": group_name}


@pytest.mark.parametrize("text", [
    "qarzdorlarga eslatma yubor", "qarzdorlarga xabar yuboring", "Ali qarzdorlikni to'ladi",
    "qarzdorlarni o'chir", "salom", "Kids mishkat", "Nomalum guruh qarzdorlari",
])
def test_other_commands_are_not_captured(text):
    assert debtors_report.parse_intent(text, GROUPS) is None


# ---------------------------------------------------------------- chat


def say(bot, uid, text, state=None):
    message = media(bot, uid, text=text)
    run(hubs.msg_quick_search(message, state or FakeState()))


def documents(bot):
    return bot.of("SendDocument")


REAL_VIEWS = P._get_debtor_views


@pytest.fixture
def debts(app_env, monkeypatch):
    """Three debtors in two groups behind the real debtor engine."""
    cycle = {"title": "DEKABR 2026 (Sikl #1)", "cycle_number": 1, "dates": [], "date_strs": [], "lesson_count": 8}
    owing = [dict(s, Qarzdor_Oylar="1") for s in STUDENTS]
    app_env.get_student_cycle_lesson_stats = lambda *_a, **_k: {
        "cycle_title": "", "total_held_lessons": 0, "attended_lessons": 0, "missed_lessons": 0,
    }
    app_env.get_debtors = lambda *_a, **_k: [dict(s) for s in owing]
    app_env.get_unpaid_cycles_for_students = lambda students: {s["Talaba_ID"]: [dict(cycle)] for s in students}
    monkeypatch.setattr(P, "_get_debtor_views", REAL_VIEWS)
    P._debtor_view_cache.clear()
    return app_env


def names_of(_env):
    return run(P._get_debtor_views(ADMIN, "latn", refresh=True))["groups"]


def test_typed_commands_send_the_list_or_the_pdf(debts):
    groups = names_of(debts)
    bot = ApiBot()
    say(bot, ADMIN, "qarzdorlarni ro'yxatini tashlab ber")
    kb = last_kb(bot)
    assert datas(kb)[0] == "debt_pdf:all" and kb.inline_keyboard[0][0].text == "📄 PDF yuklab olish"
    assert not documents(bot)

    bot = ApiBot()
    say(bot, ADMIN, "qarzdorlar PDF hujjatini shakllantirib ber")
    (sent,) = documents(bot)
    text, _pages = pdf_text(sent.document.data)
    assert "Мухаммад Зохид" in text and "Dekabr (1 oy)" in text and "425,000 so'm" in text
    assert all(g["name"] in text and all(e["name"] in text for e in g["entries"]) for g in groups)
    assert sent.caption.startswith("📄 Qarzdorlar hisoboti (Barcha guruhlar) · ")
    assert sent.document.filename.startswith("Mishkat_Qarzdorlar_")
    assert any("tayyorlanmoqda" in m.text for m in bot.of("SendMessage")) and bot.of("DeleteMessage")


def test_one_group_list_and_pdf(debts):
    groups = names_of(debts)
    chosen = groups[0]
    others = [e["name"] for g in groups[1:] for e in g["entries"]]
    bot = ApiBot()
    say(bot, ADMIN, f"{chosen['name']} qarzdorlarini tashlab ber")
    row = last_kb(bot).inline_keyboard[-1]
    assert [b.text for b in row] == ["📄 Shu guruh PDF", "⬅️ Barcha guruhlar"]

    bot = ApiBot()
    say(bot, ADMIN, f"{chosen['name']} qarzdorlarini PDF qilib ber")
    (sent,) = documents(bot)
    text, _pages = pdf_text(sent.document.data)
    assert all(e["name"] in text for e in chosen["entries"]) and not any(n in text for n in others)
    assert f"Jami ({chosen['name']})" in text and f"({chosen['name']})" in sent.caption

    bot = ApiBot()
    tap(bot, FakeState(), ADMIN, f"debt_pdf:{chosen['key']}")
    assert len(documents(bot)) == 1


def test_empty_state_is_a_message_not_a_file(app_env, monkeypatch):
    async def nobody(*_a, **_k):
        return {"empty": True}

    monkeypatch.setattr(P, "_get_debtor_views", nobody)
    bot = ApiBot()
    say(bot, ADMIN, "qarzdorlar pdf")
    assert not documents(bot) and any("qarzdorlar yo‘q" in m.text for m in bot.of("SendMessage"))


@pytest.mark.parametrize("uid", [TEACHER, PARENT])
def test_others_get_neither_list_nor_pdf(app_env, uid):
    bot = ApiBot()
    for text in ("qarzdorlar ro'yxati", "qarzdorlar pdf"):
        assert not run(hubs.try_debtors_command(media(bot, uid, text=text), uid, text))
    assert bot.calls == []
    tap(bot, FakeState(), uid, "debt_pdf:all")
    assert not documents(bot) and bot.of("AnswerCallbackQuery")[-1].show_alert
    # Voice: the tool is not offered to them, and delivery checks the role itself.
    role = "teacher" if uid == TEACHER else "parent"
    assert not ai.tool_allowed(ai.ToolContext(uid, role, "latn", "U"), "send_debtors_report")
    bot = ApiBot()
    assert not run(debtors_report.deliver(media(bot, uid), uid, {"pdf": True, "group": ""}))
    assert bot.calls == []


def test_a_form_in_progress_keeps_its_text(app_env):
    from app.handlers.hubs import search_router

    filters = search_router.message.handlers[0].filters
    assert any("StateFilter" in type(f.callback).__name__ for f in filters)


def test_voice_tool_uses_the_same_delivery(debts):
    name = names_of(debts)[0]["name"]
    ctx = ai.ToolContext(ADMIN, "admin", "latn", "Admin")
    out = run(ai.dispatch_tool(ctx, "send_debtors_report", {"pdf": True, "group": name}))
    assert out["opened"] == "debtors_pdf" and ctx.debtors_report == {"pdf": True, "group": name}
    from app.handlers.ai import deliver_reply

    bot = ApiBot()
    reply = SimpleNamespace(
        text="", menu_lang="", pending_decision=None, lookup="", menu_sections=[], info_cards=[], contacts=[],
        drafts=[], lang="latn", debtors_report=ctx.debtors_report,
    )
    run(deliver_reply(media(bot, ADMIN), FakeState(), "admin", reply))
    assert len(documents(bot)) == 1


def test_the_command_wins_through_the_real_router_order(debts):
    from tests.test_app_navigation import say as dispatch

    bot = ApiBot()
    dispatch(bot, FakeState(), ADMIN, "qarzdorlarni PDF qilib ber")
    assert len(documents(bot)) == 1
    bot = ApiBot()  # inside a form the text belongs to the form
    dispatch(bot, FakeState(state="StudentManageStates:editing_field"), ADMIN, "qarzdorlar pdf")
    assert not documents(bot)
