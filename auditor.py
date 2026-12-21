"""AUTONOMICZNY AUDYTOR (rozdz. 34) + DIAGNOSTYKA (rozdz. 35).

Audytor co godzinę (przy każdym cyklu): zgodność gotówki, jednostek, prowizji,
duplikatów, limitów ryzyka; NIEZALEŻNE przeliczenie wartości portfela z dziennika
transakcji. Rozbieżność -> protokół incydentu: wstrzymanie transakcji papierowych
(status='halted'), zapis incydentu, odtworzenie stanu z dziennika, test spójności,
wznowienie dopiero po poprawnej kontroli. Historii się NIE nadpisuje.
"""
import json
import os
from decimal import Decimal

import config
import db
from money import D

KNOWN_FEE_RATES = sorted({config.FEE_RATE} | set(config.EXCHANGE_FEES.values()))


def recompute_from_journal(conn, pid):
    """Niezależna rekonstrukcja: gotówka i pozycje wyłącznie z tabeli trades.
    Arytmetyka w Decimal (Etap 1 audytu) — bez dryfu float."""
    pf = conn.execute("SELECT * FROM portfolios WHERE id=?", (pid,)).fetchone()
    if not pf:
        return None
    cash = D(pf["initial_capital"])
    pos = {}
    for t in conn.execute("SELECT * FROM trades WHERE portfolio_id=? ORDER BY id", (pid,)):
        if t["side"] == "BUY":
            cash -= D(t["gross"]) + D(t["fee"])
            q, a = pos.get(t["symbol"], (Decimal(0), Decimal(0)))
            nq = q + D(t["qty"])
            pos[t["symbol"]] = (nq, (q * a + D(t["qty"]) * D(t["price"])) / nq if nq else Decimal(0))
        else:
            cash += D(t["gross"]) - D(t["fee"])
            q, a = pos.get(t["symbol"], (Decimal(0), Decimal(0)))
            pos[t["symbol"]] = (q - D(t["qty"]), a)
    return {"cash": float(cash),
            "positions": {s: float(v[0]) for s, v in pos.items() if v[0] > D("0.00000001")}}


def reconcile(conn, pid):
    """Niezależne uzgodnienie salda (Etap 1.4): stan bieżący vs pełna historia
    transakcji. Zwraca dict z różnicami; ok=False przy rozbieżności > 0,01 USD
    (gotówka) lub > 1e-6 (ilości)."""
    pf = conn.execute("SELECT * FROM portfolios WHERE id=?", (pid,)).fetchone()
    if not pf:
        return {"portfolio": pid, "ok": False, "error": "brak portfela"}
    rec = recompute_from_journal(conn, pid)
    cash_diff = abs(D(pf["cash"]) - D(rec["cash"]))
    live = {r["symbol"]: r["qty"] for r in conn.execute(
        "SELECT * FROM positions WHERE portfolio_id=? AND qty>0", (pid,))}
    pos_diffs = {}
    for sym in set(live) | set(rec["positions"]):
        d = abs(D(live.get(sym, 0)) - D(rec["positions"].get(sym, 0)))
        if d > D("0.000001"):
            pos_diffs[sym] = float(d)
    return {"portfolio": pid, "ok": cash_diff <= D("0.01") and not pos_diffs,
            "cash_db": pf["cash"], "cash_journal": rec["cash"],
            "cash_diff": float(cash_diff), "position_diffs": pos_diffs}


