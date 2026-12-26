"""
📄 Qarzdorlar PDF: group after group (never interleaved), large type, one table
per group with a subtotal, a grand total and page numbers. Pure rendering — the
numbers come from the same debtor entries as the list in the chat.

DejaVu Sans is bundled (app/assets/fonts): Uzbek Latin apostrophes and Cyrillic
render on any server.
"""

from __future__ import annotations

import io
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import CondPageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.services.fin_texts import money

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
FONT, BOLD = "DejaVuSans", "DejaVuSans-Bold"
MARGIN = 13 * mm
WIDTH = A4[0] - 2 * MARGIN
# №, name, months, amount, phone
COLUMNS = [10 * mm, 52 * mm, 44 * mm, 39 * mm, WIDTH - 145 * mm]

INK = colors.HexColor("#111827")
BRAND = colors.HexColor("#0F3D5E")
MUTED = colors.HexColor("#4B5563")
ZEBRA = colors.HexColor("#F1F5F9")
HEAD = colors.HexColor("#DBE7F0")
LINE = colors.HexColor("#94A3B8")

TEXTS = {
    "latn": {
        "brand": "Mishkat | NTM", "title": "Mishkat | NTM — Qarzdorlar hisoboti", "all": "Barcha guruhlar",
        "made": "Tuzilgan: {when} (Toshkent)", "kpi_people": "Jami qarzdorlar: {n} ta",
        "kpi_groups": "Guruhlar: {n} ta", "kpi_total": "Jami qarz: {total}",
        "group_line": "Qarzdorlar: {n} ta · Guruh qarzi: {total}", "no_group": "Guruhsiz",
        "cols": ("№", "Talaba (F.I.O.)", "Qarzdor oylar", "Qarz summasi", "Telefon"),
        "subtotal": "Jami ({group}):", "grand": "UMUMIY JAMI QARZ: {total}",
    },
    "cyrl": {
        "brand": "Мишкат | НТМ", "title": "Мишкат | НТМ — Қарздорлар ҳисоботи", "all": "Барча гуруҳлар",
        "made": "Тузилган: {when} (Тошкент)", "kpi_people": "Жами қарздорлар: {n} та",
        "kpi_groups": "Гуруҳлар: {n} та", "kpi_total": "Жами қарз: {total}",
        "group_line": "Қарздорлар: {n} та · Гуруҳ қарзи: {total}", "no_group": "Гуруҳсиз",
        "cols": ("№", "Талаба (Ф.И.О.)", "Қарздор ойлар", "Қарз суммаси", "Телефон"),
        "subtotal": "Жами ({group}):", "grand": "УМУМИЙ ЖАМИ ҚАРЗ: {total}",
    },
}

_FONT_LOCK = threading.Lock()


def _register_fonts() -> None:
    with _FONT_LOCK:
        if BOLD in pdfmetrics.getRegisteredFontNames():
            return
        pdfmetrics.registerFont(TTFont(FONT, str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont(BOLD, str(FONT_DIR / "DejaVuSans-Bold.ttf")))


def printable(value: Any) -> str:
    """Only characters the font can draw: an emoji in a name must not become □."""
    _register_fonts()
    glyphs = pdfmetrics.getFont(FONT).face.charToGlyph
    text = "".join(c for c in str(value or "") if ord(c) in glyphs or c == " ")
    return " ".join(text.split())


def _style(size: float, font: str = FONT, color: Any = INK, align: int = 0) -> ParagraphStyle:
    return ParagraphStyle(
        f"{font}-{size}-{align}", fontName=font, fontSize=size, leading=size * 1.35,
        textColor=color, alignment=align,
    )


def _p(value: Any, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(printable(value)), style)


def _numbered_canvas(footer: str) -> type:
    """Footer with "page / pages" (the total is known only after layout)."""

    class NumberedCanvas(canvas.Canvas):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._pages: list[dict[str, Any]] = []

        def showPage(self) -> None:  # noqa: N802 (reportlab API)
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self) -> None:
            total = len(self._pages)
            for page in self._pages:
                self.__dict__.update(page)
                self.setStrokeColor(LINE)
                self.line(MARGIN, 14 * mm, A4[0] - MARGIN, 14 * mm)
                self.setFont(FONT, 9.5)
                self.setFillColor(MUTED)
                self.drawString(MARGIN, 9 * mm, footer)
                self.drawRightString(A4[0] - MARGIN, 9 * mm, f"{self._pageNumber} / {total}")
                super().showPage()
            super().save()

    return NumberedCanvas


def _banner(rows: list[list[Any]], background: Any, pad: float = 8) -> Table:
    table = Table(rows, colWidths=[WIDTH])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), background),
        ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, 0), pad), ("BOTTOMPADDING", (0, -1), (-1, -1), pad),
    ]))
    return table


