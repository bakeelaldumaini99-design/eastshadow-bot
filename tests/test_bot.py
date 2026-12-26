import asyncio
import json
import sqlite3
from io import BytesIO

import pytest
from conftest import MAIN, OWNER, World, buttons, texts
from openpyxl import load_workbook

import jobs
import posts
import reports
from db import DB, now
from restore import restore


def run(w, fn):
    async def go():
        await w.start()
        await fn()
        await asyncio.sleep(0)
    asyncio.run(go())


def test_gate_blocks_until_real_join(w):
    async def t():
        c = await w.say(1, "/start")
        assert "إجباري" in texts(c) and any(b.get("url") for b in buttons(c))
        c = await w.tap(1, "u:check")
        assert [m for m, _ in c][-2] == "answerCallbackQuery" and "لم تكتمل" in str(c)
        c = await w.tap(1, "u:link")
        assert "start=r1" not in texts(c)
        await w.member(1, True)
        assert "القائمة" in texts(await w.tap(1, "u:check"))
        assert "start=r1" in texts(await w.tap(1, "u:link"))
        await w.member(1, False)  # المغادرة توقف الخدمة فورًا
        assert "إجباري" in texts(await w.tap(1, "u:link"))
    run(w, t)


def test_referral_lifecycle(w):
    async def t():
        c = w.core
        await w.join(1)
        await w.say(2, "/start r1")
        assert c.valid_count(1) == 0  # الضغط على الرابط وحده لا يُحتسب
        n = len(w.tg.sent(1))
        await w.member(2, True)
        assert c.valid_count(1) == 1 and c.points(1) == 10 and len(w.tg.sent(1)) == n + 1
        await w.tap(2, "u:check"); await w.say(2, "/start r1")
        assert c.valid_count(1) == 1 and len(w.tg.sent(1)) == n + 1
        await w.member(2, False)
        assert c.valid_count(1) == 0 and c.points(1) == 0
        await w.member(2, True)
        assert c.valid_count(1) == 1 and len(w.tg.sent(1)) == n + 1  # لا إشعار مكرر
        await w.join(3); await w.say(2, "/start r3")
        assert c.valid_count(3) == 0
        await w.say(4, "/start r4"); await w.member(4, True)
        assert c.valid_count(4) == 0
        w.tg.members.add((MAIN, 5)); await w.say(5, "/start r1"); await w.tap(5, "u:check")
        assert c.valid_count(1) == 1  # عضو قديم في القناة
        await w.member(6, True); await w.member(6, False); await w.invite(1, 6)
        assert c.valid_count(1) == 1  # خرج ليعود من الرابط
        await w.say(7, "/start r999999"); await w.say(8, "/start rabc"); await w.say(9, "/start s_tiktok")
        assert c.user(9)["source"] == "tiktok" and c.user(7)["source"] == "direct"
    run(w, t)


def test_concurrent_checks_count_once(w):
    async def t():
        await w.join(1); await w.say(2, "/start r1"); w.tg.members.add((MAIN, 2))
        r = await asyncio.gather(*(w.core.validate(w.app.bot, 2) for _ in range(20)))
        assert sum(r) == 1 and w.core.points(1) == 10
    run(w, t)


def test_channel_link_from_v1_still_counts(w):
    async def t():
        await w.join(1)
        assert "t.me/+1" in texts(await w.tap(1, "u:chanlink"))
        await w.member(2, True, link="https://t.me/+1")
        assert w.core.valid_count(1) == 1
        await w.member(1, False); await w.member(1, True, link="https://t.me/+1")
        assert w.core.valid_count(1) == 1
    run(w, t)


def test_multiple_required_channels(w):
    async def t():
        w.tg.bot_admin[-100222222] = "الثانية"
        await w.tap(OWNER, "a:chans:add")
        assert "غير" not in texts(await w.say(OWNER, "-100222222"))
        w.tg.members.add((MAIN, 1)); w.tg.members.add((-100222222, 1)); await w.say(1, "/start")
        await w.say(2, "/start r1"); await w.member(2, True)
        assert w.core.valid_count(1) == 0
        await w.member(2, True, chat=-100222222)
        assert w.core.valid_count(1) == 1
        await w.member(2, False, chat=-100222222)
        assert w.core.valid_count(1) == 0
        await w.tap(OWNER, "a:chans:add")
        assert "تعذرت" in texts(await w.say(OWNER, "@notadmin"))
    run(w, t)


