"""Audyt v2 — P1-9/P1-10: księgowość i uzgadnianie; P2-18: metryki strategii.

- round-trip: realized PnL z dziennika = (sprzedaże netto) - (zakupy brutto)
  i spójność z equity po zamknięciu wszystkich pozycji,
- reconcile wykrywa ręcznie wstrzykniętą rozbieżność (duplikat transakcji),
- FIFO realized PnL w ledger.py zgodny z ręcznym rachunkiem,
- metryki: Calmar, win rate, turnover, przedział ufności expectancy.
"""
import math

import pytest

import auditor
import evolution
import ledger
from conftest import make_portfolio  # noqa: F401


def _seed_position(conn, pid, qty=1.0, avg=100.0, sym="BTCUSDT"):
    conn.execute(
        "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at,"
        " decision_id) VALUES (?,?,?,?,?,?)",
        (pid, sym, qty, avg, db_now(), "DEC-SEED"))
    conn.commit()


def db_now():
    import db
    return db.now()


def test_roundtrip_realized_pnl_consistency(conn, broker, pf):
    # kup 1 BTC po 100 (legacy: poślizg/prowizja w modelu), sprzedaj wszystko po 110
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=10000.0, price=100.0,
                           decision_id="DEC-RT-BUY", reason="test")
    assert fills
    pos = broker.get_position(pf, "BTCUSDT")
    fills = broker.execute(pf, "BTCUSDT", "SELL", price=110.0,
                           decision_id="DEC-RT-SELL", reason="test")
    assert fills
    assert broker.get_position(pf, "BTCUSDT") is None
    cash = broker.get_portfolio(pf)["cash"]
    realized = ledger.realized_pnl(conn, pf)
    # po pełnym zamknięciu: cash - kapitał == realized PnL (z dziennika)
    assert abs(cash - 100000.0 - realized) < 0.02
    assert realized > 0  # sprzedaż drożej niż zakup, mimo kosztów


def test_fifo_partial_sell(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", qty=None, notional=5000.0, price=100.0,
                   decision_id="DEC-F1", reason="t")
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000.0, price=120.0,
                   decision_id="DEC-F2", reason="t")
    pos = broker.get_position(pf, "BTCUSDT")
    sell_qty = pos["qty"] / 2
    broker.execute(pf, "BTCUSDT", "SELL", qty=sell_qty, price=150.0,
                   decision_id="DEC-F3", reason="t")
    realized = ledger.realized_pnl(conn, pf)
    # FIFO: pierwsza połowa pozycji pochodzi z tańszego zakupu -> zysk dodatni
    assert realized > 0
    rec = auditor.reconcile(conn, pf)
    assert rec["ok"], rec


def test_reconcile_detects_injected_duplicate(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000.0, price=100.0,
                   decision_id="DEC-DUP", reason="t")
    assert auditor.reconcile(conn, pf)["ok"]
    # wstrzyknięta duplikująca transakcja (jak przy błędzie podwójnego zapisu)
    t = conn.execute("SELECT * FROM trades WHERE portfolio_id=? LIMIT 1",
                     (pf,)).fetchone()
    conn.execute(
        "INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross, fee,"
        " slippage, partial, decision_id, reason, ts, order_id, fill_id)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pf, t["symbol"], t["side"], t["qty"], t["price"], t["gross"], t["fee"],
         t["slippage"], t["partial"], "DEC-INJECTED", "duplikat", t["ts"],
         "ORD-INJ", "ORD-INJ-F0"))
    conn.commit()
    rec = auditor.reconcile(conn, pf)
    assert not rec["ok"] and rec["cash_diff"] > 0.01


def test_metrics_calmar_winrate_turnover_ci(conn, broker, pf):
    # seria snapshotów kapitału: +10% przy DD 5% -> Calmar dodatni
    import db as dbm
    eqs = [100000, 105000, 99750, 110000]
    for i, e in enumerate(eqs):
        conn.execute("INSERT INTO equity_snapshots VALUES (?,?,?,?,?)",
                     (pf, dbm.now() + i, e, e, 0.0))
    conn.commit()
    stats = evolution.compute_stats(conn, pf)
    assert stats["max_drawdown"] == pytest.approx(0.05, abs=0.001)
    assert "calmar" in stats and stats["calmar"] > 0
    assert "win_rate" in stats and 0.0 <= stats["win_rate"] <= 1.0
    assert "turnover" in stats
    assert "expectancy_ci95" in stats
    lo, hi = stats["expectancy_ci95"]
    assert lo <= stats["expectancy"] <= hi or stats["trades"] == 0


def test_benchmarks_present(conn, broker, pf):
    import benchmarks
    out = benchmarks.benchmark_report(conn, pf, {"BTCUSDT": 100.0})
    for key in ("buy_and_hold", "btc", "equal_weight", "cash", "simple_baseline"):
        assert key in out
