"""
Pure-script signatures (Mishkat NTM Ma'muriyati / Мишкат НТМ Маъмурияти) and the
silent 425,000 default monthly fee for unconfigured groups.
"""

import re
from pathlib import Path

from tests.conftest import FakeWS, make_manager

ROOT = Path(__file__).resolve().parents[1]
LATN_SIG = "Mishkat NTM Ma'muriyati"
CYRL_SIG = "Мишкат НТМ Маъмурияти"
LATIN_RE = re.compile(r"[A-Za-z]")
CYR_RE = re.compile(r"[Ѐ-ӿ]")


def _plain(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).rstrip()


def test_every_template_signature_is_pure_script():
    from app.locales import TEXTS

    latn_hits = cyrl_hits = 0
    for key, value in TEXTS["latn"].items():
        if isinstance(value, str) and "NTM" in value and "Ma'muriyati" in value:
            assert _plain(value).endswith(LATN_SIG), key
            latn_hits += 1
    for key, value in TEXTS["cyrl"].items():
        if isinstance(value, str) and "Маъмурияти" in value:
            assert _plain(value).endswith(CYRL_SIG), key
            tail = value[value.index("Мишкат НТМ"):]
            assert not LATIN_RE.search(_plain(tail)), key  # zero Latin inside the signature
            cyrl_hits += 1
    assert latn_hits >= 20 and cyrl_hits >= 20


def test_runtime_signature_helpers():
    from app import announcements, debt_view, scheduler

    assert scheduler._center_signature("latn") == LATN_SIG
    assert scheduler._center_signature("cyrl") == CYRL_SIG
    for table in (announcements.CENTER_SIGNATURE, debt_view.CENTER_SIGNATURE):
        assert table == {"latn": LATN_SIG, "cyrl": CYRL_SIG}
    assert not LATIN_RE.search(CYRL_SIG)  # pure Cyrillic: zero Latin characters
    assert not CYR_RE.search(LATN_SIG)  # pure Latin: zero Cyrillic characters


def test_old_signature_strings_are_gone_from_the_codebase():
    forbidden = [
        "Mishkat Nodavlat Ta'lim Muassasasi",
        "Мишкат Нодавлат Таълим Муассасаси",
        "Mishkat NTM Маъмурияти",
        "Ҳурмат билан, Мишкат",
        "Ҳурмат билан,\\nМишкат",
        "Hurmat bilan,\\nMishkat",
        "Hurmat bilan, Mishkat",
    ]
    this_file = Path(__file__).resolve()
    # The receipt announcement closes with the wording the owner asked for.
    asked_for = {
        ROOT / "app" / "handlers" / "receipt_announce.py": {"Ҳурмат билан, Мишкат", "Hurmat bilan, Mishkat"},
        ROOT / "tests" / "test_receipt_hint_and_announce.py": {"Hurmat bilan, Mishkat"},
    }
    for path in list(ROOT.glob("*.py")) + list((ROOT / "app").rglob("*.py")) + list(
        (ROOT / "tests").glob("*.py")
    ):
        if path.resolve() == this_file:
            continue
        source = path.read_text(encoding="utf-8")
        for bad in set(forbidden) - asked_for.get(path, set()):
            assert bad not in source, f"{bad!r} still in {path.relative_to(ROOT)}"


# ----------------------------------------------------------------------
# Default fee
# ----------------------------------------------------------------------


class _Groups:
    def __init__(self, rows):
        self.rows = {g["Guruh_Nomi"]: dict(g) for g in rows}
        self.writes: list[tuple[str, dict]] = []

    def get_all_groups(self):
        return [dict(g) for g in self.rows.values()]

    def update_group(self, name, updates):
        self.writes.append((name, dict(updates)))
        self.rows[name].update(updates)
        return True


def _manager(rows):
    from app.sheets import SheetsManager

    fake = _Groups(rows)
    sm = make_manager([FakeWS("Guruhlar", [])], {"Guruh_Nomi": "x"})
    sm.get_all_groups = fake.get_all_groups
    sm.update_group = fake.update_group
    return sm, fake, SheetsManager