def test_api_failure_never_counts(w):
    async def t():
        await w.join(1); await w.say(2, "/start r1")
        w.tg.members.add((MAIN, 2)); w.tg.fail["getChatMember"] = (403, "Forbidden: bot is not a member")
        c = await w.tap(2, "u:check")
        assert "تعذر التحقق" in texts(c) and w.core.valid_count(1) == 0 and w.tg.sent(OWNER)
        w.tg.fail["getChatMember"] = "net"  # انقطاع عابر: يعيد المحاولة وينجح
        await w.tap(2, "u:check")
        assert w.core.valid_count(1) == 1
    run(w, t)


def test_csca_50_wins_once(w):
    async def t():
        c = w.core
        x = c.active()[0]
        assert x["target"] == 50 and "60" in x["prize"]
        await w.join(1)
        for i in range(100, 149):
            await w.invite(1, i)
        assert not c.db.q("SELECT * FROM winners")
        assert "المتبقي: <b>1</b>" in texts(await w.tap(1, "u:stats"))
        await w.invite(1, 200)
        win = c.db.q("SELECT * FROM winners")
        assert len(win) == 1 and win[0]["status"] == "pending"
        assert win[0]["code"] in texts([("", p) for p in w.tg.sent(1)]) and win[0]["code"] in texts([("", p) for p in w.tg.sent(OWNER)])
        got = {r["key"] for r in c.db.q("SELECT key FROM ledger WHERE user_id=1 AND key LIKE ?", "milestone:%")}
        assert got == {f"milestone:{n}" for n in (5, 10, 20, 30, 40, 50)}
        await w.invite(1, 201)
        assert len(c.db.q("SELECT * FROM winners")) == 1
        await w.tap(OWNER, f"a:comps:set:{x['id']}:content"); await w.say(OWNER, "رابط الدورة")
        await w.tap(OWNER, f"a:winners:ok:{win[0]['id']}")
        assert "رابط الدورة" in w.tg.sent(1)[-1]["text"]
        assert [c.use_code(win[0]["code"], OWNER)[0] for _ in range(2)] == ["ok", "used"]
        assert c.use_code("MEEP-XXXX", OWNER)[0] == "none"
    run(w, t)


def test_award_rechecks_members(w):
    """50 مسجلين لكن أحدهم غادر دون أن يصل التحديث: لا جائزة."""
    async def t():
        await w.join(1)
        w.db.run("UPDATE comps SET target=3, delivery='auto', content='X'")
        await w.invite(1, 10); await w.invite(1, 11)
        w.tg.members.discard((MAIN, 10))
        await w.invite(1, 12)
        assert not w.db.q("SELECT * FROM winners") and w.core.valid_count(1) == 2
        await w.invite(1, 13)
        assert w.db.one("SELECT * FROM winners")["status"] == "delivered"
    run(w, t)


def test_parallel_contests_and_dates(w):
    async def t():
        await w.join(1)
        await w.say(OWNER, "/newcontest مسابقة ثانية")
        a, b = w.core.active()
        await w.invite(1, 10)
        assert w.core.score(a, 1) == w.core.score(b, 1) == 1
        w.db.run("UPDATE comps SET end_at=? WHERE id=?", now(), b["id"])
        await jobs.tick(ctx(w))
        b = w.core.comp(b["id"])
        assert b["status"] == "ended" and len(w.db.q("SELECT * FROM winners")) == 1
        assert "الفائزون" in w.tg.sent(MAIN)[-1]["text"] and "***" in w.tg.sent(MAIN)[-1]["text"]
        w.db.run("UPDATE referrals SET validated_at=validated_at-5"); w.db.run("UPDATE comps SET start_at=start_at-9, end_at=end_at-2 WHERE id=?", b["id"])
        await w.member(10, False)
        assert w.core.score(w.core.comp(b["id"]), 1) == 1 and w.core.score(a, 1) == 0
        await jobs.tick(ctx(w))
        assert len(w.db.q("SELECT * FROM winners")) == 1
        w.db.run("UPDATE comps SET start_at=? WHERE id=?", now() + 999, a["id"])
        assert not w.core.active() and "لم تبدأ" in texts(await w.tap(1, f"u:comp:{a['id']}"))
    run(w, t)


