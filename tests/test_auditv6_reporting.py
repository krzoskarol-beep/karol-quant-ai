"""AUDYT V6, pkt 2 i 5: rozdzielenie pojęć w raportowaniu + rozbudowa raportu.

Definicje (pkt 2) — raport liczy OSOBNO:
- DECYZJE: wiersze decisions z okresu (wszystkie akcje, w tym HOLD/ABSTAIN),
  dodatkowo ile z nich to BUY/SELL,
- ZLECENIA: wiersze orders utworzone w okresie,
- WYKONANIA: wiersze trades (fille) — to NIE są „zamknięte transakcje",
- CZĘŚCIOWE WYKONANIA: wiersze trades z partial=1 oraz liczba odrębnych
  zleceń wykonanych częściowo,
- ZAMKNIĘTE TRANSAKCJE: SELL domykający pozycję (FIFO) do zera.

Pkt 5: PnL 24h/7d/30d ze snapshotów equity, blokada publikacji wyniku
zbiorczego przy niekompletnej wycenie, ROI, gotówka, ekspozycja ważona
kapitałem, benchmarki, Sharpe/Sortino/Profit Factor, ranking WSZYSTKICH
portfeli.
"""
import pytest

import config
import db
import ledger
import report


@pytest.fixture(autouse=True)
def _reports_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "REPORTS_DIR", str(tmp_path / "reports"))


def _pf(conn, pid, capital, cash, kind="main", created=None):
    conn.execute(
        "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
        " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (pid, kind, pid, "MOM", "TEST v1", "{}", "{}", capital, cash,
         created if created is not None else db.now() - 40 * 86400))
    conn.commit()


def _decision(conn, did, pid, action, ts):
    conn.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?)",
                 (did, pid, "BTCUSDT", action, 0.5, "{}", "test", ts))
    conn.commit()


def _order(conn, oid, pid, status, ts):
    conn.execute(
        "INSERT INTO orders(order_id, idempotency_key, portfolio_id, symbol, side,"
        " requested_notional, requested_qty, status, decision_id, reason, exchange,"
        " execution_model, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (oid, "IDEM-" + oid, pid, "BTCUSDT", "BUY", 100.0, None, status,
         None, "", "binance", "orderbook", ts, ts))
    conn.commit()


def _trade(conn, pid, symbol, side, qty, price, ts, partial=0, order_id=None, fee=0.0):
    conn.execute(
        "INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross, fee,"
        " slippage, partial, decision_id, reason, ts, order_id, fill_id)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, symbol, side, qty, price, qty * price, fee, 0.0, partial,
         None, "", ts, order_id, (order_id + "-F0") if order_id else None))
    conn.commit()


def _snap(conn, pid, ts, equity, cash=None):
    conn.execute("INSERT INTO equity_snapshots VALUES (?,?,?,?,?)",
                 (pid, ts, equity, equity if cash is None else cash, 0.0))
    conn.commit()


def _activity_dataset(conn):
    """Kontrolowany zestaw z ostatnich 24h. Oczekiwane liczniki:
    decyzje=5 (BUY/SELL=3), zlecenia=3, wykonania=5, partial fille=3,
    zlecenia częściowo wykonane=2, zamknięte transakcje=1 (PnL +30)."""
    now = db.now()
    _pf(conn, "pf_a", 10000.0, 9000.0)
    for i, act in enumerate(["BUY", "SELL", "HOLD", "ABSTAIN", "BUY"]):
        _decision(conn, f"DEC-{i}", "pf_a", act, now - 3600 + i)
    _decision(conn, "DEC-OLD", "pf_a", "BUY", now - 3 * 86400)  # poza okresem
    _order(conn, "ORD-P1", "pf_a", "PARTIAL", now - 3000)
    _order(conn, "ORD-P2", "pf_a", "PARTIAL", now - 2000)
    _order(conn, "ORD-F", "pf_a", "FILLED", now - 1000)
    _order(conn, "ORD-OLD", "pf_a", "FILLED", now - 3 * 86400)  # poza okresem
    _trade(conn, "pf_a", "BTCUSDT", "BUY", 2.0, 100.0, now - 3500, 0, "ORD-F")
    _trade(conn, "pf_a", "BTCUSDT", "SELL", 1.0, 110.0, now - 3400, 1, "ORD-P1")
    _trade(conn, "pf_a", "BTCUSDT", "SELL", 1.0, 120.0, now - 3300, 1, "ORD-P1")
    _trade(conn, "pf_a", "ETHUSDT", "BUY", 0.5, 200.0, now - 3200, 1, "ORD-P2")
    _trade(conn, "pf_a", "ETHUSDT", "BUY", 0.5, 200.0, now - 4 * 86400, 0, "ORD-OLD")
    return now


