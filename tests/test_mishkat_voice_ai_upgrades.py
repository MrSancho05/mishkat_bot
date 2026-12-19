"""
Voice AI agent upgrades: button-to-voice parity across Admin, Ustoz, Talaba
and Ota-ona (Guest stays non-AI), ultra-short commands, FSM escape, direct audio
to Gemini (no transcription echo) + structured memory, saved-script anchoring (zero Russian), slot
defaults, batch / voice confirmation, limits and every new parity tool.

Nothing here talks to Telegram, Google Sheets or Gemini.
"""

import asyncio
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import ai_assistant as ai
from app import database
from app.handlers import ai as ai_handlers
from app.services import ai_extra_actions as extra
from app.services.uz_script import enforce_script, has_foreign_letters
from app.utils import LESSON_DAY_ABBR, today_tashkent


def run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------------
# Fakes
# ----------------------------------------------------------------------


class FakeSent:
    def __init__(self, bot, chat_id, text, markup, message_id):
        self.bot = bot
        self.chat = SimpleNamespace(id=chat_id)
        self.text = text
        self.reply_markup = markup
        self.message_id = message_id
        self.deleted = False

    async def edit_text(self, text, **_kw):
        self.text = text
        self.bot.log.append(("edit", self.message_id, text))
        return self

    async def edit_reply_markup(self, reply_markup=None, **_kw):
        self.reply_markup = reply_markup
        return self

    async def delete(self):
        self.deleted = True
        return True


class FakeBot:
    def __init__(self):
        self.sent: list[FakeSent] = []
        self.log: list[tuple] = []
        self.card_edits: dict[int, str] = {}

    async def send_message(self, chat_id, text, reply_markup=None, **_kw):
        msg = FakeSent(self, int(chat_id), str(text), reply_markup, len(self.sent) + 1)
        self.sent.append(msg)
        self.log.append(("send", msg.message_id, str(text)))
        return msg

    async def edit_message_text(self, text, chat_id=None, message_id=None, **_kw):
        self.card_edits[int(message_id)] = str(text)
        return True

    async def send_chat_action(self, *_a, **_kw):
        return True

    async def download(self, _file, destination):
        destination.write(b"OggS-fake-voice")
        return destination

    async def get_me(self):
        return SimpleNamespace(username="mishkat_test_bot")

    def texts(self):
        return [m.text for m in self.sent]


class FakeMessage:
    def __init__(self, bot, user_id, text=None, voice=None, audio=None, video_note=None, document=None):
        self.bot = bot
        self.from_user = SimpleNamespace(id=user_id, full_name="Test User", username=None)
        self.chat = SimpleNamespace(id=user_id, type="private")
        self.text = text
        self.voice = voice
        self.audio = audio
        self.video_note = video_note
        self.document = document
        self.message_id = 999

    async def answer(self, text, reply_markup=None, **kw):
        return await self.bot.send_message(self.chat.id, text, reply_markup=reply_markup, **kw)

    async def answer_contact(self, **_kw):
        return None


class FakeState:
    def __init__(self, state=None):
        self.state = state
        self.data = {}
        self.cleared = False

    async def get_state(self):
        return self.state

    async def clear(self):
        self.state = None
        self.data = {}
        self.cleared = True

    async def set_state(self, value):
        self.state = value

    async def update_data(self, **kw):
        self.data.update(kw)

    async def get_data(self):
        return dict(self.data)


class FakeCallback:
    def __init__(self, bot, user_id, data, message):
        self.bot = bot
        self.from_user = SimpleNamespace(id=user_id, full_name="Test User", username=None)
        self.data = data
        self.message = message
        self.answers = []

    async def answer(self, text=None, show_alert=False, **_kw):
        self.answers.append((text, show_alert))
        return True


def _voice(duration=4, size=6000):
    return SimpleNamespace(file_unique_id="v1", duration=duration, file_size=size, mime_type="audio/ogg")


def _setup(monkeypatch, role="teacher"):
    run(database.init_db())
    ai._memory.clear()
    ai._last_group.clear()
    ai._user_locks.clear()
    ai._last_request_at.clear()
    monkeypatch.setattr(ai, "RATE_LIMIT_SECONDS", 0.0)
    monkeypatch.setattr(ai_handlers, "AI_ENABLED", True)

    async def fake_role(_uid):
        return role

    monkeypatch.setattr(ai, "resolve_ai_role", fake_role)


def _today_abbr():
    return LESSON_DAY_ABBR[today_tashkent().weekday()]


def _other_abbr():
    return LESSON_DAY_ABBR[(today_tashkent().weekday() + 3) % 7]


# ----------------------------------------------------------------------
# 1. FSM escape: a voice message mid-flow clears the state and executes
# ----------------------------------------------------------------------


def test_voice_mid_fsm_clears_state_and_sends_audio_directly(monkeypatch):
    _setup(monkeypatch, "teacher")
    calls = {}

    async def fake_ask(**kw):
        calls["ask"] = kw
        return ai.AiReply(
            "Yo‘qlama tayyor, tasdiqlang.",
            [{"draft_id": "d-escape", "action": "attendance", "payload": {
                "group": "Kids 2", "date_dmy": "10.12.2026", "date": "2026-12-10", "session": None,
                "already_marked": False, "date_status": "present", "marks": {"S1": "✅"},
                "names": {"S1": "Ali Valiyev"}}}],
            "latn",
        )

    monkeypatch.setattr(ai, "ask", fake_ask)
    bot = FakeBot()
    state = FakeState("ProfileEditStates:entering_full_name")
    msg = FakeMessage(bot, 501, voice=_voice())
    run(ai_handlers.ai_media_message(msg, state))

    assert state.cleared is True and state.state is None
    # The audio itself goes to Gemini: no local transcript, no echo message.
    assert calls["ask"]["audio"] == b"OggS-fake-voice"
    assert calls["ask"]["audio_mime"] == "audio/ogg"
    assert calls["ask"]["text"] == ""
    texts = [t for (_k, _i, t) in bot.log]
    assert not any("Eshitdim" in t or "Эшитдим" in t for t in texts)
    assert any("Yo‘qlama" in t and "(qoralama)" in t for t in bot.texts())


