"""
Voice AI agent — 100% button-to-voice parity for Admin, Ustoz, Talaba and
Ota-ona (Guest and Kuzatuvchi stay non-AI).

Covers the parity upgrade: audio goes DIRECTLY to Gemini (no "🎙 Eshitdim"
echo), structured voice-turn memory (intent / group / student / draft id),
spoken "Ha / Tasdiq / Bekor / Hammasini tasdiqla" through the
decide_pending_drafts tool (same atomic claim as the card buttons), FSM
escape, group auto-default order, synonyms in the system prompt, the batch
keyboard, limits and the Section 5 tool matrix.

Nothing here talks to Telegram, Google Sheets or Gemini.
"""

import asyncio
import re
from types import SimpleNamespace

import pytest

from app import ai_assistant as ai
from app import database
from app.handlers import ai as ai_handlers
from tests.test_mishkat_voice_ai_upgrades import (
    FakeBot,
    FakeMessage,
    FakeState,
    _AttSheets,
    _ctx,
    _make_drafts,
    _other_abbr,
    _roster,
    _setup,
    _today_abbr,
    _voice,
)


def run(coro):
    return asyncio.run(coro)


def _resp(text="", calls=None):
    part = SimpleNamespace(text=text, thought=False)
    return SimpleNamespace(
        function_calls=list(calls or []),
        candidates=[SimpleNamespace(content=SimpleNamespace(role="model", parts=[part]))],
    )


def _scripted_generate(responses):
    """_generate stand-in returning the given responses round by round."""
    queue = list(responses)

    async def fake_generate(contents, ctx):
        return queue.pop(0) if queue else _resp("")

    return fake_generate


# ----------------------------------------------------------------------
# Section 1: media input, FSM escape, no echo
# ----------------------------------------------------------------------


def test_no_transcription_step_and_no_echo_texts():
    assert not hasattr(ai, "transcribe")
    for lang in ("latn", "cyrl"):
        assert "heard" not in ai.TEXTS[lang]
        assert "transcribe_failed" not in ai.TEXTS[lang]
        assert not any("Eshitdim" in v or "Эшитдим" in v for v in ai.TEXTS[lang].values())


@pytest.mark.parametrize("role", ["admin", "teacher", "student", "parent"])
def test_every_ai_role_voice_escapes_fsm_and_goes_straight_to_gemini(monkeypatch, role):
    _setup(monkeypatch, role)
    seen = {}

    async def fake_ask(**kw):
        seen.update(kw)
        return ai.AiReply("Tayyor.", lang="latn")

    monkeypatch.setattr(ai, "ask", fake_ask)
    bot = FakeBot()
    state = FakeState("PaymentStates:entering_amount")
    run(ai_handlers.ai_media_message(FakeMessage(bot, 1100 + len(role), voice=_voice()), state))
    assert state.cleared and state.state is None
    assert seen["role"] == role and seen["audio"] == b"OggS-fake-voice" and seen["text"] == ""
    log = [t for (_k, _i, t) in bot.log]
    # Exactly one bubble (thinking -> answer), never an intermediate echo.
    assert len(bot.sent) == 1 and bot.sent[0].text == "Tayyor."
    assert not any("Eshitdim" in t or "Эшитдим" in t for t in log)


@pytest.mark.parametrize("role", [None, "guest", "observer"])
def test_guest_and_observer_voice_never_reach_ai(monkeypatch, role):
    from aiogram.dispatcher.event.bases import SkipHandler

    _setup(monkeypatch, role)

    async def no_ask(**_kw):
        raise AssertionError("non-AI role reached Gemini")

    monkeypatch.setattr(ai, "ask", no_ask)
    state = FakeState("GuestLeadStates:entering_phone")
    with pytest.raises(SkipHandler):
        run(ai_handlers.ai_media_message(FakeMessage(FakeBot(), 1200, voice=_voice()), state))
    assert state.state == "GuestLeadStates:entering_phone"
    assert ai.AI_ROLES == {"admin", "teacher", "student", "parent"}


