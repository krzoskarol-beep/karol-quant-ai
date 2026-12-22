"""ETAP 1 audytu — testy księgowości: idempotencja, Decimal, wycena bez
fallbacku, reconcile, budżet z prowizją. Baza wyłącznie testowa (fixture)."""
import threading
from decimal import Decimal

import pytest

import auditor
import config
import db
from broker import PaperBroker
from conftest import make_portfolio
from money import D, q_money


def test_double_buy_same_decision_debits_once(conn, broker, pf):
    did = db.new_decision_id()
    f1 = broker.execute(pf, "BTCUSDT", "BUY", notional=2000, price=50000,
                        decision_id=did)
    cash1 = broker.get_portfolio(pf)["cash"]
    f2 = broker.execute(pf, "BTCUSDT", "BUY", notional=2000, price=50000,
                        decision_id=did)
    cash2 = broker.get_portfolio(pf)["cash"]
    assert f1 and f2
    assert [x["fill_id"] for x in f1] == [x["fill_id"] for x in f2]
    assert cash1 == cash2  # drugie wykonanie NIE obciążyło ponownie
    orders = conn.execute("SELECT COUNT(*) c FROM orders WHERE portfolio_id=?",
                          (pf,)).fetchone()["c"]
    assert orders == 1
    assert auditor.reconcile(conn, pf)["ok"]


def test_100_parallel_same_order_single_buy(conn, broker, pf, tmp_path):
    path = str(tmp_path / "test_quant.db")
    did = "DEC-PARALLEL-TEST-1"
    results, errors = [], []

    def worker():
        try:
            c = db.connect(path)
            b = PaperBroker(c)
            r = b.execute(pf, "ETHUSDT", "BUY", notional=3000, price=3000,
                          decision_id=did)
            results.append(r)
            c.close()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(100)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors[:3]
    assert all(r for r in results)
    fill_ids = {tuple(x["fill_id"] for x in r) for r in results}
    assert len(fill_ids) == 1  # wszyscy dostali TE SAME realizacje
    orders = conn.execute(
        "SELECT COUNT(*) c FROM orders WHERE idempotency_key LIKE 'IDEM-%'").fetchone()["c"]
    assert orders == 1
    trades = conn.execute("SELECT COUNT(*) c FROM trades WHERE portfolio_id=?",
                          (pf,)).fetchone()["c"]
    assert trades == len(results[0])  # tylko fille jednego zlecenia
    rec = auditor.reconcile(conn, pf)
    assert rec["ok"], rec


def test_double_sell_same_decision_credits_once(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000, price=50000,
                   decision_id=db.new_decision_id())
    did = db.new_decision_id()
    s1 = broker.execute(pf, "BTCUSDT", "SELL", price=51000, decision_id=did)
    cash1 = broker.get_portfolio(pf)["cash"]
    s2 = broker.execute(pf, "BTCUSDT", "SELL", price=51000, decision_id=did)
    cash2 = broker.get_portfolio(pf)["cash"]
    assert s1 and s2 and cash1 == cash2
    assert broker.get_position(pf, "BTCUSDT") is None  # sprzedano raz, w całości
    assert auditor.reconcile(conn, pf)["ok"]


def test_equity_missing_price_no_avg_fallback(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=50000,
                   decision_id=db.new_decision_id())
    pos = broker.get_position(pf, "BTCUSDT")
    cash = broker.get_portfolio(pf)["cash"]
    val = broker.equity(pf, {})  # brak ceny BTC
    assert val["complete"] is False
    assert val["missing"] == ["BTCUSDT"]
    assert val["stale"] is True
    # Audyt v6 (pkt 4): equity = None — wcześniej zwracano samą gotówkę
    # (pozycja wyceniona na 0), co dawało fikcyjną stratę w raporcie.
    assert val["equity"] is None


def test_equity_uses_last_complete_valuation_when_stale(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=50000,
                   decision_id=db.new_decision_id())
    snap = broker.snapshot_equity(pf, {"BTCUSDT": 60000})
    assert snap["complete"] is True
    val = broker.equity(pf, {})  # teraz brak ceny
    assert val["complete"] is False and val["stale"] is True
    # Audyt v6 (pkt 4): bieżące equity = None; ostatnia kompletna wycena
    # tylko jako last_complete_equity (nie jako bieżąca liczba).
    assert val["equity"] is None
    assert val["last_complete_equity"] == pytest.approx(snap["equity"], abs=0.01)
    assert val["as_of"] is not None