def test_guest_voice_falls_through_untouched(monkeypatch):
    from aiogram.dispatcher.event.bases import SkipHandler

    _setup(monkeypatch, None)
    state = FakeState("GuestLeadStates:entering_full_name")
    with pytest.raises(SkipHandler):
        run(ai_handlers.ai_media_message(FakeMessage(FakeBot(), 9, voice=_voice()), state))
    assert state.state == "GuestLeadStates:entering_full_name"


def test_media_kinds_and_dynamic_mime():
    bot = FakeBot()
    audio = SimpleNamespace(file_unique_id="a", duration=5, file_size=10, mime_type="audio/x-m4a", file_name="x.m4a")
    assert ai_handlers.media_info(FakeMessage(bot, 1, audio=audio))["mime"] == "audio/mp4"
    vnote = SimpleNamespace(file_unique_id="n", duration=7, file_size=10)
    info = ai_handlers.media_info(FakeMessage(bot, 1, video_note=vnote))
    assert info["kind"] == "video_note" and info["mime"] == "video/mp4"
    doc = SimpleNamespace(file_unique_id="d", file_size=10, mime_type="application/octet-stream", file_name="cmd.opus")
    msg = FakeMessage(bot, 1, document=doc)
    assert ai_handlers.is_audio_document(msg) and ai_handlers.media_info(msg)["mime"] == "audio/ogg"
    pdf = SimpleNamespace(file_unique_id="p", file_size=10, mime_type="application/pdf", file_name="a.pdf")
    assert ai_handlers.media_info(FakeMessage(bot, 1, document=pdf)) is None


def test_media_router_runs_before_every_fsm_router():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    first = src.index("dp.include_router(ai_media_router)")
    assert first < src.index("dp.include_router(start_router)")
    assert src.index("dp.include_router(ai_router)") > src.index("dp.include_router(groups_info_router)")


def test_text_only_fsm_steps_filter_on_text():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app" / "handlers"
    bare = []
    for path in root.glob("*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.fullmatch(r"@router\.message\([A-Za-z]+States\.(entering|editing)_[a-z_]+\)", line.strip()):
                bare.append(f"{path.name}: {line.strip()}")
    assert bare == []


def test_media_over_35_seconds_gets_clean_retry_prompt(monkeypatch):
    _setup(monkeypatch, "admin")
    asked = []

    async def fake_ask(**kw):
        asked.append(kw)
        return ai.AiReply("x")

    monkeypatch.setattr(ai, "ask", fake_ask)
    bot = FakeBot()
    run(ai_handlers.ai_media_message(FakeMessage(bot, 502, voice=_voice(duration=36)), FakeState()))
    assert asked == []
    assert "35 soniyadan oshmasin" in bot.texts()[-1]


def test_media_turn_timeout_gets_clean_retry_prompt(monkeypatch):
    _setup(monkeypatch, "teacher")
    monkeypatch.setattr(ai, "MEDIA_TURN_TIMEOUT_SECONDS", 0.05)

    async def slow_ask(**_kw):
        await asyncio.sleep(1)
        return ai.AiReply("x")

    monkeypatch.setattr(ai, "ask", slow_ask)
    bot = FakeBot()
    run(ai_handlers.ai_media_message(FakeMessage(bot, 503, voice=_voice()), FakeState()))
    assert any("qisqaroq" in t for (_k, _i, t) in bot.log)


# ----------------------------------------------------------------------
# 2. No echo, history storage, Latin / Cyrillic anchoring, zero Russian
# ----------------------------------------------------------------------


def _fake_generate_factory(reply_text):
    async def fake_generate(contents, ctx):
        part = SimpleNamespace(text=reply_text, thought=False)
        return SimpleNamespace(
            function_calls=[],
            candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))],
        )

    return fake_generate


def test_history_stores_real_transcript_and_reply_in_saved_cyrillic(monkeypatch):
    _setup(monkeypatch, "teacher")
    monkeypatch.setattr(ai, "AI_ENABLED", True)
    monkeypatch.setattr(ai, "_generate", _fake_generate_factory("Пожалуйста, Kids 2 yo'qlamasi tayyor."))
    reply = run(ai.ask(user_id=601, role="teacher", actor_name="U", lang_hint="cyrl", text="Kids 2 hamma keldi"))
    assert reply.lang == "cyrl"
    assert not re.search(r"[A-Za-z]", reply.text)
    assert not re.search(r"[ыщьЫЩЬ]", reply.text)
    assert "Пожалуйста" not in reply.text and "Илтимос" in reply.text
    history = ai._history(601)
    assert history[-1][0] == "Kids 2 hamma keldi"
    assert history[-1][0] != "[ovozli xabar]" and "[qoralama yaratildi]" not in history[-1][1]


