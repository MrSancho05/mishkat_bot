"""Phase 3: the Admin-only Mini App — signature, roles, endpoints."""

import asyncio
import hashlib
import hmac
import json
import re
import sys
import time
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import User
from aiohttp.test_utils import TestClient, TestServer

from app import config, database
from app.handlers import hubs
from app.services import delivery, undo
from app.utils import TASHKENT_TZ
from app.webapp import api_home, menu, server
from app.webapp.auth import verify_init_data
from app.webapp.core import finish_running
from tests.test_receipt_direct_and_cheklar_errors import ApiBot
from tests.test_sqlite_first import YEAR, env  # noqa: F401

ADMIN, OTHER, PARENT, KID, TEACHER = 1, 9_990_002, 9_990_003, 9_990_004, 9_990_005
TODAY = date(YEAR, 12, 26)
NOW = datetime(YEAR, 12, 26, 12, 0, tzinfo=TASHKENT_TZ)
TITLE = f"DEKABR {YEAR} (Sikl #1)"


def run(coro):
    return asyncio.run(coro)


def signed(uid, *, token=None, age=0, **extra):
    fields = {
        "auth_date": str(int(time.time()) - age), "query_id": "AAE",
        "user": json.dumps({"id": uid, "first_name": "Ali & Vali", **extra}),
    }
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", (token or config.BOT_TOKEN).encode(), hashlib.sha256).digest()
    return urlencode({**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()})


_ops = iter(range(10**6))


def api(bot, method, path, body=None, *, uid=ADMIN, init=None, op=None):
    async def go():
        async with TestClient(TestServer(server.create_app(bot))) as client:
            raw = signed(uid) if init is None else init
            kwargs = {"headers": {server.HEADER: raw} if raw else {}}
            if method != "GET":
                kwargs["json"] = {**(body or {}), "operation_id": op or f"test-op-{next(_ops)}"}
            response = await client.request(method, path if path.startswith("/app") else server.API + path, **kwargs)
            await finish_running()
            kind = response.headers.get("Content-Type", "")
            data = await response.json() if "json" in kind else await response.read()
            return SimpleNamespace(status=response.status, data=data, headers=response.headers)

    return run(go())


def ok(answer):
    assert answer.status == 200, (answer.status, answer.data)
    return answer.data


@pytest.fixture
def world(env, monkeypatch, tmp_path):  # noqa: F811
    for name, module in list(sys.modules.items()):
        if name.startswith("app") and hasattr(module, "DB_PATH"):
            monkeypatch.setattr(module, "DB_PATH", tmp_path / "bot.db")
    run(database.init_db())
    sm, _g = env()
    sm.ensure_master_sheets()
    for name, module in list(sys.modules.items()):
        if name.startswith("app"):
            for attr, value in (("get_sheets_manager", lambda: sm), ("today_tashkent", lambda: TODAY),
                                ("now_tashkent", lambda: NOW)):
                if hasattr(module, attr):
                    monkeypatch.setattr(module, attr, value)
    monkeypatch.setattr(config, "CARD_OWNER_ID", ADMIN)
    monkeypatch.setattr(asyncio, "sleep", _fast(asyncio.sleep))
    undo._ENTRIES.clear()

    async def seed():
        for uid, role in ((OTHER, "student"), (PARENT, "parent"), (KID, "student"), (TEACHER, "teacher")):
            await database.upsert_user(uid, role=role, roles=[role], full_name=role.title(), lang="latn")
        await database.set_user_lang(ADMIN, "latn")
        await database.reconcile_all_student_debts(sm)

    for sid in ("ST001", "ST002", "ST003"):
        sm.update_student(sid, {"Qarzdor_Oylar": TITLE})
    sm._get_or_create_worksheet(sm.PAYMENT_HISTORY_SHEET, headers=sm.PAYMENT_HISTORY_HEADERS, rows=10, cols=20)
    sm.update_student("ST001", {"Talaba_Chat_ID": str(KID), "Otasi_Chat_ID": str(PARENT), "Talaba_Tel": "+998901112233"})
    run(seed())
    bot = NamedBot()
    return SimpleNamespace(sm=sm, bot=bot)


