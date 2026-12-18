"""
✅ The single clean payment confirmation sent to a student (and, with the
child's name, to parents) when a payment is approved:

    ✅ To'lovingiz tasdiqlandi!

    👤 Talaba: {student_name}
    📚 Guruh: {group_name}
    📅 O'quv oyi: {cycle_label}
    🗓 Davr: {period_text} ({start_date} sanadan {end_date} sanagacha bo'lib o'tgan / o'tadigan darslar uchun)

    Rahmat! O'qishlaringizda omad tilaymiz.
    Mishkat NTM Ma'muriyati

The "🗓 Davr" line appears only when the lesson range is known (never a
"Sana kiritilmagan" placeholder). An optional "⚠️ Qolgan to'lovlar" block
(app.services.remaining_payments) is inserted before the thank-you line.
"""

from __future__ import annotations

import html
from typing import Any, Optional

from app.services.period_span import period_phrase, spanned_months_label, to_date

SIGNATURE = {"latn": "Mishkat NTM Ma'muriyati", "cyrl": "Мишкат НТМ Маъмурияти"}

TEXTS: dict[str, dict[str, str]] = {
    "latn": {
        "title": "✅ <b>To'lovingiz tasdiqlandi!</b>",
        "student": "👤 Talaba: <b>{name}</b>",
        "group": "📚 Guruh: <b>{group}</b>",
        "cycle": "📅 O'quv oyi: <b>{cycle}</b>",
        "period": "🗓 Davr: <b>{months}</b> ({phrase})",
        "thanks": "Rahmat! O'qishlaringizda omad tilaymiz.",
    },
    "cyrl": {
        "title": "✅ <b>Тўловингиз тасдиқланди!</b>",
        "student": "👤 Талаба: <b>{name}</b>",
        "group": "📚 Гуруҳ: <b>{group}</b>",
        "cycle": "📅 Ўқув ойи: <b>{cycle}</b>",
        "period": "🗓 Давр: <b>{months}</b> ({phrase})",
        "thanks": "Раҳмат! Ўқишларингизда омад тилаймиз.",
    },
}


def period_line(span: Optional[dict[str, Any]], lang: str = "latn") -> str:
    """'🗓 Davr: <b>Noyabr – Dekabr 2026</b> (17.11.2026 sanadan ... uchun)' or ''."""
    lg = "cyrl" if lang == "cyrl" else "latn"
    start = to_date((span or {}).get("start"))
    if start is None:
        return ""
    end = to_date((span or {}).get("end")) or start
    return TEXTS[lg]["period"].format(
        months=html.escape(spanned_months_label(start, end, lg), quote=False),
        phrase=html.escape(period_phrase(start, end, lg), quote=False),
    )


def confirmation_text(
    lang: str,
    student_name: str,
    group_name: str,
    cycle_label: str,
    span: Optional[dict[str, Any]] = None,
    remaining_block: str = "",
) -> str:
    lg = "cyrl" if lang == "cyrl" else "latn"
    tx = TEXTS[lg]
    lines = [
        tx["title"],
        "",
        tx["student"].format(name=html.escape(str(student_name or "—"), quote=False)),
        tx["group"].format(group=html.escape(str(group_name or "—"), quote=False)),
    ]
    if str(cycle_label or "").strip():
        lines.append(tx["cycle"].format(cycle=html.escape(str(cycle_label).strip(), quote=False)))
    p_line = period_line(span, lg)
    if p_line:
        lines.append(p_line)
    if remaining_block:
        lines += ["", remaining_block.strip()]
    lines += ["", tx["thanks"], SIGNATURE[lg]]
    return "\n".join(lines)


__all__ = ["SIGNATURE", "confirmation_text", "period_line"]