def test_latin_user_gets_latin_even_for_cyrillic_input(monkeypatch):
    _setup(monkeypatch, "admin")
    monkeypatch.setattr(ai, "AI_ENABLED", True)
    monkeypatch.setattr(ai, "_generate", _fake_generate_factory("Ҳаммаси тайёр, группа Кидс 2."))
    reply = run(ai.ask(user_id=602, role="admin", actor_name="A", lang_hint="latn", text="Кидс 2 ҳамма келди"))
    assert reply.lang == "latn"
    assert not has_foreign_letters(reply.text, "latn")
    assert "guruh" in reply.text and "Hammasi tayyor" in reply.text


def test_draft_summary_lands_in_memory_for_follow_ups():
    drafts = [{"action": "attendance", "payload": {
        "group": "Kids 2", "date_dmy": "10.12.2026", "marks": {"S1": "✅", "S2": "❌"},
        "names": {"S1": "Ali", "S2": "Vali"}}}]
    line = ai.summarize_drafts(drafts)
    assert line.startswith("[qoralama: attendance Kids 2") and "Vali" in line


def test_uz_script_round_trip_and_letters():
    cyr = enforce_script("O‘quvchi G‘ani to‘lov qildi, ertaga dars yo‘q", "cyrl")
    assert cyr == "Ўқувчи Ғани тўлов қилди, эртага дарс йўқ"
    assert enforce_script(cyr, "latn") == "O‘quvchi G‘ani to‘lov qildi, ertaga dars yo‘q"
    assert enforce_script("Mishkat NTM Ma'muriyati", "cyrl") == "Мишкат НТМ Маъмурияти"
    # URLs, @usernames and IDs are never transliterated.
    assert "https://t.me/x" in enforce_script("Havola https://t.me/x @admin_bot T-0012", "cyrl")
    assert "T-0012" in enforce_script("ID T-0012", "cyrl")


def test_prompt_rules_numbered_1_to_12_with_signatures():
    ctx = ai.ToolContext(1, "teacher", "latn", "Ustoz")
    prompt = ai._system_prompt(ctx)
    numbers = [int(n) for n in re.findall(r"\n(\d+)\. ", prompt)]
    assert numbers == list(range(1, 13))
    assert "Mishkat NTM Ma’muriyati" in prompt and "NEVER answer in Russian" in prompt
    cyr_prompt = ai._system_prompt(ai.ToolContext(1, "parent", "cyrl", "Ота"))
    assert "Мишкат НТМ Маъмурияти" in cyr_prompt and "ў қ ғ ҳ" in cyr_prompt


def test_voice_reply_in_saved_script_without_echo(monkeypatch):
    _setup(monkeypatch, "parent")

    async def fake_lang(_uid):
        return "cyrl"

    monkeypatch.setattr(ai_handlers, "get_user_lang", fake_lang)
    seen = {}

    async def fake_ask(**kw):
        seen.update(kw)
        return ai.AiReply("Мана тўловларингиз.", lang="cyrl")

    monkeypatch.setattr(ai, "ask", fake_ask)
    bot = FakeBot()
    run(ai_handlers.ai_media_message(FakeMessage(bot, 604, voice=_voice()), FakeState()))
    assert seen["lang_hint"] == "cyrl"
    log = [t for (_k, _i, t) in bot.log]
    assert "Мана тўловларингиз." in log
    assert not any("Эшитдим" in t or "Eshitdim" in t for t in log)


# ----------------------------------------------------------------------
# 3. Slot defaults: "Hamma keldi" with 1 group / 1 lesson today
# ----------------------------------------------------------------------


class _AttSheets:
    def get_group_lesson_dates_categorized(self, name, today, lang):
        return {"today_lessons": [{"session": None, "is_marked": False, "is_cancelled": False}], "past_lessons": []}

    def classify_lesson_date(self, name, day, session=None):
        return {"status": "present"}


def _roster(group):
    return [
        {"Talaba_ID": f"{group}-1", "F.I.O.": "Ali Valiyev", "Guruh": group, "Status": "O'qiyapti"},
        {"Talaba_ID": f"{group}-2", "F.I.O.": "Vali Aliyev", "Guruh": group, "Status": "O'qiyapti"},
    ]


def _ctx(role, groups, students, user_id=700):
    ctx = ai.ToolContext(user_id, role, "latn", "U")
    ctx._groups = groups
    ctx._students = students
    return ctx


def test_hamma_keldi_defaults_to_teachers_single_group(monkeypatch):
    _setup(monkeypatch, "teacher")
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: _AttSheets())
    group = {"Guruh_Nomi": "Kids 2", "Dars_Kunlari": _other_abbr(), "Dars_Vaqti": "14:00"}
    ctx = _ctx("teacher", [group], _roster("Kids 2"))
    result = run(ai.tool_prepare_attendance(ctx))
    assert result.get("draft_created") is True
    payload = ctx.drafts[-1]["payload"]
    assert payload["group"] == "Kids 2" and set(payload["marks"].values()) == {"✅"}
    assert ai.last_group(ctx.user_id) == "Kids 2"


def test_hamma_keldi_defaults_to_the_only_lesson_today(monkeypatch):
    _setup(monkeypatch, "admin")
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: _AttSheets())
    today_group = {"Guruh_Nomi": "IELTS 1", "Dars_Kunlari": _today_abbr(), "Dars_Vaqti": "Kelishilgan vaqtda"}
    other = {"Guruh_Nomi": "Kids 2", "Dars_Kunlari": _other_abbr(), "Dars_Vaqti": "14:00"}
    ctx = _ctx("admin", [other, today_group], _roster("IELTS 1") + _roster("Kids 2"), user_id=701)
    result = run(ai.tool_prepare_attendance(ctx, absent=["Vali"]))
    assert result.get("draft_created") is True
    payload = ctx.drafts[-1]["payload"]
    assert payload["group"] == "IELTS 1"
    assert payload["marks"]["IELTS 1-2"] == "❌" and payload["marks"]["IELTS 1-1"] == "✅"


