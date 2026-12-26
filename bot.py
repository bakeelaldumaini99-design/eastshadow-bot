"""ظل الشرق — بوت مسابقة دعوات: يراقب المنضمين، يحصي النقاط، ويعلن الفائزين."""
import logging
import os
from html import escape

from dotenv import load_dotenv
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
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


async def reply(update, text):
    await update.effective_chat.send_message(text, parse_mode="HTML", reply_markup=MENU)


async def start(update, ctx):
    await reply(update, "🌑 <b>ظلّ الشرق</b>\nأراقب المنضمين، وأحصي النقاط، وأعلن الفائزين.\n\n"
                        "خذ رابطك الخاص وانشره: كل من ينضم منه يمنحك نقطة، ومن يغادر تُخصم نقطته.")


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
    await reply(update, f"🔗 رابطك الخاص:\n{url}")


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
    await {"link": link, "me": me, "top": top}[update.callback_query.data](update, ctx)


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


def inside(m):
    return m.status in ("member", "administrator", "creator") or (m.status == "restricted" and m.is_member)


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
    inviter = db.joined(u.id, cm.invite_link.invite_link if cm.invite_link else None)
    if inviter:
        try:
            await ctx.bot.send_message(inviter, f"⭐ انضم عضو جديد من رابطك. نقاطك الآن: {db.points(inviter)}")
        except TelegramError:
            pass  # المستخدم حظر البوت


def build(token, db):
    app = Application.builder().token(token).build()
    app.bot_data["db"] = db
    private = filters.ChatType.PRIVATE
    for name, fn in {"start": start, "link": link, "me": me, "top": top, "id": my_id,
                     "newcontest": new_contest, "endcontest": end_contest}.items():
        app.add_handler(CommandHandler(name, fn, private))
    app.add_handler(CallbackQueryHandler(button, "^(link|me|top)$"))
    app.add_handler(ChatMemberHandler(member_changed, ChatMemberHandler.CHAT_MEMBER))
    return app


if __name__ == "__main__":
    chat_id()
    build(os.environ["BOT_TOKEN"], DB(os.environ.get("DB_PATH", "eastshadow.db"))).run_polling(
        allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY, Update.CHAT_MEMBER])