def test_backfill_sets_425000_only_for_unconfigured_groups_and_sends_nothing(monkeypatch):
    import app.scheduler as scheduler

    sent: list = []

    async def spy(*a, **k):
        sent.append((a, k))
        return True

    monkeypatch.setattr(scheduler, "_safe_send_message", spy)
    monkeypatch.setattr(scheduler, "send_group_chat_message", spy)
    rows = [
        {"Guruh_Nomi": "Empty", "Oylik_Tolov_Summa": ""},
        {"Guruh_Nomi": "Zero", "Oylik_Tolov_Summa": "0"},
        {"Guruh_Nomi": "NoneStr", "Oylik_Tolov_Summa": "None"},
        {"Guruh_Nomi": "Latn", "Oylik_Tolov_Summa": "Belgilanmagan"},
        {"Guruh_Nomi": "Cyrl", "Oylik_Tolov_Summa": "Киритилмаган"},
        {"Guruh_Nomi": "Missing"},
        {"Guruh_Nomi": "Plain", "Oylik_Tolov_Summa": "500000"},
        {"Guruh_Nomi": "Fmt", "Oylik_Tolov_Summa": "300,000 so'm"},
        {"Guruh_Nomi": "Small", "Oylik_Tolov_Summa": "1"},
    ]
    sm, fake, _cls = _manager(rows)
    from app.sheets import SheetsManager

    updated = SheetsManager.backfill_default_group_fees(sm)
    assert sorted(updated) == sorted(["Empty", "Zero", "NoneStr", "Latn", "Cyrl", "Missing"])
    for name in updated:
        assert fake.rows[name]["Oylik_Tolov_Summa"] == "425000"
    # Existing valid fees are untouched (not even written).
    assert fake.rows["Plain"]["Oylik_Tolov_Summa"] == "500000"
    assert fake.rows["Fmt"]["Oylik_Tolov_Summa"] == "300,000 so'm"
    assert fake.rows["Small"]["Oylik_Tolov_Summa"] == "1"
    assert {n for n, _ in fake.writes} == set(updated)
    assert sent == []  # zero Telegram messages
    # Idempotent: a second run changes nothing.
    n = len(fake.writes)
    assert SheetsManager.backfill_default_group_fees(sm) == [] and len(fake.writes) == n


def test_backfilled_fee_is_displayed_as_425_000_som():
    from app.locales import format_uzs

    assert format_uzs(425000) == "425,000 so'm"
    assert format_uzs(425000, "cyrl") == "425,000 сўм"


def test_new_group_defaults_to_425000_but_keeps_a_custom_fee():
    from app.sheets import SheetsManager, _fee_or_default

    assert _fee_or_default("") == 425000 and _fee_or_default(0) == 425000
    assert _fee_or_default(None) == 425000 and _fee_or_default("Belgilanmagan") == 425000
    assert _fee_or_default(300000) == 300000 and _fee_or_default("450 000") == 450000

    ws = FakeWS("Guruhlar", [["Guruh_Nomi", "Oylik_Tolov_Summa"]])
    sm = make_manager([ws], {"Guruh_Nomi": "x"})
    sm._get_or_create_worksheet = lambda *a, **k: ws
    sm._ensure_missing_headers = lambda w, h: ["Guruh_Nomi", "Oylik_Tolov_Summa"]
    sm.get_group = lambda name: None
    appended: list[list[str]] = []
    sm._append_row_and_get_index = lambda w, row: appended.append(row) or 2
    sm._sync_row_missing_cells = lambda *a, **k: None
    sm._invalidate_groups_cache = lambda: None
    SheetsManager.add_group(sm, "New A")  # no fee specified (button / AI default)
    SheetsManager.add_group(sm, "New B", monthly_price=350000)
    assert appended[0][1] == "425000" and appended[1][1] == "350000"


def test_ai_group_create_draft_defaults_fee(monkeypatch):
    from app import ai_assistant as ai

    assert ai.DEFAULT_GROUP_FEE == 425000
    from app import config

    assert config.DEFAULT_GROUP_FEE == 425000
    import app.debt_view as dv

    assert dv.default_monthly_fee() in (425000, int(__import__("os").getenv("DEFAULT_MONTHLY_FEE") or 425000))
