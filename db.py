"""تخزين المسابقة والنقاط في SQLite."""
import sqlite3


class DB:
    def __init__(self, path="eastshadow.db"):
        self.c = sqlite3.connect(path)
        self.c.executescript("""
        CREATE TABLE IF NOT EXISTS links(user_id INTEGER PRIMARY KEY, name TEXT, link TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS joins(seq INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER UNIQUE,
            inviter INTEGER, contest INTEGER, active INTEGER);
        CREATE TABLE IF NOT EXISTS contests(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, open INTEGER);
        CREATE TABLE IF NOT EXISTS participants(contest INTEGER, user_id INTEGER, PRIMARY KEY(contest, user_id));
        """)
        # ترقية قواعد البيانات القديمة
        have = {r[1] for r in self.c.execute("PRAGMA table_info(joins)")}
        for col in ("name", "username", "joined_at"):
            if col not in have:
                self._run(f"ALTER TABLE joins ADD COLUMN {col} TEXT")

    def _one(self, sql, *a):
        return self.c.execute(sql, a).fetchone()

    def _run(self, sql, *a):
        with self.c:
            self.c.execute(sql, a)

    # المسابقات
    def contest(self):
        """آخر مسابقة: (id, title, open) أو None."""
        return self._one("SELECT id, title, open FROM contests ORDER BY id DESC LIMIT 1")

    def new_contest(self, title):
        self._run("INSERT INTO contests(title, open) VALUES(?, 1)", title)

    def close_contest(self):
        self._run("UPDATE contests SET open=0")

    # الروابط
    def link(self, uid):
        r = self._one("SELECT link FROM links WHERE user_id=?", uid)
        return r and r[0]

    def save_link(self, uid, name, link):
        self._run("INSERT OR REPLACE INTO links VALUES(?,?,?)", uid, name, link)
        self._run("INSERT OR IGNORE INTO participants VALUES(?,?)", self.contest()[0], uid)

    # الانضمام والمغادرة
    def joined(self, uid, link, name="", username=None):
        """يسجل المنضم ويعيد رقم الداعي إذا احتُسبت نقطة جديدة."""
        con = self.contest()
        cid = con[0] if con and con[2] else None
        if self._one("SELECT 1 FROM joins WHERE user_id=?", uid):
            # عضو معروف: ترجع نقطته الأصلية فقط، ولا تُحتسب نقطة جديدة
            self._run("UPDATE joins SET active=1 WHERE user_id=? AND contest=?", uid, cid)
            return None
        r = self._one("SELECT user_id FROM links WHERE link=?", link) if link else None
        inviter = r[0] if r and cid and r[0] != uid else None
        self._run("INSERT INTO joins(user_id, inviter, contest, active, name, username, joined_at) "
                  "VALUES(?,?,?,1,?,?,datetime('now'))", uid, inviter, cid, name, username)
        return inviter

    def left(self, uid):
        con = self.contest()
        cid = con[0] if con and con[2] else None
        # من غادر دون تسجيل سابق كان عضوًا قديمًا، فلا يُحتسب إذا عاد
        self._run("INSERT OR IGNORE INTO joins(user_id, inviter, contest, active) VALUES(?,NULL,NULL,0)", uid)
        self._run("UPDATE joins SET active=0 WHERE user_id=? AND contest=?", uid, cid)

    # النقاط
    def points(self, uid):
        con = self.contest()
        if not con:
            return 0
        return self._one("SELECT COUNT(*) FROM joins WHERE inviter=? AND contest=? AND active=1", uid, con[0])[0]

    def top(self, n=10):
        """[(user_id, name, points)] — عند التعادل يتقدم من وصل إلى نقاطه أولًا."""
        con = self.contest()
        if not con:
            return []
        return self.c.execute(
            "SELECT j.inviter, l.name, COUNT(*) p FROM joins j JOIN links l ON l.user_id=j.inviter "
            "WHERE j.contest=? AND j.active=1 GROUP BY j.inviter ORDER BY p DESC, MAX(j.seq) LIMIT ?",
            (con[0], n)).fetchall()

    # الإحصائيات
    def stats(self):
        """كل المشاركين في آخر مسابقة: [(user_id, name, الباقون, المغادرون)]."""
        con = self.contest()
        if not con:
            return []
        return self.c.execute(
            "SELECT p.user_id, l.name, COALESCE(SUM(j.active=1),0) a, COALESCE(SUM(j.active=0),0) "
            "FROM participants p JOIN links l ON l.user_id=p.user_id "
            "LEFT JOIN joins j ON j.inviter=p.user_id AND j.contest=p.contest "
            "WHERE p.contest=? GROUP BY p.user_id ORDER BY a DESC, MAX(j.seq)", (con[0],)).fetchall()

    def invited(self, uid=None):
        """من انضموا عبر مشارك (أو عبر الجميع): [(الداعي, الاسم, المعرف, الوقت, باقٍ)]."""
        con = self.contest()
        if not con:
            return []
        return self.c.execute(
            "SELECT l.name, j.name, j.username, j.joined_at, j.active FROM joins j "
            "JOIN links l ON l.user_id=j.inviter WHERE j.contest=? AND (? IS NULL OR j.inviter=?) "
            "ORDER BY j.inviter, j.seq", (con[0], uid, uid)).fetchall()
