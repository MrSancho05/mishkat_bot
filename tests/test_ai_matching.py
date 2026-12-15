"""AI assistant: Cyrillic <-> Latin fuzzy matching, friendly errors, drafts."""

import asyncio

from app import ai_assistant as ai


def test_translit_and_norm():
    assert ai._norm("Кидс 2") == ai._norm("Kids 2") == "kids 2"
    assert ai._norm("Ўқитувчи Ғани") == "o'qituvchi g'ani"
    assert ai._norm("O‘ktam  Sho’ira") == "o'ktam sho'ira"


def test_name_score_word_order_and_distinct_parts():
    assert ai._name_match_score(["ali", "val"], ["ali", "valiyev"]) > 0
    assert ai._name_match_score(["vali", "aliyev"], ["ali", "valiyev"]) == 0


def _students():
    return [
        {"Talaba_ID": "S1", "F.I.O.": "Ali Valiyev", "Telefon": "+998901112233"},
        {"Talaba_ID": "S2", "F.I.O.": "Азиз Каримов", "Telefon": "+998907778899"},
        {"Talaba_ID": "S3", "F.I.O.": "Hasan Xoliqov", "Telefon": ""},
    ]


def test_fuzzy_pick_cross_script():
    hit, _ = ai._fuzzy_pick("Aziz Karimov", _students())
    assert hit and hit["Talaba_ID"] == "S2"
    hit, _ = ai._fuzzy_pick("Али Валиев", _students())
    assert hit and hit["Talaba_ID"] == "S1"
    hit, _ = ai._fuzzy_pick("S3", _students())
    assert hit and hit["Talaba_ID"] == "S3"


class _Ctx:
    def __init__(self, groups):
        self._groups = groups

    async def groups(self):
        return self._groups


def test_match_group_cross_script():
    ctx = _Ctx([{"Guruh_Nomi": "Кидс 2"}, {"Guruh_Nomi": "Kids 1"}, {"Guruh_Nomi": "IELTS Pro"}])
    grp, _ = asyncio.run(ai._match_group(ctx, "kids 2"))
    assert grp["Guruh_Nomi"] == "Кидс 2"
    grp, _ = asyncio.run(ai._match_group(ctx, "Кидс 1"))
    assert grp["Guruh_Nomi"] == "Kids 1"
    grp, err = asyncio.run(ai._match_group(ctx, "Matematika"))
    assert grp is None and err["error"] == "group_not_found_or_not_allowed"


def test_exec_failed_is_never_raw():
    for lang in ("latn", "cyrl"):
        text = ai.tr("exec_failed", lang, reason="Date '02.12' not found in active cycle for group 'X'")
        assert "not found" not in text and "Date" not in text
    assert "kelajakdagi" in ai.tr("exec_failed", "latn", reason="future_date")
    assert "келажакдаги" in ai.tr("exec_failed", "cyrl", reason="future_date")


def test_attendance_card_micro_copy():
    payload = {
        "group": "Кидс 2", "date": "2026-12-02", "date_dmy": "02.12.2026", "session": None,
        "already_marked": False, "date_status": "after_end",
        "marks": {"S1": "✅", "S2": "❌"}, "names": {"S1": "Ali", "S2": "Vali"},
    }
    card = ai.render_draft_card("attendance", payload, "latn")
    assert "🟢 Ali — Kelgan" in card and "🔴 Vali — Kelmagan" in card
    assert "yangi sikl ochiladi" in card


def test_draft_claim_lifecycle():
    from app.database import claim_ai_draft, create_ai_draft, init_db

    async def run():
        await init_db()
        await create_ai_draft("d1", 10, "attendance", {"group": "X"})
        assert (await claim_ai_draft("d1", 99, "confirmed"))[0] == "forbidden"
        result, draft = await claim_ai_draft("d1", 10, "confirmed")
        assert result == "ok" and draft["payload"] == {"group": "X"}
        assert (await claim_ai_draft("d1", 10, "confirmed"))[0] == "done"
        assert (await claim_ai_draft("nope", 10, "confirmed"))[0] == "not_found"
        await create_ai_draft("d2", 10, "attendance", {}, ttl_minutes=-1)
        assert (await claim_ai_draft("d2", 10, "confirmed"))[0] == "expired"

    asyncio.run(run())


def test_role_gate_students_get_read_only_tools(monkeypatch):
    async def fake_user(uid):
        return {"active_role": "student", "role": "student"}

    monkeypatch.setattr(ai, "get_user", fake_user, raising=False)
    role = asyncio.run(ai.resolve_ai_role(424242))
    assert role == "student" and role in ai.AI_ROLES
    student_tools = {name for name, spec in ai.TOOLS.items() if "student" in spec[0]}
    # Own data only: menu sections, script, own profile, public course info and
    # the main-admin role toggle (Python-gated to the main admin).
    assert student_tools == {
        "open_menu_section",
        "switch_language",
        "prepare_edit_own_profile",
        "get_courses_info",
        "prepare_role_toggle",
        "decide_pending_drafts",
        # 📜 To'lov tarixi: own / children / linked relatives only (Python-gated).
        "get_student_payment_history",
    }


def test_role_gate_blocks_guests(monkeypatch):
    async def fake_user(uid):
        return {"active_role": "guest", "role": "guest"}

    monkeypatch.setattr(ai, "get_user", fake_user, raising=False)
    assert asyncio.run(ai.resolve_ai_role(424242)) is None
