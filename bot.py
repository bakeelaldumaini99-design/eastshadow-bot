"""ظل الشرق — بوت مسابقة دعوات: يراقب المنضمين، يحصي النقاط، ويعلن الفائزين."""
import csv
import io
import logging
import os
from html import escape
from urllib.parse import quote

from dotenv import load_dotenv
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler, filters

from db import DB

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # حتى لا يظهر التوكن في السجل

MEDALS = ["🥇", "🥈", "🥉"]
MENU = InlineKeyboardMarkup([
    [B("🔗 رابطي", callback_data="link"), B("⭐ نقاطي", callback_data="me")],
    [B("🏆 الترتيب", callback_data="top")],
])


def chat_id():
    v = os.environ["CHAT_ID"].strip()
    return v if v.startswith("@") else int(v)


def admins():
    return {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(",", " ").split()}


def board(rows):
    return "\n".join(
        f"{MEDALS[i] if i < 3 else f'{i + 1}.'} {escape(name)} — <b>{p}</b>"
        for i, (_, name, p) in enumerate(rows))


async def reply(update, text, markup=MENU):
    await update.effective_chat.send_message(text, parse_mode="HTML", reply_markup=markup)


def inside(m):
    return m.status in ("member", "administrator", "creator") or (m.status == "restricted" and m.is_member)


async def is_member(bot, uid):
    try:
        return inside(await bot.get_chat_member(chat_id(), uid))
    except BadRequest as e:
        if "user not found" in str(e).lower() or "participant_id_invalid" in str(e).lower():
            return False
        raise


async def join_url(ctx):
    """رابط الانضمام: العام إن وُجد، وإلا رابط دعوة ينشئه البوت."""
    if "join_url" not in ctx.bot_data:
        c = await ctx.bot.get_chat(chat_id())
        ctx.bot_data["join_url"] = (f"https://t.me/{c.username}" if c.username else
                                    (await ctx.bot.create_chat_invite_link(chat_id(), name="join")).invite_link)
    return ctx.bot_data["join_url"]


def members_only(fn):
    """الاشتراك الإجباري: لا ينفذ الأمر إلا لمن انضم."""
    async def run(update, ctx):
        q = update.callback_query
        try:
            ok = await is_member(ctx.bot, update.effective_user.id)
            url = None if ok else await join_url(ctx)
        except TelegramError:
            logging.exception("membership check")
            if q:
                await q.answer()
            return await reply(update, "تعذر التحقق من الاشتراك. على المشرف التأكد أن البوت مشرف في القناة.", None)
        if ok:
            return await fn(update, ctx)
        if q and q.data == "check":
            return await q.answer("لم تنضم بعد! انضم أولًا ثم اضغط تحقق.", show_alert=True)
        if q:
            await q.answer()
        await reply(update, "🔒 <b>الاشتراك إجباري</b>\nانضم أولًا، ثم اضغط «تحققت من الانضمام» لتأخذ رابطك وتشارك.",
                    InlineKeyboardMarkup([[B("📢 انضم الآن", url=url)],
                                          [B("✅ تحققت من الانضمام", callback_data="check")]]))
    return run


async def start(update, ctx):
    await reply(update, "🌑 <b>ظلّ الشرق</b>\nأراقب المنضمين، وأحصي النقاط، وأعلن الفائزين.\n\n"
                        "خذ رابطك الخاص وانشره: كل من ينضم منه يمنحك نقطة، ومن يغادر تُخصم نقطته.")
    con = ctx.bot_data["db"].contest()
    if con and con[2]:
        await link(update, ctx)


async def link(update, ctx):
    db, u = ctx.bot_data["db"], update.effective_user
    con = db.contest()
    if not con or not con[2]:
        return await reply(update, "لا توجد مسابقة مفتوحة الآن.")
    url = db.link(u.id)
    if not url:
        try:
            url = (await ctx.bot.create_chat_invite_link(chat_id(), name=str(u.id))).invite_link
        except TelegramError:
            logging.exception("create_chat_invite_link")
            return await reply(update, "تعذر إنشاء الرابط. على المشرف التأكد أن البوت مشرف وله صلاحية دعوة المستخدمين.")
    db.save_link(u.id, u.full_name, url)
    share = f"https://t.me/share/url?url={quote(url, safe='')}&text={quote('انضم معنا من رابطي 🌑')}"
    await reply(update, f"🏁 أنت مشارك في: <b>{escape(con[1])}</b>\n\n🔗 رابطك الخاص:\n{url}",
                InlineKeyboardMarkup([[B("📤 شارك الرابط مع أصدقائك", url=share)], *MENU.inline_keyboard]))


async def me(update, ctx):
    await reply(update, f"⭐ نقاطك: <b>{ctx.bot_data['db'].points(update.effective_user.id)}</b>")


async def top(update, ctx):
    db = ctx.bot_data["db"]
    con, rows = db.contest(), db.top(10)
    if not rows:
        return await reply(update, "لا توجد نقاط بعد.")
    await reply(update, f"🏆 <b>{escape(con[1])}</b>\n\n{board(rows)}")


async def button(update, ctx):
    await update.callback_query.answer()
    await {"link": link, "me": me, "top": top, "check": start}[update.callback_query.data](update, ctx)


async def my_id(update, ctx):
    await reply(update, f"رقمك: <code>{update.effective_user.id}</code>")


async def new_contest(update, ctx):
    if update.effective_user.id not in admins():
        return
    db = ctx.bot_data["db"]
    con = db.contest()
    if con and con[2]:
        return await reply(update, "توجد مسابقة مفتوحة. أنهها أولًا بالأمر /endcontest")
    title = " ".join(ctx.args) or "مسابقة ظل الشرق"
    db.new_contest(title)
    await reply(update, f"✅ بدأت: <b>{escape(title)}</b>")


