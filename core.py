"""منطق العمل: العضوية، الإحالات، النقاط، المسابقات، الفائزون."""
import asyncio
import json
import logging
import os
import secrets
import time
from datetime import datetime, timedelta
from html import escape
from urllib.parse import quote
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, NetworkError, TelegramError, TimedOut

from db import DB, now
from texts import COMMON, CSCA, SETTINGS, TEMPLATES, TEXTS, URLS

log = logging.getLogger("core")
SECTIONS = {
    "stats": "📊 الإحصائيات العامة", "users": "👥 إدارة المستخدمين", "comps": "🏆 إدارة المسابقات",
    "store": "🎁 إدارة الجوائز", "posts": "📢 إدارة الإعلانات", "sched": "🗓 جدولة المنشورات",
    "urls": "🔗 إدارة الروابط", "chans": "📣 إدارة القنوات", "cast": "📨 الإذاعة الجماعية",
    "winners": "🥇 إدارة الفائزين", "ban": "🚫 الحظر وإلغاء الحظر", "settings": "⚙️ الإعدادات",
    "admins": "👨‍💻 إدارة المشرفين", "reports": "📥 تصدير التقارير", "backup": "💾 النسخ الاحتياطي",
    "maint": "🛠 وضع الصيانة",
}
OWNER_ONLY = {"admins", "backup"}


def B(text, data=None, url=None):
    return InlineKeyboardButton(text, callback_data=data, url=url)


def KB(*rows):
    return InlineKeyboardMarkup([r if isinstance(r, list) else [r] for r in rows if r])