def audit_portfolio(conn, pid, prices):
    pf = conn.execute("SELECT * FROM portfolios WHERE id=?", (pid,)).fetchone()
    issues, warnings = [], []
    rec_result = reconcile(conn, pid)
    if not rec_result["ok"]:
        if rec_result["cash_diff"] > 0.01:
            issues.append(f"gotówka: baza={rec_result['cash_db']:.2f} "
                          f"dziennik={rec_result['cash_journal']:.2f}")
        for sym, d in rec_result["position_diffs"].items():
            issues.append(f"pozycja {sym}: rozbieżność ilości {d}")
    live = {r["symbol"]: r["qty"] for r in conn.execute(
        "SELECT * FROM positions WHERE portfolio_id=? AND qty>0", (pid,))}
    # prowizje: fee/gross musi odpowiadać jednej ze znanych stawek (legacy/exchange)
    bad_fees = 0
    for t in conn.execute("SELECT gross, fee FROM trades WHERE portfolio_id=?", (pid,)):
        if t["gross"] and not any(abs(t["fee"] - t["gross"] * r) <= max(0.02, t["gross"] * 0.0005)
                                  for r in KNOWN_FEE_RATES):
            bad_fees += 1
    if bad_fees:
        issues.append(f"prowizje: {bad_fees} transakcji z nietypową prowizją")
    # duplikaty wykonań: ten sam decision_id w więcej niż jednym zleceniu = błąd
    # idempotencji (Etap 1.1). Równe chunki partial fills w obrębie jednego
    # zlecenia są legalne.
    dup_orders = conn.execute(
        "SELECT COUNT(*) c FROM (SELECT 1 FROM trades WHERE portfolio_id=? "
        "AND decision_id IS NOT NULL AND order_id IS NOT NULL "
        "GROUP BY decision_id HAVING COUNT(DISTINCT order_id) > 1)",
        (pid,)).fetchone()["c"]
    if dup_orders:
        issues.append(f"duplikaty: {dup_orders} decyzji z wieloma zleceniami")
    # limity ryzyka — tylko dla pozycji z ceną; brak ceny = ostrzeżenie o wycenie,
    # NIE podstawianie zera ani avg_price (Etap 1.2)
    risk = json.loads(pf["risk_rules"])
    missing = [s for s in live if not prices.get(s)]
    if missing:
        warnings.append(f"brak cen (wycena niekompletna): {missing}")
    eq = pf["cash"] + sum(q * prices[s] for s, q in live.items() if prices.get(s))
    for s, q in live.items():
        if prices.get(s) and eq > 0 and q * prices[s] / eq > risk.get("max_position_pct", 0.25) + 0.15:
            issues.append(f"limit ryzyka: {s} przekracza max_position_pct")
    ok = not issues
    db.log_audit(conn, "audit", ok, {"portfolio": pid, "issues": issues,
                                     "warnings": warnings})
    conn.commit()
    return {"portfolio": pid, "ok": ok, "issues": issues, "warnings": warnings}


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
    try:  # Etap 10 audytu: monitoring CPU/RAM całego systemu (psutil)
        import psutil
        checks["cpu_percent"] = psutil.cpu_percent(interval=0.1)
        vm = psutil.virtual_memory()
        checks["ram_total_gb"] = round(vm.total / 1e9, 2)
        checks["ram_available_gb"] = round(vm.available / 1e9, 2)
        checks["ram_percent"] = vm.percent
    except Exception as e:
        checks["cpu_percent"] = None
        checks["ram_error"] = str(e)[:100]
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


# ------------------------------------------------------------------ backup/restore (Etap 10)
def make_backup(conn, backup_path=None):
    """Kopia bazy przez SQLite backup API (bezpieczna przy WAL)."""
    import sqlite3
    backup_path = backup_path or os.path.join(config.DATA_DIR, "quant_backup.db")
    dst = sqlite3.connect(backup_path)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    return backup_path


def restore_backup(backup_path, target_path):
    """Odtwarza bazę z backupu do target_path (NIE nadpisuje źródła backupu).
    Zwraca ścieżkę docelową. Weryfikacja: verify_restore()."""
    import sqlite3
    if not os.path.exists(backup_path):
        raise FileNotFoundError(f"brak backupu: {backup_path}")
    src = sqlite3.connect(backup_path)
    dst = sqlite3.connect(target_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target_path


def verify_restore(restored_path, reference_counts=None):
    """Weryfikuje odtworzoną bazę: integralność SQLite + liczby rekordów
    w kluczowych tabelach (vs counts referencyjne, jeśli podane)."""
    import sqlite3
    conn = sqlite3.connect(restored_path)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = {}
        for table in ("portfolios", "trades", "decisions", "candles", "orders"):
            try:
                counts[table] = conn.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except Exception:
                counts[table] = None
    finally:
        conn.close()
    ok = integrity == "ok"
    if reference_counts:
        ok = ok and all(counts.get(k) == v for k, v in reference_counts.items())
    return {"ok": ok, "integrity": integrity, "counts": counts}
