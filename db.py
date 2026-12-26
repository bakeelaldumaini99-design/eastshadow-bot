"""طبقة قاعدة البيانات: SQLite افتراضيًا، وPostgreSQL إذا ضُبط DATABASE_URL.

الاستعلامات تُكتب مرة واحدة بعلامة ? وتعمل على القاعدتين. الأوقات مخزنة ثوانيَ UTC.
"""
import calendar
import logging
import sqlite3
import time
from contextlib import contextmanager

log = logging.getLogger("db")

TABLES = {
    "users": """user_id BIGINT PRIMARY KEY, name TEXT, username TEXT, first_seen BIGINT, last_seen BIGINT,
        source TEXT, notify INTEGER DEFAULT 1, banned INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0,
        chan_link TEXT UNIQUE, last_remind BIGINT DEFAULT 0""",
    # كل من عُرف أنه كان عضوًا في القناة، حتى لا يُحتسب «جديدًا» إذا خرج وعاد
    "seen": "user_id BIGINT PRIMARY KEY",
    # المفتاح الأساسي هو المدعو: لا يمكن احتسابه إلا مرة واحدة مهما تزامنت الطلبات
    "referrals": """invitee BIGINT PRIMARY KEY, inviter BIGINT, name TEXT, username TEXT, status TEXT, via TEXT,
        reason TEXT, created_at BIGINT, validated_at BIGINT, left_at BIGINT""",
    "ledger": "user_id BIGINT, key TEXT, amount INTEGER, at BIGINT, PRIMARY KEY(user_id, key)",
    "comps": """id {PK}, kind TEXT, title TEXT, descr TEXT, terms TEXT, prize TEXT, start_at BIGINT, end_at BIGINT,
        status TEXT, target INTEGER, winners INTEGER, delivery TEXT, content TEXT, announce INTEGER DEFAULT 1""",
    "entries": "comp_id BIGINT, user_id BIGINT, at BIGINT, PRIMARY KEY(comp_id, user_id)",
    "winners": """id {PK}, comp_id BIGINT, user_id BIGINT, score INTEGER, code TEXT UNIQUE, status TEXT, at BIGINT,
        used_at BIGINT, used_by BIGINT, UNIQUE(comp_id, user_id)""",
    "store": "id {PK}, title TEXT, cost INTEGER, stock INTEGER, content TEXT, active INTEGER DEFAULT 1",
    "orders": """id {PK}, item_id BIGINT, user_id BIGINT, cost INTEGER, code TEXT UNIQUE, status TEXT, at BIGINT,
        used_at BIGINT, used_by BIGINT""",
    "questions": "id {PK}, comp_id BIGINT, body TEXT, options TEXT, correct INTEGER, active INTEGER DEFAULT 1",
    "answers": "user_id BIGINT, question_id BIGINT, correct INTEGER, at BIGINT, PRIMARY KEY(user_id, question_id)",
    "channels": """chat_id BIGINT PRIMARY KEY, title TEXT, url TEXT, required INTEGER DEFAULT 0,
        task INTEGER DEFAULT 0, can_post INTEGER DEFAULT 0, main INTEGER DEFAULT 0""",
    "urls": "id {PK}, slot TEXT, title TEXT, url TEXT",
    "kv": "key TEXT PRIMARY KEY, value TEXT",
    "posts": """id {PK}, title TEXT, media TEXT, file_id TEXT, body TEXT, buttons TEXT, targets TEXT,
        is_template INTEGER DEFAULT 0, next_at BIGINT, repeat TEXT, at BIGINT""",
    "runs": """id {PK}, post_id BIGINT, target TEXT, cursor BIGINT DEFAULT 0, ok INTEGER DEFAULT 0,
        fail INTEGER DEFAULT 0, status TEXT, error TEXT, at BIGINT, done_at BIGINT""",
    "sent": "post_id BIGINT, chat_id BIGINT, message_id BIGINT, at BIGINT, PRIMARY KEY(chat_id, message_id)",
    "admins": "user_id BIGINT PRIMARY KEY, name TEXT, perms TEXT",
    "audit": "id {PK}, admin_id BIGINT, action TEXT, detail TEXT, at BIGINT",
}
SERIAL = [t for t, d in TABLES.items() if "{PK}" in d]
INDEXES = [
    "CREATE INDEX IF NOT EXISTS i_ref ON referrals(inviter, status)",
    "CREATE INDEX IF NOT EXISTS i_users ON users(first_seen)",
    "CREATE INDEX IF NOT EXISTS i_runs ON runs(status)",
]


def now():
    return int(time.time())