def test_group_default_falls_back_to_memory_then_asks(monkeypatch):
    _setup(monkeypatch, "admin")
    g1 = {"Guruh_Nomi": "Kids 2", "Dars_Kunlari": _other_abbr()}
    g2 = {"Guruh_Nomi": "IELTS 1", "Dars_Kunlari": _other_abbr()}
    ctx = _ctx("admin", [g1, g2], [], user_id=702)
    grp, err = run(ai._match_group_or_default(ctx, ""))
    assert grp is None and err["error"] == "group_required" and err["ask"] == "Qaysi guruh?"
    ai.remember_group(702, "Kids 2")
    grp, err = run(ai._match_group_or_default(ctx, ""))
    assert grp["Guruh_Nomi"] == "Kids 2" and err == {"defaulted_from": "last_mentioned"}


# ----------------------------------------------------------------------
# 4. Batch confirm, voice "Tasdiq" / "Bekor", limits
# ----------------------------------------------------------------------


def _make_drafts(user_id, n=2):
    ctx = ai.ToolContext(user_id, "admin", "latn", "A")
    for i in range(n):
        run(ai._make_draft(ctx, "topic", {"group": "Kids 2", "date": "10.12", "date_full": f"1{i}.12.2026",
                                          "topic": f"Mavzu {i}", "plan": ""}))
    return ctx


def test_two_drafts_get_batch_keyboard_and_confirm_all(monkeypatch):
    _setup(monkeypatch, "admin")
    executed = []

    async def fake_execute(bot, actor_id, actor_name, draft, lang):
        executed.append(draft["draft_id"])
        return "✅ Saqlandi"

    monkeypatch.setattr(ai, "execute_draft", fake_execute)
    ctx = _make_drafts(801)
    bot = FakeBot()
    msg = FakeMessage(bot, 801, text="x")
    reply = ai.AiReply("Ikki karta tayyor.", ctx.drafts, "latn")
    run(ai_handlers.deliver_reply(msg, FakeState(), "admin", reply, None))
    batch_msg = bot.sent[-1]
    buttons = [b for row in batch_msg.reply_markup.inline_keyboard for b in row]
    assert buttons[0].text == "✅ Hammasini tasdiqlash (2 ta)"
    assert buttons[1].text == "❌ Hammasini bekor qilish"
    assert buttons[0].callback_data.startswith("ai_mk_all:")
    # Individual buttons stay on every card.
    for card in bot.sent[1:3]:
        assert [b.callback_data.split(":")[0] for b in card.reply_markup.inline_keyboard[0]] == ["ai_mk_confirm", "ai_mk_cancel"]

    cb = FakeCallback(bot, 801, buttons[0].callback_data, batch_msg)
    run(ai_handlers.cb_ai_batch_decision(cb))
    assert sorted(executed) == sorted(d["draft_id"] for d in ctx.drafts)
    assert "Bajarildi: <b>2</b>" in batch_msg.text
    assert len(bot.card_edits) == 2  # each card shows its own outcome
    # Second press: nothing left.
    cb2 = FakeCallback(bot, 801, buttons[0].callback_data, batch_msg)
    run(ai_handlers.cb_ai_batch_decision(cb2))
    assert cb2.answers[-1][1] is True


def test_cancel_all_batch(monkeypatch):
    _setup(monkeypatch, "admin")
    ctx = _make_drafts(802)
    bot = FakeBot()
    run(ai_handlers.deliver_reply(FakeMessage(bot, 802), FakeState(), "admin", ai.AiReply("", ctx.drafts, "latn"), None))
    batch_msg = bot.sent[-1]
    cancel_cb = batch_msg.reply_markup.inline_keyboard[1][0].callback_data
    run(ai_handlers.cb_ai_batch_decision(FakeCallback(bot, 802, cancel_cb, batch_msg)))
    assert "2 ta qoralama bekor qilindi" in batch_msg.text
    assert run(database.get_latest_pending_ai_draft(802)) is None


def test_voice_tasdiq_confirms_latest_pending_draft(monkeypatch):
    _setup(monkeypatch, "teacher")
    executed = []

    async def fake_execute(bot, actor_id, actor_name, draft, lang):
        executed.append(draft["draft_id"])
        return "✅ Yo‘qlama saqlandi"

    async def fake_ask(**kw):
        # Gemini heard "Tasdiq" and called decide_pending_drafts(decision='confirm').
        assert kw["audio"] == b"OggS-fake-voice"
        return ai.AiReply("", lang="latn", pending_decision={"confirm": True, "all": False})

    monkeypatch.setattr(ai, "execute_draft", fake_execute)
    monkeypatch.setattr(ai, "ask", fake_ask)
    ctx = _make_drafts(803, n=1)
    bot = FakeBot()
    run(ai_handlers.ai_media_message(FakeMessage(bot, 803, voice=_voice()), FakeState()))
    assert executed == [ctx.drafts[0]["draft_id"]]
    assert "✅ Yo‘qlama saqlandi" in bot.texts()[-1]


def test_voice_bekor_cancels_and_plain_ha_without_draft_goes_to_ai(monkeypatch):
    _setup(monkeypatch, "admin")
    _make_drafts(804, n=1)
    bot = FakeBot()
    handled = run(ai_handlers.handle_quick_command(FakeMessage(bot, 804), FakeState(), "admin", "latn", "Bekor"))
    assert handled and "Bekor qilindi" in bot.texts()[-1]
    assert run(database.get_latest_pending_ai_draft(804)) is None
    assert run(ai_handlers.handle_quick_command(FakeMessage(bot, 804), FakeState(), "admin", "latn", "Ha")) is False
    assert run(ai_handlers.handle_quick_command(FakeMessage(bot, 804), FakeState(), "admin", "latn", "Tasdiq")) is True
    assert "qoralama yo‘q" in bot.texts()[-1]


