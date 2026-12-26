"""الإحصائيات والتصدير والنسخ الاحتياطي."""
import csv
import gzip
import io
import json
import os
import re
from html import escape
from pathlib import Path

from openpyxl import Workbook

from db import now

DAY = 86400


def summary(core):
    v, t = core.db.val, now()
    n = lambda a, b=0: v("SELECT COUNT(*) FROM users WHERE first_seen>? AND first_seen<=?", t - a * DAY, t - b * DAY)
    week, prev = n(7), n(14, 7)
    growth = f"{(week - prev) * 100 // prev:+d}%" if prev else "—"
    start = core.parse_time(core.today() + " 00:00")
    lines = [
        "📊 <b>الإحصائيات العامة</b>", "",
        f"👥 المستخدمون: <b>{v('SELECT COUNT(*) FROM users')}</b>",
        f"🆕 اليوم: {v('SELECT COUNT(*) FROM users WHERE first_seen>=?', start)} | الأسبوع: {week} | الشهر: {n(30)}",
        f"📈 نمو الأسبوع مقارنة بما قبله: {growth}",
        f"🟢 نشطون آخر 24 ساعة: {v('SELECT COUNT(*) FROM users WHERE last_seen>?', t - DAY)}"
        f" | 7 أيام: {v('SELECT COUNT(*) FROM users WHERE last_seen>?', t - 7 * DAY)}",
        f"🔕 أوقفوا الإشعارات: {v('SELECT COUNT(*) FROM users WHERE notify=0')}"
        f" | حظروا البوت: {v('SELECT COUNT(*) FROM users WHERE blocked=1')}", "",
        "✅ إحالات صحيحة: <b>%s</b>" % v("SELECT COUNT(*) FROM referrals WHERE status='valid'"),
        "⏳ معلقة: %s | 🚪 غادروا: %s | 🚫 مرفوضة: %s" % tuple(
            v("SELECT COUNT(*) FROM referrals WHERE status=?", s) for s in ("pending", "left", "rejected")),
        "🏆 الفائزون: <b>%s</b>" % v("SELECT COUNT(*) FROM winners WHERE status<>'rejected'"),
    ]
    for c in core.db.q("SELECT * FROM comps WHERE status='active' ORDER BY id"):
        lines.append(f"• {escape(c['title'])}: {v('SELECT COUNT(*) FROM entries WHERE comp_id=?', c['id'])} مشارك")
    best = core.db.q("SELECT u.name, COUNT(*) AS n FROM referrals r JOIN users u ON u.user_id=r.inviter "
                     "WHERE r.status='valid' GROUP BY r.inviter, u.name ORDER BY n DESC LIMIT 5")
    if best:
        lines += ["", "🥇 <b>أفضل المسوقين</b>"] + [f"{i}. {escape(b['name'] or '')} — {b['n']}" for i, b in enumerate(best, 1)]
    src = core.db.q("SELECT source, COUNT(*) AS n FROM users GROUP BY source ORDER BY n DESC LIMIT 8")
    if src:
        names = {"direct": "مباشر", "referral": "دعوة صديق", "v1": "النسخة السابقة"}
        lines += ["", "🧭 <b>مصادر الانضمام</b>"] + [f"• {escape(names.get(s['source'], s['source'] or '؟'))}: {s['n']}" for s in src]
    return "\n".join(lines)


