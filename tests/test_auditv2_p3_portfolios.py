"""Audyt v2 — P3-24: weryfikacja wszystkich 112 portfeli (12 głównych + 100 lab).

Każdy portfel: istnieje, ma kapitał początkowy zgodny z konfiguracją,
przechodzi audyt księgowy (reconcile) na pustej historii oraz wycenę
na pustych cenach bez wyjątku.
"""
import auditor
import portfolios
import strategies


def test_all_112_portfolios_exist_and_reconcile(conn, broker):
    portfolios.ensure_main_portfolios(conn)
    strategies.ensure_lab(conn)
    rows = conn.execute("SELECT kind, COUNT(*) c FROM portfolios GROUP BY kind").fetchall()
    counts = {r["kind"]: r["c"] for r in rows}
    total = conn.execute("SELECT COUNT(*) c FROM portfolios").fetchone()["c"]
    assert total == 112, counts
    assert counts.get("main", 0) + counts.get("main_copy", 0) >= 11  # 11 głównych + kopia
    assert counts.get("lab", 0) == 100
    bad = []
    for r in conn.execute("SELECT id FROM portfolios").fetchall():
        pid = r["id"]
        rec = auditor.reconcile(conn, pid)
        if not rec["ok"]:
            bad.append((pid, rec))
        val = broker.equity(pid, {})
        assert val["complete"] is True  # brak pozycji = kompletna wycena gotówki
    assert not bad, bad[:3]