def test_audio_document_video_note_and_size_limit(monkeypatch):
    _setup(monkeypatch, "teacher")
    seen = []

    async def fake_ask(**kw):
        seen.append(kw["audio_mime"])
        return ai.AiReply("Ok.", lang="latn")

    monkeypatch.setattr(ai, "ask", fake_ask)
    bot = FakeBot()
    doc = SimpleNamespace(file_unique_id="d", file_size=2000, mime_type="audio/mpeg", file_name="a.mp3")
    run(ai_handlers.ai_media_message(FakeMessage(bot, 1201, document=doc), FakeState()))
    vnote = SimpleNamespace(file_unique_id="n", duration=6, file_size=3000)
    run(ai_handlers.ai_media_message(FakeMessage(bot, 1201, video_note=vnote), FakeState()))
    assert seen == ["audio/mpeg", "video/mp4"]
    big = SimpleNamespace(file_unique_id="b", file_size=ai.MAX_VOICE_BYTES + 1, mime_type="audio/ogg", file_name="b.ogg")
    run(ai_handlers.ai_media_message(FakeMessage(bot, 1201, document=big), FakeState()))
    assert len(seen) == 2 and "15" in bot.texts()[-1]


def test_media_timeout_never_cuts_card_delivery(monkeypatch):
    """The 35 s cap covers the model turn only; delivery/execution always finishes."""
    _setup(monkeypatch, "admin")
    monkeypatch.setattr(ai, "MEDIA_TURN_TIMEOUT_SECONDS", 0.2)
    ctx = _make_drafts(1202, n=1)

    async def fast_ask(**_kw):
        return ai.AiReply("Karta tayyor.", ctx.drafts, "latn")

    slow_calls = []
    original_set_card = ai_handlers.set_ai_draft_card

    async def slow_set_card(draft_id, message_id):
        await asyncio.sleep(0.4)
        slow_calls.append(draft_id)
        return await original_set_card(draft_id, message_id)

    monkeypatch.setattr(ai, "ask", fast_ask)
    monkeypatch.setattr(ai_handlers, "set_ai_draft_card", slow_set_card)
    bot = FakeBot()
    run(ai_handlers.ai_media_message(FakeMessage(bot, 1202, voice=_voice()), FakeState()))
    assert slow_calls == [ctx.drafts[0]["draft_id"]]
    assert not any("qisqaroq" in t for (_k, _i, t) in bot.log)


# ----------------------------------------------------------------------
# Section 2: structured memory, prompt rules, script anchoring
# ----------------------------------------------------------------------


def test_summarize_turn_lists_intent_group_student_and_draft_ids():
    line = ai.summarize_turn(
        [("prepare_payment_confirmation", {"student": "Ali", "group": "Kids 2"})],
        [{"draft_id": "abc123", "action": "payment", "payload": {"group": "Kids 2", "student_name": "Ali Valiyev"}}],
    )
    assert line.startswith("[ovozli buyruq] niyat: prepare_payment_confirmation")
    assert "guruh: Kids 2" in line and "talaba: Ali, Ali Valiyev" in line and "qoralama: abc123" in line
    assert ai.summarize_turn([], []) == "[ovozli buyruq] niyat: suhbat"


