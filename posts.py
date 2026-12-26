"""النشر والإذاعة والجدولة. الحالة كلها في القاعدة، فتستمر بعد إعادة التشغيل."""
import asyncio
import calendar
import json
import logging
from datetime import datetime, timedelta
from html import escape

from telegram import InputMediaAnimation, InputMediaAudio, InputMediaDocument, InputMediaPhoto, InputMediaVideo
from telegram.error import BadRequest, Forbidden, TelegramError

from core import B, KB, retry
from db import now

log = logging.getLogger("posts")
MEDIA = {"photo": InputMediaPhoto, "video": InputMediaVideo, "document": InputMediaDocument,
         "animation": InputMediaAnimation, "audio": InputMediaAudio}
REPEAT = {"": "بدون تكرار", "h6": "كل 6 ساعات", "h12": "كل 12 ساعة", "d1": "يوميًا", "d2": "كل يومين",
          "w1": "أسبوعيًا", "m1": "شهريًا"}


def parse_buttons(core, text):
    """كل سطر صف: «النص - الرابط»، ويفصل | بين أزرار الصف الواحد."""
    rows = []
    for line in (text or "").replace("{bot}", f"https://t.me/{core.username}").splitlines():
        row = []
        for part in filter(None, (p.strip() for p in line.split("|"))):
            label, sep, url = part.rpartition(" - ")
            url = url.strip()
            if not sep or not label.strip() or not url.startswith(("https://", "http://", "tg://")) or " " in url:
                raise ValueError(part)
            row.append(B(label.strip(), url=url))
        if row:
            rows.append(row)
    return KB(*rows) if rows else None


def render(core, post, user=None):
    text = post["body"] or ""
    if "{leaderboard}" in text:
        text = text.replace("{leaderboard}", core.leaderboard())
    if user:
        text = text.replace("{name}", escape(user["name"] or "")).replace("{link}", core.deep_link(user["user_id"]))
    else:
        text = text.replace("{link}", f"https://t.me/{core.username}")
    return text


async def deliver(core, bot, post, chat, user=None):
    """يرسل المنشور إلى وجهة واحدة ويعيد الرسالة."""
    text, kb = render(core, post, user), parse_buttons(core, post["buttons"])
    if post["media"]:
        return await retry(getattr(bot, "send_" + post["media"]), chat, post["file_id"], caption=text or None,
                           parse_mode="HTML", reply_markup=kb)
    return await retry(bot.send_message, chat, text, parse_mode="HTML", reply_markup=kb)


def next_time(core, ts, rep, after):
    """الموعد التالي بعد «after»، مع ثبات الساعة المحلية."""
    if not rep:
        return None
    d, n = datetime.fromtimestamp(ts, core.tz), int(rep[1:])
    first, i = d, 0
    while int(d.timestamp()) <= after:
        i += 1
        if rep[0] == "h":
            d = datetime.fromtimestamp(ts + i * n * 3600, core.tz)
        elif rep[0] == "m":
            y, m = divmod(first.year * 12 + first.month - 1 + i * n, 12)
            d = first.replace(year=y, month=m + 1, day=min(first.day, calendar.monthrange(y, m + 1)[1]))
        else:
            d = first + timedelta(days=i * n * (7 if rep[0] == "w" else 1))
    return int(d.timestamp())


def enqueue(core, post_id):
    """يحول المنشور إلى عمليات إرسال محفوظة، ويعيد أرقامها."""
    p = core.db.one("SELECT * FROM posts WHERE id=?", post_id)
    return [core.db.insert("runs", post_id=post_id, target=str(t), status="running", at=now())
            for t in json.loads(p["targets"] or "[]")]


def due(core):
    """يستحق النشر الآن: يحدد الموعد التالي ويضيف الإرسال في معاملة واحدة، فلا يتكرر ولا يضيع."""
    for p in core.db.q("SELECT * FROM posts WHERE next_at IS NOT NULL AND next_at<=? ORDER BY next_at", now()):
        with core.db.tx():
            if core.db.q("UPDATE posts SET next_at=? WHERE id=? AND next_at=? RETURNING id",
                         next_time(core, p["next_at"], p["repeat"], now()), p["id"], p["next_at"]):
                enqueue(core, p["id"])