def test_quick_command_parser_latin_and_cyrillic():
    assert ai.parse_quick_command("Tasdiq") == "confirm"
    assert ai.parse_quick_command("Тасдиқ!") == "confirm"
    assert ai.parse_quick_command("Ha") == "confirm"
    assert ai.parse_quick_command("Yo‘q") == "cancel"
    assert ai.parse_quick_command("Бекор") == "cancel"
    assert ai.parse_quick_command("Hammasini tasdiqla") == "confirm_all"
    assert ai.parse_quick_command("Kirill") == "cyrl"
    assert ai.parse_quick_command("Лотин") == "latn"
    assert ai.parse_quick_command("Kids 2 hamma keldi") is None


def test_kirill_switches_script_locally(monkeypatch):
    _setup(monkeypatch, "student")
    run(database.upsert_user(805, role="student", full_name="Ali", lang="latn"))
    bot = FakeBot()
    assert run(ai_handlers.handle_quick_command(FakeMessage(bot, 805), FakeState(), "student", "latn", "Kirill"))
    assert run(database.get_user_lang(805)) == "cyrl"
    assert "Кирилл" in bot.texts()[-1]


def test_limits_and_queue_instead_of_drop(monkeypatch):
    assert ai.RATE_LIMIT_SECONDS == 1.0
    assert ai.MAX_OUTPUT_TOKENS == 1200 and ai.MAX_TOOL_ROUNDS == 8
    assert ai.MAX_MEDIA_SECONDS == 35
    monkeypatch.setattr(ai, "RATE_LIMIT_SECONDS", 0.05)
    ai._user_locks.clear()
    ai._last_request_at.clear()
    order = []

    async def turn(tag):
        async with ai.user_turn(806):
            order.append((tag, asyncio.get_running_loop().time()))

    async def both():
        await asyncio.gather(turn("a"), turn("b"))

    run(both())
    assert [t for t, _ in order] == ["a", "b"]  # both ran, none dropped
    assert order[1][1] - order[0][1] >= 0.045


def test_tool_results_are_summarized():
    big = {"debtors": [{"id": i, "name": "x" * 20} for i in range(500)]}
    out = ai.compact_tool_result(big)
    assert len(out["debtors"]) == ai.TOOL_LIST_ITEM_LIMIT + 1
    assert "more (total 500)" in out["debtors"][-1]


# ----------------------------------------------------------------------
# 5. New parity tools: permissions + execution
# ----------------------------------------------------------------------


# 👨‍🏫 Ustoz keeps only the 4 core domains (yo'qlama / mavzu / vazifa / to'lov).
NEW_TOOLS = {
    "prepare_add_student": {"admin"},
    "prepare_cancel_today_lesson": {"admin", "teacher"},
    "prepare_extra_lesson": {"admin", "teacher"},
    "prepare_group_settings": {"admin"},
    "prepare_mark_legacy_paid": {"admin"},
    "prepare_remind_all_debtors": {"admin"},
    "list_pending_requests": {"admin"},
    "prepare_request_decision": {"admin"},
    "prepare_role_toggle": {"admin", "student", "parent"},
    "prepare_year_rollover": {"admin"},
    "today_report": {"admin"},
    "prepare_edit_own_profile": {"admin", "student", "parent"},
    "get_courses_info": {"admin", "student", "parent"},
}


def test_new_tool_role_matrix_and_guest_never_ai():
    for name, roles in NEW_TOOLS.items():
        assert ai.TOOLS[name][0] == roles, name
    assert "guest" not in ai.AI_ROLES
    for spec in ai.TOOLS.values():
        assert "guest" not in spec[0]


@pytest.mark.parametrize(
    "role,tool",
    [
        ("teacher", "prepare_group_settings"),
        ("teacher", "prepare_mark_legacy_paid"),
        ("teacher", "prepare_year_rollover"),
        ("teacher", "today_report"),
        ("student", "prepare_add_student"),
        ("parent", "prepare_cancel_today_lesson"),
        ("student", "prepare_remind_all_debtors"),
        ("parent", "prepare_request_decision"),
    ],
)
def test_role_lock_is_enforced_in_python(role, tool):
    result = run(ai.dispatch_tool(ai.ToolContext(1, role, "latn", "U"), tool, {}))
    assert result == {"error": "tool_not_allowed_for_role", "role": role}


def test_executor_refuses_admin_action_for_teacher(monkeypatch):
    async def teacher_role(_uid):
        return "teacher"

    monkeypatch.setattr(ai, "resolve_ai_role", teacher_role)
    for action in ("group_setting", "legacy_paid", "year_rollover", "add_student"):
        out = run(ai._execute_draft_inner(None, 5, "T", {"action": action, "payload": {"group": ""}}, "latn"))
        assert "ruxsatingiz yo‘q" in out, action