def test_voice_turn_memory_is_structured_not_a_placeholder(monkeypatch):
    _setup(monkeypatch, "teacher")
    monkeypatch.setattr(ai, "AI_ENABLED", True)
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: _AttSheets())
    group = {"Guruh_Nomi": "Kids 2", "Dars_Kunlari": _other_abbr(), "Dars_Vaqti": "14:00"}
    created = {}

    real_ctx_init = ai.ToolContext.__init__

    def ctx_init(self, *a, **kw):
        real_ctx_init(self, *a, **kw)
        self._groups = [group]
        self._students = _roster("Kids 2")
        created["ctx"] = self

    monkeypatch.setattr(ai.ToolContext, "__init__", ctx_init)
    call = SimpleNamespace(name="prepare_attendance", args={"absent": ["Vali"]})
    monkeypatch.setattr(
        ai, "_generate", _scripted_generate([_resp("", [call]), _resp("Yo‘qlama tayyor, tasdiqlang.")])
    )
    reply = run(ai.ask(user_id=1300, role="teacher", actor_name="U", lang_hint="latn", audio=b"OggS"))
    assert reply.drafts and reply.drafts[0]["payload"]["group"] == "Kids 2"
    user_turn, model_turn = ai._history(1300)[-1]
    assert user_turn != "[ovozli xabar]"
    assert user_turn.startswith("[ovozli buyruq] niyat: prepare_attendance")
    assert "guruh: Kids 2" in user_turn
    assert f"qoralama: {reply.drafts[0]['draft_id']}" in user_turn
    assert "Vali" in model_turn  # absent list kept for "Vali ham" follow-ups


def test_text_turn_memory_keeps_the_real_words(monkeypatch):
    _setup(monkeypatch, "admin")
    monkeypatch.setattr(ai, "AI_ENABLED", True)
    monkeypatch.setattr(ai, "_generate", _scripted_generate([_resp("Hisobot tayyor.")]))
    run(ai.ask(user_id=1301, role="admin", actor_name="A", lang_hint="latn", text="Hisobot"))
    assert ai._history(1301)[-1][0] == "Hisobot"


@pytest.mark.parametrize("role", ["admin", "teacher", "student", "parent"])
@pytest.mark.parametrize("lang", ["latn", "cyrl"])
def test_prompt_rules_1_to_12_script_anchor_and_no_russian(role, lang):
    prompt = ai._system_prompt(ai.ToolContext(1, role, lang, "U"))
    assert [int(n) for n in re.findall(r"\n(\d+)\. ", prompt)] == list(range(1, 13))
    assert "NEVER answer in Russian" in prompt
    if lang == "cyrl":
        assert "Uzbek CYRILLIC only" in prompt and "Мишкат НТМ Маъмурияти" in prompt
    else:
        assert "Uzbek LATIN only" in prompt and "Mishkat NTM Ma’muriyati" in prompt
    assert "'Eshitdim ...' is forbidden" in prompt


def test_cyrillic_saved_script_wins_over_latin_model_text(monkeypatch):
    _setup(monkeypatch, "parent")
    monkeypatch.setattr(ai, "AI_ENABLED", True)
    monkeypatch.setattr(ai, "_generate", _scripted_generate([_resp("To‘lovlaringiz ko‘rsatildi.")]))
    reply = run(ai.ask(user_id=1302, role="parent", actor_name="O", lang_hint="cyrl", audio=b"OggS"))
    assert reply.text == "Тўловларингиз кўрсатилди."


# ----------------------------------------------------------------------
# Section 3: group auto-default order + synonyms
# ----------------------------------------------------------------------


def test_group_default_order_single_then_today_then_memory_then_ask(monkeypatch):
    _setup(monkeypatch, "admin")
    single = _ctx("teacher", [{"Guruh_Nomi": "Kids 2", "Dars_Kunlari": _other_abbr()}], [], user_id=1400)
    ai.remember_group(1400, "Other")
    grp, reason = run(ai.default_group(single))
    assert grp["Guruh_Nomi"] == "Kids 2" and reason == "single_group"

    today = {"Guruh_Nomi": "IELTS 1", "Dars_Kunlari": _today_abbr(), "Dars_Vaqti": "Kelishilgan vaqtda"}
    other = {"Guruh_Nomi": "Kids 2", "Dars_Kunlari": _other_abbr(), "Dars_Vaqti": "14:00"}
    two = _ctx("admin", [other, today], [], user_id=1401)
    ai.remember_group(1401, "Kids 2")
    grp, reason = run(ai.default_group(two))
    assert grp["Guruh_Nomi"] == "IELTS 1" and reason in {"lesson_now", "only_lesson_today"}

    no_today = _ctx("admin", [other, dict(today, Dars_Kunlari=_other_abbr())], [], user_id=1402)
    grp, reason = run(ai.default_group(no_today))
    assert grp is None and reason == ""
    ai.remember_group(1402, "Kids 2")
    grp, reason = run(ai.default_group(no_today))
    assert grp["Guruh_Nomi"] == "Kids 2" and reason == "last_mentioned"