# --------------------------------------------------------------- pkt 2
def test_activity_counts_separate_concepts(conn):
    now = _activity_dataset(conn)
    counts = report.activity_counts(conn, now - 86400)
    assert counts["decisions"] == 5
    assert counts["decisions_buy_sell"] == 3
    assert counts["decisions_hold"] == 1
    assert counts["orders"] == 3
    assert counts["executions"] == 4  # wiersze trades w okresie (5. jest stary)
    assert counts["partial_fills"] == 3
    assert counts["partially_filled_orders"] == 2
    assert counts["closed_transactions"] == 1


def test_closed_transactions_require_full_close(conn):
    now = db.now()
    _pf(conn, "pf_a", 10000.0, 9000.0)
    # same partial fille, pozycja nigdy nie schodzi do zera -> 0 zamknięć
    _trade(conn, "pf_a", "BTCUSDT", "BUY", 2.0, 100.0, now - 3000, 1, "ORD-1")
    _trade(conn, "pf_a", "BTCUSDT", "SELL", 1.0, 110.0, now - 2000, 1, "ORD-1")
    _trade(conn, "pf_a", "BTCUSDT", "SELL", 0.5, 120.0, now - 1000, 1, "ORD-1")
    counts = report.activity_counts(conn, now - 86400)
    assert counts["partial_fills"] == 3
    assert counts["closed_transactions"] == 0
    assert ledger.full_close_events(conn, "pf_a") == []


def test_full_close_pnl_aggregates_partial_sells(conn):
    now = _activity_dataset(conn)
    events = ledger.full_close_events(conn, "pf_a")
    assert len(events) == 1
    # dwa partial selle: (110-100)*1 + (120-100)*1 = +30 jako JEDNO zamknięcie
    assert events[0]["pnl"] == pytest.approx(30.0)
    assert events[0]["symbol"] == "BTCUSDT"


def test_report_has_activity_section_with_definitions(conn):
    _activity_dataset(conn)
    _, text = report.generate_report(conn, {"BTCUSDT": 100.0, "ETHUSDT": 200.0})
    assert "Decyzje (wiersze decisions" in text
    assert "Zlecenia (wiersze orders" in text
    assert "Częściowe wykonania" in text
    assert "Zamknięte transakcje" in text
    # stara, myląca etykieta nie może nazywać wykonań „transakcjami dnia"
    assert "transakcji, obrót" not in text


# --------------------------------------------------------------- pkt 5
def _pnl_dataset(conn):
    """Snapshoty zbiorcze: t-30d=16000, t-7d=16500, t-24h=17500, teraz=18000.
    PnL: 24h=+500, 7d=+1500, 30d=+2000. Kapitał początkowy łącznie 16000."""
    now = db.now()
    _pf(conn, "pf_a", 10000.0, 5000.0)
    _pf(conn, "pf_b", 6000.0, 6000.0, kind="lab")
    conn.execute("INSERT INTO positions(portfolio_id, symbol, qty, avg_price,"
                 " opened_at) VALUES ('pf_a','BTCUSDT',1.0,5000.0,?)", (now - 86400,))
    conn.commit()
    for pid, base in (("pf_a", 10000.0), ("pf_b", 6000.0)):
        pass
    series = [(-30 * 86400, 10000.0, 6000.0), (-7 * 86400, 10500.0, 6000.0),
              (-86400, 11000.0, 6500.0), (0, 12000.0, 6000.0)]
    for off, a, b in series:
        _snap(conn, "pf_a", now + off, a)
        _snap(conn, "pf_b", now + off, b)
    return now


def test_snapshot_pnl_horizons(conn):
    now = _pnl_dataset(conn)
    assert report.snapshot_pnl(conn, 86400, now)["pnl"] == pytest.approx(500.0)
    assert report.snapshot_pnl(conn, 7 * 86400, now)["pnl"] == pytest.approx(1500.0)
    assert report.snapshot_pnl(conn, 30 * 86400, now)["pnl"] == pytest.approx(2000.0)


def test_snapshot_pnl_missing_data_is_none_not_zero(conn):
    now = db.now()
    _pf(conn, "pf_a", 10000.0, 10000.0)
    _snap(conn, "pf_a", now, 10000.0)  # brak snapshotu sprzed 24h/7d/30d
    assert report.snapshot_pnl(conn, 86400, now) is None
    assert report.snapshot_pnl(conn, 30 * 86400, now) is None


def test_report_pnl_roi_cash_weighted_exposure(conn):
    _pnl_dataset(conn)
    _, text = report.generate_report(conn, {"BTCUSDT": 7000.0})
    assert "PnL 24h (snapshoty equity): +500.00 USD" in text
    assert "PnL 7d (snapshoty equity): +1500.00 USD" in text
    assert "PnL 30d (snapshoty equity): +2000.00 USD" in text
    # ROI od początku: (18000-16000)/16000 = 12.50%
    assert "ROI od początku: +12.50%" in text
    assert "Gotówka łączna: 11000.00 USD" in text
    # ekspozycja ważona kapitałem: 7000/18000 = 38.9% (średnia arytm. = 29.2%)
    assert "ważona kapitałem): 38.9%" in text