def test_add_student_admin_flow(monkeypatch):
    _setup(monkeypatch, "admin")
    calls = {}

    class Sheets:
        async def a_get_active_cycle_elapsed_info(self, group):
            return {"past_dates_count": 3, "cycle_title": "DEKABR"}

        async def a_add_student(self, **kw):
            calls["add"] = kw
            return {"Talaba_ID": "T-0099"}

        async def a_enroll_student_in_active_cycle(self, group, sid, name, mode):
            calls["enroll"] = (group, sid, name, mode)
            return {"mode": mode, "past_dates_count": 3, "marked": 3}

    sheets = Sheets()
    monkeypatch.setattr(ai, "get_sheets_manager", lambda: sheets)
    import app.sheets as sheets_mod
    import app.handlers.students as students_mod
    import app.scheduler as scheduler_mod
    import app.debt_view as debt_view

    monkeypatch.setattr(sheets_mod, "get_sheets_manager", lambda: sheets)
    monkeypatch.setattr(students_mod, "_ensure_extended_student_headers_sync", lambda: None)
    monkeypatch.setattr(scheduler_mod, "schedule_group_initial_notice", lambda bot, g: calls.setdefault("notice", g))

    async def fee(_s, _g):
        return 500000

    monkeypatch.setattr(debt_view, "get_group_monthly_fee", fee)
    ctx = _ctx("admin", [{"Guruh_Nomi": "Kids 2"}], [], user_id=1)
    first = run(ai.tool_prepare_add_student(ctx, student_name="Ali Valiyev", group="Kids 2"))
    assert first["error"] == "enroll_mode_required" and first["past_lessons"] == 3
    made = run(ai.tool_prepare_add_student(ctx, student_name="Ali Valiyev", group="Kids 2",
                                          parent_phone="90 123 45 67", enroll_mode="oy boshidan"))
    assert made["draft_created"] and ctx.drafts[-1]["payload"]["enroll_mode"] == "full"
    out = run(extra.exec_add_student(FakeBot(), 1, "Admin", ctx.drafts[-1]["payload"], "latn"))
    assert calls["add"]["full_name"] == "Ali Valiyev" and calls["add"]["parent_phone"] == "+998901234567"
    assert calls["enroll"] == ("Kids 2", "T-0099", "Ali Valiyev", "full")
    assert calls["notice"] == "Kids 2" and "T-0099" in out and "start=stu_T-0099" in out


def test_add_student_teacher_gets_invite_link_only():
    ctx = _ctx("teacher", [{"Guruh_Nomi": "Kids 2"}], [], user_id=7)
    ctx.bot = FakeBot()
    out = run(ai.tool_prepare_add_student(ctx, student_name="Ali Valiyev", group="Kids 2"))
    assert "start=join_" in out["student_invite_link"] and ctx.drafts == []


def test_cancel_today_tool_and_executor(monkeypatch):
    _setup(monkeypatch, "teacher")
    ctx = _ctx("teacher", [{"Guruh_Nomi": "Kids 2", "Dars_Kunlari": _other_abbr()}], [], user_id=901)
    assert run(ai.tool_prepare_cancel_today_lesson(ctx))["error"] == "no_lesson_today"
    ctx = _ctx("teacher", [{"Guruh_Nomi": "Kids 2", "Dars_Kunlari": _today_abbr()}], [], user_id=901)
    assert run(ai.tool_prepare_cancel_today_lesson(ctx))["draft_created"]
    payload = ctx.drafts[-1]["payload"]
    import app.handlers.attendance as att

    seen = {}

    async def can(_uid, group):
        return group == "Kids 2"

    async def fake_exec(bot, uid, name, group, day, session, lang):
        seen["args"] = (group, day, session)
        return {"ok": True, "text": "🚫 Kids 2 — dars qoldirildi"}

    monkeypatch.setattr(att, "_can_manage_group", can)
    monkeypatch.setattr(att, "execute_cancel_today_lesson", fake_exec)
    out = run(extra.exec_cancel_today(FakeBot(), 901, "U", payload, "latn"))
    assert out == "🚫 Kids 2 — dars qoldirildi" and seen["args"][0] == "Kids 2"
    payload_other = dict(payload, group="IELTS 9")
    assert "ruxsatingiz" in run(extra.exec_cancel_today(FakeBot(), 901, "U", payload_other, "latn"))


def test_extra_lesson_tool_and_executor(monkeypatch):
    _setup(monkeypatch, "teacher")
    ctx = _ctx("teacher", [{"Guruh_Nomi": "Kids 2"}], [], user_id=902)
    assert run(ai.tool_prepare_extra_lesson(ctx, date="ertaga"))["error"] == "future_date_not_allowed"
    assert run(ai.tool_prepare_extra_lesson(ctx, date="bugun"))["draft_created"]
    import app.handlers.attendance as att

    async def can(_uid, _g):
        return True

    async def ready(bot, uid, group, day, session=None, allow_extra=False):
        assert allow_extra is True
        return {"status": "extra_added"}

    monkeypatch.setattr(att, "_can_manage_group", can)
    monkeypatch.setattr(att, "ensure_lesson_date_ready", ready)
    out = run(extra.exec_extra_lesson(FakeBot(), 902, "U", ctx.drafts[-1]["payload"], "latn"))
    assert "qo‘shimcha dars qo‘shildi" in out