class ctx:
    def __init__(self, w):
        self.bot, self.bot_data, self.application = w.app.bot, w.app.bot_data, self
        self.tasks = []

    def create_task(self, c):
        self.tasks.append(asyncio.ensure_future(c))


def test_quiz_contest(w):
    async def t():
        await w.join(1)
        await w.tap(OWNER, "a:comps:new:quiz"); await w.say(OWNER, "ثقافية")
        i = w.db.val("SELECT MAX(id) FROM comps")
        assert "أضف الأسئلة" in str(await w.tap(OWNER, f"a:comps:open:{i}"))
        await w.tap(OWNER, f"a:comps:qs:{i}:add")
        assert "راجع" in texts(await w.say(OWNER, "سؤال\nأ\nب"))
        await w.say(OWNER, "س1؟\nأ\n*ب\n\nس2؟\n*ج\nد")  # يبقى السؤال مفتوحًا بعد الخطأ
        await w.tap(OWNER, f"a:comps:open:{i}")
        q1, q2 = w.db.q("SELECT * FROM questions ORDER BY id")
        assert "س1" in texts(await w.tap(1, f"u:play:{i}"))
        assert "صحيحة" in texts(await w.tap(1, f"u:ans:{q1['id']}:1"))
        assert "سبق" in texts(await w.tap(1, f"u:ans:{q1['id']}:1"))
        assert "❌" in texts(await w.tap(1, f"u:ans:{q2['id']}:1"))
        assert w.core.score(w.core.comp(i), 1) == 1 and w.core.points(1) == 5 and w.core.valid_count(1) == 0
    run(w, t)


def test_daily_tasks_and_store(w):
    async def t():
        c = w.core
        await w.join(1)
        await w.tap(1, "u:daily"); await w.tap(1, "u:daily")
        assert c.points(1) == 5 and c.streak(1) == 1
        for q in ("س1؟\n*أ\nب", "س2؟\n*أ\nب"):
            await w.tap(OWNER, "a:comps:qs:0:add"); await w.say(OWNER, q)
        ids = [q["id"] for q in w.db.q("SELECT id FROM questions ORDER BY id")]
        await w.tap(1, f"u:ans:{ids[0]}:0"); await w.tap(1, f"u:ans:{ids[1]}:0")
        assert c.points(1) == 10  # سؤال واحد في اليوم
        w.tg.bot_admin[-1003] = "مهمة"
        await c.add_channel(w.app.bot, -1003, task=1)
        await w.tap(1, "u:chan:-1003"); assert c.points(1) == 10
        w.tg.members.add((-1003, 1)); await w.tap(1, "u:chan:-1003"); await w.tap(1, "u:chan:-1003")
        assert c.points(1) == 15
        await w.tap(OWNER, "a:store:new"); await w.say(OWNER, "ملخص - 10")
        i = w.db.val("SELECT id FROM store"); w.db.run("UPDATE store SET stock=1")
        await w.tap(1, f"u:buy:{i}"); assert c.points(1) == 15
        await w.tap(1, f"u:buy:{i}:1"); await w.tap(1, f"u:buy:{i}:1")
        assert c.points(1) == 5 and len(w.db.q("SELECT * FROM orders")) == 1
    run(w, t)


def test_admin_security(w):
    async def t():
        await w.join(1)
        assert not w.tg.sent(1)[-1].get("text", "").startswith("🏛")
        assert not await_texts(await w.say(1, "/admin"))
        for s in ("stats", "users", "backup:now", "reports:xlsx", "admins:add", "maint:tog", "comps:end:1:1"):
            c = await w.tap(1, f"a:{s}")
            assert [m for m, _ in c if m != "answerCallbackQuery"] == []
        await w.tap(OWNER, "a:admins:add"); await w.say(OWNER, "1")
        assert "الإحصائيات" in texts(await w.tap(1, "a:stats"))
        for s in ("backup:now", "admins:add", "settings", "cast:new"):
            assert "صلاحية" in str(await w.tap(1, f"a:{s}"))
        await w.tap(OWNER, "a:admins:tog:1:backup"); await w.tap(OWNER, "a:admins:tog:1:cast")
        assert w.core.perms(1) == {"stats", "users", "cast"}
        # سحب الصلاحية أثناء الإدخال
        await w.tap(1, "a:cast:new"); await w.tap(OWNER, "a:admins:tog:1:cast"); await w.say(1, "سبام")
        assert not w.db.q("SELECT * FROM posts WHERE is_template=0")
        assert w.db.val("SELECT COUNT(*) FROM audit") == 3
    run(w, t)