def _group_table(group: dict[str, Any], start: int, lang: str, t: dict[str, Any]) -> Table:
    name = group["name"] or t["no_group"]
    total = money(group["total"], lang)
    cell, right = _style(11), _style(11, BOLD, align=TA_RIGHT)
    head = _style(10, BOLD, BRAND)
    rows: list[list[Any]] = [
        # Group strip + column titles are repeated on every page of the group.
        [[_p(name, _style(14.5, BOLD, colors.white)),
          _p(t["group_line"].format(n=group["count"], total=total), _style(10.5, FONT, colors.white))], "", "", "", ""],
        [_p(title, head) for title in t["cols"]],
    ]
    for number, entry in enumerate(group["entries"], start):
        rows.append([
            _p(number, _style(11, align=TA_CENTER)),
            _p(entry.get("name") or "—", _style(11, BOLD)),
            _p(entry.get("months_text") or "—", cell),
            _p(money(entry.get("amount"), lang), right),
            _p(entry.get("phone_text"), _style(10)),
        ])
    rows.append(["", _p(t["subtotal"].format(group=name), _style(11.5, BOLD)), "",
                 _p(total, _style(11.5, BOLD, align=TA_RIGHT)), ""])
    table = Table(rows, colWidths=COLUMNS, repeatRows=2)
    last = len(rows) - 1
    style = [
        ("SPAN", (0, 0), (-1, 0)), ("BACKGROUND", (0, 0), (-1, 0), BRAND),
        ("BACKGROUND", (0, 1), (-1, 1), HEAD), ("SPAN", (1, last), (2, last)),
        ("BACKGROUND", (0, last), (-1, last), HEAD), ("LINEABOVE", (0, last), (-1, last), 1.2, BRAND),
        ("LINEBELOW", (0, 1), (-1, -1), 0.5, LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("NOSPLIT", (0, last - 1), (-1, last)),  # the subtotal never stands alone
    ]
    style += [("BACKGROUND", (0, row), (-1, row), ZEBRA) for row in range(3, last, 2)]
    table.setStyle(TableStyle(style))
    return table


def render(groups: list[dict[str, Any]], *, when: datetime, lang: str = "latn", single: str = "") -> bytes:
    """
    ``groups`` = [{name, count, total, entries: [{name, months_text, amount,
    phone_text}]}] already in print order; ``single`` = the group name of a
    one-group report. Raises ValueError when there is nobody to print.
    """
    if not any(g["entries"] for g in groups):
        raise ValueError("no debtors")
    _register_fonts()
    lang = "cyrl" if lang == "cyrl" else "latn"
    t = TEXTS[lang]
    people = sum(g["count"] for g in groups)
    total = money(sum(g["total"] for g in groups), lang)
    stamp = when.strftime("%d.%m.%Y %H:%M")

    out = io.BytesIO()
    doc = SimpleDocTemplate(
        out, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=13 * mm, bottomMargin=19 * mm,
        title=printable(t["title"]), author=printable(t["brand"]),
    )
    kpi = Table(
        [[_p(t[key].format(n=n, total=total), _style(12, BOLD, BRAND, TA_CENTER))
          for key, n in (("kpi_people", people), ("kpi_groups", len(groups)), ("kpi_total", 0))]],
        colWidths=[WIDTH * 0.32, WIDTH * 0.24, WIDTH * 0.44],
    )
    kpi.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), HEAD), ("INNERGRID", (0, 0), (-1, -1), 3, colors.white),
        ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story: list[Any] = [
        _banner([
            [_p(t["title"], _style(17, BOLD, colors.white))],
            [_p(f"{single or t['all']}   ·   {t['made'].format(when=stamp)}", _style(11, FONT, colors.white))],
        ], BRAND, pad=12),
        Spacer(1, 4 * mm),
        kpi,
    ]
    number = 1
    for group in groups:
        table = _group_table(group, number, lang, t)
        table.wrap(WIDTH, A4[1])
        # Strip, column titles and the first row stay together.
        story += [Spacer(1, 6 * mm), CondPageBreak(sum(table._rowHeights[:4])), table]
        number += group["count"]
    if not single:
        story += [Spacer(1, 7 * mm), _banner(
            [[_p(t["grand"].format(total=total), _style(15, BOLD, colors.white, TA_CENTER))]], BRAND, pad=12,
        )]
    doc.build(story, canvasmaker=_numbered_canvas(f"{printable(t['brand'])}   ·   {stamp}"))
    return out.getvalue()


def filename(when: datetime, group: str = "") -> str:
    slug = re.sub(r"[^\w]+", "_", group, flags=re.UNICODE).strip("_")
    middle = f"{slug}_" if slug else ""
    return f"Mishkat_Qarzdorlar_{middle}{when:%Y-%m-%d}.pdf"
