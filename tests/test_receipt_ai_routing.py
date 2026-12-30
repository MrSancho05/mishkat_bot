"""
Zero-question receipts: the sum is read from a photo / PDF, the months are
picked oldest first, and a parent is asked "for whom?" only when the money
cannot cover everybody. The approver sees the remaining debt before and the
sender after the confirmation.
"""

import io

import pytest

from app import database
from app.services import payment_receipts as R
from app.services import receipt_ocr as O
from tests.test_fifo_debt_history_and_family_link import FakeState
from tests.test_payment_date_spans_and_revert_notify import ADMIN, penv  # noqa: F401
from tests.test_payment_receipts_cheklar import CARD_OWNER, NOV, OCT, _db, renv  # noqa: F401
from tests.test_receipt_auto_forward_and_family import (  # noqa: F401
    PARENT, SENT, STUDENT, fam, last_text, posts, receipt_id,
)
from tests.test_receipt_direct_and_cheklar_errors import ApiBot, datas, last_kb, media, push, run, tap

FEE = 500_000


def send(fam, bot, amount, uid=PARENT, **kw):  # noqa: F811
    fam.read["detected_amount"] = amount
    push(bot, FakeState(), media(bot, uid, **kw))


def confirm(bot):
    tap(bot, FakeState(), CARD_OWNER, f"pay_ok:{receipt_id(posts(bot)[0])}")


def sender_notice(bot, uid=PARENT):
    return next(m.text for m in reversed(bot.of("SendMessage", uid)) if "Chekingiz tasdiqlandi" in m.text)


@pytest.mark.parametrize("pdf", [None, "SINGLE-PDF"])
def test_single_student_is_never_asked_and_gets_the_warm_reply(fam, pdf):  # noqa: F811
    fam.install(1)
    bot = ApiBot()
    send(fam, bot, FEE, uid=STUDENT, pdf=pdf)
    assert len(posts(bot)) == 1 and last_text(bot).startswith(SENT)
    assert not any("Kim uchun" in str(getattr(m, "text", "")) for m in bot.calls)


def test_payment_covering_all_debt_is_split_between_all_children(fam):  # noqa: F811
    sheets = fam.install(2)
    bot = ApiBot()
    send(fam, bot, 4 * FEE)
    assert len(posts(bot)) == 1 and last_text(bot).startswith(SENT)
    confirm(bot)
    assert sorted(sheets.paid) == sorted(
        (sid, m["cycle_title"]) for sid in ("FM-1", "FM-2") for m in (OCT, NOV)
    )
    assert "qolgan qarz: 0 so‘m ✅" in sender_notice(bot)


def test_one_month_for_everybody_closes_the_oldest_month_of_each(fam):  # noqa: F811
    sheets = fam.install(3)
    bot = ApiBot()
    send(fam, bot, 3 * FEE)
    assert len(posts(bot)) == 1
    card = posts(bot)[0].caption
    assert "🤖 (AI o‘qidi)" in card and "1,500,000" in card
    assert all(f"Bola {i}" in card for i in (1, 2, 3))
    assert "Jami qoladigan qarz: <b>1,500,000" in card
    confirm(bot)
    assert sheets.paid == [(f"FM-{i}", OCT["cycle_title"]) for i in (1, 2, 3)]
    notice = sender_notice(bot)
    assert "Yopildi" in notice and notice.count("Oktabr 2026") == 3
    assert "Qolgan qarz: <b>1,500,000" in notice and "Noyabr 2026" in notice and "Sikl" not in notice


def test_extra_money_goes_on_to_the_next_oldest_months(fam):  # noqa: F811
    sheets = fam.install(2)
    bot = ApiBot()
    send(fam, bot, 3 * FEE)
    confirm(bot)
    assert ("FM-1", NOV["cycle_title"]) in sheets.paid and ("FM-2", NOV["cycle_title"]) not in sheets.paid
    assert "Qolgan qarz: <b>500,000" in sender_notice(bot)


def test_too_small_for_everybody_still_asks_which_child(fam):  # noqa: F811
    fam.install(3)
    bot = ApiBot()
    send(fam, bot, 2 * FEE)
    assert not posts(bot) and "rcpt:fam:FM-2" in datas(last_kb(bot))


