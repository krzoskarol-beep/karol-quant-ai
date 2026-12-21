"""Health check systemu (Etap 10 audytu) — używany też przez Dockerfile
HEALTHCHECK. Kod wyjścia 0 = zdrowy, 1 = problem. Wypisuje JSON."""
import json
import os
import shutil
import sqlite3
import sys
import time

import config


def check():
    out = {"db_path": config.DB_PATH, "checks": {}}
    ok = True
    try:
        conn = sqlite3.connect(config.DB_PATH, timeout=5)
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        need = {"portfolios", "trades", "decisions", "candles", "orders"}
        out["checks"]["tables_ok"] = need <= tables
        out["checks"]["portfolios"] = conn.execute(
            "SELECT COUNT(*) FROM portfolios").fetchone()[0]
        row = conn.execute("SELECT MAX(ts) FROM audit_log").fetchone()
        last_audit = row[0] if row else None
        out["checks"]["last_audit_age_h"] = (
            round((time.time() - last_audit) / 3600, 2) if last_audit else None)
        conn.close()
    except Exception as e:
        out["checks"]["db_error"] = str(e)[:200]
        ok = False
    disk = shutil.disk_usage(config.BASE_DIR)
    out["checks"]["disk_free_gb"] = round(disk.free / 1e9, 2)
    if disk.free < 0.5e9:
        ok = False
    out["ok"] = ok and out["checks"].get("tables_ok", False)
    return out


if __name__ == "__main__":
    result = check()
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result["ok"] else 1)