class NamedBot(ApiBot):
    async def __call__(self, method, request_timeout=None):
        if type(method).__name__ == "GetMe":
            return User(id=42, is_bot=True, first_name="Bot", username="mishkat_test_bot")

        async def send(_bot, m):
            return await super(NamedBot, self).__call__(m, request_timeout)

        return await delivery.DeliveryTrackingRequestMiddleware()(send, self, method)


def _fast(real):
    async def sleep(seconds, result=None):
        return await real(0 if seconds < 5 else seconds, result)

    return sleep


# ----------------------------------------------------------------------
# (7) Access
# ----------------------------------------------------------------------


def test_signature_check():
    good = signed(5)
    assert verify_init_data(good, config.BOT_TOKEN)["id"] == 5
    for bad in (
        "", "garbage", "a=1&hash=", good.replace("Ali", "Bek"), signed(5, token="999:OTHER"), signed(5, age=86_401),
        signed(5, age=-4000), good + "&user=%7B%22id%22%3A1%7D", re.sub("hash=[0-9a-f]+", "hash=" + "0" * 64, good),
    ):
        assert verify_init_data(bad, config.BOT_TOKEN) is None, bad


def every_route():
    fill = {"{id}": "1", "{kind:join|pjoin|role|lead}": "join", "{kind:pdf|csv}": "pdf"}

    def path(raw):
        for key, value in fill.items():
            raw = raw.replace(key, value)
        return raw

    return [("GET", path(p)) for p in server.READS] + [(m, path(p)) for m, p in server.WRITES]


def test_every_endpoint_refuses_strangers_and_other_roles(world):
    for method, path in [*every_route(), ("GET", "/no-such-page")]:
        assert api(world.bot, method, path, init="").status == 401, path
        assert api(world.bot, method, path, init=signed(ADMIN, age=90_000)).status == 401, path
        # user_id and role sent by the client mean nothing
        answer = api(world.bot, method, path + f"?user_id={ADMIN}", {"user_id": ADMIN, "role": "admin"}, uid=PARENT)
        assert answer.status == 403, path
        assert set(answer.data) == {"error"}
    assert not world.bot.calls
    for uid in (KID, TEACHER, OTHER):
        assert api(world.bot, "GET", "/dashboard", uid=uid).status == 403
    assert api(world.bot, "GET", "/me").status == 200


def test_new_admin_gets_in_and_a_removed_one_is_out_at_once(world):
    run(database.add_dynamic_admin(OTHER, "Yangi", added_by=ADMIN))
    assert api(world.bot, "GET", "/me", uid=OTHER).status == 200
    assert api(world.bot, "DELETE", f"/admins/{ADMIN}", uid=OTHER).status == 403
    ok(api(world.bot, "DELETE", f"/admins/{OTHER}"))
    assert api(world.bot, "GET", "/me", uid=OTHER).status == 403


def test_the_button_is_only_for_admins(world, monkeypatch):
    async def today(uid):
        return [b for row in (await hubs.screen_today(uid, "latn"))[1].inline_keyboard for b in row if b.web_app]

    monkeypatch.setattr(config, "WEBAPP_URL", "")
    assert not run(today(ADMIN))
    run(menu.sync_buttons(world.bot))
    assert not world.bot.of("SetChatMenuButton")

    monkeypatch.setattr(config, "WEBAPP_URL", "https://app.example.com/app/")
    assert [b.web_app.url for b in run(today(ADMIN))] == ["https://app.example.com/app/"]
    assert not run(today(TEACHER))
    run(database.add_dynamic_admin(OTHER, "Yangi", added_by=ADMIN))
    run(menu.sync_buttons(world.bot))
    run(menu.sync_buttons(world.bot))  # nothing new: nothing is sent
    calls = world.bot.of("SetChatMenuButton")
    assert {c.chat_id for c in calls} >= {ADMIN, OTHER} and len({c.chat_id for c in calls}) == len(calls)
    assert not {c.chat_id for c in calls} & {None, PARENT, KID, TEACHER}

    world.bot.calls.clear()
    ok(api(world.bot, "DELETE", f"/admins/{OTHER}"))
    assert [(c.chat_id, c.menu_button.type) for c in world.bot.of("SetChatMenuButton")] == [(OTHER, "default")]
    world.bot.calls.clear()
    monkeypatch.setattr(config, "WEBAPP_URL", "")
    run(menu.sync_buttons(world.bot))
    assert {(c.chat_id, c.menu_button.type) for c in world.bot.of("SetChatMenuButton")} >= {(ADMIN, "default")}