class DB:
    def __init__(self, url="eastshadow.db"):
        self.url = url
        self.pg = url.startswith(("postgres://", "postgresql://"))
        self._depth = 0
        self._connect()
        for t, d in TABLES.items():
            pk = "BIGSERIAL PRIMARY KEY" if self.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
            self.run(f"CREATE TABLE IF NOT EXISTS {t}({d.replace('{PK}', pk)})")
        for i in INDEXES:
            self.run(i)
        self._migrate_v1()

    def _connect(self):
        if self.pg:
            import psycopg
            from psycopg.rows import dict_row
            self.c = psycopg.connect(self.url, autocommit=True, row_factory=dict_row, connect_timeout=15)
        else:
            self.c = sqlite3.connect(self.url, isolation_level=None, timeout=30)
            self.c.row_factory = sqlite3.Row
            self.c.execute("PRAGMA journal_mode=WAL")

    def q(self, sql, *a):
        """ينفذ الاستعلام ويعيد الصفوف قواميس."""
        if not self.pg:
            return [dict(r) for r in self.c.execute(sql, a).fetchall()]
        import psycopg
        sql = sql.replace("?", "%s")
        try:
            cur = self.c.execute(sql, a or None)
        except psycopg.OperationalError:
            # انقطع الاتصال: أعد الاتصال مرة واحدة، لكن ليس وسط معاملة حتى لا تُنفذ ناقصة
            if self._depth or not self.c.broken and not self.c.closed:
                raise
            log.warning("reconnecting to PostgreSQL")
            self._connect()
            cur = self.c.execute(sql, a or None)
        return cur.fetchall() if cur.description else []

    run = q

    def one(self, sql, *a):
        r = self.q(sql, *a)
        return r[0] if r else None

    def val(self, sql, *a):
        r = self.one(sql, *a)
        return next(iter(r.values())) if r else None

    @contextmanager
    def tx(self):
        """معاملة ذرية: إما تُنفذ كلها أو لا شيء."""
        self.q("SELECT 1")  # يكشف الاتصال المنقطع قبل بدء المعاملة
        self.c.execute("BEGIN" if self.pg else "BEGIN IMMEDIATE")
        self._depth += 1
        try:
            yield
        except BaseException:
            self.c.execute("ROLLBACK")
            raise
        else:
            self.c.execute("COMMIT")
        finally:
            self._depth -= 1

    def insert(self, table, **kw):
        """يضيف صفًا ويعيد رقمه."""
        cols = ", ".join(kw)
        marks = ", ".join("?" * len(kw))
        return self.val(f"INSERT INTO {table}({cols}) VALUES({marks}) RETURNING id", *kw.values())

    # الإعدادات والنصوص
    def get(self, key):
        return self.val("SELECT value FROM kv WHERE key=?", key)

    def set(self, key, value):
        self.run("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 key, str(value))

    def once(self, key, value="1"):
        """يعيد True أول مرة فقط لهذا المفتاح."""
        return bool(self.q("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT DO NOTHING RETURNING key", key, value))

    def tables(self):
        return list(TABLES)

    def _migrate_v1(self):
        """ينقل بيانات النسخة الأولى (links/contests/participants/joins) ولا يحذف الجداول القديمة."""
        if self.pg or self.get("m:v1"):
            return
        old = {r["name"] for r in self.q("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"links", "contests", "joins"} <= old:
            return
        cols = {r["name"] for r in self.q("PRAGMA table_info(joins)")}
        extra = ", ".join(c if c in cols else f"NULL AS {c}" for c in ("name", "username", "joined_at"))

        def ts(s):
            return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S")) if s else None

        t = now()
        with self.tx():
            for r in self.q("SELECT * FROM links"):
                self.run("INSERT INTO users(user_id, name, first_seen, last_seen, source, chan_link) "
                         "VALUES(?,?,?,?,'v1',?) ON CONFLICT DO NOTHING", r["user_id"], r["name"], t, t, r["link"])
            joins = self.q(f"SELECT user_id, inviter, contest, active, {extra} FROM joins ORDER BY seq")
            span = {}
            for j in joins:
                at = ts(j["joined_at"]) or t
                if j["contest"]:
                    a, b = span.get(j["contest"], (at, at))
                    span[j["contest"]] = (min(a, at), max(b, at))
            ids = {}
            for c in self.q("SELECT * FROM contests ORDER BY id"):
                a, b = span.get(c["id"], (t, t))
                ids[c["id"]] = self.insert(
                    "comps", kind="invite", title=c["title"], descr="", terms="", prize="", start_at=a,
                    end_at=None if c["open"] else b, status="active" if c["open"] else "ended",
                    target=0, winners=3, delivery="manual", content="")
            for j in joins:
                self.run("INSERT INTO seen(user_id) VALUES(?) ON CONFLICT DO NOTHING", j["user_id"])
                if j["inviter"]:
                    at = ts(j["joined_at"]) or t
                    self.run("INSERT INTO referrals(invitee, inviter, name, username, status, via, created_at, "
                             "validated_at, left_at) VALUES(?,?,?,?,?,'channel',?,?,?) ON CONFLICT DO NOTHING",
                             j["user_id"], j["inviter"], j["name"], j["username"],
                             "valid" if j["active"] else "left", at, at, None if j["active"] else at)
            if "participants" in old:
                for p in self.q("SELECT * FROM participants"):
                    if p["contest"] in ids:
                        self.run("INSERT INTO entries(comp_id, user_id, at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                                 ids[p["contest"]], p["user_id"], t)
            self.set("m:v1", t)
        log.info("migrated v1 data: %s joins", len(joins))
