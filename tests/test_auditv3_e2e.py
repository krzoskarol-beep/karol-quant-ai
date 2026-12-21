"""Audyt v3 (P9) — rzeczywisty end-to-end w trybie ORDERBOOK
z syntetycznym providerem książki (fixture conn z conftest):

seed ceny/decyzji -> wykonanie papierowe -> WERYFIKACJA LICZBOWA gotówki
i pozycji -> trailing stop zamyka pozycję -> księga (ledger FIFO)
zgodna z gotówką -> zapis stanu -> RESTART (nowe połączenie do tej samej
bazy plikowej, nowy PaperBroker) -> stan odtworzony identyczny.
"""
import pytest

import auditor
import broker as broker_mod
import config
import db
import ledger
from conftest import make_portfolio

CAPITAL = 100000.0


def _trades_sum(conn, pid, side=None):
    q = "SELECT COALESCE(SUM(gross),0) g, COALESCE(SUM(fee),0) f FROM trades WHERE portfolio_id=?"
    args = [pid]
    if side:
        q += " AND side=?"
        args.append(side)
    r = conn.execute(q, args).fetchone()
    return r["g"], r["f"]


def test_e2e_orderbook_full_cycle_and_restart(conn, tmp_path):
    assert config.EXECUTION_MODE == "orderbook"
    pid = make_portfolio(conn, "e2e_pf", CAPITAL)
    broker = broker_mod.PaperBroker(conn)
    path = conn.execute("SELECT file FROM pragma_database_list()").fetchone()[0]

    # ---- 1) sygnał/decyzja -> wykonanie BUY 10 000 USD po cenie ref 100
    did = db.new_decision_id()
    db.log_decision(conn, did, pid, "BTCUSDT", "BUY", 0.9,
                    {"signal": "e2e"}, "test:auditv3_e2e")
    fills = broker.execute(pid, "BTCUSDT", "BUY", notional=10000.0, price=100.0,
                           decision_id=did, reason="signal:E2E")
    assert fills
    order = conn.execute("SELECT execution_model, status FROM orders WHERE "
                         "decision_id=?", (did,)).fetchone()
    assert order["execution_model"] == "orderbook"

    # ---- 2) weryfikacja liczbowa: książka syntetyczna ma best ask = 100.05,
    # prowizja binance 0,1%, budżet 10 000 obejmuje prowizję (gross+fee=10000)
    buy_gross, buy_fee = _trades_sum(conn, pid, "BUY")
    filled_qty = sum(f["qty"] for f in fills)
    pos = broker.get_position(pid, "BTCUSDT")
    assert pos is not None
    assert pos["qty"] == pytest.approx(filled_qty, abs=1e-6)
    assert pos["avg_price"] == pytest.approx(100.05, abs=0.01)
    assert buy_gross == pytest.approx(filled_qty * 100.05, abs=0.05)
    assert buy_fee == pytest.approx(buy_gross * 0.001, abs=0.02)
    cash = broker.get_portfolio(pid)["cash"]
    assert cash == pytest.approx(CAPITAL - buy_gross - buy_fee, abs=0.02)
    assert cash == pytest.approx(CAPITAL - 10000.0, abs=0.05)  # budżet z prowizją
    assert auditor.reconcile(conn, pid)["ok"]

    # ---- 3) wycena kompletna zapisana do bazy (stan przed restartem)
    val = broker.snapshot_equity(pid, {"BTCUSDT": 100.0})
    assert val["complete"] is True
    assert val["equity"] == pytest.approx(cash + pos["qty"] * 100.0, abs=0.02)

    # ---- 4) trailing stop: szczyt 130 -> stop 122.2; spadek do 121 zamyka
    assert broker.update_trailing_stops(pid, {"BTCUSDT": 130.0}, 0.06) == []
    stops = broker.update_trailing_stops(pid, {"BTCUSDT": 121.0}, 0.06)
    assert len(stops) == 1 and stops[0]["symbol"] == "BTCUSDT"
    assert broker.get_position(pid, "BTCUSDT") is None

    # ---- 5) gotówka po zamknięciu zgodna z dziennikiem i księgą FIFO
    sell_gross, sell_fee = _trades_sum(conn, pid, "SELL")
    cash_after = broker.get_portfolio(pid)["cash"]
    expected = CAPITAL - buy_gross - buy_fee + sell_gross - sell_fee
    assert cash_after == pytest.approx(expected, abs=0.02)
    # sprzedaż poszła po best bid książki dla ref 121: 121*0.9995 = 120.9395
    assert sell_gross == pytest.approx(filled_qty * 120.9395, abs=1.0)
    realized = ledger.realized_pnl(conn, pid)
    assert realized == pytest.approx(cash_after - CAPITAL, abs=0.02)
    assert realized > 0  # kupno ~100.05, sprzedaż ~120.94
    assert auditor.reconcile(conn, pid)["ok"]

    # ---- 6) nowa pozycja, by restart miał co odtwarzać
    fills2 = broker.execute(pid, "ETHUSDT", "BUY", notional=5000.0, price=3000.0,
                            decision_id=db.new_decision_id(), reason="signal:E2E")
    assert fills2
    pos_before = broker.positions(pid)
    cash_before = broker.get_portfolio(pid)["cash"]
    trades_before = conn.execute("SELECT COUNT(*) c FROM trades WHERE "
                                 "portfolio_id=?", (pid,)).fetchone()["c"]
    assert len(pos_before) == 1 and pos_before[0]["symbol"] == "ETHUSDT"
    assert pos_before[0]["avg_price"] == pytest.approx(3001.5, abs=0.5)

    # ---- 7) RESTART: nowe połączenie do TEJ SAMEJ bazy plikowej + nowy broker
    conn2 = db.connect(path)
    try:
        db.init_db(conn2)
        broker2 = broker_mod.PaperBroker(conn2)
        pos_after = broker2.positions(pid)
        assert len(pos_after) == 1
        assert pos_after[0]["symbol"] == pos_before[0]["symbol"]
        assert pos_after[0]["qty"] == pytest.approx(pos_before[0]["qty"], abs=1e-9)
        assert pos_after[0]["avg_price"] == pytest.approx(
            pos_before[0]["avg_price"], abs=1e-9)
        assert broker2.get_portfolio(pid)["cash"] == pytest.approx(cash_before,
                                                                   abs=1e-9)
        trades_after = conn2.execute("SELECT COUNT(*) c FROM trades WHERE "
                                     "portfolio_id=?", (pid,)).fetchone()["c"]
        assert trades_after == trades_before
        assert auditor.reconcile(conn2, pid)["ok"]
        assert ledger.realized_pnl(conn2, pid) == pytest.approx(realized, abs=0.02)
    finally:
        conn2.close()