def test_no_keyboard_has_a_web_app_button():
    from pathlib import Path

    root = Path(server.__file__).parents[1]
    users = {p.name for p in root.rglob("*.py") if "WebAppInfo" in p.read_text("utf-8")}
    assert users == {"menu.py"}
    globally = [p for p in root.rglob("*.py") if re.search(r"set_chat_menu_button\((?!chat_id=)", p.read_text("utf-8"))]
    assert not globally


def test_off_without_url_and_a_taken_port_does_not_stop_the_bot(world, monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_URL", "")
    assert run(server.start(world.bot)) is None

    async def twice():
        monkeypatch.setattr(config, "WEBAPP_URL", "https://app.example.com/app/")
        monkeypatch.setattr(config, "WEBAPP_PORT", 18_088)
        first = await server.start(world.bot)
        second = await server.start(world.bot)
        await server.stop(first)
        return first, second

    first, second = run(twice())
    assert first is not None and second is None


def test_page_and_its_files(world):
    page = api(world.bot, "GET", "/app/", init="")
    assert page.status == 200 and b"telegram-web-app.js" in page.data
    assert "script-src 'self' https://telegram.org" in page.headers["Content-Security-Policy"]
    for name in ("app.css", "ui.js", "app.js"):
        assert api(world.bot, "GET", f"/app/{name}", init="").status == 200
    for name in ("server.py", "..", "missing.js"):
        assert api(world.bot, "GET", f"/app/{name}", init="").status == 404


# ----------------------------------------------------------------------
# One tap = one change
# ----------------------------------------------------------------------


def test_the_same_operation_is_done_once(world):
    first = api(world.bot, "POST", "/courses", {"name": "Nemis tili", "price": "425000"}, op="same-op-1")
    again = api(world.bot, "POST", "/courses", {"name": "Nemis tili", "price": "425000"}, op="same-op-1")
    assert ok(first) == ok(again)
    names = [c["name"] for c in ok(api(world.bot, "GET", "/courses"))["items"]]
    assert names.count("Nemis tili") == 1
    assert ok(api(world.bot, "GET", "/op/same-op-1"))["ok"]
    assert api(world.bot, "GET", "/op/unknown-op-1").status == 404
    assert api(world.bot, "POST", "/courses", {"name": "X"}, op="!").status == 400


# ----------------------------------------------------------------------
# (8) Endpoints
# ----------------------------------------------------------------------


def test_dashboard_search_and_sync(world):
    data = ok(api(world.bot, "GET", "/dashboard"))
    assert data["debtors"] == 3 and data["debt_total"] > 0 and data["sync"]["state"]
    assert {"lessons", "receipts", "requests"} <= set(data)
    found = ok(api(world.bot, "GET", "/search?q=st001"))
    assert [s["id"] for s in found["students"]] == ["ST001"]
    assert [s["id"] for s in ok(api(world.bot, "GET", "/search?q=1112233"))["students"]] == ["ST001"]
    assert ok(api(world.bot, "GET", "/search?q=Кидс"))["groups"] == ["Kids"]
    assert "sync" in ok(api(world.bot, "POST", "/sync/retry"))


def test_debtors_by_group_pdf_and_reminder(world):
    data = ok(api(world.bot, "GET", "/debtors"))
    group = data["groups"][0]
    assert group["name"] == "Kids" and group["count"] == 3 == len(group["people"])
    assert group["people"][0]["months"]
    ok(api(world.bot, "POST", "/debtors/pdf", {"group": group["key"]}))
    ok(api(world.bot, "POST", "/debtors/pdf"))
    documents = world.bot.of("SendDocument")
    assert len(documents) == 2 and {d.chat_id for d in documents} == {ADMIN}
    assert documents[0].document.data.startswith(b"%PDF")
    sent = ok(api(world.bot, "POST", "/debtors/remind", {"students": ["ST001"]}))
    assert sent["sent"] == 2 and {m.chat_id for m in world.bot.of("SendMessage")} >= {KID, PARENT}


def test_payment_history_and_undo(world):
    form = ok(api(world.bot, "GET", "/payments/form?student=ST002"))
    assert form["total"] == 425_000 and len(form["items"]) == 1
    assert api(world.bot, "POST", "/payments", {"student": "ST002", "amount": 9_000_000}).status == 400
    paid = ok(api(world.bot, "POST", "/payments", {"student": "ST002", "amount": "200 000"}))
    assert ok(api(world.bot, "GET", "/payments/form?student=ST002"))["total"] == 225_000
    history = ok(api(world.bot, "GET", "/payments/history?q=talaba st002"))
    assert history["items"][0]["amount"] == 200_000 and history["undo"][0]["token"] == paid["undo"]
    ok(api(world.bot, "POST", "/undo", {"token": paid["undo"]}))
    assert ok(api(world.bot, "GET", "/payments/form?student=ST002"))["total"] == 425_000


def _receipt():
    async def go():
        from app.services import debt_queue

        items = (await debt_queue.load_queue("Kids", "ST001"))["items"]
        return await database.create_payment_receipt(
            "ST001", 425_000, student_name="Talaba ST001", group_name="Kids", receipt_file_id="F1", receipt_file_type="photo",
            target_items=[{"key": i["key"], "label": i["label"], "due": i["due"]} for i in items],
            submitted_by=PARENT, submitted_by_name="Ota",
        )

    row = run(go())
    return row["id"] if isinstance(row, dict) else row


def test_receipt_queue_amount_and_decision(world, monkeypatch):
    from app.services import receipt_ocr

    rid = _receipt()
    item = ok(api(world.bot, "GET", "/receipts"))["items"][0]
    assert item["id"] == rid and item["amount"] == 425_000 and item["children"][0]["after"] == 0
    assert item["children"][0]["months"]

    monkeypatch.setattr(receipt_ocr, "_download", AsyncMock(return_value=b"\xff\xd8\xffphoto"))
    photo = api(world.bot, "GET", f"/receipts/{rid}/file")
    assert photo.status == 200 and photo.headers["Content-Type"] == "image/jpeg"
    assert photo.headers["Cache-Control"] == "no-store"
    assert api(world.bot, "GET", f"/receipts/{rid}/file", uid=PARENT).status == 403

    changed = ok(api(world.bot, "PUT", f"/receipts/{rid}/amount", {"amount": 200_000}))["receipt"]
    assert changed["amount"] == 200_000 and changed["corrected"] and changed["children"][0]["after"] == 225_000

    # Another Admin sees the queue but cannot decide.
    run(database.add_dynamic_admin(OTHER, "Yangi", added_by=ADMIN))
    assert ok(api(world.bot, "GET", "/receipts", uid=OTHER))["can_decide"] is False
    for method, path in (("POST", "confirm"), ("POST", "reject"), ("PUT", "amount")):
        assert api(world.bot, method, f"/receipts/{rid}/{path}", {"amount": 1000}, uid=OTHER).status == 403
    run(database.remove_dynamic_admin(OTHER)) if hasattr(database, "remove_dynamic_admin") else None

    ok(api(world.bot, "POST", f"/receipts/{rid}/confirm"))
    assert api(world.bot, "POST", f"/receipts/{rid}/confirm").status == 409
    assert ok(api(world.bot, "GET", "/payments/form?student=ST001"))["total"] == 225_000


def test_attendance_with_excused_and_undo(world):
    lessons = ok(api(world.bot, "GET", "/lessons?group=Kids"))["items"]
    day = f"{YEAR}-12-03"
    assert day in [i["date"] for i in lessons]
    url = f"/attendance?group=Kids&date={day}"
    before = ok(api(world.bot, "GET", url))["students"]
    marks = {"ST001": "present", "ST002": "absent", "ST003": "excused"}
    assert api(world.bot, "POST", "/attendance", {"group": "Kids", "date": day, "marks": {"ST001": "present"}}).status == 400
    saved = ok(api(world.bot, "POST", "/attendance", {"group": "Kids", "date": day, "marks": marks}))
    assert {s["id"]: s["mark"] for s in ok(api(world.bot, "GET", url))["students"]} == marks
    token = saved.get("undo") or undo.active(ADMIN, "attendance")[0]["token"]
    ok(api(world.bot, "POST", "/undo", {"token": token}))
    assert ok(api(world.bot, "GET", url))["students"] == before


def test_student_card_edit_and_start_date(world):
    card = ok(api(world.bot, "GET", "/students/ST001"))
    assert card["debt"] == 425_000 and card["start"]["amount"] == 425_000
    ok(api(world.bot, "PUT", "/students/ST001", {"name": "Yangi Ism", "phone": "901234567"}))
    assert api(world.bot, "PUT", "/students/ST001", {"phone": "12"}).status == 400
    assert ok(api(world.bot, "GET", "/students/ST001"))["name"] == "Yangi Ism"

    preview = ok(api(world.bot, "GET", f"/students/ST001/start?date={YEAR}-12-08"))
    assert preview["before"]["amount"] == 425_000 > preview["after"]["amount"]
    assert ok(api(world.bot, "GET", "/students/ST001"))["debt"] == 425_000  # only shown
    ok(api(world.bot, "POST", "/students/ST001/start", {"date": f"{YEAR}-12-08"}))
    assert ok(api(world.bot, "GET", "/students/ST001"))["debt"] == preview["after"]["amount"]
    ok(api(world.bot, "POST", "/students/ST001/start", {}))
    assert ok(api(world.bot, "GET", "/students/ST001"))["debt"] == 425_000


def test_reserve_restore_add_and_transfer(world):
    ok(api(world.bot, "POST", "/students/ST002/reserve"))
    lists = ok(api(world.bot, "GET", "/students?tab=reserve"))
    assert (lists["active"], lists["reserve"], lists["items"][0]["id"]) == (2, 1, "ST002")
    asked = ok(api(world.bot, "GET", "/groups/start-info?group=Kids"))
    if asked["ask"]:
        assert api(world.bot, "POST", "/students/ST002/restore", {"group": "Kids"}).status == 400
    ok(api(world.bot, "POST", "/students/ST002/restore", {"group": "Kids", "mode": "full"}))
    assert ok(api(world.bot, "GET", "/students"))["active"] == 3

    body = {"group": "Kids", "name": "Aziza Karimova", "phone": "", "mode": "full"}
    ok(api(world.bot, "POST", "/students", body))
    assert api(world.bot, "POST", "/students", body).data["reason"] == "twin"
    assert ok(api(world.bot, "GET", "/students?q=aziza"))["items"][0]["group"] == "Kids"

    ok(api(world.bot, "POST", "/groups", {"name": "Arab 1", "days": [1, 3], "time": "10:00", "lessons": 8, "fee": 400000}))
    ok(api(world.bot, "POST", "/students/ST003/transfer", {"group": "Arab 1", "mode": "new"}))
    assert ok(api(world.bot, "GET", "/students/ST003"))["group"] == "Arab 1"


def test_group_edit_sends_one_message(world):
    chat = -100_777
    world.sm.link_group_tg_chat("Kids", chat)
    body = {"group": "Kids", "time": "16:00", "fee": 500000, "name": "Kids A", "announce": True}
    result = ok(api(world.bot, "PUT", "/groups", body))
    assert result["changes"] == 3 and result["group"] == "Kids A"
    group = ok(api(world.bot, "GET", "/groups"))["items"][0]
    assert (group["name"], group["time"], group["fee"], group["students"]) == ("Kids A", "16:00", 500000, 3)
    in_group = [m for m in world.bot.of("SendMessage") if m.chat_id == chat]
    assert len(in_group) == 1 and "16:00" in in_group[0].text and "Kids A" in in_group[0].text

    world.bot.calls.clear()
    ok(api(world.bot, "PUT", "/groups", {"group": "Kids A", "time": "17:00", "announce": False}))
    assert not [m for m in world.bot.of("SendMessage") if m.chat_id == chat]
    assert api(world.bot, "PUT", "/groups", {"group": "Kids A", "time": "99"}).status == 400
    assert ok(api(world.bot, "PUT", "/groups", {"group": "Kids A", "time": "17:00"}))["changes"] == 0
    ok(api(world.bot, "POST", "/groups/freeze", {"group": "Kids A", "freeze": True}))
    assert ok(api(world.bot, "GET", "/groups"))["items"][0]["frozen"]
    assert api(world.bot, "DELETE", "/groups", {"group": "Kids A", "confirm": "Kids"}).status == 400
    ok(api(world.bot, "DELETE", "/groups", {"group": "Kids A", "confirm": "Kids A"}))
    assert ok(api(world.bot, "GET", "/groups"))["items"] == []


def test_teachers_and_homework(world):
    world.sm.add_teacher(full_name="Ustoz Bir", chat_id=TEACHER, teacher_id="U1")
    ok(api(world.bot, "POST", "/teachers/U1/assign", {"group": "Kids"}))
    ok(api(world.bot, "PUT", "/teachers/U1", {"name": "Ustoz Ikki", "phone": "+998901234567"}))
    teacher = ok(api(world.bot, "GET", "/teachers"))["items"][0]
    assert teacher["name"] == "Ustoz Ikki" and teacher["groups"] == ["Kids"]
    assert "start=" in ok(api(world.bot, "POST", "/teachers/invite", {"group": "Kids"}))["link"]
    ok(api(world.bot, "POST", "/homework", {"group": "Kids", "date": f"{YEAR}-12-26", "text": "5-mashq"}))
    world.bot.calls.clear()
    ok(api(world.bot, "POST", "/homework", {"group": "Kids", "date": f"{YEAR}-12-26", "text": "6-mashq", "send": True}))
    assert KID in {m.chat_id for m in world.bot.of("SendMessage")}
    items = ok(api(world.bot, "GET", "/homework?group=Kids"))["items"]
    assert [i["text"] for i in items] == ["6-mashq", "5-mashq"]
    ok(api(world.bot, "DELETE", f"/homework/{items[0]['id']}"))
    ok(api(world.bot, "DELETE", "/teachers/U1"))
    assert ok(api(world.bot, "GET", "/teachers"))["items"] == []


def test_announcement_count_confirmation_and_blocked_details(world):
    world.sm.update_student("ST002", {"Otasi_Chat_ID": str(PARENT)})  # one parent of two children
    body = {"kind": "groups", "groups": ["Kids"], "text": "Ertaga <bayram>"}
    preview = ok(api(world.bot, "POST", "/announce/preview", body))
    assert preview["count"] == 2 and "Ertaga <bayram>" in preview["text"]
    assert not world.bot.of("SendMessage")
    assert api(world.bot, "POST", "/announce/send", {**body, "count": 2}).status == 400
    assert api(world.bot, "POST", "/announce/send", {**body, "count": 9, "confirmed": True}).data["reason"] == "count"
    world.bot.fail = lambda m: (
        TelegramForbiddenError(method=m, message="Forbidden: bot was blocked by the user")
        if getattr(m, "chat_id", None) == PARENT else None
    )
    result = ok(api(world.bot, "POST", "/announce/send", {**body, "count": 2, "confirmed": True}))
    assert (result["sent"], result["total"]) == (1, 2)
    person = result["failed"][0]
    assert person["chat_id"] == PARENT and person["roles"] and person["reason"] and person["children"]
    texts = [m.text for m in world.bot.of("SendMessage", KID)]
    assert len(texts) == 1 and "Ertaga &lt;bayram&gt;" in texts[0]
    blocked = ok(api(world.bot, "GET", "/people?tab=blocked"))["items"]
    assert PARENT in [p["chat_id"] for p in blocked] and blocked[0]["when"]


def test_receipt_announcement_template(world):
    preview = ok(api(world.bot, "POST", "/announce/preview", {"kind": "receipt"}))
    assert preview["count"] and "chek" in preview["text"].lower()
    sent = ok(api(world.bot, "POST", "/announce/send", {"kind": "receipt", "count": preview["count"], "confirmed": True}))
    assert sent["sent"] == preview["count"]


def test_people_requests_and_links(world):
    users = ok(api(world.bot, "GET", "/people"))["items"]
    assert {"student", "parent"} <= {u["kind"] for u in users}
    admins = ok(api(world.bot, "GET", "/people?tab=admins"))["items"]
    assert any(a["me"] for a in admins)
    assert "items" in ok(api(world.bot, "GET", "/people?tab=observers"))
    assert "?start=adm_" in ok(api(world.bot, "POST", "/admins/invite"))["link"]
    assert ok(api(world.bot, "POST", "/observers/invite"))["link"].startswith("https://t.me/")

    found = ok(api(world.bot, "GET", f"/links?q={PARENT}"))
    assert found["items"][0]["chat_id"] == PARENT and found["relations"]
    ok(api(world.bot, "POST", "/students/ST003/links", {"target": PARENT, "relation": "akasi"}))
    link = ok(api(world.bot, "GET", "/students/ST003"))["links"][0]
    ok(api(world.bot, "DELETE", f"/links/{link['id']}"))
    assert not ok(api(world.bot, "GET", "/students/ST003"))["links"]

    run(database.save_lead(OTHER, "Mehmon", "+998901112233", "Ingliz tili")) if hasattr(database, "save_lead") else None
    for item in ok(api(world.bot, "GET", "/requests"))["items"]:
        if item["kind"] == "lead":
            ok(api(world.bot, "POST", f"/requests/lead/{item['id']}", {"decision": "approve"}))
            assert api(world.bot, "POST", f"/requests/lead/{item['id']}", {"decision": "approve"}).status == 409


def test_reports_and_exports(world):
    ok(api(world.bot, "POST", "/payments", {"student": "ST001", "amount": 425000}))
    data = ok(api(world.bot, "GET", "/reports"))
    assert data["plan"] == 3 * 425_000 and data["groups"][0]["students"] == 3 and len(data["months"]) == 6
    world.bot.calls.clear()
    ok(api(world.bot, "POST", "/reports/pdf"))
    ok(api(world.bot, "POST", "/reports/csv", {"month": data["month"]}))
    pdf, table = world.bot.of("SendDocument")
    assert pdf.document.data.startswith(b"%PDF") and table.document.data.startswith(b"\xef\xbb\xbf")
    assert {pdf.chat_id, table.chat_id} == {ADMIN}


def test_settings(world):
    ok(api(world.bot, "GET", "/settings"))
    assert api(world.bot, "POST", "/settings/rollover", {"confirm": "xato"}).status == 400
    assert api(world.bot, "PUT", "/settings/lang", {"lang": "ru"}).status == 400
    ok(api(world.bot, "PUT", "/settings/lang", {"lang": "cyrl"}))
    me = ok(api(world.bot, "GET", "/me"))
    assert me["lang"] == "cyrl" and "texts" in me
    assert not re.search("[A-Za-z]", api(world.bot, "POST", "/courses", {"name": ""}).data["error"])


def test_cyrillic_interface_has_no_latin_letters():
    texts = api_home.interface_texts()
    assert len(texts) > 150
    allowed = re.compile(r"\{\w*\}|PDF|CSV|ID|AI|@username|Excel|Google|Telegram|Mini App|\+998\d+|https?://\S+")
    bad = {k: v for k, v in texts.items() if re.search("[A-Za-z]", allowed.sub("", v))}
    assert not bad