def test_group_settings_tools_and_executors(monkeypatch):
    _setup(monkeypatch, "admin")
    group = {"Guruh_Nomi": "Kids 2", "Guruh_TG_Chat_ID": "", "Dars_Kunlari": "Du, Chor", "Dars_Vaqti": "14:00",
             "Oylik_Dars_Soni": "12", "Kunlik_Dars_Soni": "1", "Otilgan_Dars_Hisoblagich": "2"}
    ctx = _ctx("admin", [group], [], user_id=1)
    assert run(ai.tool_prepare_group_settings(ctx, group="Kids 2", tg_chat_id="abc"))["error"] == "invalid_chat_id"
    res = run(ai.tool_prepare_group_settings(ctx, group="Kids 2", tg_chat_id="-1001234567890",
                                            start_date="15.12.2026", lessons_per_day=2))
    assert res["fields"] == ["tg_chat_id", "start_date", "lessons_per_day"] and len(ctx.drafts) == 3

    calls = []

    class Sheets:
        async def a_get_group(self, name):
            return dict(group)

        def link_group_tg_chat(self, name, raw):
            calls.append(("link", name, raw))

        async def a_reschedule_active_cycle_start(self, name, picked, today):
            calls.append(("start", picked))
            return {"ok": True, "start_date": picked, "dates": [picked, picked + timedelta(days=2)],
                    "elapsed": 0, "total": 12, "date_strs": ["15.12", "17.12"]}

        def update_group(self, name, fields):
            calls.append(("update", fields))

        def apply_schedule_change(self, name, count, days, time_raw, daily_changed=False):
            calls.append(("rebuild", daily_changed))
            return ["15.12", "17.12"], True

    import app.sheets as sheets_mod
    import app.handlers.groups_info as gi
    import app.scheduler as scheduler_mod

    monkeypatch.setattr(sheets_mod, "get_sheets_manager", lambda: Sheets())

    async def broadcast(*_a, **_kw):
        calls.append(("broadcast", _kw.get("change_items")))
        return 3

    async def start_date(_g):
        return None

    async def resync(*_a):
        calls.append(("resync",))

    monkeypatch.setattr(gi, "_broadcast_group_update", broadcast)
    monkeypatch.setattr(gi, "_current_group_start_date", start_date)
    monkeypatch.setattr(scheduler_mod, "schedule_group_initial_notice", lambda *_a: None)
    monkeypatch.setattr(scheduler_mod, "resync_escalations_after_schedule_change", resync)
    outs = [run(extra.exec_group_settings(FakeBot(), 1, "Admin", d["payload"], "latn")) for d in ctx.drafts]
    assert ("link", "Kids 2", "-1001234567890") in calls
    assert ("update", {"Kunlik_Dars_Soni": "2"}) in calls and ("rebuild", True) in calls and ("resync",) in calls
    assert "-1001234567890" in outs[0] and "15.12.2026" in outs[1] and "1 → <b>2</b>" in outs[2]
    # Not an admin -> refused before touching anything.
    assert "ruxsatingiz" in run(extra.exec_group_settings(FakeBot(), 4242, "X", ctx.drafts[0]["payload"], "latn"))


def test_mark_legacy_paid(monkeypatch):
    _setup(monkeypatch, "admin")
    debt = run(database.add_legacy_debt("T-1", "Sentyabr 2026", 400000, student_name="Ali"))
    from tests.conftest import date_legacy_rows

    date_legacy_rows("T-1")
    ctx = _ctx("admin", [], [], user_id=1)
    assert run(ai.tool_prepare_mark_legacy_paid(ctx, debt_id=f"#{debt['id']}"))["draft_created"]
    notified = []
    import app.handlers.students as students_mod

    async def notify(bot, row):
        notified.append(row["id"])

    monkeypatch.setattr(students_mod, "_notify_legacy_paid", notify)
    out = run(extra.exec_legacy_paid(FakeBot(), 1, "Admin", ctx.drafts[-1]["payload"], "latn"))
    assert "to‘landi" in out and notified == [debt["id"]]
    assert int(run(database.get_legacy_debt(debt["id"]))["is_paid"]) == 1


def test_remind_all_debtors(monkeypatch):
    _setup(monkeypatch, "teacher")
    students = _roster("Kids 2")

    async def debtors(ctx, group=""):
        return {"debtors": [{"id": "Kids 2-1"}, {"id": "Kids 2-2"}]}

    monkeypatch.setattr(ai, "tool_list_debtors", debtors)
    ctx = _ctx("teacher", [{"Guruh_Nomi": "Kids 2"}], students, user_id=903)
    assert run(ai.tool_prepare_remind_all_debtors(ctx))["draft_created"]
    payload = ctx.drafts[-1]["payload"]
    assert payload["student_ids"] == ["Kids 2-1", "Kids 2-2"]
    import app.announcements as ann

    sent = {}

    async def notices(bot, actor_id, actor_name, teacher_name, ids):
        sent["ids"] = ids
        return {"students_notified": 2, "parents_notified": 1}

    monkeypatch.setattr(ann, "send_targeted_debt_notices", notices)
    out = run(extra.exec_remind_all_debtors(FakeBot(), 903, "U", payload, "latn", "Ustoz"))
    assert sent["ids"] == ["Kids 2-1", "Kids 2-2"] and "<b>2</b>" in out


def test_join_request_reject_via_voice_runs_button_handler(monkeypatch):
    _setup(monkeypatch, "admin")
    import app.handlers.start as start_mod

    monkeypatch.setattr(start_mod, "get_sheets_manager", lambda: SimpleNamespace())
    req_id = run(database.create_join_request(4444, None, "Sardor Karimov", "+998901112233", "Kids 2"))
    ctx = _ctx("admin", [{"Guruh_Nomi": "Kids 2"}], [], user_id=1)
    pending = run(ai.tool_list_pending_requests(ctx))
    assert any(r["request_id"] == req_id for r in pending["student_join"])
    assert run(ai.tool_prepare_request_decision(ctx, kind="join", request="Sardor", decision="reject"))["draft_created"]
    payload = ctx.drafts[-1]["payload"]
    assert payload["request_id"] == req_id and payload["decision"] == "reject"
    bot = FakeBot()
    out = run(extra.exec_request_decision(bot, 1, "Admin", payload, "latn"))
    assert "Sardor Karimov" in out
    assert any(m.chat.id == 4444 for m in bot.sent)  # the student was told
    assert run(database.get_join_request(req_id))["status"] == "rejected"