async def end_contest(update, ctx):
    if update.effective_user.id not in admins():
        return
    db = ctx.bot_data["db"]
    con = db.contest()
    if not con or not con[2]:
        return await reply(update, "لا توجد مسابقة مفتوحة.")
    n = int(ctx.args[0]) if ctx.args and ctx.args[0].isdecimal() else 3
    rows = db.top(max(1, min(n, 50)))
    if rows:
        try:
            await ctx.bot.send_message(
                chat_id(), f"🌑 <b>انتهت {escape(con[1])}</b>\n\nالفائزون:\n{board(rows)}\n\nمبارك لكم! 🎉",
                parse_mode="HTML")
        except TelegramError:
            logging.exception("announce")
            return await reply(update, "تعذر نشر النتائج، فلم أُنهِ المسابقة. تأكد من صلاحية النشر للبوت.")
    db.close_contest()
    await reply(update, "✅ انتهت المسابقة وأُعلن الفائزون." if rows else "انتهت المسابقة دون نقاط.")


def pack(lines, limit=3800):
    """يقسم الأسطر على رسائل لا تتجاوز حد تيليجرام."""
    out, cur = [], ""
    for x in lines:
        if cur and len(cur) + len(x) + 1 > limit:
            out.append(cur)
            cur = ""
        cur += x + "\n"
    return out + [cur] if cur else out


async def stats(update, ctx):
    if update.effective_user.id not in admins():
        return
    db = ctx.bot_data["db"]
    con, rows = db.contest(), db.stats()
    if not rows:
        return await reply(update, "لا يوجد مشاركون بعد.")
    lines = [f"📊 <b>{escape(con[1])}</b>",
             f"المشاركون: <b>{len(rows)}</b> | انضم عبرهم: <b>{sum(r[2] for r in rows)}</b>"
             f" | غادر: <b>{sum(r[3] for r in rows)}</b>", ""]
    for i, (_, name, active, gone) in enumerate(rows, 1):
        lines.append(f"{i}. {escape(name)} — انضم عبره <b>{active}</b>" + (f" (غادر {gone})" if gone else ""))
    # زر لكل من له مدعوون لعرض أسمائهم
    keys = [[B(f"👥 {name[:30]} ({a + g})", callback_data=f"who:{uid}")] for uid, name, a, g in rows if a + g][:20]
    keys.append([B("📄 تنزيل الكل CSV", callback_data="csv")])
    parts = pack(lines)
    for p in parts[:-1]:
        await reply(update, p, None)
    await reply(update, parts[-1], InlineKeyboardMarkup(keys))


async def admin_button(update, ctx):
    q = update.callback_query
    if q.from_user.id not in admins():
        return await q.answer("للمشرف فقط")
    await q.answer()
    db = ctx.bot_data["db"]
    if q.data == "csv":
        f = io.StringIO()
        w = csv.writer(f)
        w.writerow(["الداعي", "المنضم", "المعرف", "وقت الانضمام (UTC)", "الحالة"])
        for a, b, user, at, active in db.invited():
            # الفاصلة العليا تمنع Excel من تنفيذ الأسماء كمعادلات
            a, b = ("'" + x if x[:1] in ("=", "+", "-", "@") else x for x in (a, b or ""))
            w.writerow([a, b, user or "", at, "باقٍ" if active else "غادر"])
        return await update.effective_chat.send_document(f.getvalue().encode("utf-8-sig"), filename="stats.csv")
    rows = db.invited(int(q.data[4:]))
    if not rows:
        return await reply(update, "لا يوجد منضمون.", None)
    lines = [f"👥 انضموا عبر <b>{escape(rows[0][0])}</b>:", ""]
    for i, (_, name, user, _, active) in enumerate(rows, 1):
        lines.append(f"{i}. {'✅' if active else '❌'} {escape(name or 'بدون اسم')}" + (f" @{user}" if user else ""))
    for p in pack(lines):
        await reply(update, p, None)


async def member_changed(update, ctx):
    cm, target = update.chat_member, chat_id()
    if target != cm.chat.id and str(target).lower() != f"@{cm.chat.username}".lower():
        return
    u = cm.new_chat_member.user
    before, after = inside(cm.old_chat_member), inside(cm.new_chat_member)
    if u.is_bot or before == after:
        return
    db = ctx.bot_data["db"]
    if not after:
        return db.left(u.id)
    inviter = db.joined(u.id, cm.invite_link.invite_link if cm.invite_link else None,
                        u.full_name, u.username)
    if inviter:
        try:
            await ctx.bot.send_message(inviter, f"⭐ انضم عضو جديد من رابطك. نقاطك الآن: {db.points(inviter)}")
        except TelegramError:
            pass  # المستخدم حظر البوت


def build(token, db):
    app = Application.builder().token(token).build()
    app.bot_data["db"] = db
    private = filters.ChatType.PRIVATE
    for name, fn in {"start": members_only(start), "link": members_only(link), "me": members_only(me),
                     "top": members_only(top), "id": my_id,
                     "stats": stats, "newcontest": new_contest, "endcontest": end_contest}.items():
        app.add_handler(CommandHandler(name, fn, private))
    app.add_handler(CallbackQueryHandler(members_only(button), "^(link|me|top|check)$"))
    app.add_handler(CallbackQueryHandler(admin_button, r"^(who:\d+|csv)$"))
    app.add_handler(ChatMemberHandler(member_changed, ChatMemberHandler.CHAT_MEMBER))
    return app


if __name__ == "__main__":
    chat_id()
    build(os.environ["BOT_TOKEN"], DB(os.environ.get("DB_PATH", "eastshadow.db"))).run_polling(
        allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY, Update.CHAT_MEMBER])