def await_texts(calls):
    return texts([c for c in calls if c[0].startswith(("send", "edit"))])


def test_every_admin_and_user_screen_opens(w):
    """يضغط كل زر يظهر في اللوحة والقائمة (عدا الأفعال الخارجية) ويتأكد ألا خطأ."""
    async def t():
        errors = []
        w.app.add_error_handler(lambda u, c: _err(errors, u, c))
        await w.join(1); await w.invite(1, 10); await w.member(OWNER, True)
        await w.say(OWNER, "/newcontest ب")
        await w.core.award(w.app.bot, w.core.active()[0], 1, 50)
        w.db.insert("store", title="م", cost=1, stock=-1, content="")
        seen = set()
        for uid, first in ((OWNER, "a:home"), (OWNER, "u:home"), (1, "u:home")):
            todo = [first]
            while todo:
                d = todo.pop()
                if (uid, d) in seen or any(x in d for x in (":del", ":end:", ":no:", ":rej", "ban:set", ":maint:tog")):
                    continue
                seen.add((uid, d))
                calls = await w.tap(uid, d)
                assert not errors, (d, errors)
                for p in (p for m, p in calls if m.startswith(("send", "edit")) and "text" in p):
                    assert 0 < len(p["text"]) <= 4096, d
                if len(seen) < 900:
                    todo += [b["callback_data"] for b in buttons(calls) if "callback_data" in b]
        assert len(seen) > 120
    run(w, t)


async def _err(errors, u, c):
    errors.append(repr(c.error))


def test_texts_links_settings_editable(w):
    async def t():
        await w.join(1)
        from texts import TEXTS
        k = list(TEXTS)
        await w.tap(OWNER, f"a:settings:text:{k.index('btn.link')}"); await w.say(OWNER, "رابطي الجديد")
        await w.tap(OWNER, f"a:settings:text:{k.index('home')}")
        await w.say(OWNER, "أهلا {name}", entities=[{"type": "bold", "offset": 0, "length": 4}])
        c = await w.tap(1, "u:home")
        assert "<b>أهلا</b> &lt;ط1&gt;" in texts(c) and any(b["text"] == "رابطي الجديد" for b in buttons(c))
        await w.tap(OWNER, "a:urls:add:social"); await w.say(OWNER, "واتساب - https://whatsapp.com/channel/abc")
        assert any(b.get("url") == "https://whatsapp.com/channel/abc" for b in buttons(await w.tap(1, "u:chans")))
        await w.tap(OWNER, "a:urls:add:social")
        assert "الصيغة" in texts(await w.say(OWNER, "x - javascript:alert(1)"))
        from texts import SETTINGS
        await w.tap(OWNER, f"a:settings:edit:{list(SETTINGS).index('milestones')}")
        assert "مثال" in texts(await w.say(OWNER, "خطأ")); await w.say(OWNER, "2:7")
        assert w.core.pairs("milestones") == [(2, 7)]
    run(w, t)


def test_publish_media_edit_delete(w):
    async def t():
        await w.tap(OWNER, "a:posts:new")
        await w.say(OWNER, caption="صورة", photo=[{"file_id": "F", "file_unique_id": "f", "width": 1, "height": 1}])
        i = w.db.val("SELECT MAX(id) FROM posts")
        assert "حدد وجهات" in str(await w.tap(OWNER, f"a:posts:go:{i}:1"))
        await w.tap(OWNER, f"a:posts:set:{i}:buttons")
        assert "غير صحيح" in texts(await w.say(OWNER, "بلا رابط")); await w.say(OWNER, "موقع - https://a.co | بوت - {bot}")
        await w.tap(OWNER, f"a:posts:to:{i}:{MAIN}")
        assert (await w.tap(OWNER, f"a:posts:prev:{i}"))[0][0] == "sendPhoto"
        w.tg.calls.clear()
        await w.tap(OWNER, f"a:posts:go:{i}"); assert not w.tg.sent(MAIN)
        await w.tap(OWNER, f"a:posts:go:{i}:1"); await w.runner.work(w.app.bot); await asyncio.sleep(.05)
        s = w.tg.sent(MAIN)
        assert len(s) == 1 and s[0]["photo"] == "F" and len(buttons([("", s[0])])) == 2
        await w.tap(OWNER, f"a:posts:body:{i}"); await w.say(OWNER, "تعليق جديد")
        assert "✅ 1" in texts(await w.tap(OWNER, f"a:posts:upd:{i}"))
        assert "editMessageMedia" in [m for m, _ in w.tg.calls]
        await w.tap(OWNER, f"a:posts:wipe:{i}:1"); assert not w.db.q("SELECT * FROM sent")
    run(w, t)