def sheets(core):
    """اسم الورقة: (العناوين، الصفوف)."""
    q, f = core.db.q, lambda t: core.fmt(t) if t else ""
    status = {"valid": "صحيحة", "pending": "معلقة", "left": "غادر", "rejected": "مرفوضة"}
    return {
        "المستخدمون": (["الرقم", "الاسم", "المعرف", "أول دخول", "آخر نشاط", "المصدر", "دعوات صحيحة", "النقاط", "محظور"], [
            [u["user_id"], u["name"], u["username"], f(u["first_seen"]), f(u["last_seen"]), u["source"], u["n"], int(u["p"]), u["banned"]]
            for u in q("SELECT u.*, (SELECT COUNT(*) FROM referrals r WHERE r.inviter=u.user_id AND r.status='valid') AS n, "
                       "(SELECT COALESCE(SUM(amount),0) FROM ledger l WHERE l.user_id=u.user_id) AS p FROM users u ORDER BY u.first_seen")]),
        "الإحالات": (["رقم الداعي", "الداعي", "رقم المنضم", "المنضم", "المعرف", "الحالة", "الطريقة", "وقت الاحتساب", "السبب"], [
            [r["inviter"], r["iname"], r["invitee"], r["name"], r["username"], status.get(r["status"]),
             "رابط القناة" if r["via"] == "channel" else "رابط البوت", f(r["validated_at"]), r["reason"]]
            for r in q("SELECT r.*, u.name AS iname FROM referrals r LEFT JOIN users u ON u.user_id=r.inviter ORDER BY r.inviter, r.created_at")]),
        "المسابقات": (["الرقم", "الاسم", "النوع", "الحالة", "البداية", "النهاية", "الهدف", "الجائزة", "المشاركون"], [
            [c["id"], c["title"], c["kind"], c["status"], f(c["start_at"]), f(c["end_at"]), c["target"], c["prize"], c["n"]]
            for c in q("SELECT c.*, (SELECT COUNT(*) FROM entries e WHERE e.comp_id=c.id) AS n FROM comps c ORDER BY c.id")]),
        "الفائزون": (["المسابقة", "رقم الفائز", "الفائز", "النتيجة", "الكود", "الحالة", "تاريخ الفوز", "استخدام الكود"], [
            [w["title"], w["user_id"], w["name"], w["score"], w["code"], w["status"], f(w["at"]), f(w["used_at"])]
            for w in q("SELECT w.*, c.title, u.name FROM winners w JOIN comps c ON c.id=w.comp_id "
                       "LEFT JOIN users u ON u.user_id=w.user_id ORDER BY w.id")]),
        "سجل المشرفين": (["الوقت", "المشرف", "العملية", "التفاصيل"], [
            [f(a["at"]), a["admin_id"], a["action"], a["detail"]] for a in q("SELECT * FROM audit ORDER BY id")]),
    }


def clean(x):
    """يمنع تنفيذ الأسماء كمعادلات في Excel ويزيل الرموز غير المسموحة."""
    if not isinstance(x, str):
        return x
    x = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", x)
    return "'" + x if x[:1] in ("=", "+", "-", "@", "\t", "\r") else x


def xlsx(core):
    wb = Workbook()
    wb.remove(wb.active)
    for name, (head, rows) in sheets(core).items():
        ws = wb.create_sheet(name)
        ws.sheet_view.rightToLeft = True
        ws.append(head)
        for r in rows:
            ws.append([clean(x) for x in r])
        ws.freeze_panes = "A2"
        for i in range(len(head)):
            ws.column_dimensions[chr(65 + i)].width = 20
    f = io.BytesIO()
    wb.save(f)
    return f.getvalue()


def to_csv(core, name):
    head, rows = sheets(core)[name]
    f = io.StringIO()
    csv.writer(f).writerows([head] + [[clean(x) for x in r] for r in rows])
    return f.getvalue().encode("utf-8-sig")


def dump(db):
    """نسخة كاملة من القاعدة (JSON مضغوط)، تُستعاد بملف restore.py على أي من القاعدتين."""
    with db.tx():
        data = {t: db.q(f"SELECT * FROM {t}") for t in db.tables()}
    return gzip.compress(json.dumps({"version": 2, "at": now(), "tables": data}, ensure_ascii=False).encode())


def backup(core, keep=7):
    """يحفظ نسخة على الخادم ويبقي آخر 7."""
    d = Path(os.environ.get("BACKUP_DIR", "backups"))
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"eastshadow-{core.fmt(now()).replace(':', '').replace(' ', '-')}.json.gz"
    p.write_bytes(dump(core.db))
    for old in sorted(d.glob("eastshadow-*.json.gz"))[:-keep]:
        old.unlink()
    return p
