"""لوحة الإدارة /admin. كل قسم محمي بصلاحيته، وكل تعديل يُسجل."""
import json
import logging
import re
from html import escape
from zoneinfo import ZoneInfo

from telegram.error import TelegramError

import posts
import reports
from core import B, KB, OWNER_ONLY, SECTIONS
from db import now
from texts import COMMON, SETTINGS, TEXTS
from user import core, show, toast

log = logging.getLogger("admin")
PER = 8

# الحقول القابلة للتعديل: الجدول → الحقل: (الاسم، النوع)
FIELDS = {
    "comps": {"title": ("الاسم", "line"), "descr": ("الوصف", "html"), "prize": ("الجائزة", "line"), "terms": ("الشروط", "html"),
              "target": ("عدد الدعوات المطلوب (0 = الفوز بالترتيب)", "int"), "winners": ("عدد الفائزين (0 = بلا حد)", "int"),
              "start_at": ("البداية", "time"), "end_at": ("النهاية", "time?"), "content": ("محتوى الجائزة المُسلَّم للفائز", "html")},
    "store": {"title": ("الاسم", "line"), "cost": ("السعر بالنقاط", "int"), "stock": ("الكمية (-1 = بلا حد)", "sint"),
              "content": ("المحتوى المُسلَّم (اختياري)", "html")},
    "posts": {"title": ("الاسم الداخلي", "line"), "buttons": ("الأزرار", "buttons"), "next_at": ("موعد النشر", "time?")},
    "urls": {"title": ("الاسم", "line"), "url": ("الرابط", "url")},
}
SLOTS = {"site": "🌐 موقع المنصة", "social": "📢 القنوات الرسمية (واتساب وغيرها)", "support": "💬 الدعم الفني",
         "scholar": "🎓 المنح الدراسية", "csca": "📚 دورات CSCA"}
HINTS = {"time": "بالصيغة: <code>2027-01-15 20:00</code>", "time?": "بالصيغة: <code>2027-01-15 20:00</code> أو أرسل - للحذف",
         "int": "رقمًا", "sint": "رقمًا", "url": "رابطًا يبدأ بـ https://",
         "html": "النص (يُحفظ تنسيقه)، أو - للحذف",
         "buttons": "كل سطر صف، بالصيغة:\n<code>النص - https://رابط</code>\nوللصق زرين في صف واحد افصل بـ |\nأو أرسل - للحذف"}


class Bad(ValueError):
    """قيمة غير صالحة برسالة للمستخدم."""


