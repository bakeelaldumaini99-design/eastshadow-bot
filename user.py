"""واجهة المستخدم: القائمة، المسابقات، الدعوات، المهام، الحساب."""
import json
import logging
from html import escape

from telegram.error import BadRequest, TelegramError
from telegram.ext import ApplicationHandlerStop

from core import B, KB, bar, inside, retry
from db import now

log = logging.getLogger("user")


def core(ctx):
    return ctx.bot_data["core"]


async def show(update, text, kb=None):
    """يعدل الرسالة نفسها عند ضغط زر، ويرسل جديدة عند الأمر."""
    q = update.callback_query
    if q and q.message and getattr(q.message, "text", None):
        try:
            return await q.edit_message_text(text, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
        except BadRequest as e:
            if "not modified" in str(e).lower():
                return
            if "can't be edited" not in str(e).lower() and "not found" not in str(e).lower():
                raise
    await update.effective_chat.send_message(text, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)


async def toast(update, text, alert=False):
    q = update.callback_query
    if q:
        await q.answer(text[:200], show_alert=alert)
    else:
        await update.effective_chat.send_message(text, parse_mode="HTML")


def home_kb(c):
    site = c.urls("site")
    t = lambda k: c.T("btn." + k)
    return KB([B(t("comps"), "u:comps"), B(t("free"), "u:free")],
              [B(t("link"), "u:link"), B(t("stats"), "u:stats")],
              [B(t("top"), "u:top"), B(t("tasks"), "u:tasks")],
              [B(t("scholar"), "u:scholar"), B(t("csca"), "u:csca")],
              [B(t("site"), url=site[0]["url"]) if site else B(t("site"), "u:site"), B(t("chans"), "u:chans")],
              [B(t("support"), "u:support"), B(t("terms"), "u:terms")],
              [B(t("me"), "u:me")])


def back(c, *rows):
    return KB(*rows, B(c.T("btn.home"), "u:home"))


# ---------- الحارس: التسجيل والحظر والصيانة ----------
async def guard(update, ctx):
    u, chat = update.effective_user, update.effective_chat
    if not u or u.is_bot or not chat or chat.type != "private" or not (update.message or update.callback_query):
        return
    c = core(ctx)
    msg = update.message
    payload = ""
    if msg and msg.text and msg.text.startswith("/start"):
        payload = (msg.text.split(maxsplit=1) + [""])[1].strip()
    await c.register(ctx.bot, u, payload)
    admin = c.is_admin(u.id)
    block = None
    if c.user(u.id)["banned"] and u.id not in c.owners:
        block = "banned"
    elif c.db.get("s:maintenance") == "1" and not admin:
        block = "maint"
    if block:
        if update.callback_query:
            await update.callback_query.answer(c.T(block)[:200], show_alert=True)
        else:
            await chat.send_message(c.T(block), parse_mode="HTML")
        raise ApplicationHandlerStop


async def gate(update, ctx):
    """الاشتراك الإجباري. يعيد True إذا اكتمل، ويحتسب دعوة صاحبه عندها."""
    c, uid = core(ctx), update.effective_user.id
    fresh = bool(update.callback_query and update.callback_query.data == "u:check")
    try:
        miss = await c.missing(ctx.bot, uid, fresh)
    except TelegramError:
        await show(update, c.T("gate.error"), KB(B("🔄 حاول مجددًا", "u:check")))
        return False
    if not miss:
        await c.validate(ctx.bot, uid)
        return True
    if fresh:
        await toast(update, c.T("gate.no"), True)
        return False
    await show(update, c.T("gate"), KB(*[B(f"📢 {x['title']}", url=x["url"]) for x in miss], B(c.T("btn.check"), "u:check")))
    return False


# ---------- الصفحات ----------
async def home(update, ctx):
    c = core(ctx)
    await show(update, c.T("home", name=escape(update.effective_user.first_name or "")), home_kb(c))


async def link(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    c.enroll(uid)
    text = c.T("link", link=c.deep_link(uid), valid=c.valid_count(uid))
    for x in c.active("invite"):
        if x["target"]:
            s = c.score(x, uid)
            text += f"\n\n🏆 {escape(x['title'])}\n{bar(s, x['target'])}  ({s}/{x['target']})"
    await show(update, text, back(c, B(c.T("btn.share"), url=c.share_url(uid)),
                                  [B(c.T("btn.ad"), "u:ad"), B("📢 رابط القناة المباشر", "u:chanlink")]))


async def ad(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    await update.effective_chat.send_message(c.T("ad", link=c.deep_link(uid)), parse_mode="HTML")
    await update.effective_chat.send_message("👆 إعلانك الجاهز. حوّله إلى أصدقائك أو انسخه.",
                                             reply_markup=back(c, B(c.T("btn.share"), url=c.share_url(uid))))


async def chanlink(update, ctx):
    """رابط دعوة القناة الفريد (وظيفة النسخة الأولى): يحتسب من ينضم منه مباشرة."""
    c, uid = core(ctx), update.effective_user.id
    c.enroll(uid)
    url, m = c.user(uid)["chan_link"], c.main()
    if not url and m:
        try:
            url = (await retry(ctx.bot.create_chat_invite_link, m["chat_id"], name=str(uid))).invite_link
            c.db.run("UPDATE users SET chan_link=? WHERE user_id=?", url, uid)
        except TelegramError:
            log.exception("create_chat_invite_link")
    if not url:
        return await show(update, "تعذر إنشاء رابط القناة الآن. استخدم رابط دعوتك الأساسي.", back(c, B(c.T("btn.link"), "u:link")))
    await show(update, f"📢 <b>رابط القناة المباشر</b>\n{url}\n\nمن ينضم إلى القناة من هذا الرابط يُحتسب لك أيضًا، "
                       "إذا كان جديدًا واستوفى الشروط.", back(c, B(c.T("btn.link"), "u:link")))


def next_goal(c, n):
    for count, pts in c.pairs("milestones"):
        if n < count:
            return f"\n🎯 المكافأة التالية عند {count} دعوة ({pts} نقطة)، بقي <b>{count - n}</b>"
    return ""


async def stats(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    by = {r["status"]: r["n"] for r in c.db.q("SELECT status, COUNT(*) AS n FROM referrals WHERE inviter=? GROUP BY status", uid)}
    n = by.get("valid", 0)
    t = (f"📊 <b>إحصائياتك</b>\n\n✅ دعوات صحيحة: <b>{n}</b>\n⏳ لم يكملوا الاشتراك: {by.get('pending', 0)}\n"
         f"🚪 غادروا: {by.get('left', 0)}\n🚫 غير محتسبة: {by.get('rejected', 0)}\n⭐ نقاطك: <b>{c.points(uid)}</b>") + next_goal(c, n)
    for x in c.active():
        s = c.score(x, uid)
        t += f"\n\n🏆 {escape(x['title'])}: <b>{s}</b>"
        if x["target"]:
            t += f"\n{bar(s, x['target'])}\nالمتبقي: <b>{max(0, x['target'] - s)}</b>"
    await show(update, t, back(c, [B(c.T("btn.link"), "u:link"), B(c.T("btn.top"), "u:top")]))


async def top(update, ctx, cid=None):
    c, comps = core(ctx), core(ctx).active()
    x = c.comp(int(cid)) if cid else comps[0] if comps else c.db.one("SELECT * FROM comps WHERE status='ended' ORDER BY id DESC LIMIT 1")
    if not x or x["status"] == "draft":
        return await show(update, c.T("board.empty"), back(c))
    s = c.score(x, update.effective_user.id)
    await show(update, c.board(x) + f"\n\n👤 نتيجتك: <b>{s}</b>",
               back(c, *[B(f"🏆 {y['title']}", f"u:top:{y['id']}") for y in comps if y["id"] != x["id"]]))


async def comps(update, ctx):
    c = core(ctx)
    live = c.active()
    soon = c.db.q("SELECT * FROM comps WHERE status='active' AND start_at>? ORDER BY start_at", now())
    if not live and not soon:
        return await show(update, "🏆 لا توجد مسابقات مفتوحة الآن. تابع قناتنا للجديد.", back(c))
    await show(update, "🏆 <b>المسابقات الحالية</b>\nاختر مسابقة:",
               back(c, *[B(("🧠 " if x["kind"] == "quiz" else "🎁 ") + x["title"], f"u:comp:{x['id']}") for x in live],
                    *[B("⏳ " + x["title"], f"u:comp:{x['id']}") for x in soon]))


async def comp(update, ctx, cid):
    c, uid = core(ctx), update.effective_user.id
    x = c.comp(int(cid))
    if not x or x["status"] == "draft":
        return await comps(update, ctx)
    t = f"🏆 <b>{escape(x['title'])}</b>\n\n{x['descr'] or ''}\n\n🎁 الجائزة: {escape(x['prize'] or '—')}\n🗓 البداية: {c.fmt(x['start_at'])}\n🏁 النهاية: " + (
        c.fmt(x["end_at"]) if x["end_at"] else "مفتوحة")
    live, rows = c.running(x), []
    s = c.score(x, uid)
    if x["kind"] == "quiz":
        total = c.db.val("SELECT COUNT(*) FROM questions WHERE comp_id=? AND active=1", x["id"])
        t += f"\n\n🧠 إجاباتك الصحيحة: <b>{s}</b> من {total}"
        if live and c.next_question(uid, x["id"]):
            rows.append(B("▶️ ابدأ / أكمل الأسئلة", f"u:play:{x['id']}"))
    else:
        t += f"\n\n{bar(s, x['target'])}\n✅ {s}/{x['target']} — المتبقي: <b>{max(0, x['target'] - s)}</b>" if x["target"] else f"\n\n✅ دعواتك: <b>{s}</b>"
        if live:
            rows.append(B(c.T("btn.link"), "u:link"))
    if not live:
        t += "\n\n" + ("⏳ لم تبدأ بعد." if x["status"] == "active" and x["start_at"] > now() else "🏁 انتهت المسابقة.")
    rows.append([B(c.T("btn.top"), f"u:top:{x['id']}"), B(c.T("btn.terms"), f"u:terms:{x['id']}")])
    await show(update, t, back(c, *rows))


async def free(update, ctx):
    f = core(ctx).db.get("s:featured")
    x = core(ctx).comp(int(f)) if f else None
    if x and x["status"] == "active":
        return await comp(update, ctx, x["id"])
    await comps(update, ctx)


async def terms(update, ctx, cid=None):
    c = core(ctx)
    x = c.comp(int(cid)) if cid else None
    t = f"📜 <b>شروط {escape(x['title'])}</b>\n\n{x['terms']}" if x and x["terms"] else c.T("terms")
    await show(update, t, back(c, *([] if cid else [B("📜 " + y["title"], f"u:terms:{y['id']}") for y in c.active() if y["terms"]])))


def question_kb(c, q, tail):
    return back(c, *[B(o, f"u:ans:{q['id']}:{i}") for i, o in enumerate(json.loads(q["options"]))], tail)


async def play(update, ctx, cid):
    c, uid = core(ctx), update.effective_user.id
    x = c.comp(int(cid)) if int(cid) else None
    if x and not c.running(x):
        return await comp(update, ctx, cid)
    q = c.next_question(uid, int(cid))
    if not q:
        return await (comp(update, ctx, cid) if x else tasks(update, ctx))
    await show(update, f"🧠 <b>{escape(q['body'])}</b>", question_kb(c, q, None))


async def ans(update, ctx, qid, i):
    c, uid = core(ctx), update.effective_user.id
    r = c.answer(uid, int(qid), int(i))
    if not r:
        return await show(update, "سبق أن أجبت عن هذا السؤال أو أُغلق.", back(c))
    ok, q = r
    right = escape(json.loads(q["options"])[q["correct"]])
    nxt = c.next_question(uid, q["comp_id"]) if q["comp_id"] else None
    await show(update, (f"✅ إجابة صحيحة! +{c.S('p_quiz')} نقاط" if ok else f"❌ الإجابة الصحيحة: <b>{right}</b>"),
               back(c, B("▶️ السؤال التالي", f"u:play:{q['comp_id']}") if nxt else
                    B("🏆 المسابقة", f"u:comp:{q['comp_id']}") if q["comp_id"] else B(c.T("btn.tasks"), "u:tasks")))


async def tasks(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    done = bool(c.db.one("SELECT 1 AS x FROM ledger WHERE user_id=? AND key=?", uid, "daily:" + c.today()))
    rows = [B("✅ سجلت حضورك اليوم" if done else f"📅 تسجيل الحضور (+{c.S('p_daily')})", "u:daily")]
    if c.next_question(uid, 0):
        rows.append(B(f"🧠 سؤال اليوم (+{c.S('p_quiz')})", "u:play:0"))
    for x in c.db.q("SELECT * FROM channels WHERE task=1 ORDER BY chat_id"):
        if not c.db.one("SELECT 1 AS x FROM ledger WHERE user_id=? AND key=?", uid, f"chan:{x['chat_id']}"):
            rows.append([B(f"📢 {x['title']} (+{c.S('p_chan')})", url=x["url"]), B("تحقق ✅", f"u:chan:{x['chat_id']}")])
    rows += [B(f"🔗 ادعُ صديقًا (+{c.S('p_ref')})", "u:link"), B(c.T("btn.store"), "u:store")]
    await show(update, c.T("tasks", points=c.points(uid)) + f"\n🔥 أيام الحضور المتتالية: <b>{c.streak(uid)}</b>", back(c, *rows))


async def daily(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    ok = c.add_points(uid, "daily:" + c.today(), c.S("p_daily"))
    await toast(update, f"تم تسجيل حضورك +{c.S('p_daily')} ⭐" if ok else "سجلت حضورك اليوم. عد غدًا!")
    if ok:
        await tasks(update, ctx)


async def chan(update, ctx, chat):
    c, uid = core(ctx), update.effective_user.id
    x = c.db.one("SELECT * FROM channels WHERE chat_id=? AND task=1", int(chat))
    try:
        ok = x and await c.is_member(ctx.bot, x["chat_id"], uid, fresh=True)
    except TelegramError:
        ok = False
    if not ok:
        return await toast(update, "لم أجد اشتراكك في القناة. اشترك ثم اضغط تحقق.", True)
    new = c.add_points(uid, f"chan:{x['chat_id']}", c.S("p_chan"))
    await toast(update, f"+{c.S('p_chan')} ⭐" if new else "حصلت على مكافأة هذه القناة من قبل.")
    await tasks(update, ctx)


async def store(update, ctx):
    c, uid = core(ctx), update.effective_user.id
    items = c.db.q("SELECT * FROM store WHERE active=1 AND stock<>0 ORDER BY cost")
    await show(update, f"🛍 <b>متجر المكافآت</b>\n⭐ رصيدك: <b>{c.points(uid)}</b>" + ("" if items else "\n\nلا توجد مكافآت متاحة الآن."),
               back(c, *[B(f"{i['title']} — {i['cost']} ⭐", f"u:buy:{i['id']}") for i in items], B(c.T("btn.tasks"), "u:tasks")))


async def buy(update, ctx, iid, sure=None):
    c, uid = core(ctx), update.effective_user.id
    i = c.db.one("SELECT * FROM store WHERE id=? AND active=1", int(iid))
    if not i:
        return await store(update, ctx)
    if not sure:
        return await show(update, f"استبدال <b>{i['cost']}</b> نقطة بـ <b>{escape(i['title'])}</b>؟",
                          KB([B("✅ نعم", f"u:buy:{iid}:1"), B("إلغاء", "u:store")]))
    r = c.redeem(uid, int(iid))
    if isinstance(r, str):
        return await toast(update, r, True)
    if r["content"]:
        c.db.run("UPDATE orders SET status='delivered' WHERE id=?", r["id"])
    await show(update, f"✅ تم الاستبدال: <b>{escape(r['title'])}</b>\nالكود: <code>{r['code']}</code>\n\n" +
               (r["content"] or "ستسلمك الإدارة مكافأتك هنا."), back(c))
    await c.notify_admins(ctx.bot, f"🛍 طلب مكافأة: <b>{escape(r['title'])}</b>\n👤 {escape(update.effective_user.full_name)} "
                                   f"(<code>{uid}</code>)\nالكود: <code>{r['code']}</code>", "store")


async def page(update, ctx, name):
    c = core(ctx)
    slot = {"scholar": "scholar", "csca": "csca", "chans": "social"}[name]
    rows = [B(x["title"], url=x["url"]) for x in c.urls(slot)]
    if name == "chans":
        have = {x["url"].lower() for x in c.urls(slot)}
        rows += [B(f"📢 {x['title']}", url=x["url"]) for x in c.required() if x["url"].lower() not in have]
    else:
        rows += [B(c.T("btn.site"), url=x["url"]) for x in c.urls("site")[:1]]
        if name == "csca":
            rows.append(B(c.T("btn.free"), "u:free"))
    await show(update, c.T(name), back(c, *rows))


async def support(update, ctx):
    c = core(ctx)
    ctx.user_data["ask"] = ("support", [])
    await show(update, c.T("support"), back(c, *[B(x["title"], url=x["url"]) for x in c.urls("support")]))


async def me(update, ctx, toggle=None):
    c, uid = core(ctx), update.effective_user.id
    if toggle == "notify":
        c.db.run("UPDATE users SET notify=1-notify WHERE user_id=?", uid)
    u, b = c.user(uid), c.badges(uid)
    t = (f"👤 <b>{escape(u['name'] or '')}</b>\n🆔 <code>{uid}</code>\n📅 انضم: {c.fmt(u['first_seen'])}\n\n"
         f"⭐ النقاط: <b>{c.points(uid)}</b>\n🎖 المستوى: <b>{escape(c.level(uid))}</b>\n✅ الدعوات: <b>{c.valid_count(uid)}</b>\n"
         f"🏅 الشارات: {'، '.join(b) if b else 'لا شارات بعد'}")
    for w in c.db.q("SELECT w.*, c.title FROM winners w JOIN comps c ON c.id=w.comp_id WHERE w.user_id=? AND w.status<>'rejected'", uid):
        t += f"\n\n🏆 {escape(w['title'])}\n<code>{w['code']}</code> " + ("(مستخدم)" if w["used_at"] else "(صالح)")
    await show(update, t, back(c, B("🔔 الإشعارات: تعمل" if u["notify"] else "🔕 الإشعارات: متوقفة", "u:me:notify")))


async def stop(update, ctx):
    c = core(ctx)
    c.db.run("UPDATE users SET notify=0 WHERE user_id=?", update.effective_user.id)
    await show(update, c.T("stop"), back(c))


async def site(update, ctx):
    await show(update, "سيُضاف رابط المنصة قريبًا.", back(core(ctx)))


PAGES = {"home": home, "check": home, "link": link, "ad": ad, "chanlink": chanlink, "stats": stats, "top": top, "comps": comps,
         "comp": comp, "free": free, "terms": terms, "play": play, "ans": ans, "tasks": tasks, "daily": daily, "chan": chan,
         "store": store, "buy": buy, "support": support, "me": me, "stop": stop, "site": site}
OPEN = {"support", "stop", "terms"}  # تعمل دون اشتراك


async def button(update, ctx):
    _, name, *args = update.callback_query.data.split(":")
    ctx.user_data.pop("ask", None)
    if name not in OPEN and not await gate(update, ctx):
        return
    if name in ("scholar", "csca", "chans"):
        return await page(update, ctx, name)
    if name in PAGES:
        await PAGES[name](update, ctx, *args)


def command(name):
    async def run(update, ctx):
        ctx.user_data.pop("ask", None)
        if name in OPEN or await gate(update, ctx):
            await PAGES[name](update, ctx)
            if name == "home" and ctx.args is not None and update.message.text.startswith("/start"):
                await link(update, ctx)
    return run


async def my_id(update, ctx):
    await update.effective_chat.send_message(f"رقمك: <code>{update.effective_user.id}</code>", parse_mode="HTML")


async def on_support(update, ctx):
    """رسالة دعم: تصل للإدارة مع زر رد."""
    c, u = core(ctx), update.effective_user
    text = update.message.text or update.message.caption or ""
    if not text:
        ctx.user_data["ask"] = ("support", [])
        return await update.message.reply_text("أرسل رسالتك نصًا من فضلك.")
    await c.notify_admins(ctx.bot, f"💬 <b>دعم فني</b> من {escape(u.full_name)} (<code>{u.id}</code>):\n\n{escape(text[:3000])}",
                          "users", KB(B("↩️ رد", f"a:users:reply:{u.id}")))
    await update.message.reply_text(c.T("support.ok"), parse_mode="HTML", reply_markup=back(c))


# ---------- تحديثات العضوية ----------
async def member_changed(update, ctx):
    c, cm = core(ctx), update.chat_member
    ch = c.db.one("SELECT * FROM channels WHERE chat_id=? AND (required=1 OR main=1)", cm.chat.id)
    u = cm.new_chat_member.user
    before, after = inside(cm.old_chat_member), inside(cm.new_chat_member)
    if not ch or u.is_bot or before == after:
        return
    c.forget(cm.chat.id, u.id)
    if after:
        await c.channel_join(ctx.bot, cm.chat.id, u, cm.invite_link.invite_link if cm.invite_link else None)
    else:
        if ch["main"]:
            c.db.run("INSERT INTO seen(user_id) VALUES(?) ON CONFLICT DO NOTHING", u.id)
        if ch["required"]:
            c.mark_left(u.id)


async def bot_member_changed(update, ctx):
    """البوت أُضيف مشرفًا أو أُزيل: يحدث قائمة وجهات النشر."""
    c, cm = core(ctx), update.my_chat_member
    if cm.chat.type == "private":
        blocked = int(cm.new_chat_member.status == "kicked")
        return c.db.run("UPDATE users SET blocked=? WHERE user_id=?", blocked, cm.chat.id)
    if cm.new_chat_member.status == "administrator":
        try:
            await c.add_channel(ctx.bot, cm.chat.id)
        except TelegramError:
            log.exception("add_channel")
    else:
        c.db.run("UPDATE channels SET can_post=0 WHERE chat_id=?", cm.chat.id)