@pytest.mark.parametrize("months,amount,closing", [((OCT, NOV), FEE, "OKTABR 2026"), ((NOV,), FEE, "NOYABR 2026")])
def test_oldest_month_first_and_the_current_one_without_old_debt(fam, months, amount, closing):  # noqa: F811
    sheets = fam.install(1, months=months)
    bot = ApiBot()
    send(fam, bot, amount)
    assert not any("Qaysi oy" in str(getattr(m, "text", "")) for m in bot.calls)
    assert closing in posts(bot)[0].caption.split("📉")[0]
    confirm(bot)
    assert [title for _sid, title in sheets.paid] == [months[0]["cycle_title"]]


def test_no_debt_parent_needs_one_fee_per_child(fam):  # noqa: F811
    fam.install(2, months=())
    bot = ApiBot()
    send(fam, bot, FEE)
    assert not posts(bot)
    send(fam, bot, 2 * FEE, mid=11, pdf="SECOND")
    assert len(posts(bot)) == 1


def test_covers_everyone_rule():
    a = {"items": [{"due": 100}, {"due": 100}], "fee": 100}
    b = {"items": [{"due": 40}], "fee": 100}
    free = {"items": [], "fee": 100}
    assert R.covers_everyone([a, b], 140) and not R.covers_everyone([a, b], 139)
    assert R.covers_everyone([a, free], 200) and not R.covers_everyone([free, free], 150)
    assert not R.covers_everyone([a, b], None)


def test_cyrillic_confirmation_has_no_latin_letters():
    child = {
        "student_name": "Али", "targets": [{"label": "OKTABR 2026 (Sikl #1)", "due": FEE}], "applied": FEE,
        "surplus": 0, "remaining_due": FEE, "remaining_labels": ["NOYABR 2026 (Sikl #2)"],
    }
    text = R.confirmation_summary({"student_name": "Али", "amount": FEE}, [child], "cyrl")
    visible = text.replace("<b>", "").replace("</b>", "")
    assert not any("a" <= ch.lower() <= "z" for ch in visible), visible


def pdf_bytes(text):
    """A one-page PDF with the given line of text ("" = a page without text)."""
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = io.BytesIO(), []
    out.write(b"%PDF-1.4\n")
    for n, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % n + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.write(b"".join(b"%010d 00000 n \n" % off for off in offsets))
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, xref))
    return out.getvalue()


def test_pdf_text_is_read_and_a_scan_is_rendered():
    assert "Summa 425 000 UZS" in O.pdf_text(pdf_bytes("Tolov cheki. Summa 425 000 UZS. Muvaffaqiyatli"))
    scan = pdf_bytes("")
    assert O.pdf_text(scan) == "" and O.pdf_page_png(scan).startswith(b"\x89PNG")
    assert O.pdf_text(b"not a pdf") == "" and O.pdf_page_png(b"not a pdf") is None


@pytest.mark.parametrize("text,sent", [
    ("Tolov cheki. Summa 425 000 UZS. Muvaffaqiyatli", ["text", "image/png"]),
    ("", ["image/png"]),
])
def test_pdf_goes_to_the_model_as_text_and_page_one_together(monkeypatch, text, sent):
    from types import SimpleNamespace

    seen = []

    async def generate_content(model, contents, config):
        assert contents[-1] == O.PROMPT and config.response_schema == O.RESPONSE_SCHEMA
        seen.append(["text" if isinstance(p, str) else p.inline_data.mime_type for p in contents[:-1]])
        return SimpleNamespace(text='{"document_type": "bank_transfer", "confidence": 0.9, "amount_uzs": 425000}')

    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    monkeypatch.setattr("app.ai_assistant._get_client", lambda: client)
    monkeypatch.setattr("app.config.AI_ENABLED", True)

    class Bot:
        async def download(self, _file_id, destination):
            destination.write(pdf_bytes(text))

    found = run(O.extract_receipt(Bot(), "F", "document", "application/pdf"))
    assert found["detected_amount"] == 425_000 and seen == [sent]