def test_synonyms_are_in_the_prompt():
    prompt = ai._system_prompt(ai.ToolContext(1, "admin", "latn", "A"))
    for phrase, tool in (
        ("'X och'", "prepare_group_unfreeze"),
        ("'Bugun dars yo'q'", "prepare_cancel_today_lesson"),
        ("'Ali eslat'", "send_individual_debt_notice"),
        ("'Kirill' / 'Lotin'", "switch_language"),
        ("'Hammasini tasdiqla'", "decide_pending_drafts"),
        ("'Hisobot'", "today_report"),
    ):
        assert phrase in prompt and tool in prompt, phrase


# ----------------------------------------------------------------------
# Section 4: voice / batch confirmation, limits
# ----------------------------------------------------------------------


def test_decide_pending_drafts_tool_for_all_four_roles(monkeypatch):
    _setup(monkeypatch, "admin")
    assert ai.TOOLS["decide_pending_drafts"][0] == {"admin", "teacher", "student", "parent"}
    for uid, role in ((1500, "admin"), (1501, "teacher"), (1502, "student"), (1503, "parent")):
        ctx = ai.ToolContext(uid, role, "latn", "U")
        assert run(ai.dispatch_tool(ctx, "decide_pending_drafts", {"decision": "confirm"}))["error"] == "no_pending_draft"
        assert ctx.pending_decision is None
    _make_drafts(1504, n=1)
    ctx = ai.ToolContext(1504, "teacher", "latn", "U")
    out = run(ai.dispatch_tool(ctx, "decide_pending_drafts", {"decision": "cancel", "scope": "all"}))
    assert out["queued"] == "cancel" and ctx.pending_decision == {"confirm": False, "all": True}
    bad = run(ai.dispatch_tool(ctx, "decide_pending_drafts", {"decision": "maybe"}))
    assert bad["error"] == "decision_must_be_confirm_or_cancel"


def test_card_created_this_turn_is_never_auto_confirmed(monkeypatch):
    _setup(monkeypatch, "admin")
    ctx = _make_drafts(1505, n=1)
    out = run(ai.dispatch_tool(ctx, "decide_pending_drafts", {"decision": "confirm"}))
    assert out["error"] == "user_must_confirm_new_card" and ctx.pending_decision is None


def test_spoken_tasdiq_end_to_end_through_ask(monkeypatch):
    _setup(monkeypatch, "teacher")
    monkeypatch.setattr(ai, "AI_ENABLED", True)
    executed = []

    async def fake_execute(bot, actor_id, actor_name, draft, lang):
        executed.append(draft["draft_id"])
        return "✅ Saqlandi"

    monkeypatch.setattr(ai, "execute_draft", fake_execute)
    drafts = _make_drafts(1506, n=1)
    call = SimpleNamespace(name="decide_pending_drafts", args={"decision": "confirm"})
    monkeypatch.setattr(ai, "_generate", _scripted_generate([_resp("", [call]), _resp("")]))
    bot = FakeBot()
    run(ai_handlers.ai_media_message(FakeMessage(bot, 1506, voice=_voice()), FakeState()))
    assert executed == [drafts.drafts[0]["draft_id"]]
    assert "✅ Saqlandi" in bot.texts()[-1]
    assert not any("javob" in t.lower() and "bo‘sh" in t.lower() for t in bot.texts())
    assert "niyat: decide_pending_drafts" in ai._history(1506)[-1][0]


