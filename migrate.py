"""Migracje bazy — CLI (Etap 10 audytu).

Migracje są WERSJONOWANE (db.MIGRATIONS + tabela schema_migrations)
i wyłącznie ADDYTYWNE. Przed migracją istniejącej bazy wykonywany jest
backup (data/quant_backup_pre_migration_<ts>.db).

Użycie:
  python3 migrate.py status   # wersja schematu i oczekujące migracje
  python3 migrate.py apply    # backup + zastosowanie migracji
"""
import os
import shutil
import sys

import config
import db


def schema_status(conn):
    try:
        applied = {r["version"] for r in
                   conn.execute("SELECT version FROM schema_migrations")}
    except Exception:
        applied = set()
    known = [(v, name) for v, name, _ in db.MIGRATIONS]
    return {"applied": sorted(applied),
            "pending": [(v, n) for v, n in known if v not in applied],
            "known": known}


def apply_migrations(path=None):
    path = path or config.DB_PATH
    backup_path = None
    if os.path.exists(path) and os.path.getsize(path) > 0:
        backup_path = os.path.join(
            config.DATA_DIR,
            f"quant_backup_pre_migration_{db.now()}.db")
        shutil.copy2(path, backup_path)
    conn = db.connect(path)
    before = schema_status(conn)
    db.init_db(conn)
    after = schema_status(conn)
    conn.close()
    return {"backup": backup_path, "before": before["applied"],
            "after": after["applied"], "pending_after": after["pending"]}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        conn = db.connect()
        print(schema_status(conn))
        conn.close()
    elif cmd == "apply":
        print(apply_migrations())
    else:
        print(__doc__)
        sys.exit(2)
