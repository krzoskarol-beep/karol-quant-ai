"""AUTONOMICZNY AUDYTOR (rozdz. 34) + DIAGNOSTYKA (rozdz. 35).

Audytor co godzinę (przy każdym cyklu): zgodność gotówki, jednostek, prowizji,
duplikatów, limitów ryzyka; NIEZALEŻNE przeliczenie wartości portfela z dziennika
transakcji. Rozbieżność -> protokół incydentu: wstrzymanie transakcji papierowych
(status='halted'), zapis incydentu, odtworzenie stanu z dziennika, test spójności,
wznowienie dopiero po poprawnej kontroli. Historii się NIE nadpisuje.
"""
import json
import os

import config
import db


def recompute_from_journal(conn, pid):
    """Niezależna rekonstrukcja: gotówka i pozycje wyłącznie z tabeli trades."""
    pf = conn.execute("SELECT * FROM portfolios WHERE id=?", (pid,)).fetchone()
    if not pf:
        return None
    cash = pf["initial_capital"]
    pos = {}
    for t in conn.execute("SELECT * FROM trades WHERE portfolio_id=? ORDER BY id", (pid,)):
        if t["side"] == "BUY":
            cash -= t["gross"] + t["fee"]
            q, a = pos.get(t["symbol"], (0.0, 0.0))
            nq = q + t["qty"]
            pos[t["symbol"]] = (nq, (q * a + t["qty"] * t["price"]) / nq if nq else 0.0)
        else:
            cash += t["gross"] - t["fee"]
            q, a = pos.get(t["symbol"], (0.0, 0.0))
            pos[t["symbol"]] = (q - t["qty"], a)
    return {"cash": cash, "positions": {s: v[0] for s, v in pos.items() if v[0] > 1e-9}}


def audit_portfolio(conn, pid, prices):
    pf = conn.execute("SELECT * FROM portfolios WHERE id=?", (pid,)).fetchone()
    issues = []
    rec = recompute_from_journal(conn, pid)
    if abs(rec["cash"] - pf["cash"]) > 0.51:
        issues.append(f"gotówka: baza={pf['cash']:.2f} dziennik={rec['cash']:.2f}")
    live = {r["symbol"]: r["qty"] for r in conn.execute(
        "SELECT * FROM positions WHERE portfolio_id=? AND qty>0", (pid,))}
    for sym in set(live) | set(rec["positions"]):
        if abs(live.get(sym, 0) - rec["positions"].get(sym, 0)) > 1e-6:
            issues.append(f"pozycja {sym}: baza={live.get(sym, 0)} dziennik={rec['positions'].get(sym, 0)}")
    # prowizje: każda transakcja ma fee = gross * FEE_RATE (tolerancja na chunki)
    bad_fees = conn.execute(
        "SELECT COUNT(*) c FROM trades WHERE portfolio_id=? AND ABS(fee - gross*?) > 0.02",
        (pid, config.FEE_RATE)).fetchone()["c"]
    if bad_fees:
        issues.append(f"prowizje: {bad_fees} transakcji z nietypową prowizją")
    # duplikaty: identyczne transakcje podejrzane dopiero, gdy ich liczba przekracza
    # liczbę chunków jednego zlecenia częściowego (równe chunki partial fills są legalne)
    dups = conn.execute(
        "SELECT COUNT(*) c FROM (SELECT 1 FROM trades WHERE portfolio_id=? "
        "GROUP BY ts, symbol, side, qty, price "
        "HAVING COUNT(*) > ? AND SUM(partial) < COUNT(*))",
        (pid, config.PARTIAL_FILL_CHUNKS)).fetchone()["c"]
    if dups:
        issues.append(f"duplikaty: {dups} grup podejrzanych transakcji")
    # limity ryzyka: pojedyncza pozycja <= max_position_pct equity (z tolerancją)
    risk = json.loads(pf["risk_rules"])
    eq = pf["cash"] + sum(q * prices.get(s, 0) for s, q in live.items())
    for s, q in live.items():
        if eq > 0 and q * prices.get(s, 0) / eq > risk.get("max_position_pct", 0.25) + 0.15:
            issues.append(f"limit ryzyka: {s} przekracza max_position_pct")
    ok = not issues
    db.log_audit(conn, "audit", ok, {"portfolio": pid, "issues": issues})
    conn.commit()
    return {"portfolio": pid, "ok": ok, "issues": issues}