def parse(c, kind, msg):
    raw = (msg.text or "").strip()
    if not raw:
        raise Bad("أرسل نصًا.")
    if raw == "-" and kind in ("time?", "html", "buttons"):
        return None if kind == "time?" else ""
    if kind in ("int", "sint", "hour"):
        if not re.fullmatch(r"-?\d{1,9}", raw):
            raise Bad("أرسل رقمًا صحيحًا.")
        n = int(raw)
        if n < (-1 if kind == "sint" else 0) or kind == "hour" and n > 23:
            raise Bad("الرقم خارج النطاق المسموح.")
        return n
    if kind in ("time", "time?"):
        try:
            return c.parse_time(raw.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
        except ValueError:
            raise Bad("صيغة الوقت غير صحيحة. مثال: 2027-01-15 20:00")
    if kind == "url":
        if not re.fullmatch(r"https?://[^\s<>\"]+\.[^\s<>\"]+", raw):
            raise Bad("أرسل رابطًا كاملًا يبدأ بـ https://")
        return raw
    if kind == "tz":
        try:
            ZoneInfo(raw)
        except Exception:
            raise Bad("منطقة غير معروفة. مثال: Asia/Aden أو Asia/Riyadh")
        return raw
    if kind == "pairs":
        if not re.fullmatch(r"\d+:\d+(\s+\d+:\d+)*", raw):
            raise Bad("مثال: 5:20 10:50 20:100")
        return raw
    if kind == "levels":
        if not re.fullmatch(r"\d+:\S+(\s+\d+:\S+)*", raw):
            raise Bad("مثال: 0:مبتدئ 100:نشيط")
        return raw
    if kind == "buttons":
        try:
            posts.parse_buttons(c, raw)
        except ValueError as e:
            raise Bad(f"زر غير صحيح: {e}\nالصيغة: النص - https://رابط")
        return raw
    if kind == "html":
        return msg.text_html
    return raw.replace("\n", " ")[:120]


def ask(ctx, name, *args):
    ctx.user_data["ask"] = (name, list(args))


CANCEL = "\n\nللإلغاء: /cancel"


def menu_kb(c, uid):
    p = [k for k in SECTIONS if k in c.perms(uid)]
    btn = [B(SECTIONS[k], f"a:{k}") for k in p]
    return KB(*[btn[i:i + 2] for i in range(0, len(btn), 2)], B("🏠 قائمة المستخدم", "u:home"))


def bk(sec, *rows):
    home = B("🏛 لوحة الإدارة", "a:home")
    return KB(*rows, home if sec == "home" else [B("↩️ رجوع", f"a:{sec}"), home])


async def panel(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    if not c.is_admin(uid):
        return
    ctx.user_data.pop("ask", None)
    on = c.db.get("s:maintenance") == "1"
    await show(update, "🏛 <b>لوحة الإدارة</b>" + ("\n\n🛠 وضع الصيانة يعمل الآن." if on else ""), menu_kb(c, uid))


# ---------- الإحصائيات ----------
async def s_stats(update, ctx):
    await show(update, reports.summary(core(ctx)), bk("home", B("🔄 تحديث", "a:stats")))


# ---------- المستخدمون ----------
async def s_users(update, ctx, act=None, uid=None, *a):
    c, admin = core(ctx), update.effective_user.id
    if act == "find":
        ask(ctx, "user_find")
        return await show(update, "أرسل رقم المستخدم أو معرفه أو جزءًا من اسمه." + CANCEL)
    if act == "reply":
        ask(ctx, "reply", int(uid))
        return await show(update, f"اكتب ردك على <code>{uid}</code>." + CANCEL)
    if act == "points":
        ask(ctx, "points", int(uid))
        return await show(update, "أرسل عدد النقاط المضافة، أو بالسالب للخصم." + CANCEL)
    if act in ("view", "refs", "rej"):
        uid = int(uid)
        u = c.user(uid)
        if not u:
            return await toast(update, "المستخدم غير موجود.", True)
        if act == "rej":
            if c.reject_referral(int(a[0])):
                c.audit(admin, "رفض إحالة", f"{a[0]} ← {uid}")
            act = "refs"
        if act == "refs":
            icons = {"valid": "✅", "left": "🚪", "pending": "⏳", "rejected": "🚫"}
            rs = c.db.q("SELECT * FROM referrals WHERE inviter=? ORDER BY created_at DESC LIMIT 40", uid)
            t = f"👥 دعوات <b>{escape(u['name'] or '')}</b> (آخر 40):\n\n" + ("\n".join(
                f"{icons[r['status']]} {escape((r['name'] or 'بدون اسم')[:30])}" + (f" @{r['username']}" if r["username"] else "") +
                f" <code>{r['invitee']}</code>" for r in rs) or "لا توجد.")
            return await show(update, t, bk(f"users:view:{uid}", *[
                B(f"🚫 رفض: {(r['name'] or str(r['invitee']))[:25]}", f"a:users:rej:{uid}:{r['invitee']}") for r in rs if r["status"] == "valid"][:15]))
        n = lambda s: c.db.val("SELECT COUNT(*) FROM referrals WHERE inviter=? AND status=?", uid, s)
        t = (f"👤 <b>{escape(u['name'] or '')}</b>" + (f" @{u['username']}" if u["username"] else "") + f"\n🆔 <code>{uid}</code>\n"
             f"📅 {c.fmt(u['first_seen'])}\n🟢 آخر نشاط: {c.fmt(u['last_seen'])}\n🧭 المصدر: {escape(u['source'] or '')}\n"
             f"⭐ {c.points(uid)} نقطة\n✅ {n('valid')} | ⏳ {n('pending')} | 🚪 {n('left')} | 🚫 {n('rejected')}" +
             ("\n🚫 <b>محظور</b>" if u["banned"] else ""))
        ban = "ban" in c.perms(admin)
        return await show(update, t, bk("users", [B("👥 دعواته", f"a:users:refs:{uid}"), B("⭐ تعديل النقاط", f"a:users:points:{uid}")],
                                        [B("✉️ مراسلة", f"a:users:reply:{uid}")] +
                                        ([B("إلغاء الحظر" if u["banned"] else "🚫 حظر", f"a:ban:set:{uid}")] if ban else [])))
    rows = c.db.q("SELECT user_id, name FROM users ORDER BY last_seen DESC LIMIT 10")
    await show(update, f"👥 <b>المستخدمون</b>: {c.db.val('SELECT COUNT(*) FROM users')}\nآخر النشطين:",
               bk("home", B("🔎 بحث", "a:users:find"), *[B(r["name"] or str(r["user_id"]), f"a:users:view:{r['user_id']}") for r in rows]))


async def i_user_find(update, ctx):
    c, s = core(ctx), (update.message.text or "").strip().lstrip("@")
    if s.isdecimal() and len(s) < 16:
        rows = c.db.q("SELECT * FROM users WHERE user_id=?", int(s))
    else:
        rows = c.db.q("SELECT * FROM users WHERE LOWER(username)=? OR LOWER(name) LIKE ? LIMIT 15", s.lower(), f"%{s.lower()}%")
    await show(update, f"النتائج: {len(rows)}", bk("users", *[B(f"{r['name']} ({r['user_id']})", f"a:users:view:{r['user_id']}") for r in rows]))


async def i_reply(update, ctx, uid):
    c = core(ctx)
    ok = await c.send(ctx.bot, uid, "💬 <b>رد الإدارة:</b>\n\n" + (update.message.text_html or ""))
    c.audit(update.effective_user.id, "رد على مستخدم", uid)
    await show(update, "✅ وصل الرد." if ok else "❌ تعذر الإرسال، ربما حظر البوت.", bk("users"))


async def i_points(update, ctx, uid):
    c, raw = core(ctx), (update.message.text or "").strip()
    if not re.fullmatch(r"-?\d{1,6}", raw):
        raise Bad("أرسل رقمًا مثل 50 أو -20.")
    c.add_points(uid, f"admin:{update.message.message_id}:{now()}", int(raw))
    c.audit(update.effective_user.id, "تعديل نقاط", f"{uid}: {raw}")
    await show(update, f"✅ رصيده الآن: {c.points(uid)}", bk(f"users:view:{uid}"))


# ---------- الحظر ----------
async def s_ban(update, ctx, act=None, uid=None):
    c = core(ctx)
    if act == "add":
        ask(ctx, "ban")
        return await show(update, "أرسل رقم المستخدم لحظره أو إلغاء حظره." + CANCEL)
    if act == "set":
        return await toggle_ban(update, ctx, int(uid))
    rows = c.db.q("SELECT user_id, name FROM users WHERE banned=1 ORDER BY last_seen DESC LIMIT 30")
    await show(update, f"🚫 <b>المحظورون</b>: {len(rows)}\nاضغط الاسم لإلغاء حظره.",
               bk("home", B("➕ حظر برقم المستخدم", "a:ban:add"), *[B(f"✅ {r['name']}", f"a:ban:set:{r['user_id']}") for r in rows]))


async def toggle_ban(update, ctx, uid):
    c, admin = core(ctx), update.effective_user.id
    if c.is_admin(uid):
        return await show(update, "لا يمكن حظر مشرف.", bk("ban"))
    r = c.db.q("UPDATE users SET banned=1-banned WHERE user_id=? RETURNING banned, name", uid)
    if not r:
        return await show(update, "المستخدم غير موجود.", bk("ban"))
    c.audit(admin, "حظر" if r[0]["banned"] else "إلغاء حظر", uid)
    await show(update, f"{'🚫 حُظر' if r[0]['banned'] else '✅ أُلغي حظر'} {escape(r[0]['name'] or '')}", bk("ban"))


async def i_ban(update, ctx):
    raw = (update.message.text or "").strip()
    if not raw.isdecimal() or len(raw) > 15:
        raise Bad("أرسل الرقم فقط.")
    await toggle_ban(update, ctx, int(raw))


# ---------- المسابقات ----------
async def s_comps(update, ctx, act=None, cid=None, *a):
    c, admin = core(ctx), update.effective_user.id
    if act == "new":
        ask(ctx, "comp_new", cid)
        return await show(update, "أرسل اسم المسابقة." + CANCEL)
    x = c.comp(int(cid)) if cid else None
    if not x:
        st = {"active": "🟢", "draft": "📝", "ended": "🏁"}
        cs = c.db.q("SELECT * FROM comps ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'draft' THEN 1 ELSE 2 END, id DESC LIMIT 30")
        return await show(update, "🏆 <b>المسابقات</b>\n🟢 مفتوحة  📝 مسودة  🏁 منتهية\n\nأسئلة المهام اليومية من زر «سؤال اليوم».", bk(
            "home", [B("➕ مسابقة دعوات", "a:comps:new:invite"), B("➕ مسابقة أسئلة", "a:comps:new:quiz")],
            B("🧠 سؤال اليوم", "a:comps:qs:0") if cid != "0" else None, *[B(f"{st[y['status']]} {y['title']}", f"a:comps:view:{y['id']}") for y in cs]
        )) if act != "qs" else await questions(update, ctx, 0, *a)
    i = x["id"]
    if act == "qs":
        return await questions(update, ctx, i, *a)
    if act == "f":
        return await fields(update, "comps", x, f"comps:view:{i}")
    if act == "tog":
        if a[0] == "delivery":
            c.db.run("UPDATE comps SET delivery=? WHERE id=?", "manual" if x["delivery"] == "auto" else "auto", i)
        elif a[0] == "announce":
            c.db.run("UPDATE comps SET announce=1-announce WHERE id=?", i)
        elif a[0] == "feature":
            c.db.set("s:featured", i)
        c.audit(admin, "تعديل مسابقة", f"#{i} {a[0]}")
        x = c.comp(i)
    if act == "open" and x["status"] == "draft":
        if x["kind"] == "quiz" and not c.db.val("SELECT COUNT(*) FROM questions WHERE comp_id=? AND active=1", i):
            return await toast(update, "أضف الأسئلة أولًا.", True)
        if x["end_at"] and x["end_at"] <= now():
            return await toast(update, "تاريخ النهاية مضى، عدّله أولًا.", True)
        c.db.run("UPDATE comps SET status='active', start_at=? WHERE id=?", max(x["start_at"], now()), i)
        c.audit(admin, "فتح مسابقة", f"#{i} {x['title']}")
        x = c.comp(i)
    if act == "end" and x["status"] == "active":
        if not a:
            return await show(update, f"إنهاء «{escape(x['title'])}»؟ لا يمكن إعادة فتحها.", KB(
                B("🏁 إنهاء ونشر النتائج في القناة", f"a:comps:end:{i}:1"), B("🏁 إنهاء دون نشر", f"a:comps:end:{i}:0"), B("إلغاء", f"a:comps:view:{i}")))
        await c.finish(ctx.bot, x, a[0] == "1")
        c.audit(admin, "إنهاء مسابقة", f"#{i} {x['title']}")
        x = c.comp(i)
    if act == "del" and x["status"] == "draft":
        if not a:
            return await show(update, f"حذف المسودة «{escape(x['title'])}» نهائيًا؟", KB([B("🗑 نعم", f"a:comps:del:{i}:1"), B("إلغاء", f"a:comps:view:{i}")]))
        with c.db.tx():
            c.db.run("DELETE FROM questions WHERE comp_id=?", i)
            c.db.run("DELETE FROM comps WHERE id=?", i)
        c.audit(admin, "حذف مسودة", x["title"])
        return await s_comps(update, ctx)
    if act == "rank":
        return await comp_rank(update, ctx, x)
    if act == "who":
        return await comp_who(update, ctx, x, int(a[0]))
    n = c.db.val("SELECT COUNT(*) FROM entries WHERE comp_id=?", i)
    win = c.db.val("SELECT COUNT(*) FROM winners WHERE comp_id=? AND status<>'rejected'", i)
    warn = "\n\n⚠️ التسليم تلقائي لكن محتوى الجائزة فارغ، فستنتظر الجوائز موافقتك." if x["delivery"] == "auto" and not x["content"] else ""
    t = (f"🏆 <b>{escape(x['title'])}</b> #{i}\nالحالة: {dict(active='مفتوحة', draft='مسودة', ended='منتهية')[x['status']]}\n"
         f"النوع: {'أسئلة' if x['kind'] == 'quiz' else 'دعوات'}\nالبداية: {c.fmt(x['start_at'])}\nالنهاية: {c.fmt(x['end_at'])}\n"
         f"الهدف: {x['target'] or 'الفوز بالترتيب'}\nعدد الفائزين: {x['winners'] or 'بلا حد'}\nالجائزة: {escape(x['prize'] or '—')}\n"
         f"المشاركون: {n} | الفائزون: {win}{warn}")
    rows = [[B("✏️ تعديل", f"a:comps:f:{i}"), B("📊 الترتيب والمنضمون", f"a:comps:rank:{i}")],
            [B("التسليم: " + ("تلقائي" if x["delivery"] == "auto" else "بموافقتي"), f"a:comps:tog:{i}:delivery"),
             B("نشر النتائج: " + ("نعم" if x["announce"] else "لا"), f"a:comps:tog:{i}:announce")]]
    if x["kind"] == "quiz":
        rows.append(B("🧠 الأسئلة", f"a:comps:qs:{i}"))
    if x["status"] == "draft":
        rows.append([B("🟢 فتح المسابقة", f"a:comps:open:{i}"), B("🗑 حذف", f"a:comps:del:{i}")])
    if x["status"] == "active":
        rows.append(B("🏁 إنهاء المسابقة", f"a:comps:end:{i}"))
        if c.db.get("s:featured") != str(i):
            rows.append(B("⭐ اجعلها «اربح دورة مجانية»", f"a:comps:tog:{i}:feature"))
    await show(update, t, bk("comps", *rows))


async def i_comp_new(update, ctx, kind):
    c = core(ctx)
    title = parse(c, "line", update.message)
    i = c.db.insert("comps", kind="quiz" if kind == "quiz" else "invite", title=title, descr="", prize="", content="",
                    terms="" if kind == "quiz" else COMMON, start_at=now(), end_at=None, status="draft", target=0, winners=3, delivery="manual")
    c.audit(update.effective_user.id, "إنشاء مسابقة", f"#{i} {title}")
    await s_comps(update, ctx, "view", str(i))


async def comp_rank(update, ctx, x):
    """كم انضم عبر كل طالب، مع زر لأسماء المنضمين (وظيفة /stats الأصلية)."""
    c = core(ctx)
    rows = c.ranking(x, 1000)
    total = c.db.val("SELECT COUNT(*) FROM entries WHERE comp_id=?", x["id"])
    if x["kind"] == "invite":
        end = x["end_at"] or 9999999999
        gone = {r["inviter"]: r["n"] for r in c.db.q(
            "SELECT inviter, COUNT(*) AS n FROM referrals WHERE status='left' AND validated_at>=? AND left_at<=? GROUP BY inviter", x["start_at"], end)}
        word = "انضم عبره"
    else:
        gone, word = {}, "أجاب صحيحًا"
    lines = [f"📊 <b>{escape(x['title'])}</b>", f"المشاركون: <b>{total}</b> | المجموع: <b>{sum(r['score'] for r in rows)}</b>"
             f" | غادر: <b>{sum(gone.values())}</b>", ""]
    shown = {r["user_id"] for r in rows}
    zero = [r for r in c.db.q("SELECT e.user_id, u.name, 0 AS score FROM entries e JOIN users u ON u.user_id=e.user_id "
                              "WHERE e.comp_id=? ORDER BY e.at LIMIT 200", x["id"]) if r["user_id"] not in shown]
    for i, r in enumerate(rows + zero, 1):
        g = gone.get(r["user_id"], 0)
        s = f"{i}. {escape((r['name'] or '')[:40])} — {word} <b>{r['score']}</b>" + (f" (غادر {g})" if g else "")
        if sum(map(len, lines)) + len(lines) + len(s) > 3500:
            lines.append("… البقية في ملف Excel من «تصدير التقارير».")
            break
        lines.append(s)
    kb = [B(f"👥 {(r['name'] or '')[:30]} ({r['score']})", f"a:comps:who:{x['id']}:{r['user_id']}") for r in rows[:20]] if x["kind"] == "invite" else []
    await show(update, "\n".join(lines), bk(f"comps:view:{x['id']}", *kb))


async def comp_who(update, ctx, x, uid):
    c = core(ctx)
    end = x["end_at"] or 9999999999
    rs = c.db.q("SELECT * FROM referrals WHERE inviter=? AND validated_at>=? AND validated_at<=? AND status IN ('valid','left') "
                "ORDER BY validated_at LIMIT 100", uid, x["start_at"], end)
    lines = [f"👥 انضموا عبر <b>{escape((c.user(uid) or {}).get('name') or str(uid))}</b>:", ""] + [
        f"{i}. {'✅' if r['status'] == 'valid' else '❌'} {escape((r['name'] or 'بدون اسم')[:40])}" + (f" @{r['username']}" if r["username"] else "")
        for i, r in enumerate(rs, 1)]
    t = ""
    for s in lines:
        if len(t) + len(s) > 3800:
            t += "…"
            break
        t += s + "\n"
    await show(update, t, bk(f"comps:rank:{x['id']}"))


# ---------- الأسئلة ----------
async def questions(update, ctx, cid, act=None, qid=None):
    c = core(ctx)
    if act == "add":
        ask(ctx, "questions", cid)
        return await show(update, "أرسل السؤال ثم خياراته، كل خيار في سطر، وضع * قبل الصحيح:\n\n<code>ما عاصمة الصين؟\nشنغهاي\n*بكين\nهاربين</code>\n\n"
                                  "لإضافة عدة أسئلة دفعة واحدة، افصل بينها بسطر فارغ." + CANCEL)
    if act == "del":
        c.db.run("UPDATE questions SET active=0 WHERE id=? AND comp_id=?", int(qid), cid)
        c.audit(update.effective_user.id, "حذف سؤال", qid)
    qs = c.db.q("SELECT * FROM questions WHERE comp_id=? AND active=1 ORDER BY id", cid)
    await show(update, f"🧠 <b>{'أسئلة المسابقة' if cid else 'أسئلة المهام اليومية'}</b>: {len(qs)}\nاضغط السؤال لحذفه." +
               ("" if cid else "\nيظهر لكل طالب سؤال واحد جديد كل يوم."),
               bk(f"comps:view:{cid}" if cid else "comps", B("➕ إضافة أسئلة", f"a:comps:qs:{cid}:add"),
                  *[B(f"🗑 {q['body'][:45]}", f"a:comps:qs:{cid}:del:{q['id']}") for q in qs[:40]]))


def parse_questions(text):
    out = []
    for block in re.split(r"\n\s*\n", text.strip()):
        ls = [s.strip() for s in block.splitlines() if s.strip()]
        right = [i for i, s in enumerate(ls[1:]) if s.startswith("*")]
        if not 3 <= len(ls) <= 9 or len(right) != 1 or ls[0].startswith("*"):
            raise Bad(f"راجع هذا السؤال: يحتاج من خيارين إلى 8، وعلامة * واحدة قبل الصحيح.\n\n{block[:200]}")
        out.append((ls[0], [s.lstrip("* ")[:60] for s in ls[1:]], right[0]))
    return out


async def i_questions(update, ctx, cid):
    c = core(ctx)
    qs = parse_questions(update.message.text or "")
    for body, opts, right in qs:
        c.db.insert("questions", comp_id=cid, body=body, options=json.dumps(opts, ensure_ascii=False), correct=right)
    c.audit(update.effective_user.id, "إضافة أسئلة", f"{len(qs)} للمسابقة {cid}")
    await questions(update, ctx, cid)


# ---------- محرر الحقول العام ----------
SEC = {"comps": "comps", "store": "store", "posts": "posts", "urls": "urls"}


async def fields(update, table, x, ret):
    await show(update, "✏️ ماذا تريد أن تعدّل؟", bk(ret, *[B(label, f"a:{SEC[table]}:set:{x['id']}:{f}") for f, (label, _) in FIELDS[table].items()]))


async def ask_field(update, ctx, table, i, f):
    c = core(ctx)
    label, kind = FIELDS[table][f]
    x = c.db.one(f"SELECT * FROM {table} WHERE id=?", int(i))
    if not x:
        return await toast(update, "العنصر غير موجود.", True)
    cur = x[f]
    cur = c.fmt(cur) if kind.startswith("time") else "—" if cur in (None, "") else cur if kind == "html" else escape(str(cur))
    ask(ctx, "field", table, int(i), f)
    await show(update, f"✏️ <b>{label}</b>\n\nالحالي:\n{str(cur)[:2500]}\n\nأرسل {HINTS.get(kind, 'القيمة الجديدة')}." +
               (f"\n(المنطقة الزمنية: {c.S('tz')})" if kind.startswith("time") else "") + CANCEL)


async def i_field(update, ctx, table, i, f):
    c = core(ctx)
    v = parse(c, FIELDS[table][f][1], update.message)
    x = c.db.one(f"SELECT * FROM {table} WHERE id=?", i)
    if table == "comps":
        if x["status"] == "ended" and f in ("target", "winners", "start_at", "end_at"):
            raise Bad("المسابقة منتهية، ولا يمكن تعديل هذا الحقل.")
        a, b = (v if f == "start_at" else x["start_at"]), (v if f == "end_at" else x["end_at"])
        if b and b <= a:
            raise Bad("النهاية يجب أن تكون بعد البداية.")
        if f == "end_at" and v and v <= now():
            raise Bad("هذا الوقت مضى.")
    if table == "posts" and f == "next_at" and v:
        if v <= now():
            raise Bad("هذا الوقت مضى.")
        if not json.loads(x["targets"] or "[]"):
            raise Bad("حدد وجهات النشر أولًا.")
        ts, p = set(json.loads(x["targets"])), c.perms(update.effective_user.id)
        if "users" in ts and "cast" not in p or ts - {"users"} and "posts" not in p:
            raise Bad("ليست لديك صلاحية النشر في كل وجهات هذا الإعلان.")
    c.db.run(f"UPDATE {table} SET {f}=? WHERE id=?", v, i)
    c.audit(update.effective_user.id, f"تعديل {table}", f"#{i} {FIELDS[table][f][0]}")
    await update.message.reply_text("✅ حُفظ.")
    await {"comps": s_comps, "store": s_store, "posts": s_posts, "urls": s_urls}[table](update, ctx, "view", str(i))


# ---------- الجوائز والمتجر ----------
async def s_store(update, ctx, act=None, i=None, *a):
    c, admin = core(ctx), update.effective_user.id
    if act == "new":
        ask(ctx, "store_new")
        return await show(update, "أرسل المكافأة بالصيغة:\n<code>الاسم - السعر بالنقاط</code>\nمثال: ملخص الكيمياء PDF - 200" + CANCEL)
    if act == "orders":
        rs = c.db.q("SELECT o.*, s.title, u.name FROM orders o JOIN store s ON s.id=o.item_id JOIN users u ON u.user_id=o.user_id "
                    "ORDER BY CASE o.status WHEN 'pending' THEN 0 ELSE 1 END, o.id DESC LIMIT 20")
        return await show(update, "📦 <b>الطلبات</b>\n\n" + ("\n".join(
            f"{'⏳' if r['status'] == 'pending' else '✅'} {escape(r['name'] or '')} — {escape(r['title'])}\n<code>{r['code']}</code>" for r in rs) or "لا طلبات."),
            bk("store", *[B(f"✅ سُلّم: {r['name']}"[:50], f"a:store:done:{r['id']}") for r in rs if r["status"] == "pending"]))
    if act == "done":
        c.db.run("UPDATE orders SET status='delivered', used_at=?, used_by=? WHERE id=? AND used_at IS NULL", now(), admin, int(i))
        c.audit(admin, "تسليم طلب", i)
        return await s_store(update, ctx, "orders")
    x = c.db.one("SELECT * FROM store WHERE id=?", int(i)) if i else None
    if not x:
        its = c.db.q("SELECT * FROM store ORDER BY id DESC LIMIT 30")
        cs = c.db.q("SELECT id, title, prize FROM comps WHERE status<>'ended' ORDER BY id LIMIT 15")
        return await show(update, "🎁 <b>الجوائز</b>\nجوائز المسابقات، ومكافآت متجر النقاط.", bk(
            "home", [B("➕ مكافأة في المتجر", "a:store:new"), B("📦 الطلبات", "a:store:orders")],
            *([B(f"🏆 {x['prize'] or x['title']}"[:50], f"a:comps:f:{x['id']}") for x in cs] if "comps" in c.perms(admin) else []),
            *[B(f"{'🟢' if y['active'] else '⚪️'} {y['title']} — {y['cost']}⭐", f"a:store:view:{y['id']}") for y in its]))
    if act == "tog":
        c.db.run("UPDATE store SET active=1-active WHERE id=?", x["id"])
        c.audit(admin, "تفعيل/إيقاف مكافأة", x["title"])
        x["active"] = 1 - x["active"]
    if act == "f":
        return await fields(update, "store", x, f"store:view:{x['id']}")
    await show(update, f"🎁 <b>{escape(x['title'])}</b>\nالسعر: {x['cost']} نقطة\nالكمية: {'بلا حد' if x['stock'] < 0 else x['stock']}\n"
                       f"التسليم: {'تلقائي' if x['content'] else 'يدوي'}",
               bk("store", [B("✏️ تعديل", f"a:store:f:{x['id']}"), B("⚪️ إيقاف" if x["active"] else "🟢 تفعيل", f"a:store:tog:{x['id']}")]))


async def i_store_new(update, ctx):
    c = core(ctx)
    title, _, cost = (update.message.text or "").rpartition("-")
    if not title.strip() or not cost.strip().isdecimal() or not 0 < int(cost) < 10**8:
        raise Bad("الصيغة: الاسم - السعر. مثال: ملخص الكيمياء - 200")
    i = c.db.insert("store", title=title.strip()[:100], cost=int(cost), stock=-1, content="")
    c.audit(update.effective_user.id, "إضافة مكافأة", title.strip())
    await s_store(update, ctx, "view", str(i))


# ---------- الإعلانات ----------
async def s_posts(update, ctx, act=None, i=None, *a):
    c, admin = core(ctx), update.effective_user.id
    can_cast, can_post = "cast" in c.perms(admin), "posts" in c.perms(admin)
    if act == "new":
        ask(ctx, "post_new", a[0] if a else "")
        return await show(update, "أرسل الإعلان الآن: نص، أو صورة، أو فيديو، أو ملف (مع تعليق).\n\nيمكنك استخدام:\n"
                                  "<code>{leaderboard}</code> ترتيب المتسابقين\n<code>{name}</code> و<code>{link}</code> اسم المستخدم ورابط دعوته (في الإذاعة)" + CANCEL)
    if act in ("list", "tpl"):
        ps = c.db.q("SELECT * FROM posts WHERE is_template=? ORDER BY id DESC LIMIT 30", int(act == "tpl"))
        return await show(update, "📁 <b>القوالب</b>" if act == "tpl" else "📢 <b>المنشورات</b>", bk(
            "posts", *[B(f"{'🗓 ' if p['next_at'] else ''}{p['title']}"[:50], f"a:posts:view:{p['id']}") for p in ps]))
    p = c.db.one("SELECT * FROM posts WHERE id=?", int(i)) if i else None
    if not p:
        rs = c.db.one("SELECT COALESCE(SUM(ok),0) AS ok, COALESCE(SUM(fail),0) AS fail FROM runs")
        return await show(update, f"📢 <b>الإعلانات</b>\n\nإجمالي الإرسال: ✅ {rs['ok']} | ❌ {rs['fail']}", bk(
            "home", B("➕ إعلان جديد", "a:posts:new"), [B("📢 المنشورات", "a:posts:list"), B("📁 القوالب", "a:posts:tpl")]))
    i = p["id"]
    if act == "copy":
        n = c.db.insert("posts", title=(p["title"] or "")[:90], media=p["media"], file_id=p["file_id"], body=p["body"], buttons=p["buttons"],
                        targets="[]", is_template=int(a[0]), at=now())
        c.audit(admin, "حفظ قالب" if a[0] == "1" else "إعلان من قالب", f"#{n}")
        return await s_posts(update, ctx, "view", str(n))
    if act == "body":
        ask(ctx, "post_body", i)
        return await show(update, "أرسل المحتوى الجديد (نص أو وسائط مع تعليق)." + CANCEL)
    if act == "f":
        return await fields(update, "posts", p, f"posts:view:{i}")
    targets = json.loads(p["targets"] or "[]")
    if act == "to":
        if a:
            t = a[0] if a[0] == "users" else int(a[0])
            if t == "users" and not can_cast:
                return await toast(update, "ليست لديك صلاحية الإذاعة.", True)
            if t != "users" and not can_post:
                return await toast(update, "ليست لديك صلاحية النشر في القنوات.", True)
            targets = [x for x in targets if x != t] if t in targets else targets + [t]
            c.db.run("UPDATE posts SET targets=? WHERE id=?", json.dumps(targets), i)
        chs = c.db.q("SELECT * FROM channels WHERE can_post=1 ORDER BY title")
        mark = lambda t: "✅ " if t in targets else "▫️ "
        return await show(update, "📍 <b>أين يُنشر؟</b>\nتظهر القنوات والمجموعات التي البوت مشرف فيها.", bk(
            f"posts:view:{i}", *[B(mark(x["chat_id"]) + x["title"], f"a:posts:to:{i}:{x['chat_id']}") for x in chs],
            B(mark("users") + "👥 مستخدمو البوت (إذاعة)", f"a:posts:to:{i}:users") if can_cast else None))
    if act == "rep":
        if a:
            c.db.run("UPDATE posts SET repeat=? WHERE id=?", a[0] if a[0] in posts.REPEAT else "", i)
            c.audit(admin, "تكرار منشور", f"#{i} {posts.REPEAT.get(a[0], '')}")
            return await s_posts(update, ctx, "view", str(i))
        return await show(update, "🔁 تكرار النشر ابتداءً من موعده:", bk(f"posts:view:{i}", *[
            B(("✅ " if (p["repeat"] or "") == k else "") + v, f"a:posts:rep:{i}:{k or 'x'}") for k, v in posts.REPEAT.items()]))
    if act == "prev":
        try:
            await posts.deliver(c, ctx.bot, p, update.effective_chat.id, c.user(admin))
        except TelegramError as e:
            return await show(update, f"❌ تيليجرام رفض المنشور:\n<code>{escape(str(e))}</code>", bk(f"posts:view:{i}"))
        await update.effective_chat.send_message("👆 هكذا سيظهر.", reply_markup=bk(f"posts:view:{i}"))
        return
    if act == "go":
        if not targets:
            return await toast(update, "حدد وجهات النشر أولًا.", True)
        if "users" in targets and not can_cast:
            return await toast(update, "ليست لديك صلاحية الإذاعة.", True)
        if set(targets) - {"users"} and not can_post:
            return await toast(update, "ليست لديك صلاحية النشر في القنوات.", True)
        n = c.db.val("SELECT COUNT(*) FROM users WHERE notify=1 AND banned=0 AND blocked=0")
        if not a:
            ch = len([t for t in targets if t != "users"])
            return await show(update, f"🚀 نشر الآن في {ch} قناة/مجموعة" + (f" وإذاعة إلى {n} مستخدم" if "users" in targets else "") + "؟", KB(
                [B("✅ انشر", f"a:posts:go:{i}:1"), B("إلغاء", f"a:posts:view:{i}")]))
        ids = posts.enqueue(c, i)
        c.audit(admin, "نشر", f"#{i} إلى {len(ids)} وجهة")
        ctx.application.create_task(ctx.bot_data["runner"].work(ctx.bot))
        return await show(update, "🚀 بدأ النشر. افتح «النتائج» لمتابعته.", bk(f"posts:view:{i}", B("📈 النتائج", f"a:posts:runs:{i}")))
    if act == "runs":
        rs = c.db.q("SELECT r.*, c.title FROM runs r LEFT JOIN channels c ON CAST(c.chat_id AS TEXT)=r.target WHERE r.post_id=? ORDER BY r.id DESC LIMIT 15", i)
        st = {"done": "✅", "failed": "❌", "running": "⏳", "stopped": "⏹"}
        return await show(update, "📈 <b>نتائج النشر</b>\n\n" + ("\n\n".join(
            f"{st[r['status']]} {'إذاعة' if r['target'] == 'users' else escape(r['title'] or r['target'])} — {c.fmt(r['at'])}\nنجح {r['ok']} | فشل {r['fail']}" +
            (f"\n<code>{escape(r['error'])}</code>" if r["error"] else "") for r in rs) or "لم يُنشر بعد."),
            bk(f"posts:view:{i}", B("🔄 تحديث", f"a:posts:runs:{i}"),
               B("⏹ إيقاف الإذاعة", f"a:posts:halt:{i}") if any(r["status"] == "running" and r["target"] == "users" for r in rs) else None))
    if act == "halt":
        c.db.run("UPDATE runs SET status='stopped', done_at=? WHERE post_id=? AND status='running' AND target='users'", now(), i)
        c.audit(admin, "إيقاف إذاعة", f"#{i}")
        return await s_posts(update, ctx, "runs", str(i))
    if act == "upd":
        ok, fail = await posts.edit_published(c, ctx.bot, p)
        c.audit(admin, "تعديل منشور منشور", f"#{i}")
        return await show(update, f"🔁 عُدّلت النسخ المنشورة: ✅ {ok} | ❌ {fail}", bk(f"posts:view:{i}"))
    if act in ("wipe", "del"):
        if not a:
            return await show(update, "حذف كل النسخ المنشورة من القنوات؟ لا يمكن التراجع." if act == "wipe" else
                              "حذف هذا الإعلان من البوت نهائيًا؟ النسخ المنشورة في القنوات تبقى.",
                              KB([B("🗑 نعم", f"a:posts:{act}:{i}:1"), B("إلغاء", f"a:posts:view:{i}")]))
        c.audit(admin, "حذف من القنوات" if act == "wipe" else "حذف إعلان", f"#{i} {p['title']}")
        if act == "wipe":
            ok, fail = await posts.delete_published(c, ctx.bot, i)
            return await show(update, f"🗑 حُذف: ✅ {ok} | ❌ {fail}" + ("\nلا يسمح تيليجرام بحذف بعض الرسائل القديمة." if fail else ""), bk(f"posts:view:{i}"))
        c.db.run("DELETE FROM posts WHERE id=?", i)
        return await s_posts(update, ctx)
    live = c.db.val("SELECT COUNT(*) FROM sent WHERE post_id=?", i)
    if p["is_template"]:
        return await show(update, f"📁 <b>قالب: {escape(p['title'] or '')}</b>\n\n{(p['body'] or '')[:3000]}", bk(
            "posts:tpl", B("📢 استخدام القالب", f"a:posts:copy:{i}:0"),
            [B("✏️ المحتوى", f"a:posts:body:{i}"), B("🔘 الأزرار", f"a:posts:set:{i}:buttons")], [B("👁 معاينة", f"a:posts:prev:{i}"), B("🗑 حذف", f"a:posts:del:{i}")]))
    names = {x["chat_id"]: x["title"] for x in c.db.q("SELECT chat_id, title FROM channels")}
    where = "، ".join("مستخدمو البوت" if t == "users" else escape(names.get(t, str(t))) for t in targets) or "لم تُحدد"
    t = (f"📢 <b>{escape(p['title'] or '')}</b> #{i}\nالنوع: {p['media'] or 'نص'}\nالوجهات: {where}\nالموعد: {c.fmt(p['next_at'])}\n"
         f"التكرار: {posts.REPEAT.get(p['repeat'] or '', '—')}\nنسخ منشورة: {live}")
    await show(update, t, bk(
        "posts:list", [B("👁 معاينة", f"a:posts:prev:{i}"), B("🚀 نشر الآن", f"a:posts:go:{i}")],
        [B("✏️ المحتوى", f"a:posts:body:{i}"), B("🔘 الأزرار", f"a:posts:set:{i}:buttons")],
        [B("📍 الوجهات", f"a:posts:to:{i}"), B("📈 النتائج", f"a:posts:runs:{i}")],
        [B("🗓 الموعد", f"a:posts:set:{i}:next_at"), B("🔁 التكرار", f"a:posts:rep:{i}")],
        [B("🔁 تحديث المنشور", f"a:posts:upd:{i}"), B("🗑 حذف من القنوات", f"a:posts:wipe:{i}")] if live else None,
        [B("📁 حفظ كقالب", f"a:posts:copy:{i}:1"), B("🗑 حذف", f"a:posts:del:{i}")]))


def content(msg):
    """يستخرج (النوع، الملف، النص) من رسالة المشرف."""
    for m in ("animation", "photo", "video", "document", "audio"):  # الصورة المتحركة تأتي أيضًا document
        f = getattr(msg, m)
        if f:
            return m, (f[-1] if m == "photo" else f).file_id, msg.caption_html or ""
    if not msg.text:
        raise Bad("هذا النوع غير مدعوم. أرسل نصًا أو صورة أو فيديو أو ملفًا.")
    return None, None, msg.text_html


async def i_post_new(update, ctx, target):
    c, m = core(ctx), update.message
    media, fid, body = content(m)
    title = ((m.text or m.caption or "").strip().split("\n")[0] or "إعلان")[:45]
    i = c.db.insert("posts", title=title, media=media, file_id=fid, body=body, buttons="",
                    targets=json.dumps(["users"] if target == "users" else []), at=now())
    c.audit(update.effective_user.id, "إنشاء إعلان", f"#{i}")
    await s_posts(update, ctx, "view", str(i))


async def i_post_body(update, ctx, i):
    c = core(ctx)
    media, fid, body = content(update.message)
    old = c.db.one("SELECT * FROM posts WHERE id=?", i)
    if old["media"] and not media:  # نص فقط: يغير التعليق ويبقي الصورة
        media, fid = old["media"], old["file_id"]
    elif media and not old["media"] and c.db.val("SELECT COUNT(*) FROM sent WHERE post_id=?", i):
        raise Bad("نُشر هذا الإعلان نصًا، ولا يمكن إضافة وسائط إليه. أنشئ إعلانًا جديدًا.")
    c.db.run("UPDATE posts SET media=?, file_id=?, body=? WHERE id=?", media, fid, body, i)
    c.audit(update.effective_user.id, "تعديل إعلان", f"#{i}")
    await s_posts(update, ctx, "view", str(i))


async def s_sched(update, ctx, act=None, i=None):
    c = core(ctx)
    if act == "off":
        c.db.run("UPDATE posts SET next_at=NULL WHERE id=?", int(i))
        c.audit(update.effective_user.id, "إلغاء جدولة", f"#{i}")
    ps = c.db.q("SELECT * FROM posts WHERE next_at IS NOT NULL ORDER BY next_at LIMIT 30")
    await show(update, f"🗓 <b>المنشورات المجدولة</b>\nالمنطقة الزمنية: {c.S('tz')}\n\n" + ("\n".join(
        f"• {c.fmt(p['next_at'])} — {escape(p['title'] or '')} ({posts.REPEAT.get(p['repeat'] or '', '—')})" for p in ps) or "لا يوجد. أنشئ إعلانًا ثم حدد موعده."),
        bk("home", B("➕ إعلان جديد", "a:posts:new") if "posts" in c.perms(update.effective_user.id) else None,
           *[B(f"❌ إلغاء: {p['title']}"[:50], f"a:sched:off:{p['id']}") for p in ps]))


async def s_cast(update, ctx, act=None):
    c = core(ctx)
    n = c.db.val("SELECT COUNT(*) FROM users WHERE notify=1 AND banned=0 AND blocked=0")
    off = c.db.val("SELECT COUNT(*) FROM users WHERE notify=0")
    if act == "new":
        ask(ctx, "post_new", "users")
        return await show(update, "أرسل محتوى الإذاعة: نص أو صورة أو فيديو أو ملف.\nلن يُرسل شيء قبل المعاينة والتأكيد." + CANCEL)
    rs = c.db.q("SELECT r.*, p.title FROM runs r LEFT JOIN posts p ON p.id=r.post_id WHERE r.target='users' ORDER BY r.id DESC LIMIT 5")
    await show(update, f"📨 <b>الإذاعة الجماعية</b>\n\nستصل إلى <b>{n}</b> مستخدم.\n🔕 أوقفوا الإشعارات: {off} (لن تصلهم)\n\n" + "\n".join(
        f"• {escape(r['title'] or 'محذوف')}: ✅ {r['ok']} | ❌ {r['fail']}" for r in rs), bk("home", B("➕ إذاعة جديدة", "a:cast:new")))


# ---------- الروابط ----------
async def s_urls(update, ctx, act=None, i=None, *a):
    c, admin = core(ctx), update.effective_user.id
    if act == "add":
        ask(ctx, "url_new", i)
        return await show(update, f"{SLOTS[i]}\nأرسل بالصيغة:\n<code>الاسم - https://رابط</code>\nمثال: قناة واتساب - https://whatsapp.com/channel/..." + CANCEL)
    x = c.db.one("SELECT * FROM urls WHERE id=?", int(i)) if i else None
    if not x:
        us = c.db.q("SELECT * FROM urls ORDER BY slot, id")
        t = "🔗 <b>الروابط</b>\n" + "\n".join(f"\n<b>{v}</b>\n" + ("\n".join(f"• {escape(u['title'])}: {escape(u['url'])}" for u in us if u["slot"] == k) or "—")
                                             for k, v in SLOTS.items())
        return await show(update, t + "\n\nℹ️ روابط واتساب للعرض فقط: لا يستطيع البوت التحقق من الاشتراك فيها.", bk(
            "home", *[B(f"✏️ {u['title']}", f"a:urls:view:{u['id']}") for u in us], *[B(f"➕ {v}", f"a:urls:add:{k}") for k, v in SLOTS.items()]))
    if act == "del":
        c.db.run("DELETE FROM urls WHERE id=?", x["id"])
        c.audit(admin, "حذف رابط", x["url"])
        return await s_urls(update, ctx)
    await show(update, f"🔗 <b>{escape(x['title'])}</b>\n{escape(x['url'])}", bk(
        "urls", [B("✏️ الاسم", f"a:urls:set:{x['id']}:title"), B("✏️ الرابط", f"a:urls:set:{x['id']}:url")], B("🗑 حذف", f"a:urls:del:{x['id']}")))


async def i_url_new(update, ctx, slot):
    c, m = core(ctx), update.message
    title, sep, url = (m.text or "").rpartition(" - ")
    if not sep or not title.strip() or not re.fullmatch(r"https?://[^\s<>\"]+\.[^\s<>\"]+", url.strip()):
        raise Bad("الصيغة: الاسم - https://رابط")
    c.db.insert("urls", slot=slot, title=title.strip()[:60], url=url.strip())
    c.audit(update.effective_user.id, "إضافة رابط", url.strip())
    await s_urls(update, ctx)


# ---------- القنوات ----------
async def s_chans(update, ctx, act=None, chat=None, flag=None):
    c, admin = core(ctx), update.effective_user.id
    if act == "add":
        ask(ctx, "chan_new")
        return await show(update, "1. اجعل البوت مشرفًا في القناة أو المجموعة، بصلاحيتي دعوة المستخدمين ونشر الرسائل.\n"
                                  "2. أرسل معرفها مثل <code>@mychannel</code>، أو حوّل منها منشورًا إلى هنا." + CANCEL)
    x = c.db.one("SELECT * FROM channels WHERE chat_id=?", int(chat)) if chat else None
    if not x:
        cs = c.db.q("SELECT * FROM channels ORDER BY main DESC, title")
        return await show(update, "📣 <b>القنوات والمجموعات</b>\n⭐ رئيسية  🔒 اشتراك إجباري  🎯 مهمة  ✍️ يمكن النشر فيها", bk(
            "home", B("➕ إضافة قناة", "a:chans:add"), *[B("".join(e for k, e in (("main", "⭐"), ("required", "🔒"), ("task", "🎯"), ("can_post", "✍️")) if y[k]) +
                                                        " " + y["title"], f"a:chans:view:{y['chat_id']}") for y in cs]))
    if act == "tog" and flag in ("required", "task", "main"):
        if flag == "main":
            with c.db.tx():
                c.db.run("UPDATE channels SET main=0")
                c.db.run("UPDATE channels SET main=1, required=1 WHERE chat_id=?", x["chat_id"])
                c.db.run("UPDATE users SET chan_link=NULL")  # الروابط القديمة تخص القناة السابقة
        elif flag == "required" and x["main"]:
            return await toast(update, "القناة الرئيسية إجبارية دائمًا. عيّن قناة رئيسية أخرى أولًا.", True)
        else:
            c.db.run(f"UPDATE channels SET {flag}=1-{flag} WHERE chat_id=?", x["chat_id"])
        c.audit(admin, "تعديل قناة", f"{x['title']} {flag}")
        x = c.db.one("SELECT * FROM channels WHERE chat_id=?", x["chat_id"])
    if act == "del":
        if x["main"]:
            return await toast(update, "لا يمكن حذف القناة الرئيسية. عيّن غيرها أولًا.", True)
        c.db.run("DELETE FROM channels WHERE chat_id=?", x["chat_id"])
        c.audit(admin, "حذف قناة", x["title"])
        return await s_chans(update, ctx)
    y = lambda k: "نعم" if x[k] else "لا"
    i = x["chat_id"]
    await show(update, f"📣 <b>{escape(x['title'])}</b>\n{escape(x['url'] or '')}\n<code>{i}</code>\n\nيمكن النشر فيها: {y('can_post')}", bk(
        "chans", [B(f"🔒 إجباري: {y('required')}", f"a:chans:tog:{i}:required"), B(f"🎯 مهمة: {y('task')}", f"a:chans:tog:{i}:task")],
        B("⭐ اجعلها الرئيسية", f"a:chans:tog:{i}:main") if not x["main"] else None, B("🗑 حذف من البوت", f"a:chans:del:{i}") if not x["main"] else None))


async def i_chan_new(update, ctx):
    c, m = core(ctx), update.message
    o = m.forward_origin
    raw = re.sub(r"^(https?://)?t\.me/", "@", (m.text or "").strip())
    if o and getattr(o, "chat", None):
        ref = o.chat.id
    elif re.fullmatch(r"@\w{4,}", raw):
        ref = raw
    elif re.fullmatch(r"-\d{5,20}", raw):
        ref = int(raw)
    else:
        raise Bad("أرسل المعرف مثل @mychannel أو حوّل منشورًا من القناة.")
    try:
        x = await c.add_channel(ctx.bot, ref, required=1)
    except TelegramError as e:
        raise Bad(f"تعذرت الإضافة: {e}\nتأكد أن البوت مشرف في القناة.")
    c.audit(update.effective_user.id, "إضافة قناة", x["title"])
    await s_chans(update, ctx, "view", str(x["chat_id"]))


# ---------- الفائزون ----------
WST = {"pending": "⏳ بانتظار الموافقة", "approved": "👍 معتمد ولم يُسلَّم", "delivered": "✅ سُلّم", "rejected": "🚫 مرفوض"}


async def s_winners(update, ctx, act=None, i=None):
    c, admin = core(ctx), update.effective_user.id
    if act == "code":
        ask(ctx, "code")
        return await show(update, "أرسل كود الاستحقاق للتحقق منه واستخدامه." + CANCEL)
    if act in ("ok", "no", "use"):
        w = c.db.one("SELECT * FROM winners WHERE id=?", int(i))
        if act == "ok" and w["status"] in ("pending", "approved"):
            r = await c.deliver(ctx.bot, w["id"])
            c.audit(admin, "اعتماد فائز", f"#{i} {r}")
            await toast(update, {"delivered": "✅ اعتُمد وسُلّم المحتوى.", "failed": "اعتُمد، لكن تعذر إرسال المحتوى للفائز.",
                                 "approved": "اعتُمد. لا يوجد محتوى محفوظ، فسلّمه الجائزة بنفسك."}[r], True)
        elif act == "no" and w["status"] == "pending":
            c.db.run("UPDATE winners SET status='rejected' WHERE id=?", w["id"])
            c.audit(admin, "رفض فائز", f"#{i}")
            await c.send(ctx.bot, w["user_id"], c.T("win.reject", comp=escape(c.comp(w["comp_id"])["title"])))
        elif act == "use":
            c.use_code(w["code"], admin)
            c.audit(admin, "استخدام كود", w["code"])
    if i:
        w = c.db.one("SELECT w.*, c.title, u.name, u.username FROM winners w JOIN comps c ON c.id=w.comp_id "
                     "LEFT JOIN users u ON u.user_id=w.user_id WHERE w.id=?", int(i))
        rows = [[B("✅ اعتماد وتسليم", f"a:winners:ok:{i}")] + ([B("🚫 رفض", f"a:winners:no:{i}")] if w["status"] == "pending" else [])] if w["status"] in ("pending", "approved") else []
        if not w["used_at"] and w["status"] != "rejected":
            rows.append(B("🎟 تعليم الكود كمستخدم", f"a:winners:use:{i}"))
        return await show(update, f"🏆 <b>{escape(w['title'])}</b>\n👤 {escape(w['name'] or '')}" + (f" @{w['username']}" if w["username"] else "") +
                          f" (<code>{w['user_id']}</code>)\nالنتيجة: {w['score']}\nالحالة: {WST[w['status']]}\nالكود: <code>{w['code']}</code> " +
                          (f"(استُخدم {c.fmt(w['used_at'])})" if w["used_at"] else "(لم يُستخدم)") + f"\nالتاريخ: {c.fmt(w['at'])}",
                          bk("winners", *rows, B("👥 مراجعة دعواته", f"a:users:refs:{w['user_id']}") if "users" in c.perms(admin) else None))
    ws = c.db.q("SELECT w.id, w.status, u.name, c.title FROM winners w JOIN comps c ON c.id=w.comp_id LEFT JOIN users u ON u.user_id=w.user_id "
                "ORDER BY CASE w.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END, w.id DESC LIMIT 30")
    await show(update, f"🥇 <b>الفائزون</b>: {c.db.val('SELECT COUNT(*) FROM winners')}", bk(
        "home", B("🎟 التحقق من كود", "a:winners:code"), *[B(f"{WST[w['status']][0]} {w['name'] or ''} — {w['title']}"[:55], f"a:winners:view:{w['id']}") for w in ws]))


async def i_code(update, ctx):
    c, admin = core(ctx), update.effective_user.id
    st, r = c.use_code(update.message.text or "", admin)
    if st == "ok":
        c.audit(admin, "استخدام كود", r["code"])
    who = escape((c.user(r["user_id"]) or {}).get("name") or "") if r else ""
    await show(update, {"ok": f"✅ كود صحيح لصاحبه <b>{who}</b>، وعُلّم الآن كمستخدم.", "rejected": "🚫 هذا الكود مرفوض.",
                        "used": f"⚠️ استُخدم هذا الكود من قبل: {c.fmt(r['used_at']) if r else ''}", "none": "❌ كود غير موجود."}[st], bk("winners"))


# ---------- الإعدادات والنصوص ----------
async def s_settings(update, ctx, act=None, key=None):
    c, admin = core(ctx), update.effective_user.id
    keys, tkeys = list(SETTINGS), list(TEXTS)
    if act == "edit":
        key = keys[int(key)]
        label, _, kind = SETTINGS[key]
        if kind == "bool":
            c.db.set("s:" + key, 1 - c.S(key))
            c.audit(admin, "تعديل إعداد", label)
        else:
            ask(ctx, "setting", key)
            return await show(update, f"⚙️ <b>{label}</b>\nالحالي: <code>{escape(str(c.S(key)))}</code>\n\nأرسل القيمة الجديدة." + CANCEL)
    if act == "texts":
        p = int(key or 0)
        part = tkeys[p * PER:(p + 1) * PER]
        nav = [B("◀️ السابق", f"a:settings:texts:{p - 1}")] * (p > 0) + [B("التالي ▶️", f"a:settings:texts:{p + 1}")] * ((p + 1) * PER < len(tkeys))
        return await show(update, "📝 <b>النصوص والأزرار</b>\nاختر نصًا لتعديله:", bk("settings", *[
            B(re.sub(r"<[^>]+>", "", c.T(k)).replace("\n", " ")[:45], f"a:settings:text:{tkeys.index(k)}") for k in part], nav))
    if act in ("text", "reset"):
        k = tkeys[int(key)]
        if act == "reset":
            c.db.run("DELETE FROM kv WHERE key=?", "t:" + k)
            c.audit(admin, "استعادة نص", k)
            return await toast(update, "أُعيد النص الأصلي.", True)
        ask(ctx, "text", k)
        marks = " ".join(sorted(set(re.findall(r"\{\w+\}", TEXTS[k]))))
        return await show(update, f"📝 <b>النص الحالي:</b>\n\n{c.T(k)}\n\n———\nأرسل النص الجديد." + (f"\nأبقِ الرموز كما هي: <code>{marks}</code>" if marks else "") + CANCEL,
                          bk("settings:texts", B("↩️ استعادة الأصلي", f"a:settings:reset:{key}")))
    val = lambda k: ("✅" if c.S(k) else "❌") if SETTINGS[k][2] == "bool" else str(c.S(k))[:18]
    await show(update, "⚙️ <b>الإعدادات</b>", bk("home", B("📝 النصوص والأزرار", "a:settings:texts:0"),
                                                *[B(f"{SETTINGS[k][0]}: {val(k)}"[:60], f"a:settings:edit:{i}") for i, k in enumerate(keys)]))


async def i_setting(update, ctx, key):
    c = core(ctx)
    c.db.set("s:" + key, parse(c, SETTINGS[key][2], update.message))
    c.audit(update.effective_user.id, "تعديل إعداد", SETTINGS[key][0])
    await s_settings(update, ctx)


async def i_text(update, ctx, key):
    c, m = core(ctx), update.message
    if not m.text:
        raise Bad("أرسل نصًا.")
    c.db.set("t:" + key, m.text.strip()[:60] if key.startswith("btn.") else m.text_html)
    c.audit(update.effective_user.id, "تعديل نص", key)
    await show(update, "✅ حُفظ النص الجديد.", bk("settings:texts:" + str(list(TEXTS).index(key) // PER)))


# ---------- المشرفون (للمالك) ----------
async def s_admins(update, ctx, act=None, uid=None, sec=None):
    c, admin = core(ctx), update.effective_user.id
    if act == "add":
        ask(ctx, "admin_new")
        return await show(update, "أرسل رقم المشرف الجديد (يعرفه بإرسال /id للبوت)." + CANCEL)
    if act == "log":
        rs = c.db.q("SELECT a.*, u.name FROM audit a LEFT JOIN users u ON u.user_id=a.admin_id ORDER BY a.id DESC LIMIT 25")
        return await show(update, "🧾 <b>سجل المشرفين</b>\n\n" + ("\n".join(
            f"{c.fmt(r['at'])} — {escape(r['name'] or str(r['admin_id']))}: {escape(r['action'])} {escape((r['detail'] or '')[:60])}" for r in rs) or "فارغ."), bk("admins"))
    if uid:
        uid = int(uid)
        p = set(json.loads(c.db.val("SELECT perms FROM admins WHERE user_id=?", uid) or "[]"))
        if act == "tog" and sec in SECTIONS and sec not in OWNER_ONLY:
            p ^= {sec}
            c.db.run("UPDATE admins SET perms=? WHERE user_id=?", json.dumps(sorted(p)), uid)
            c.audit(admin, "صلاحية", f"{uid} {sec} {'+' if sec in p else '-'}")
        if act == "del":
            c.db.run("DELETE FROM admins WHERE user_id=?", uid)
            c.audit(admin, "إزالة مشرف", uid)
        else:
            return await show(update, f"👨‍💻 <b>{escape((c.user(uid) or {}).get('name') or str(uid))}</b>\nاضغط لمنح الصلاحية أو سحبها:", bk("admins", *[
                B(("✅ " if k in p else "▫️ ") + v, f"a:admins:tog:{uid}:{k}") for k, v in SECTIONS.items() if k not in OWNER_ONLY], B("🗑 إزالة المشرف", f"a:admins:del:{uid}")))
    rs = c.db.q("SELECT a.user_id, COALESCE(u.name, a.name) AS name FROM admins a LEFT JOIN users u ON u.user_id=a.user_id")
    await show(update, "👨‍💻 <b>المشرفون</b>\nالمالك يُحدد من ADMIN_IDS في الاستضافة. هذا القسم والنسخ الاحتياطي للمالك فقط.", bk(
        "home", [B("➕ إضافة مشرف", "a:admins:add"), B("🧾 السجل", "a:admins:log")], *[B(r["name"] or str(r["user_id"]), f"a:admins:view:{r['user_id']}") for r in rs]))


async def i_admin_new(update, ctx):
    c, raw = core(ctx), (update.message.text or "").strip()
    if not raw.isdecimal() or len(raw) > 15:
        raise Bad("أرسل الرقم فقط.")
    # يبدأ بصلاحيات محدودة، والمالك يوسعها بنفسه
    c.db.run("INSERT INTO admins(user_id, name, perms) VALUES(?,?,?) ON CONFLICT DO NOTHING", int(raw), raw, json.dumps(["stats", "users"]))
    c.audit(update.effective_user.id, "إضافة مشرف", raw)
    await s_admins(update, ctx, "view", raw)


# ---------- التقارير والنسخ والصيانة ----------
async def s_reports(update, ctx, act=None):
    c, admin = core(ctx), update.effective_user.id
    kinds = {"users": "المستخدمون", "refs": "الإحالات", "win": "الفائزون"}
    if act:
        data, name = (reports.xlsx(c), "eastshadow.xlsx") if act == "xlsx" else (reports.to_csv(c, kinds[act]), f"{act}.csv")
        c.audit(admin, "تصدير", name)
        return await update.effective_chat.send_document(data, filename=name)
    await show(update, "📥 <b>تصدير التقارير</b>\nالملفات تحوي بيانات الطلاب، فلا تنشرها.", bk(
        "home", B("📗 Excel كامل", "a:reports:xlsx"), *[B(f"📄 CSV: {v}", f"a:reports:{k}") for k, v in kinds.items()]))


async def s_backup(update, ctx, act=None):
    c = core(ctx)
    if act == "now":
        p = reports.backup(c)
        c.audit(update.effective_user.id, "نسخة احتياطية", p.name)
        return await update.effective_chat.send_document(p.read_bytes(), filename=p.name, caption="💾 احفظها في مكان آمن. للاستعادة راجع README.")
    await show(update, f"💾 <b>النسخ الاحتياطي</b>\nالقاعدة: {'PostgreSQL' if c.db.pg else 'SQLite'}\nالنسخ اليومي: {'يعمل' if c.S('backup') else 'متوقف'} (يُحفظ آخر 7)",
               bk("home", B("💾 نسخة الآن", "a:backup:now")))


async def s_maint(update, ctx, act=None):
    c = core(ctx)
    on = c.db.get("s:maintenance") == "1"
    if act == "tog":
        on = not on
        c.db.set("s:maintenance", int(on))
        c.audit(update.effective_user.id, "الصيانة", "تشغيل" if on else "إيقاف")
    await show(update, f"🛠 <b>وضع الصيانة</b>: {'يعمل' if on else 'متوقف'}\nعند تشغيله يتوقف البوت عن الرد على غير المشرفين، ويستمر احتساب الانضمام.",
               bk("home", B("إيقاف الصيانة" if on else "تشغيل الصيانة", "a:maint:tog")))


HANDLERS = {k: globals()["s_" + k] for k in SECTIONS}
INPUTS = {  # الإدخال: (الدالة، القسم المطلوب)
    "user_find": (i_user_find, "users"), "reply": (i_reply, "users"), "points": (i_points, "users"), "ban": (i_ban, "ban"),
    "comp_new": (i_comp_new, "comps"), "questions": (i_questions, "comps"), "store_new": (i_store_new, "store"),
    "post_new": (i_post_new, None), "post_body": (i_post_body, "posts"), "url_new": (i_url_new, "urls"), "chan_new": (i_chan_new, "chans"),
    "code": (i_code, "winners"), "setting": (i_setting, "settings"), "text": (i_text, "settings"), "admin_new": (i_admin_new, "admins"),
    "field": (i_field, None),
}


def allowed(c, uid, sec, act=None):
    p = c.perms(uid)
    # صاحب صلاحية الإذاعة وحدها يحتاج شاشة المنشور لمعاينة إذاعته وإرسالها
    return sec in p or (sec == "posts" and "cast" in p and act in ("view", "prev", "go", "runs", "halt", "to", "body", "set"))


async def button(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    _, sec, *args = update.callback_query.data.split(":")
    ctx.user_data.pop("ask", None)
    if not c.is_admin(uid):
        return await toast(update, "للمشرفين فقط.", True)
    if sec == "home":
        return await panel(update, ctx)
    if sec not in HANDLERS or not allowed(c, uid, sec, args[0] if args else None):
        return await toast(update, "ليست لديك صلاحية هذا القسم.", True)
    if args and args[0] == "set" and sec in FIELDS:
        if args[2] in FIELDS[sec]:
            await ask_field(update, ctx, sec, args[1], args[2])
        return
    await HANDLERS[sec](update, ctx, *args)


async def on_input(update, ctx, name, args):
    """رسالة من مشرف ردًا على سؤال من اللوحة. تُفحص الصلاحية من جديد."""
    c, uid = core(ctx), update.effective_user.id
    fn, sec = INPUTS[name]
    if name == "field":
        sec = args[0]
    ok = allowed(c, uid, sec, "set") if sec else bool({"posts", "cast"} & c.perms(uid))
    if name == "post_new" and args[0] == "users":
        ok = "cast" in c.perms(uid)
    if not ok:
        return
    try:
        await fn(update, ctx, *args)
    except Bad as e:
        ask(ctx, name, *args)
        await update.message.reply_text(f"⚠️ {e}\n\nحاول مجددًا أو أرسل /cancel")


# ---------- أوامر النسخة الأولى ----------
async def cmd_stats(update, ctx):
    """الطلاب: إحصائياتهم. المشرف: كم انضم عبر كل طالب."""
    import user
    c = core(ctx)
    if "comps" not in c.perms(update.effective_user.id):
        return await user.command("stats")(update, ctx)
    cs = c.active()
    if len(cs) == 1:
        return await comp_rank(update, ctx, cs[0])
    if not cs:
        cs = c.db.q("SELECT * FROM comps WHERE status='ended' ORDER BY id DESC LIMIT 5")
    await show(update, "📊 اختر المسابقة:", bk("comps", *[B(x["title"], f"a:comps:rank:{x['id']}") for x in cs]))


async def cmd_new(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    if "comps" not in c.perms(uid):
        return
    title = " ".join(ctx.args)[:120] or "مسابقة ظل الشرق"
    i = c.db.insert("comps", kind="invite", title=title, descr="", terms=COMMON, prize="", content="", start_at=now(), end_at=None,
                    status="active", target=0, winners=3, delivery="manual")
    c.audit(uid, "فتح مسابقة", f"#{i} {title}")
    await s_comps(update, ctx, "view", str(i))


async def cmd_end(update, ctx):
    c = core(ctx)
    if "comps" not in c.perms(update.effective_user.id):
        return
    cs = c.active()
    if ctx.args and ctx.args[0].isdecimal() and len(cs) == 1 and not cs[0]["target"]:
        c.db.run("UPDATE comps SET winners=? WHERE id=?", max(1, min(int(ctx.args[0]), 50)), cs[0]["id"])
    await show(update, "🏁 أي مسابقة تريد إنهاءها؟" if cs else "لا توجد مسابقة مفتوحة.", bk("comps", *[B(x["title"], f"a:comps:end:{x['id']}") for x in cs]))


async def cancel(update, ctx):
    had = ctx.user_data.pop("ask", None)
    await update.effective_chat.send_message("أُلغي." if had else "لا يوجد ما يُلغى.")