def test_broadcast_optout_resume_and_counts(w):
    async def t():
        for i in range(1, 7):
            await w.join(i)
        await w.say(2, "/stop"); w.tg.fail[("sendMessage", 3)] = (403, "Forbidden: bot was blocked by the user")
        await w.tap(OWNER, "a:cast:new"); await w.say(OWNER, "مرحبا {name} {link}")
        i = w.db.val("SELECT MAX(id) FROM posts")
        w.tg.calls.clear()
        rid, = posts.enqueue(w.core, i)
        w.db.run("UPDATE runs SET cursor=1, ok=1 WHERE id=?", rid)  # توقف البوت بعد أول مستخدم ثم عاد
        await w.runner.work(w.app.bot)
        got = [p["chat_id"] for p in w.tg.sent() if p["text"].startswith("مرحبا")]
        assert got == [3, 4, 5, 6, OWNER] and "start=r4" in w.tg.sent(4)[0]["text"]
        r = w.db.one("SELECT * FROM runs")
        assert (r["ok"], r["fail"], r["status"]) == (5, 1, "done") and w.core.user(3)["blocked"] == 1
    run(w, t)


def test_schedule_survives_restart_and_repeats(w):
    async def t():
        i = w.db.insert("posts", title="ت", body="{leaderboard}", buttons="", targets=json.dumps([MAIN]), next_at=now() - 86400 * 3 - 5, repeat="d1", at=0)
        w2 = World(w.db); await w2.start()  # تشغيل جديد على القاعدة نفسها
        c = ctx(w2)
        await jobs.tick(c); await asyncio.gather(*c.tasks); await jobs.tick(c); await asyncio.gather(*c.tasks)
        assert len(w2.tg.sent(MAIN)) == 1 and "المتصدرون" in w2.tg.sent(MAIN)[0]["text"]
        assert 0 < w.db.one("SELECT * FROM posts WHERE id=?", i)["next_at"] - now() <= 86400
        r = w.db.insert("runs", post_id=i, target=str(MAIN), cursor=1, status="running", at=0)
        await w2.runner.work(w2.app.bot)
        assert len(w2.tg.sent(MAIN)) == 1 and w.db.one("SELECT * FROM runs WHERE id=?", r)["status"] == "failed"
    run(w, t)


def test_next_time(w):
    c = w.core
    a = c.parse_time("2027-01-31 20:00")
    assert c.fmt(posts.next_time(c, a, "m1", a)) == "2027-02-28 20:00"
    assert c.fmt(posts.next_time(c, a, "m1", posts.next_time(c, a, "m1", a))) == "2027-03-31 20:00"
    assert c.fmt(posts.next_time(c, a, "w1", a)) == "2027-02-07 20:00"
    assert posts.next_time(c, a, "h6", a) == a + 21600 and posts.next_time(c, a, "", a) is None


def test_ban_and_maintenance(w):
    async def t():
        await w.join(1); await w.join(2)
        await w.tap(OWNER, "a:ban:add"); await w.say(OWNER, "1")
        assert "محظور" in texts(await w.say(1, "/start"))
        await w.invite(1, 10); assert w.core.valid_count(1) == 0
        assert "لا يمكن" in texts(await w.tap(OWNER, f"a:ban:set:{OWNER}"))
        await w.tap(OWNER, "a:maint:tog")
        assert "صيانة" in texts(await w.say(2, "/start")) and "لوحة" in texts(await w.say(OWNER, "/admin"))
    run(w, t)


def test_support_reply(w):
    async def t():
        await w.say(1, "/start"); await w.tap(1, "u:support"); await w.say(1, "عندي <مشكلة>")
        assert "&lt;مشكلة&gt;" in w.tg.sent(OWNER)[-1]["text"]
        await w.tap(OWNER, "a:users:reply:1"); await w.say(OWNER, "حُلّت")
        assert "حُلّت" in w.tg.sent(1)[-1]["text"]
    run(w, t)


