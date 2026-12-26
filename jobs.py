"""المهام الدورية. كل مهمة تسجل تنفيذها في القاعدة فلا تتكرر بعد إعادة التشغيل."""
import logging
from datetime import datetime
from html import escape

from telegram.error import TelegramError

import posts
import reports
from core import bar
from db import now

log = logging.getLogger("jobs")


async def safely(name, coro):
    try:
        await coro
    except Exception:  # فشل مهمة لا يوقف البقية
        log.exception("job %s", name)


async def tick(ctx):
    """كل 20 ثانية: المنشورات المستحقة ونهايات المسابقات والمهام اليومية."""
    core, runner, bot = ctx.bot_data["core"], ctx.bot_data["runner"], ctx.bot
    posts.due(core)
    ctx.application.create_task(safely("runs", runner.work(bot)))
    for c in core.db.q("SELECT * FROM comps WHERE status='active' AND end_at IS NOT NULL AND end_at<=?", now()):
        await safely("finish", core.finish(bot, c, c["announce"]))
    d = datetime.now(core.tz)
    if core.S("report") and d.hour >= core.S("report_hour") and core.db.once("d:report:" + core.today()):
        await safely("report", core.notify_admins(bot, "🗓 <b>التقرير اليومي</b>\n\n" + reports.summary(core), "stats"))
    if d.hour >= 3 and core.S("backup") and core.db.once("d:backup:" + core.today()):
        await safely("backup", daily_backup(core, bot))
    if d.hour >= 17 and core.S("remind_days") and core.db.once("d:remind:" + core.today()):
        await safely("remind", remind(core, bot))


async def daily_backup(core, bot):
    p = reports.backup(core)
    core.db.run("DELETE FROM kv WHERE key LIKE ? AND key NOT LIKE ?", "d:%", "%" + core.today())
    if core.S("backup_send"):
        for uid in core.owners:
            try:
                await bot.send_document(uid, p.read_bytes(), filename=p.name, caption="💾 النسخة الاحتياطية اليومية")
            except TelegramError as e:
                log.warning("backup to %s: %s", uid, e)


async def remind(core, bot):
    """تذكير لمن بدأ الدعوة ولم يصل، لمن أبقى الإشعارات فقط، وبحد أدنى من الأيام بين كل تذكيرين."""
    t = now()
    for c in core.active("invite"):
        if not c["target"]:
            continue
        for r in core.ranking(c, 1000000):
            u = core.user(r["user_id"])
            if (r["score"] >= c["target"] or not u["notify"] or u["blocked"]
                    or u["last_remind"] > t - core.S("remind_days") * 86400 + 3600):
                continue
            core.db.run("UPDATE users SET last_remind=? WHERE user_id=?", t, u["user_id"])
            await core.send(bot, u["user_id"], core.T(
                "remind", name=escape(u["name"] or ""), left=c["target"] - r["score"], prize=escape(c["prize"] or ""),
                bar=bar(r["score"], c["target"]), link=core.deep_link(u["user_id"])))