def test_spoken_hammasini_tasdiqla_confirms_whole_batch(monkeypatch):
    _setup(monkeypatch, "admin")
    executed = []

    async def fake_execute(bot, actor_id, actor_name, draft, lang):
        executed.append(draft["draft_id"])
        return "✅ Saqlandi"

    monkeypatch.setattr(ai, "execute_draft", fake_execute)
    ctx = _make_drafts(1507, n=3)
    ids = [d["draft_id"] for d in ctx.drafts]
    run(database.set_ai_drafts_batch(ids, "b-voice"))
    bot = FakeBot()
    reply = ai.AiReply("", lang="latn", pending_decision={"confirm": True, "all": True})
    run(ai_handlers.deliver_reply(FakeMessage(bot, 1507), FakeState(), "admin", reply, None))
    assert sorted(executed) == sorted(ids)
    assert "Bajarildi: <b>3</b>" in bot.texts()[-1]
    assert run(database.get_latest_pending_ai_draft(1507)) is None


def test_batch_keyboard_texts_and_limits():
    kb = ai_handlers.batch_kb("b1", 4, "latn")
    texts = [b.text for row in kb.inline_keyboard for b in row]
    assert texts == ["✅ Hammasini tasdiqlash (4 ta)", "❌ Hammasini bekor qilish"]
    cyr = [b.text for row in ai_handlers.batch_kb("b1", 2, "cyrl").inline_keyboard for b in row]
    assert cyr[0].startswith("✅") and "2" in cyr[0]
    assert ai.RATE_LIMIT_SECONDS == 1.0
    assert ai.MAX_MEDIA_SECONDS == 35 and ai.MEDIA_TURN_TIMEOUT_SECONDS == 35.0
    assert ai.MAX_OUTPUT_TOKENS == 1200 and ai.MAX_TOOL_ROUNDS == 8
    assert ai.MAX_VOICE_BYTES == 15 * 1024 * 1024
    assert ai.TOOL_RESULT_CHAR_LIMIT >= 12000


# ----------------------------------------------------------------------
# Section 5: tool matrix (button parity)
# ----------------------------------------------------------------------


_ADMIN = {"admin"}
_BOTH = {"admin", "teacher"}
_ALL = {"admin", "teacher", "student", "parent"}

_NON_TEACHER = {"admin", "student", "parent"}

# 👨‍🏫 Ustoz keeps only the 4 core domains (yo'qlama / mavzu / vazifa / to'lov).
PARITY_TOOLS = {
    "prepare_add_student": _ADMIN,
    "prepare_cancel_today_lesson": _BOTH,
    "prepare_extra_lesson": _BOTH,
    "prepare_group_settings": _ADMIN,
    "prepare_mark_legacy_paid": _ADMIN,
    "prepare_remind_all_debtors": _ADMIN,
    "list_pending_requests": _ADMIN,
    "prepare_request_decision": _ADMIN,
    "prepare_role_toggle": _NON_TEACHER,
    "prepare_year_rollover": _ADMIN,
    "today_report": _ADMIN,
    "prepare_edit_own_profile": _NON_TEACHER,
    "get_courses_info": _NON_TEACHER,
    "open_menu_section": _NON_TEACHER,
    "switch_language": _NON_TEACHER,
    "decide_pending_drafts": _ALL,
}


def test_parity_tool_matrix():
    for name, roles in PARITY_TOOLS.items():
        assert name in ai.TOOLS, name
        assert set(ai.TOOLS[name][0]) == roles, name
    for spec in ai.TOOLS.values():
        assert "guest" not in spec[0] and "observer" not in spec[0]


def test_every_role_has_declarations_and_tool_results_are_capped(monkeypatch):
    for role in ("admin", "student", "parent"):
        names = {n for n, spec in ai.TOOLS.items() if role in spec[0]}
        assert {"decide_pending_drafts", "switch_language", "get_courses_info"} <= names
    teacher_names = set(ai._declared_tool_names("teacher"))
    assert "decide_pending_drafts" in teacher_names
    assert not {"switch_language", "get_courses_info"} & teacher_names
    big = {"rows": [{"x": "y" * 400} for _ in range(400)]}
    assert len(str(ai.compact_tool_result(big))) <= ai.TOOL_RESULT_CHAR_LIMIT + 500