def test_equity_complete_with_prices(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=50000,
                   decision_id=db.new_decision_id())
    pos = broker.get_position(pf, "BTCUSDT")
    cash = broker.get_portfolio(pf)["cash"]
    val = broker.equity(pf, {"BTCUSDT": 40000})
    assert val["complete"] is True
    assert val["equity"] == pytest.approx(cash + pos["qty"] * 40000, abs=0.01)


def test_budget_includes_fee(conn, broker, pf):
    assert config.INCLUDE_FEE_IN_BUDGET is True
    before = D(broker.get_portfolio(pf)["cash"])
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000, price=50000,
                           decision_id=db.new_decision_id())
    after = D(broker.get_portfolio(pf)["cash"])
    debit = before - after
    total = sum(D(x["price"]) * D(x["qty"]) + D(x["fee"]) for x in fills)
    assert debit <= D("1000.01")  # budżet 1000 USD obejmuje prowizję
    assert abs(debit - total) < D("0.02")


def test_partial_fills_have_own_ids_one_order(conn_legacy, broker_legacy, pf_legacy):
    # audyt v3 (P9): równe chunki partial fills to model legacy — test
    # używa jawnego fixture legacy (conn_legacy)
    conn, broker, pf = conn_legacy, broker_legacy, pf_legacy
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=20000, price=50000,
                           decision_id=db.new_decision_id())
    assert len(fills) == config.PARTIAL_FILL_CHUNKS
    assert len({x["fill_id"] for x in fills}) == len(fills)
    assert len({x["order_id"] for x in fills}) == 1
    rows = conn.execute("SELECT order_id, fill_id FROM trades WHERE portfolio_id=?",
                        (pf,)).fetchall()
    assert all(r["order_id"] and r["fill_id"] for r in rows)


def test_reconcile_detects_tampering(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000, price=50000,
                   decision_id=db.new_decision_id())
    assert auditor.reconcile(conn, pf)["ok"]
    conn.execute("UPDATE portfolios SET cash=cash+100 WHERE id=?", (pf,))
    rec = auditor.reconcile(conn, pf)
    assert rec["ok"] is False and rec["cash_diff"] == pytest.approx(100, abs=0.01)


def test_decimal_no_drift_over_many_trades(conn, broker, pf):
    for i in range(60):
        broker.execute(pf, "ETHUSDT", "BUY", notional=333.33, price=3000.11,
                       decision_id=db.new_decision_id())
        broker.execute(pf, "ETHUSDT", "SELL", qty=0.05, price=3001.07,
                       decision_id=db.new_decision_id())
    rec = auditor.reconcile(conn, pf)
    assert rec["ok"], rec
    assert rec["cash_diff"] <= 0.01


def test_money_quantization():
    assert q_money(Decimal("0.123456789")) == Decimal("0.12345679")
    assert D(0.1) + D(0.2) == Decimal("0.3")


def test_rejected_when_portfolio_halted(conn, broker, pf):
    conn.execute("UPDATE portfolios SET status='halted' WHERE id=?", (pf,))
    out = broker.execute(pf, "BTCUSDT", "BUY", notional=1000, price=50000,
                         decision_id=db.new_decision_id())
    assert out is None
    st = conn.execute("SELECT status FROM orders WHERE portfolio_id=?",
                      (pf,)).fetchone()["status"]
    assert st == "REJECTED"


def test_veto_blocks_buy(conn, broker, pf):
    import broker as broker_mod
    broker_mod.set_veto_fn(lambda c, s: (True, "crash krytyczne"))
    try:
        out = broker.execute(pf, "BTCUSDT", "BUY", notional=1000, price=50000,
                             decision_id=db.new_decision_id())
        assert out is None
    finally:
        broker_mod.set_veto_fn(None)


def test_two_portfolios_isolated(conn, broker):
    a = make_portfolio(conn, "iso_a", 10000.0)
    b = make_portfolio(conn, "iso_b", 20000.0)
    broker.execute(a, "BTCUSDT", "BUY", notional=5000, price=50000,
                   decision_id=db.new_decision_id())
    assert broker.get_portfolio(b)["cash"] == 20000.0
    assert broker.positions(b) == []
    assert auditor.reconcile(conn, a)["ok"] and auditor.reconcile(conn, b)["ok"]
