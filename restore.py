"""استعادة نسخة احتياطية إلى قاعدة فارغة. تصلح أيضًا للنقل من SQLite إلى PostgreSQL.

الاستخدام: python restore.py backup.json.gz
"""
import gzip
import json
import os
import sys

from dotenv import load_dotenv

from db import DB, SERIAL


def restore(db, raw):
    data = json.loads(gzip.decompress(raw))["tables"]
    if db.val("SELECT COUNT(*) FROM users"):
        raise SystemExit("القاعدة ليست فارغة. استخدم قاعدة جديدة حتى لا تُفقد بيانات.")
    with db.tx():
        for t in db.tables():
            db.run(f"DELETE FROM {t}")
            for r in data.get(t, []):
                db.run(f"INSERT INTO {t}({', '.join(r)}) VALUES({', '.join('?' * len(r))})", *r.values())
        if db.pg:
            for t in SERIAL:
                db.q(f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), COALESCE((SELECT MAX(id) FROM {t}), 0) + 1, false)")
    return {t: len(r) for t, r in data.items() if r}


if __name__ == "__main__":
    load_dotenv()
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    target = os.environ.get("DATABASE_URL") or os.environ.get("DB_PATH", "eastshadow.db")
    print(restore(DB(target), open(sys.argv[1], "rb").read()))