def bar(n, total, size=10):
    f = min(size, n * size // total) if total else 0
    return "▰" * f + "▱" * (size - f) + f" {min(100, n * 100 // total) if total else 0}%"


def inside(m):
    return m.status in ("member", "administrator", "creator") or (m.status == "restricted" and m.is_member)


async def retry(fn, *a, tries=3, **kw):
    """يعيد المحاولة عند انقطاع الشبكة. لا يعيدها عند انتهاء المهلة لأن الرسالة ربما وصلت."""
    for i in range(tries):
        try:
            return await fn(*a, **kw)
        except (TimedOut, BadRequest):  # كلاهما من NetworkError
            raise
        except NetworkError:
            if i == tries - 1:
                raise
            await asyncio.sleep(2 ** i)


class Core:
    def __init__(self, db: DB):
        self.db = db
        self.owners = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(",", " ").split()}
        self.username = "EastShadow_bot"
        self._member = {}  # ذاكرة قصيرة للعضوية المؤكدة
        self._warned = {}
        self._locks = {}
        self._seed()

    def _seed(self):
        with self.db.tx():
            if not self.db.once("m:seed"):
                return
            self.db.set("s:featured", self.db.insert("comps", **CSCA, start_at=now(), end_at=None, status="active"))
            for slot, title, url in URLS:
                self.db.insert("urls", slot=slot, title=title, url=url)
            for title, body, buttons in TEMPLATES:
                self.db.insert("posts", title=title, body=body, buttons=buttons, targets="[]", is_template=1, at=now())

    # ---------- النصوص والإعدادات ----------
    def T(self, key, **kw):
        s = self.db.get("t:" + key) or TEXTS[key]
        for k, v in kw.items():
            s = s.replace("{" + k + "}", str(v))
        return s

    def S(self, key):
        v = self.db.get("s:" + key)
        _, default, kind = SETTINGS[key]
        v = default if v is None else v
        return int(v) if kind in ("int", "bool", "hour") else v

    @property
    def tz(self):
        return ZoneInfo(self.S("tz"))

    def fmt(self, ts):
        return datetime.fromtimestamp(ts, self.tz).strftime("%Y-%m-%d %H:%M") if ts else "—"

    def parse_time(self, s):
        return int(datetime.strptime(s.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=self.tz).timestamp())

    def today(self):
        return datetime.now(self.tz).strftime("%Y-%m-%d")

    def pairs(self, key):
        """يقرأ إعدادًا مثل «5:20 10:50» إلى قائمة مرتبة."""
        out = []
        for x in self.S(key).split():
            a, b = x.split(":", 1)
            out.append((int(a), int(b) if b.isdecimal() else b))
        return sorted(out)

    def urls(self, slot):
        return self.db.q("SELECT * FROM urls WHERE slot=? ORDER BY id", slot)

    # ---------- المشرفون ----------
    def perms(self, uid):
        if uid in self.owners:
            return set(SECTIONS)
        r = self.db.one("SELECT perms FROM admins WHERE user_id=?", uid)
        return (set(json.loads(r["perms"])) - OWNER_ONLY) if r else set()

    def is_admin(self, uid):
        return uid in self.owners or bool(self.db.one("SELECT 1 AS x FROM admins WHERE user_id=?", uid))

    def audit(self, admin, action, detail=""):
        self.db.run("INSERT INTO audit(admin_id, action, detail, at) VALUES(?,?,?,?)",
                    admin, action, str(detail)[:500], now())

    async def notify_admins(self, bot, text, section=None, kb=None):
        ids = set(self.owners) | {r["user_id"] for r in self.db.q("SELECT user_id FROM admins")}
        for uid in ids:
            if section is None or section in self.perms(uid):
                await self.send(bot, uid, text, kb)

    async def send(self, bot, uid, text, kb=None):
        """يرسل رسالة خاصة ويعيد هل نجحت. يسجل من حظر البوت."""
        try:
            await retry(bot.send_message, uid, text, parse_mode="HTML", reply_markup=kb)
            return True
        except Forbidden:
            self.db.run("UPDATE users SET blocked=1 WHERE user_id=?", uid)
        except TelegramError as e:
            log.warning("send to %s failed: %s", uid, e)
        return False

    # ---------- العضوية ----------
    def required(self):
        return self.db.q("SELECT * FROM channels WHERE required=1 ORDER BY main DESC, chat_id")

    def main(self):
        return self.db.one("SELECT * FROM channels WHERE main=1")

    async def is_member(self, bot, chat, uid, fresh=False):
        k = (chat, uid)
        if not fresh and self._member.get(k, 0) > time.time():
            return True
        try:
            ok = inside(await retry(bot.get_chat_member, chat, uid))
        except BadRequest as e:
            s = str(e).lower().replace(" ", "_")
            if not any(x in s for x in ("user_not_found", "participant_id_invalid", "member_not_found")):
                raise
            ok = False
        if ok:
            if len(self._member) > 20000:
                self._member.clear()
            self._member[k] = time.time() + 60
        else:
            self._member.pop(k, None)
        return ok

    def forget(self, chat, uid):
        self._member.pop((chat, uid), None)

    async def missing(self, bot, uid, fresh=False):
        """القنوات الإجبارية التي لم يشترك فيها. يرفع خطأ إذا تعذر التحقق."""
        out = []
        for c in self.required():
            try:
                if not await self.is_member(bot, c["chat_id"], uid, fresh):
                    out.append(c)
            except TelegramError as e:
                if self._warned.get(c["chat_id"], 0) < time.time():
                    self._warned[c["chat_id"]] = time.time() + 3600
                    await self.notify_admins(bot, f"⚠️ لا أستطيع التحقق من الاشتراك في <b>{escape(c['title'])}</b>.\n"
                                                  f"تأكد أن البوت مشرف فيها.\n<code>{escape(str(e))}</code>", "chans")
                raise
        return out

    # ---------- المستخدمون ----------
    def user(self, uid):
        return self.db.one("SELECT * FROM users WHERE user_id=?", uid)

    async def register(self, bot, u, payload=""):
        """يسجل المستخدم، ويعيد True إن كان جديدًا. الإحالة تبقى معلقة حتى يتحقق الاشتراك."""
        t = now()
        if self.user(u.id):
            self.db.run("UPDATE users SET name=?, username=?, last_seen=?, blocked=0 WHERE user_id=?",
                        u.full_name, u.username, t, u.id)
            return False
        inviter, source = None, "direct"
        if payload.startswith("r") and payload[1:].isdecimal() and len(payload) < 20:
            inviter = int(payload[1:])
            source = "referral"
        elif payload.startswith("s_"):
            source = payload[2:40]
        reason = None
        if inviter:
            iu, m = self.user(inviter), self.main()
            if not iu or iu["banned"]:
                inviter, source = None, "direct"
            elif inviter == u.id:
                inviter = None
            elif self.S("new_only"):
                if self.db.one("SELECT 1 AS x FROM seen WHERE user_id=?", u.id):
                    reason = "عضو سابق في القناة"
                elif m:
                    try:
                        if await self.is_member(bot, m["chat_id"], u.id):
                            reason = "عضو سابق في القناة"
                    except TelegramError:
                        log.exception("membership at registration")
        with self.db.tx():
            self.db.run("INSERT INTO users(user_id, name, username, first_seen, last_seen, source) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT DO NOTHING", u.id, u.full_name, u.username, t, t, source)
            if inviter:
                self._add_referral(u, inviter, "bot", reason)
        return True

    def _add_referral(self, u, inviter, via, reason=None):
        self.db.run("INSERT INTO referrals(invitee, inviter, name, username, status, via, reason, created_at) "
                    "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING", u.id, inviter, u.full_name, u.username,
                    "rejected" if reason else "pending", via, reason, now())

    # ---------- الإحالات ----------
    def deep_link(self, uid):
        return f"https://t.me/{self.username}?start=r{uid}"

    def share_url(self, uid):
        return f"https://t.me/share/url?url={quote(self.deep_link(uid), safe='')}&text={quote(self.T('share'))}"

    def valid_count(self, uid):
        return self.db.val("SELECT COUNT(*) FROM referrals WHERE inviter=? AND status='valid'", uid)

    async def validate(self, bot, uid):
        """يحتسب دعوة المستخدم إن اكتملت شروطها فعلًا. آمن عند التكرار والتزامن."""
        r = self.db.one("SELECT * FROM referrals WHERE invitee=? AND status IN ('pending','left')", uid)
        if not r:
            return False
        iu = self.user(r["inviter"])
        if not iu or iu["banned"]:
            return False
        try:
            if not self.required() or await self.missing(bot, uid, fresh=True):
                return False
        except TelegramError:
            return False
        with self.db.tx():
            # شرط الحالة داخل UPDATE يضمن أن طلبًا واحدًا فقط ينجح
            if not self.db.q("UPDATE referrals SET status='valid', left_at=NULL, validated_at=COALESCE(validated_at, ?) "
                             "WHERE invitee=? AND status IN ('pending','left') RETURNING invitee", now(), uid):
                return False
            self.add_points(r["inviter"], f"ref:{uid}", self.S("p_ref"))
        if not r["validated_at"]:
            await self._on_new_referral(bot, r, iu)
        await self.check_wins(bot, r["inviter"])
        return True

    async def _on_new_referral(self, bot, r, iu):
        inviter = r["inviter"]
        n = self.valid_count(inviter)
        if self.S("notify_ref") and iu["notify"]:
            lines = [self.T("ref.ok", friend=escape(r["name"] or "صديقك"), valid=n)]
            for c in self.active("invite"):
                if c["target"]:
                    s = self.score(c, inviter)
                    lines.append(f"\n{escape(c['title'])}\n{bar(s, c['target'])}\nالمتبقي: <b>{max(0, c['target'] - s)}</b>")
            await self.send(bot, inviter, "\n".join(lines), KB(B(self.T("btn.share"), url=self.share_url(inviter))))
        for count, points in self.pairs("milestones"):
            if n >= count and self.add_points(inviter, f"milestone:{count}", points) and iu["notify"]:
                await self.send(bot, inviter, self.T("milestone", count=count, points=points))
        lim = self.S("alert_rate")
        h = self.db.val("SELECT COUNT(*) FROM referrals WHERE inviter=? AND validated_at>?", inviter, now() - 3600)
        if lim and h == lim + 1:
            await self.notify_admins(bot, f"⚠️ نشاط يستحق المراجعة: <b>{escape(iu['name'] or '')}</b> "
                                          f"(<code>{inviter}</code>) حصل على {h} دعوة خلال ساعة.", "users",
                                     KB(B("👤 مراجعة المستخدم", f"a:users:view:{inviter}")))

    def mark_left(self, uid):
        """غادر قناة إجبارية: تُلغى دعوته ونقاطها حتى يعود."""
        with self.db.tx():
            r = self.db.q("UPDATE referrals SET status='left', left_at=? WHERE invitee=? AND status='valid' "
                          "RETURNING inviter", now(), uid)
            if r:
                self.db.run("DELETE FROM ledger WHERE user_id=? AND key=?", r[0]["inviter"], f"ref:{uid}")
        return bool(r)

    def reject_referral(self, uid):
        with self.db.tx():
            r = self.db.q("UPDATE referrals SET status='rejected', reason='رفض إداري' WHERE invitee=? "
                          "AND status<>'rejected' RETURNING inviter", uid)
            if r:
                self.db.run("DELETE FROM ledger WHERE user_id=? AND key=?", r[0]["inviter"], f"ref:{uid}")
        return bool(r)

    async def channel_join(self, bot, chat, u, link):
        """انضمام فعلي إلى قناة، من رابط دعوة القناة أو من أي طريق آخر."""
        m = self.main()
        if m and m["chat_id"] == chat:
            known = (self.db.one("SELECT 1 AS x FROM seen WHERE user_id=?", u.id) or self.user(u.id)
                     or self.db.one("SELECT 1 AS x FROM referrals WHERE invitee=?", u.id))
            owner = self.db.one("SELECT user_id, banned FROM users WHERE chan_link=?", link) if link else None
            with self.db.tx():
                self.db.run("INSERT INTO seen(user_id) VALUES(?) ON CONFLICT DO NOTHING", u.id)
                if owner and not owner["banned"] and owner["user_id"] != u.id and not (known and self.S("new_only")):
                    self._add_referral(u, owner["user_id"], "channel")
        await self.validate(bot, u.id)

    # ---------- النقاط ----------
    def add_points(self, uid, key, amount):
        """يعيد True إن أضيفت. المفتاح يمنع تكرار المكافأة نفسها."""
        return bool(self.db.q("INSERT INTO ledger(user_id, key, amount, at) VALUES(?,?,?,?) ON CONFLICT DO NOTHING "
                              "RETURNING key", uid, key, amount, now()))

    def points(self, uid):
        return int(self.db.val("SELECT COALESCE(SUM(amount),0) FROM ledger WHERE user_id=?", uid))

    def earned(self, uid):
        return int(self.db.val("SELECT COALESCE(SUM(amount),0) FROM ledger WHERE user_id=? AND amount>0", uid))

    def level(self, uid):
        e, name = self.earned(uid), ""
        for need, n in self.pairs("levels"):
            if e >= need:
                name = str(n)
        return name

    def streak(self, uid):
        days = {r["key"][6:] for r in self.db.q("SELECT key FROM ledger WHERE user_id=? AND key LIKE ?", uid, "daily:%")}
        d, n = datetime.now(self.tz).date(), 0
        if d.isoformat() not in days:
            d -= timedelta(days=1)
        while d.isoformat() in days:
            n, d = n + 1, d - timedelta(days=1)
        return n

    def badges(self, uid):
        n, out = self.valid_count(uid), []
        icons = ["🌱", "🥉", "🥈", "🥇", "💎", "👑"]
        for i, (count, _) in enumerate(self.pairs("milestones")):
            if n >= count:
                out.append(f"{icons[min(i, 5)]} {count} دعوة")
        if self.streak(uid) >= 7:
            out.append("🔥 حضور 7 أيام")
        if self.db.val("SELECT COUNT(*) FROM answers WHERE user_id=? AND correct=1", uid) >= 10:
            out.append("🧠 10 إجابات صحيحة")
        if self.db.val("SELECT COUNT(*) FROM winners WHERE user_id=? AND status<>'rejected'", uid):
            out.append("🏆 فائز")
        return out

    # ---------- المسابقات ----------
    def comp(self, cid):
        return self.db.one("SELECT * FROM comps WHERE id=?", cid)

    def running(self, c):
        return c["status"] == "active" and c["start_at"] <= now() and (not c["end_at"] or now() < c["end_at"])

    def active(self, kind=None):
        return [c for c in self.db.q("SELECT * FROM comps WHERE status='active' ORDER BY id")
                if self.running(c) and (not kind or c["kind"] == kind)]

    def enroll(self, uid):
        for c in self.active("invite"):
            self.db.run("INSERT INTO entries(comp_id, user_id, at) VALUES(?,?,?) ON CONFLICT DO NOTHING", c["id"], uid, now())

    def ranking(self, c, limit=10, uid=None):
        """[{user_id, name, score}] — عند التعادل يتقدم من وصل أولًا."""
        extra, args = ("AND u.user_id=? ", [uid]) if uid else ("", [])
        if c["kind"] == "quiz":
            return self.db.q("SELECT a.user_id, u.name, COUNT(*) AS score FROM answers a JOIN questions q ON q.id=a.question_id "
                             "JOIN users u ON u.user_id=a.user_id WHERE q.comp_id=? AND a.correct=1 AND u.banned=0 " + extra +
                             "GROUP BY a.user_id, u.name ORDER BY score DESC, MAX(a.at) LIMIT ?", c["id"], *args, limit)
        end = c["end_at"] or 9999999999
        # بعد نهاية المسابقة لا تؤثر المغادرات اللاحقة في النتيجة
        return self.db.q("SELECT r.inviter AS user_id, u.name, COUNT(*) AS score FROM referrals r "
                         "JOIN users u ON u.user_id=r.inviter WHERE r.validated_at>=? AND r.validated_at<=? "
                         "AND (r.status='valid' OR (r.status='left' AND r.left_at>?)) AND u.banned=0 " + extra +
                         "GROUP BY r.inviter, u.name ORDER BY score DESC, MAX(r.validated_at) LIMIT ?",
                         c["start_at"], end, end, *args, limit)

    def score(self, c, uid):
        r = self.ranking(c, 1, uid)
        return r[0]["score"] if r else 0

    def mask(self, name):
        name = (name or "؟").strip()
        return name[:2] + "***" if self.S("mask") else name

    def rows(self, rows, public=True):
        medals = ["🥇", "🥈", "🥉"]
        return "\n".join(f"{medals[i] if i < 3 else f'{i + 1}.'} {escape(self.mask(r['name']) if public else r['name'] or '')}"
                         f" — <b>{r['score']}</b>" for i, r in enumerate(rows))

    def board(self, c, n=10):
        rows = self.ranking(c, n)
        return self.T("board", comp=escape(c["title"]), rows=self.rows(rows) if rows else self.T("board.empty"))

    def leaderboard(self):
        return "\n\n".join(self.board(c) for c in self.active()) or self.T("board.empty")

    def new_code(self):
        a = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
        return "MEEP-" + "-".join("".join(secrets.choice(a) for _ in range(4)) for _ in range(3))

    async def check_wins(self, bot, uid):
        for c in self.active("invite"):
            if not c["target"] or self.score(c, uid) < c["target"]:
                continue
            if self.db.one("SELECT 1 AS x FROM winners WHERE comp_id=? AND user_id=?", c["id"], uid):
                continue
            if c["winners"] and self.db.val("SELECT COUNT(*) FROM winners WHERE comp_id=? AND status<>'rejected'",
                                            c["id"]) >= c["winners"]:
                continue
            lock = self._locks.setdefault(uid, asyncio.Lock())
            if lock.locked():
                return
            async with lock:
                await self.recheck(bot, uid)
                s = self.score(c, uid)
                if s >= c["target"]:
                    await self.award(bot, c, uid, s)

    async def recheck(self, bot, inviter):
        """يعيد التحقق من عضوية كل المدعوين مباشرة من تيليجرام قبل منح الجائزة."""
        for r in self.db.q("SELECT invitee FROM referrals WHERE inviter=? AND status='valid'", inviter):
            try:
                if await self.missing(bot, r["invitee"], fresh=True):
                    self.mark_left(r["invitee"])
            except TelegramError:
                return

    async def award(self, bot, c, uid, score):
        """يسجل الفائز مرة واحدة ويصدر كوده ويبلغه والإدارة."""
        auto = c["delivery"] == "auto" and c["content"]
        r = self.db.one("INSERT INTO winners(comp_id, user_id, score, code, status, at) VALUES(?,?,?,?,'pending',?) "
                        "ON CONFLICT DO NOTHING RETURNING *", c["id"], uid, score, self.new_code(), now())
        if not r:
            return None
        u = self.user(uid)
        name = escape((u or {}).get("name") or str(uid))
        await self.send(bot, uid, self.T("win", name=name, comp=escape(c["title"]), prize=escape(c["prize"] or "—"),
                                         code=r["code"]) + ("" if auto else "\n\n" + self.T("win.wait")))
        if auto:
            await self.deliver(bot, r["id"])
        r = self.db.one("SELECT * FROM winners WHERE id=?", r["id"])
        await self.notify_admins(
            bot, f"🏆 فائز جديد في «{escape(c['title'])}»\n👤 {name} (<code>{uid}</code>)\nالنتيجة: {score}\n"
                 f"الكود: <code>{r['code']}</code>\n" + ("سُلّمت الجائزة تلقائيًا." if r["status"] == "delivered" else
                                                         "بانتظار موافقتك."),
            "winners", KB(B("فتح", f"a:winners:view:{r['id']}")))
        return r

    async def deliver(self, bot, wid):
        """يعتمد الفائز ويرسل محتوى الجائزة. يعيد: delivered أو approved (لا محتوى) أو failed."""
        r = self.db.one("SELECT * FROM winners WHERE id=?", wid)
        c = self.comp(r["comp_id"])
        if not c["content"]:
            self.db.run("UPDATE winners SET status='approved' WHERE id=?", wid)
            return "approved"
        ok = await self.send(bot, r["user_id"], self.T("win.content", prize=escape(c["prize"] or ""), content=c["content"]))
        self.db.run("UPDATE winners SET status=? WHERE id=?", "delivered" if ok else "approved", wid)
        return "delivered" if ok else "failed"

    async def finish(self, bot, c, announce):
        """ينهي المسابقة مرة واحدة ويسجل الفائزين بالترتيب."""
        t = min(now(), c["end_at"] or now())
        if not self.db.q("UPDATE comps SET status='ended', end_at=? WHERE id=? AND status='active' RETURNING id", t, c["id"]):
            return False
        c = self.comp(c["id"])
        if not c["target"]:
            rows = self.ranking(c, max(1, c["winners"] or 3))
            for r in rows:
                await self.award(bot, c, r["user_id"], r["score"])
        else:
            rows = self.db.q("SELECT w.user_id, u.name, w.score FROM winners w JOIN users u ON u.user_id=w.user_id "
                             "WHERE w.comp_id=? AND w.status<>'rejected' ORDER BY w.at LIMIT 50", c["id"])
        m, posted = self.main(), None
        if announce and m and rows:
            try:
                await retry(bot.send_message, m["chat_id"], self.T("results", comp=escape(c["title"]), rows=self.rows(rows)),
                            parse_mode="HTML")
                posted = True
            except TelegramError as e:
                posted = False
                log.warning("announce: %s", e)
        await self.notify_admins(bot, f"🏁 انتهت «{escape(c['title'])}». الفائزون: {len(rows)}" +
                                 ("" if posted is None else "\nنُشرت النتائج." if posted else
                                  "\n⚠️ تعذر نشر النتائج في القناة."), "comps")
        return True

    # ---------- الأسئلة ----------
    def next_question(self, uid, cid):
        """سؤال لم يجب عنه. للمهام اليومية (cid=0) سؤال واحد في اليوم."""
        if cid == 0:
            start = int(datetime.now(self.tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            if self.db.val("SELECT COUNT(*) FROM answers a JOIN questions q ON q.id=a.question_id "
                           "WHERE a.user_id=? AND q.comp_id=0 AND a.at>=?", uid, start):
                return None
        return self.db.one("SELECT * FROM questions WHERE comp_id=? AND active=1 AND id NOT IN "
                           "(SELECT question_id FROM answers WHERE user_id=?) ORDER BY id LIMIT 1", cid, uid)

    def answer(self, uid, qid, choice):
        """يعيد (صحيح؟، السؤال) أو None إذا أُجيب من قبل أو أُغلق."""
        q = self.db.one("SELECT * FROM questions WHERE id=? AND active=1", qid)
        if not q or (q["comp_id"] and not self.running(self.comp(q["comp_id"]))):
            return None
        if not q["comp_id"]:
            n = self.next_question(uid, 0)
            if not n or n["id"] != qid:
                return None
        ok = int(choice == q["correct"])
        with self.db.tx():
            if not self.db.q("INSERT INTO answers(user_id, question_id, correct, at) VALUES(?,?,?,?) "
                             "ON CONFLICT DO NOTHING RETURNING correct", uid, qid, ok, now()):
                return None
            if q["comp_id"]:
                self.db.run("INSERT INTO entries(comp_id, user_id, at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                            q["comp_id"], uid, now())
            if ok:
                self.add_points(uid, f"quiz:{qid}", self.S("p_quiz"))
        return ok, q

    # ---------- المتجر ----------
    def redeem(self, uid, item_id):
        """يستبدل النقاط. يعيد الطلب أو نص سبب الرفض."""
        with self.db.tx():
            i = self.db.one("SELECT * FROM store WHERE id=? AND active=1", item_id)
            if not i or i["stock"] == 0:
                return "المكافأة غير متاحة الآن."
            if self.points(uid) < i["cost"]:
                return f"رصيدك لا يكفي. تحتاج {i['cost']} نقطة."
            if i["stock"] > 0:
                self.db.run("UPDATE store SET stock=stock-1 WHERE id=?", item_id)
            oid = self.db.insert("orders", item_id=item_id, user_id=uid, cost=i["cost"], code=self.new_code(),
                                 status="pending", at=now())
            self.add_points(uid, f"order:{oid}", -i["cost"])
        return self.db.one("SELECT o.*, s.title, s.content FROM orders o JOIN store s ON s.id=o.item_id WHERE o.id=?", oid)

    def use_code(self, code, admin):
        """يستهلك الكود مرة واحدة. يعيد (الحالة، البيانات)."""
        code = code.strip().upper()
        for t in ("winners", "orders"):
            r = self.db.one(f"SELECT * FROM {t} WHERE code=?", code)
            if not r:
                continue
            if r["status"] == "rejected":
                return "rejected", r
            ok = self.db.q(f"UPDATE {t} SET used_at=?, used_by=?, status='delivered' WHERE code=? AND used_at IS NULL "
                           "AND status<>'rejected' RETURNING id", now(), admin, code)
            return ("ok" if ok else "used"), self.db.one(f"SELECT * FROM {t} WHERE code=?", code)
        return "none", None

    # ---------- الأدوار ----------
    async def setup(self, bot):
        """يجهز القناة الرئيسية من CHAT_ID عند أول تشغيل."""
        me = await bot.get_me()
        self.username = me.username
        raw = os.environ.get("CHAT_ID", "@mideast99").strip()
        if not self.main() and raw:
            await self.add_channel(bot, raw if raw.startswith("@") else int(raw), main=1, required=1)

    async def add_channel(self, bot, ref, **flags):
        """يضيف قناة بعد التأكد أن البوت مشرف فيها."""
        c = await retry(bot.get_chat, ref)
        me = await retry(bot.get_chat_member, c.id, bot.id)
        if me.status not in ("administrator", "creator"):
            raise BadRequest("البوت ليس مشرفًا في هذه القناة")
        url = f"https://t.me/{c.username}" if c.username else (
            c.invite_link or (await retry(bot.create_chat_invite_link, c.id, name="join")).invite_link)
        can = int(c.type != "channel" or bool(getattr(me, "can_post_messages", False)) or me.status == "creator")
        self.db.run("INSERT INTO channels(chat_id, title, url, can_post) VALUES(?,?,?,?) ON CONFLICT(chat_id) "
                    "DO UPDATE SET title=excluded.title, url=excluded.url, can_post=excluded.can_post",
                    c.id, c.title, url, can)
        for k, v in flags.items():
            assert k in ("main", "required", "task")
            self.db.run(f"UPDATE channels SET {k}=? WHERE chat_id=?", v, c.id)
        return self.db.one("SELECT * FROM channels WHERE chat_id=?", c.id)


DEFAULT_TERMS = COMMON