def test_old_stats_command(w):
    async def t():
        await w.join(1); await w.invite(1, 10); await w.join(2); await w.tap(2, "u:link")
        c = await w.say(OWNER, "/stats")
        assert "انضم عبره <b>1</b>" in texts(c) and "انضم عبره <b>0</b>" in texts(c)
        who = [b["callback_data"] for b in buttons(c) if ":who:" in b.get("callback_data", "")]
        assert "ط10" in texts(await w.tap(OWNER, who[0]))
        assert "إحصائياتك" in texts(await w.say(1, "/stats"))
    run(w, t)


def test_exports_backup_restore(w, tmp_path):
    async def t():
        await w.join(1); await w.invite(1, 10)
        w.db.run("UPDATE users SET name='=1+1' WHERE user_id=10")
        wb = load_workbook(BytesIO(reports.xlsx(w.core)))
        assert len(wb.sheetnames) == 5 and "'=1+1" in [c.value for c in wb["المستخدمون"]["B"]]
        assert "<ط10>" in reports.to_csv(w.core, "الإحالات").decode("utf-8-sig")
        assert "إحالات صحيحة: <b>1</b>" in reports.summary(w.core)
        assert [m for m, _ in await w.tap(OWNER, "a:reports:xlsx")][0] == "sendDocument"
        p = reports.backup(w.core)
        new = DB(str(tmp_path / "new.db"))
        restore(new, p.read_bytes())
        for x in w.db.tables():
            assert new.val(f"SELECT COUNT(*) FROM {x}") == w.db.val(f"SELECT COUNT(*) FROM {x}")
        assert new.insert("comps", title="بعد") > 1
        with pytest.raises(SystemExit):
            restore(new, p.read_bytes())
    run(w, t)


def test_daily_jobs_once_and_reminder(w, monkeypatch):
    async def t():
        await w.join(1); await w.invite(1, 10)
        w.tg.calls.clear()
        await jobs.remind(w.core, w.app.bot); await jobs.remind(w.core, w.app.bot)
        assert len(w.tg.sent(1)) == 1 and "49" in w.tg.sent(1)[0]["text"]
        w.core.db.set("s:report_hour", 0)
        await jobs.tick(ctx(w)); await jobs.tick(ctx(w))
        assert len([1 for p in w.tg.sent(OWNER) if "التقرير" in p["text"]]) == 1
    run(w, t)


def test_migration_from_v1(tmp_path):
    p = str(tmp_path / "old.db")
    c = sqlite3.connect(p)
    c.executescript("""
    CREATE TABLE links(user_id INTEGER PRIMARY KEY, name TEXT, link TEXT UNIQUE);
    CREATE TABLE joins(seq INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER UNIQUE, inviter INTEGER, contest INTEGER, active INTEGER, name TEXT, username TEXT, joined_at TEXT);
    CREATE TABLE contests(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, open INTEGER);
    CREATE TABLE participants(contest INTEGER, user_id INTEGER, PRIMARY KEY(contest, user_id));
    INSERT INTO links VALUES(1,'أحمد','L1');
    INSERT INTO contests(title,open) VALUES('قديمة',0),('جارية',1);
    INSERT INTO participants VALUES(1,1),(2,1);
    INSERT INTO joins(user_id,inviter,contest,active,name,joined_at) VALUES
      (10,1,1,1,'أ','2026-01-01 10:00:00'),(11,1,2,1,'ب','2026-02-01 10:00:00'),(12,1,2,0,'ج','2026-02-02 10:00:00'),(13,NULL,NULL,0,NULL,NULL);""")
    c.close()
    from core import Core
    for _ in range(2):  # التشغيل الثاني لا يكرر النقل
        db = DB(p)
        k = Core(db)
    old, cur = db.q("SELECT * FROM comps WHERE title IN ('قديمة','جارية') ORDER BY id")
    assert (k.score(old, 1), k.score(cur, 1)) == (1, 1) and old["status"] == "ended" and k.running(cur)
    assert k.user(1)["chan_link"] == "L1" and db.val("SELECT COUNT(*) FROM seen") == 4
    assert db.val("SELECT COUNT(*) FROM joins") == 4  # الجداول القديمة محفوظة