class Runner:
    """ينفذ عمليات الإرسال واحدة تلو الأخرى."""

    def __init__(self, core):
        self.core = core
        self.locks = {"=": asyncio.Lock(), "<>": asyncio.Lock()}  # الإذاعة الطويلة لا تؤخر منشورات القنوات

    async def work(self, bot):
        await asyncio.gather(*(self._work(bot, op) for op in self.locks))

    async def _work(self, bot, op):
        if self.locks[op].locked():
            return
        async with self.locks[op]:
            while r := self.core.db.one(f"SELECT * FROM runs WHERE status='running' AND target{op}'users' ORDER BY id LIMIT 1"):
                try:
                    await self.one(bot, r)
                except Exception as e:  # خطأ في عملية لا يوقف البقية
                    log.exception("run %s", r["id"])
                    self.end(r["id"], "failed", e)

    def end(self, rid, status, error=None):
        self.core.db.run("UPDATE runs SET status=?, done_at=?, error=COALESCE(?, error) WHERE id=?", status, now(),
                         str(error)[:300] if error else None, rid)

    async def one(self, bot, r):
        db = self.core.db
        p = db.one("SELECT * FROM posts WHERE id=?", r["post_id"])
        if not p:
            return self.end(r["id"], "failed", "حُذف المنشور")
        if r["target"] != "users":
            if r["cursor"]:  # توقف البوت أثناء الإرسال: لا نعيد حتى لا يتكرر المنشور في القناة
                return self.end(r["id"], "failed", "انقطع الإرسال، راجع القناة")
            db.run("UPDATE runs SET cursor=1 WHERE id=?", r["id"])
            try:
                m = await deliver(self.core, bot, p, int(r["target"]))
            except TelegramError as e:
                db.run("UPDATE runs SET fail=1 WHERE id=?", r["id"])
                return self.end(r["id"], "failed", e)
            db.run("INSERT INTO sent(post_id, chat_id, message_id, at) VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                   p["id"], int(r["target"]), m.message_id, now())
            db.run("UPDATE runs SET ok=1 WHERE id=?", r["id"])
            return self.end(r["id"], "done")
        while True:
            users = db.q("SELECT * FROM users WHERE user_id>? AND notify=1 AND banned=0 AND blocked=0 "
                         "ORDER BY user_id LIMIT 200", db.val("SELECT cursor FROM runs WHERE id=?", r["id"]))
            if not users:
                break
            for u in users:
                if db.val("SELECT status FROM runs WHERE id=?", r["id"]) != "running":
                    return
                db.run("UPDATE runs SET cursor=? WHERE id=?", u["user_id"], r["id"])
                field = "ok"
                try:
                    await deliver(self.core, bot, p, u["user_id"], u)
                except Forbidden:
                    field = "fail"
                    db.run("UPDATE users SET blocked=1 WHERE user_id=?", u["user_id"])
                except TelegramError as e:
                    field = "fail"
                    db.run("UPDATE runs SET error=? WHERE id=?", str(e)[:300], r["id"])
                db.run(f"UPDATE runs SET {field}={field}+1 WHERE id=?", r["id"])
                await asyncio.sleep(0.05)
        self.end(r["id"], "done")
        x = db.one("SELECT * FROM runs WHERE id=?", r["id"])
        await self.core.notify_admins(bot, f"📨 انتهت إذاعة «{escape(p['title'] or '')}»\n✅ نجح: {x['ok']}\n❌ فشل: {x['fail']}", "cast")


async def edit_published(core, bot, p):
    """يطبق آخر تعديل على النسخ المنشورة. يعيد (نجح، فشل)."""
    ok = fail = 0
    text, kb = render(core, p), parse_buttons(core, p["buttons"])
    for s in core.db.q("SELECT * FROM sent WHERE post_id=?", p["id"]):
        k = dict(chat_id=s["chat_id"], message_id=s["message_id"], reply_markup=kb)
        try:
            if p["media"]:
                await retry(bot.edit_message_media, MEDIA[p["media"]](p["file_id"], caption=text, parse_mode="HTML"), **k)
            else:
                await retry(bot.edit_message_text, text, parse_mode="HTML", **k)
            ok += 1
        except BadRequest as e:
            same = "not modified" in str(e).lower()
            ok, fail = ok + same, fail + (not same)
        except TelegramError:
            fail += 1
    return ok, fail


async def delete_published(core, bot, pid):
    ok = fail = 0
    for s in core.db.q("SELECT * FROM sent WHERE post_id=?", pid):
        try:
            await retry(bot.delete_message, s["chat_id"], s["message_id"])
            core.db.run("DELETE FROM sent WHERE chat_id=? AND message_id=?", s["chat_id"], s["message_id"])
            ok += 1
        except TelegramError:
            fail += 1
    return ok, fail
