"""📊 One month of payments as an A4 PDF, in the look of the debtors report."""

from __future__ import annotations

import io
from datetime import datetime
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Spacer, Table, TableStyle

from app.services import debtors_pdf as D
from app.services.fin_texts import money

TEXTS = {
    "latn": {
        "title": "Oylik to'lovlar hisoboti", "collected": "Tushgan: {sum}", "plan": "Oylik reja: {sum} ({rate}%)",
        "cols": ("Guruh", "Talaba", "Reja", "Tushgan", "Qarz"), "total": "Jami",
    },
    "cyrl": {
        "title": "Ойлик тўловлар ҳисоботи", "collected": "Тушган: {sum}", "plan": "Ойлик режа: {sum} ({rate}%)",
        "cols": ("Гуруҳ", "Талаба", "Режа", "Тушган", "Қарз"), "total": "Жами",
    },
}


def render(data: dict[str, Any], *, when: datetime, lang: str = "latn") -> bytes:
    D._register_fonts()
    lang = "cyrl" if lang == "cyrl" else "latn"
    t, brand = TEXTS[lang], D.TEXTS[lang]["brand"]
    white = D.colors.white
    head, cell, right = D._style(10, D.BOLD, D.BRAND), D._style(11), D._style(11, D.BOLD, align=D.TA_RIGHT)
    facts = t["collected"].format(sum=money(data["collected"], lang))
    if data["plan"]:
        facts += "   ·   " + t["plan"].format(sum=money(data["plan"], lang), rate=data["rate"])
    rows: list[list[Any]] = [[D._p(c, head) for c in t["cols"]]]

    def line(name: str, item: dict[str, Any], style: Any) -> list[Any]:
        # The plan and the debt are known only for the running month.
        known = data["current"]
        return [D._p(name, style), D._p(item["students"] if known else "—", right)] + [
            D._p(money(item[key], lang) if known or key == "collected" else "—", right) for key in ("plan", "collected", "debt")
        ]

    for group in data["groups"]:
        rows.append(line(group["name"] or "—", group, cell))
    total = {key: sum(g[key] for g in data["groups"]) for key in ("students", "plan", "collected", "debt")}
    rows.append(line(t["total"], total, D._style(11, D.BOLD)))
    table = Table(rows, colWidths=[D.WIDTH * w for w in (0.32, 0.11, 0.19, 0.19, 0.19)], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), D.HEAD), ("BACKGROUND", (0, -1), (-1, -1), D.HEAD),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, D.LINE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    stamp = when.strftime("%d.%m.%Y %H:%M")
    out = io.BytesIO()
    SimpleDocTemplate(
        out, pagesize=A4, leftMargin=D.MARGIN, rightMargin=D.MARGIN, topMargin=13 * mm, bottomMargin=19 * mm,
        title=D.printable(t["title"]), author=D.printable(brand),
    ).build([
        D._banner([
            [D._p(f"{t['title']} — {data['title']}", D._style(16, D.BOLD, white))], [D._p(facts, D._style(11, D.FONT, white))],
        ], D.BRAND, pad=12), Spacer(1, 6 * mm), table,
    ], canvasmaker=D._numbered_canvas(f"{D.printable(brand)}   ·   {stamp}"))
    return out.getvalue()
