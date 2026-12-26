"""ظل الشرق — بوت منصة الشرق الأوسط التعليمية MEEP. نقطة التشغيل."""
import logging
import os
import sys

from dotenv import load_dotenv
from telegram import BotCommand, BotCommandScopeChat, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import (AIORateLimiter, Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler, MessageHandler,
                          TypeHandler, filters)

import admin
import jobs
import user
from core import Core
from db import DB
from posts import Runner

log = logging.getLogger("bot")


def answered(fn):
    """يوقف مؤشر التحميل على الزر حتى لو لم تجب الدالة."""
    async def run(update, ctx):
        try:
            await fn(update, ctx)
        finally:
            try:
                await update.callback_query.answer()
            except BadRequest:
                pass
    return run


async def on_message(update, ctx):
    ask = ctx.user_data.pop("ask", None)
    if not ask:
        return await user.command("home")(update, ctx)
    if ask[0] == "support":
        return await user.on_support(update, ctx)
    await admin.on_input(update, ctx, *ask)


async def on_error(update, ctx):
    log.error("unhandled", exc_info=ctx.error)
    if isinstance(update, Update) and update.effective_chat and update.effective_chat.type == "private":
        try:
            await update.effective_chat.send_message("حدث خطأ غير متوقع. حاول مرة أخرى بعد قليل.")
        except TelegramError:
            pass


async def on_start(app):
    core = app.bot_data["core"]
    try:
        await core.setup(app.bot)
    except TelegramError as e:
        log.error("main channel setup failed: %s", e)
        await core.notify_admins(app.bot, "⚠️ لم أستطع تجهيز القناة الرئيسية. اجعل البوت مشرفًا فيها، ثم أضفها من: /admin ← إدارة القنوات.")
    base = [("start", "القائمة الرئيسية"), ("link", "رابط دعوتي"), ("me", "حسابي"), ("top", "المتصدرون"), ("stats", "إحصائياتي"),
            ("stop", "إيقاف الإشعارات"), ("id", "رقمي")]
    await app.bot.set_my_commands([BotCommand(*x) for x in base])
    for uid in core.owners:
        try:
            await app.bot.set_my_commands([BotCommand("admin", "لوحة الإدارة")] + [BotCommand(*x) for x in base], scope=BotCommandScopeChat(uid))
        except TelegramError:
            pass  # المالك لم يبدأ البوت بعد


def build(token, db, configure=None):
    b = Application.builder().token(token).post_init(on_start)
    app = (configure(b) if configure else b.rate_limiter(AIORateLimiter(max_retries=3))).build()
    core = Core(db)
    app.bot_data.update(core=core, runner=Runner(core))
    private = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE
    app.add_handler(TypeHandler(Update, user.guard), group=-1)
    cmds = {"start": user.command("home"), "menu": user.command("home"), "link": user.command("link"), "me": user.command("me"),
            "top": user.command("top"), "tasks": user.command("tasks"), "stop": user.command("stop"), "id": user.my_id,
            "admin": admin.panel, "stats": admin.cmd_stats, "newcontest": admin.cmd_new, "endcontest": admin.cmd_end, "cancel": admin.cancel}
    for name, fn in cmds.items():
        app.add_handler(CommandHandler(name, fn, private))
    app.add_handler(CallbackQueryHandler(answered(user.button), r"^u:"))
    app.add_handler(CallbackQueryHandler(answered(admin.button), r"^a:"))
    app.add_handler(ChatMemberHandler(user.member_changed, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(user.bot_member_changed, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(private & ~filters.COMMAND, on_message))
    app.add_error_handler(on_error)
    app.job_queue.run_repeating(jobs.tick, 20, first=5, name="tick")
    return app


def main():
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("httpx", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)  # httpx يطبع التوكن في الروابط
    if not os.environ.get("BOT_TOKEN"):
        sys.exit("BOT_TOKEN غير مضبوط في متغيرات البيئة")
    if not os.environ.get("ADMIN_IDS"):
        log.warning("ADMIN_IDS فارغ: لن يستطيع أحد فتح لوحة الإدارة")
    db = DB(os.environ.get("DATABASE_URL") or os.environ.get("DB_PATH", "eastshadow.db"))
    build(os.environ["BOT_TOKEN"], db).run_polling(
        allowed_updates=[Update.MESSAGE, Update.CALLBACK_QUERY, Update.CHAT_MEMBER, Update.MY_CHAT_MEMBER], bootstrap_retries=-1)


if __name__ == "__main__":
    main()