def test_report_no_snapshots_says_brak_danych(conn):
    _pf(conn, "pf_a", 10000.0, 10000.0)
    _, text = report.generate_report(conn, {})
    assert "PnL 24h (snapshoty equity): brak danych" in text
    assert "PnL 30d (snapshoty equity): brak danych" in text


def test_publication_block_when_valuation_incomplete(conn):
    now = db.now()
    _pf(conn, "pf_a", 10000.0, 9000.0)
    conn.execute("INSERT INTO positions(portfolio_id, symbol, qty, avg_price,"
                 " opened_at) VALUES ('pf_a','BTCUSDT',1.0,100.0,?)", (now - 3600,))
    conn.commit()
    # brak ceny BTCUSDT -> wycena niekompletna; stara logika pokazałaby
    # fikcyjną stratę -1000.00 USD (equity = sama gotówka 9000)
    _, text = report.generate_report(conn, {})
    assert "WYNIK ZBIORCZY NIEKOMPLETNY — brak cen: BTCUSDT" in text
    assert "-1000.00" not in text
    assert "Wynik od początku (wszystkie portfele): -" not in text


def test_benchmarks_section_and_cash(conn):
    now = db.now()
    _pf(conn, "pf_a", 10000.0, 10000.0, created=now - 40 * 86400)
    base = now - 31 * 86400
    rows = []
    for sym, start in (("BTCUSDT", 100.0), ("ETHUSDT", 10.0), ("SOLUSDT", 20.0)):
        for i in range(0, 31 * 24 + 1, 6):  # co 6h przez 31 dni
            rows.append((sym, "1h", base + i * 3600, start * (1 + 0.001 * i)))
    conn.executemany("INSERT INTO candles VALUES (?,?,?,?,?,?,?,?)",
                     [(s, iv, t, p, p, p, p, 1.0) for s, iv, t, p in rows])
    conn.commit()
    _, text = report.generate_report(conn, {"BTCUSDT": 100.0})
    assert "Benchmarki" in text
    assert "B&H BTC" in text and "B&H ETH" in text and "B&H SOL" in text
    assert "portfel EW" in text and "SMA" in text
    assert "gotówka: +0.00%" in text


def test_benchmarks_no_candles_says_brak_danych(conn):
    _pf(conn, "pf_a", 10000.0, 10000.0)
    _, text = report.generate_report(conn, {})
    assert "B&H BTC: brak danych" in text


def test_sharpe_sortino_profit_factor(conn):
    now = _activity_dataset(conn)
    # drugie zamknięcie: strata -20 -> PF = 30/20 = 1.50
    _trade(conn, "pf_a", "SOLUSDT", "BUY", 1.0, 200.0, now - 3000, 0, "ORD-F")
    _trade(conn, "pf_a", "SOLUSDT", "SELL", 1.0, 180.0, now - 2900, 0, "ORD-F")
    totals = [10000.0, 10200.0, 10100.0, 10500.0, 10300.0, 10800.0, 10700.0, 11000.0]
    for i, tot in enumerate(totals):
        _snap(conn, "pf_a", now - 7 * 3600 + i * 3600, tot)
    _, text = report.generate_report(conn, {"BTCUSDT": 100.0, "ETHUSDT": 200.0})
    assert "Profit Factor (zamknięte transakcje): 1.50" in text
    assert "Sharpe (snapshoty equity):" in text
    assert "Sortino (snapshoty equity):" in text
    import numpy as np
    eq = np.array(totals, float)
    rets = np.diff(eq) / eq[:-1]
    sharpe = float(np.mean(rets) / np.std(rets) * np.sqrt(24 * 365))
    assert f"Sharpe (snapshoty equity): {sharpe:.3f}" in text


def test_metrics_brak_danych_small_sample(conn):
    _pf(conn, "pf_a", 10000.0, 10000.0)
    _, text = report.generate_report(conn, {})
    assert "Sharpe (snapshoty equity): brak danych" in text
    assert "Profit Factor (zamknięte transakcje): brak danych" in text


def test_ranking_lists_all_112_portfolios(conn):
    now = db.now()
    for i in range(112):
        kind = "main" if i < 12 else "lab"
        # PnL rosnące wraz z i: pf_000 najgorszy, pf_111 najlepszy
        _pf(conn, f"pf_{i:03d}", 1000.0, 1000.0 + i, kind=kind, created=now - 86400)
    _, text = report.generate_report(conn, {})
    section = text.split("RANKING WSZYSTKICH PORTFELI")[1]
    lines = [ln.strip() for ln in section.splitlines() if ln.strip().startswith("#")]
    assert len(lines) == 112
    assert lines[0].startswith("#1 pf_111")
    assert lines[-1].startswith("#112 pf_000")
    assert "+111.00 USD (+11.10%)" in lines[0]
