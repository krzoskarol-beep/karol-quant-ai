"""NIEZALEŻNA walidacja poprawek 2026-12-29 (pkt 8 polecenia).

Przelicza PnL 24h/7d/30d z kopii bazy własnym kodem (zapytanie per portfel,
bez współdzielenia logiki z report.horizon_pnl) i porównuje z liczbami,
które generator raportu wypisuje dla tej samej kopii.

Użycie: QUANT_DB_PATH=/tmp/quant_validate.db python3 validate_fixes_20261229.py
Nigdy nie uruchamiać na produkcyjnej data/quant.db.
"""
import re
import sqlite3
import sys

import config

TOL_AFTER = 120
TOL_BEFORE = 3700


def last_complete_equity(cur, pid, target):
    row = cur.execute(
        "SELECT equity FROM valuations WHERE portfolio_id=? AND complete=1 "
        "AND ts<=? AND ts>? ORDER BY ts DESC LIMIT 1",
        (pid, target + TOL_AFTER, target - TOL_BEFORE)).fetchone()
    return None if row is None else row[0]


def independent_horizons(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    cur = con.cursor()
    pids = [r[0] for r in cur.execute("SELECT id FROM portfolios")]
    now = cur.execute("SELECT MAX(ts) FROM valuations").fetchone()[0]
    cur_set = {}
    for pid in pids:
        v = last_complete_equity(cur, pid, now)
        if v is None:
            return now, {h: None for h in ("24h", "7d", "30d")}
        cur_set[pid] = v
    out = {}
    for label, delta in (("24h", 86400), ("7d", 7 * 86400), ("30d", 30 * 86400)):
        total = 0.0
        ok = True
        for pid in pids:
            v = last_complete_equity(cur, pid, now - delta)
            if v is None:
                ok = False
                break
            total += v
        out[label] = (sum(cur_set.values()) - total) if ok else None
    con.close()
    return now, out


def main():
    path = config.DB_PATH
    if path.endswith("data/quant.db"):
        print("ODMOWA: walidacja nie działa na produkcyjnej bazie.")
        return 2
    now, expected = independent_horizons(path)
    print(f"niezależne przeliczenie (kopia: {path}, ostatni cykl ts={now}):")
    for k, v in expected.items():
        print(f"  PnL {k}: {v if v is None else round(v, 2)}")

    import db
    import market_data
    import report as report_mod
    conn = db.connect(path)
    prices = market_data.latest_prices(conn)
    _, text = report_mod.generate_report(conn, prices)
    conn.close()
    found = {}
    for label in ("24h", "7d", "30d"):
        m = re.search(rf"- {label}: (brak wyniku|[+-]?[0-9]+\.[0-9]+ USD)", text)
        if m:
            found[label] = None if m.group(1) == "brak wyniku" else float(m.group(1).split()[0])
    print(f"generator raportu: {found}")
    ok = True
    for k in expected:
        e, g = expected[k], found.get(k, "BRAK SEKCJI")
        match = (e is None and g is None) or (
            isinstance(g, float) and e is not None and abs(e - g) < 0.05)
        print(f"  {k}: {'ZGODNE' if match else f'ROZBIEŻNOŚĆ exp={e} gen={g}'}")
        ok = ok and match
    # kontrola rankingu: 112 wierszy portfeli w sekcji 23
    n_rank = len(re.findall(r"^   \d+\. (main_|lab_)", text, flags=re.M))
    print(f"wierszy rankingu portfeli w raporcie: {n_rank} (oczekiwane 112)")
    ok = ok and n_rank == 112
    print("WALIDACJA:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
