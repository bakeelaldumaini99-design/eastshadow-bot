import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
from telegram import Update
from telegram.error import NetworkError
from telegram.request import BaseRequest

import bot as app_module
from db import DB

OWNER, MAIN = 900, -1001
PG = os.environ.get("TEST_PG_URL")


class FakeTelegram(BaseRequest):
    """خادم تيليجرام وهمي: المكتبة الحقيقية تعمل كاملة، والردود فقط مصطنعة."""

    def __init__(self):
        self.calls, self.members, self.fail, self.mid = [], set(), {}, 100
        self.bot_admin = {MAIN: "الرئيسية"}

    read_timeout = 5

    async def initialize(self): pass
    async def shutdown(self): pass

    def sent(self, chat=None):
        return [p for m, p in self.calls if m.startswith(("send", "edit")) and (chat is None or p.get("chat_id") == chat)]

    async def do_request(self, url, method, request_data=None, **kw):
        name, p = url.rsplit("/", 1)[1], {}
        if request_data:
            for k, v in request_data.parameters.items():
                p[k] = v
            for k in request_data.multipart_data or {}:
                p.setdefault(k, "FILE")
        self.calls.append((name, p))
        code, res = self.reply(name, p)
        return code, json.dumps({"ok": True, "result": res} if code == 200 else {"ok": False, "error_code": code, "description": res}).encode()

    def reply(self, name, p):
        chat = p.get("chat_id")
        f = self.fail.get((name, chat)) or self.fail.get(name)
        if f:
            if f == "net":
                self.fail.pop(name, None)
                raise NetworkError("down")
            return f
        if name == "getMe":
            return 200, {"id": 77, "is_bot": True, "first_name": "b", "username": "EastShadow_bot"}
        if name == "getChat":
            cid = {"@mideast99": MAIN}.get(chat, chat)
            if cid not in self.bot_admin:
                return 400, "Bad Request: chat not found"
            return 200, {"id": cid, "type": "channel", "title": self.bot_admin[cid], "username": f"ch{abs(cid)}", "accent_color_id": 0,
                         "max_reaction_count": 1, "accepted_gift_types": {k: False for k in (
                             "unlimited_gifts", "limited_gifts", "unique_gifts", "premium_subscription", "gifts_from_channels")}}
        if name == "getChatMember":
            u = {"id": p["user_id"], "is_bot": p["user_id"] == 77, "first_name": "x"}
            if u["id"] == 77:
                rights = ("can_be_edited is_anonymous can_manage_chat can_delete_messages can_manage_video_chats can_restrict_members can_promote_members "
                          "can_change_info can_invite_users can_post_stories can_edit_stories can_delete_stories can_post_messages").split()
                return 200, {"status": "administrator", "user": u, **{r: True for r in rights}}
            return 200, {"status": "member" if (chat, u["id"]) in self.members else "left", "user": u}
        if name == "createChatInviteLink":
            return 200, {"invite_link": "https://t.me/+" + p["name"], "creator": {"id": 1, "is_bot": True, "first_name": "b"},
                         "creates_join_request": False, "is_primary": False, "is_revoked": False}
        if name.startswith(("send", "editMessage")):
            self.mid += 1
            return 200, {"message_id": self.mid, "date": int(time.time()), "chat": {"id": chat, "type": "private"}, "text": p.get("text", "")}
        return 200, True


class World:
    def __init__(self, db):
        self.tg, self.n = FakeTelegram(), 0
        self.app = app_module.build("1:TEST", db, lambda b: b.request(self.tg).get_updates_request(FakeTelegram()))
        self.core, self.db, self.runner = self.app.bot_data["core"], db, self.app.bot_data["runner"]

    async def start(self):
        await self.app.initialize()
        await app_module.on_start(self.app)
        self.tg.calls.clear()

    def u(self, uid):
        return {"id": uid, "is_bot": False, "first_name": f"<ط{uid}>", "username": f"user{uid}"}

    async def push(self, **kw):
        self.n += 1
        before = len(self.tg.calls)
        await self.app.process_update(Update.de_json({"update_id": self.n, **kw}, self.app.bot))
        return self.tg.calls[before:]

    async def say(self, uid, text=None, **kw):
        m = {"message_id": self.n + 1, "date": int(time.time()), "chat": {"id": uid, "type": "private"}, "from": self.u(uid), **kw}
        if text is not None:
            m["text"] = text
            if text.startswith("/"):
                m["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        return await self.push(message=m)

    async def tap(self, uid, data):
        assert len(data.encode()) <= 64
        return await self.push(callback_query={
            "id": "1", "from": self.u(uid), "chat_instance": "1", "data": data,
            "message": {"message_id": 5, "date": int(time.time()), "chat": {"id": uid, "type": "private"}, "text": "x"}})

    async def member(self, uid, join, chat=MAIN, link=None):
        (self.tg.members.add if join else self.tg.members.discard)((chat, uid))
        a, b = ("left", "member") if join else ("member", "left")
        k = {"chat": {"id": chat, "type": "channel", "title": "c"}, "from": self.u(uid), "date": int(time.time()),
             "old_chat_member": {"status": a, "user": self.u(uid)}, "new_chat_member": {"status": b, "user": self.u(uid)}}
        if link:
            k["invite_link"] = {"invite_link": link, "creator": self.u(1), "creates_join_request": False, "is_primary": False, "is_revoked": False}
        return await self.push(chat_member=k)

    async def invite(self, inviter, uid):
        """المسار الكامل: يفتح الرابط، ينضم، يتحقق."""
        await self.say(uid, f"/start r{inviter}")
        await self.member(uid, True)
        await self.tap(uid, "u:check")

    async def join(self, uid):
        await self.member(uid, True)
        await self.say(uid, "/start")


def texts(calls):
    return "\n".join(str(p.get("text", p.get("caption", ""))) for _, p in calls)


def buttons(calls):
    out = []
    for _, p in calls:
        kb = p.get("reply_markup")
        for row in (kb or {}).get("inline_keyboard", []) if not isinstance(kb, str) else json.loads(kb)["inline_keyboard"]:
            out += row
    return out


@pytest.fixture(params=["sqlite"] + (["pg"] if PG else []))
def db(request, tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", str(OWNER))
    monkeypatch.setenv("CHAT_ID", str(MAIN))
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "b"))
    if request.param == "pg":
        import psycopg
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        d = DB(PG)
    else:
        d = DB(str(tmp_path / "t.db"))
    yield d
    d.c.close()


@pytest.fixture
def w(db):
    return World(db)