def test_teacher_cannot_decide_role_change():
    ctx = _ctx("teacher", [], [], user_id=7)
    assert run(ai.tool_prepare_request_decision(ctx, kind="role_change", request="#1"))["error"] == "tool_not_allowed_for_role"


def test_main_admin_role_toggle(monkeypatch):
    _setup(monkeypatch, "admin")
    import app.config as config
    import app.handlers.start as start_mod

    ctx = _ctx("admin", [], [], user_id=1)
    monkeypatch.setattr(config, "is_main_admin", lambda uid: False)
    assert run(ai.tool_prepare_role_toggle(ctx, "teacher"))["error"] == "only_main_admin_can_switch_roles"
    monkeypatch.setattr(config, "is_main_admin", lambda uid: int(uid) == 1)
    monkeypatch.setattr(start_mod, "is_main_admin", lambda uid: int(uid) == 1)

    async def welcome(*_a):
        return "Xush kelibsiz"

    monkeypatch.setattr(start_mod, "_welcome_menu_text", welcome)
    monkeypatch.setattr(start_mod, "get_sheets_manager", lambda: SimpleNamespace())
    run(database.upsert_user(1, role="admin", full_name="Admin", lang="latn"))
    assert run(ai.tool_prepare_role_toggle(ctx, "ustoz"))["draft_created"]
    bot = FakeBot()
    out = run(extra.exec_main_role_switch(bot, 1, "Admin", ctx.drafts[-1]["payload"], "latn"))
    assert out and run(database.get_user(1))["active_role"] == "teacher"
    assert any("Xush kelibsiz" in t for t in bot.texts())


def test_year_rollover_and_today_report(monkeypatch):
    _setup(monkeypatch, "admin")
    ctx = _ctx("admin", [], [], user_id=1)
    assert run(ai.tool_prepare_year_rollover(ctx))["draft_created"]
    import app.scheduler as scheduler_mod

    async def rollover(bot, year, notify=True):
        return {"year": year, "created": ["Kids 2_2027"]}

    monkeypatch.setattr(scheduler_mod, "run_year_rollover", rollover)
    monkeypatch.setattr(scheduler_mod, "format_rollover_report", lambda r: f"🗓 {r['year']}: {len(r['created'])} ta")
    out = run(extra.exec_year_rollover(None, 1, "Admin", ctx.drafts[-1]["payload"], "latn"))
    assert out.startswith("🗓 ")

    async def report(lang):
        return "📊 Bugungi hisobot"

    monkeypatch.setattr(extra, "build_today_report_text", report)
    result = run(ai.tool_today_report(ctx))
    assert result["sent_card"] == "today_report" and ctx.info_cards[-1] == "📊 Bugungi hisobot"


def test_edit_own_profile_for_student_parent_teacher(monkeypatch):
    _setup(monkeypatch, "student")
    for role in ("student", "parent", "teacher"):
        ctx = _ctx(role, [], [], user_id=950)
        assert run(ai.tool_prepare_edit_own_profile(ctx, "phone", "123"))["error"] == "invalid_phone"
        assert run(ai.tool_prepare_edit_own_profile(ctx, "name", "Ali"))["error"] == "full_name_required"
        assert run(ai.tool_prepare_edit_own_profile(ctx, "telefon", "90 123 45 67"))["draft_created"]
        assert ctx.drafts[-1]["payload"] == {"group": "", "field": "phone", "value": "+998901234567"}
    import app.handlers.start as start_mod

    applied = {}

    async def card(uid, username, lang, sheets):
        return ("parent", "card", {"student_ids": ["T-1"], "parent_type": "mother"})

    async def apply_phone(uid, username, full_name, role, meta, phone, sheets):
        applied["phone"] = (uid, role, meta["parent_type"], phone)

    async def apply_name(uid, username, role, meta, name, lang, sheets):
        applied["name"] = (uid, role, name)

    monkeypatch.setattr(start_mod, "_build_profile_card", card)
    monkeypatch.setattr(start_mod, "apply_profile_phone_change", apply_phone)
    monkeypatch.setattr(start_mod, "apply_profile_name_change", apply_name)
    import app.sheets as sheets_mod

    monkeypatch.setattr(sheets_mod, "get_sheets_manager", lambda: SimpleNamespace())
    out = run(extra.exec_profile_edit(None, 950, "Ota", {"field": "phone", "value": "+998901234567"}, "latn"))
    assert applied["phone"] == (950, "parent", "mother", "+998901234567") and "+998901234567" in out
    run(extra.exec_profile_edit(None, 950, "Ota", {"field": "name", "value": "Karim Aliyev"}, "cyrl"))
    assert applied["name"] == (950, "parent", "Karim Aliyev")


def test_courses_info_for_parent_and_student(monkeypatch):
    _setup(monkeypatch, "parent")
    run(database.add_course("IELTS Intensive", price=750000, duration="3 oy"))
    import app.config as config

    monkeypatch.setattr(config, "CENTER_ADDRESS", "Toshkent, Chilonzor 5", raising=False)
    for role, lang in (("parent", "latn"), ("student", "cyrl")):
        ctx = ai.ToolContext(960, role, lang, "U")
        assert run(ai.dispatch_tool(ctx, "get_courses_info", {}))["sent_card"] == "courses_info"
        card = ctx.info_cards[-1]
        assert "IELTS Intensive" in card and "750" in card and "Chilonzor" in card
    assert "Курслар" in ctx.info_cards[-1] and "сўм" in ctx.info_cards[-1]