def run_audit(conn, prices):
    """Pełny audyt wszystkich portfeli + protokół incydentu przy rozbieżności."""
    results, incidents = [], []
    for row in conn.execute("SELECT id, status FROM portfolios").fetchall():
        res = audit_portfolio(conn, row["id"], prices)
        results.append(res)
        if not res["ok"] and row["status"] == "active":
            # PROTOKÓŁ INCYDENTU (rozdz. 34): wstrzymaj -> zapisz -> odtwórz -> test -> wznów
            conn.execute("UPDATE portfolios SET status='halted' WHERE id=?", (row["id"],))
            db.log_audit(conn, "incident", False,
                         {"portfolio": row["id"], "step": "halted", "issues": res["issues"]})
            rec = recompute_from_journal(conn, row["id"])
            conn.execute("UPDATE portfolios SET cash=? WHERE id=?", (rec["cash"], row["id"]))
            for sym, qty in rec["positions"].items():
                conn.execute("UPDATE positions SET qty=? WHERE portfolio_id=? AND symbol=?",
                             (qty, row["id"], sym))
            conn.execute("DELETE FROM positions WHERE portfolio_id=? AND qty<=0", (row["id"],))
            conn.commit()
            res2 = audit_portfolio(conn, row["id"], prices)
            if res2["ok"]:
                conn.execute("UPDATE portfolios SET status='active' WHERE id=?", (row["id"],))
                db.log_audit(conn, "incident", True,
                             {"portfolio": row["id"], "step": "recovered_from_journal"})
            incidents.append({"portfolio": row["id"], "recovered": res2["ok"]})
            conn.commit()
    return {"audited": len(results), "all_ok": all(r["ok"] for r in results),
            "incidents": incidents,
            "failed": [r for r in results if not r["ok"]]}


# ------------------------------------------------------------ rozdz. 35: diagnostyka
def diagnostics(conn):
    """Samodiagnostyka operacyjna: zasoby, świeżość danych, kompletność świec, backup."""
    import shutil
    checks = {}
    disk = shutil.disk_usage(config.BASE_DIR)
    checks["disk_free_gb"] = round(disk.free / 1e9, 2)
    try:
        import resource
        checks["ram_used_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    except Exception:
        checks["ram_used_mb"] = None
    fresh = {}
    for sym in config.CRYPTO_SYMBOLS:
        row = conn.execute("SELECT MAX(open_time) m, COUNT(*) c FROM candles WHERE symbol=?",
                           (sym,)).fetchone()
        fresh[sym] = {"candles": row["c"], "last_open_time": row["m"]}
    checks["candles"] = fresh
    # backup bazy (kopowanie pliku SQLite) + weryfikacja istnienia
    backup_path = os.path.join(config.DATA_DIR, "quant_backup.db")
    try:
        import sqlite3
        src = sqlite3.connect(config.DB_PATH)
        dst = sqlite3.connect(backup_path)
        src.backup(dst)
        dst.close(); src.close()
        checks["backup_ok"] = os.path.exists(backup_path) and os.path.getsize(backup_path) > 0
        checks["backup_path"] = backup_path
    except Exception as e:
        checks["backup_ok"] = False
        checks["backup_error"] = str(e)
    ok = checks["disk_free_gb"] > 0.5 and checks.get("backup_ok", False)
    db.log_audit(conn, "diagnostic", ok, checks)
    conn.commit()
    return {"ok": ok, **checks}
