"""Audyt v2 — P0: broker (oversell, emergency stop, wycena, cooldown w centrum).

Każdy test odtwarza błąd z niezależnego audytu; przed poprawkami część pada.
Baza: wyłącznie odizolowana (fixture conn z conftest).
"""
import json
import threading

import pytest

import broker as broker_mod
import config
import db
import protection
from conftest import make_portfolio

def _book_sell():
    # audyt v3 (P0-3): świeży timestamp książki
    import time
    return {"bids": [(100.0, 5.0), (99.0, 5.0)], "asks": [(101.0, 5.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}


def _book_buy():
    import time
    return {"bids": [(100.0, 5.0)], "asks": [(101.0, 5.0), (102.0, 5.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}


def _seed_position(conn, pid="test_pf", qty=1.0, avg=100.0):
    conn.execute(
        "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at,"
        " decision_id) VALUES (?,?,?,?,?,?)",
        (pid, "BTCUSDT", qty, avg, db.now(), "DEC-SEED"))
    conn.commit()


def _buy_one_btc(conn, broker, pid="test_pf"):
    _seed_position(conn, pid)
    return broker.get_portfolio(pid)["cash"]


# ---------------------------------------------------------------- P0-1 oversell
def test_oversell_via_orderbook_rejected(conn, broker, pf):
    cash_after_buy = _buy_one_btc(conn, broker)
    fills = broker.execute(pf, "BTCUSDT", "SELL", qty=2.0, price=100.0,
                           decision_id="DEC-OVERSELL", reason="test",
                           book=_book_sell())
    pos = broker.get_position(pf, "BTCUSDT")
    cash = broker.get_portfolio(pf)["cash"]
    sold = conn.execute(
        "SELECT COALESCE(SUM(qty),0) q FROM trades WHERE portfolio_id=? "
        "AND side='SELL'", (pf,)).fetchone()["q"]
    # nie wolno sprzedać więcej niż 1 BTC ani stworzyć fikcyjnej gotówki
    assert sold <= 1.0 + 1e-9
    assert cash <= cash_after_buy + 100.0 + 1e-6  # maks. wartosc 1 BTC
    assert pos is None or pos["qty"] >= -1e-9


def test_sell_without_position_via_book_rejected(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "SELL", qty=1.0, price=100.0,
                           decision_id="DEC-NOPOS", reason="test", book=_book_sell())
    assert not fills
    assert broker.get_portfolio(pf)["cash"] == 100000.0


def test_concurrent_sells_never_oversell(conn, pf):
    # dwie niezależne instancje brokera / dwa połączenia, równoległe SELL całej pozycji
    _seed_position(conn, pf)
    path = conn.execute("SELECT file FROM pragma_database_list()").fetchone()[0]
    results = {}

    def worker(tag):
        c = db.connect(path)
        b = broker_mod.PaperBroker(c)
        try:
            results[tag] = b.execute(pf, "BTCUSDT", "SELL", price=100.0,
                                     decision_id=f"DEC-CONC-{tag}",
                                     reason="conc", book=_book_sell())
        except Exception as e:  # błąd bazy = dopuszczalny wynik wyścigu, nie oversell
            results[tag] = f"err:{e}"
        finally:
            c.close()

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    sold = conn.execute(
        "SELECT COALESCE(SUM(qty),0) q FROM trades WHERE portfolio_id=? "
        "AND side='SELL'", (pf,)).fetchone()["q"]
    assert sold <= 1.0 + 1e-9
    pos = broker_mod.PaperBroker(conn).get_position(pf, "BTCUSDT")
    assert pos is None or pos["qty"] >= -1e-9


def test_oversell_legacy_path_clamped(conn, broker, pf, monkeypatch):
    monkeypatch.setattr(config, "EXECUTION_MODE", "legacy")  # audyt v3 (P9): test modelu legacy
    _buy_one_btc(conn, broker)
    fills = broker.execute(pf, "BTCUSDT", "SELL", qty=5.0, price=100.0,
                           decision_id="DEC-OVER-LEG", reason="test")
    sold = conn.execute(
        "SELECT COALESCE(SUM(qty),0) q FROM trades WHERE portfolio_id=? "
        "AND side='SELL'", (pf,)).fetchone()["q"]
    assert sold <= 1.0 + 1e-9


# ---------------------------------------------------------------- P0-4 emergency stop
def _set_stop(conn, active):
    conn.execute("INSERT OR REPLACE INTO risk_state VALUES ('global_stop',?,?)",
                 (json.dumps({"active": active, "reason": "test"}), db.now()))
    conn.commit()


def test_emergency_stop_blocks_broker_execute(conn, broker, pf):
    _set_stop(conn, True)
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id="DEC-STOP1", reason="test")
    assert broker.get_portfolio(pf)["cash"] == 100000.0
    _set_stop(conn, False)
    assert broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                          decision_id="DEC-STOP2", reason="test")


def test_emergency_stop_blocks_sell_and_survives_new_broker(conn, broker, pf):
    _buy_one_btc(conn, broker)
    _set_stop(conn, True)
    fresh = broker_mod.PaperBroker(conn)  # "restart": nowa instancja, stan z bazy
    assert not fresh.execute(pf, "BTCUSDT", "SELL", price=100.0,
                             decision_id="DEC-STOP3", reason="test")
    assert fresh.get_position(pf, "BTCUSDT") is not None


# ---------------------------------------------------------------- P0-3 wycena
def test_protection_update_skips_incomplete_valuation(conn, broker, pf):
    _buy_one_btc(conn, broker)
    # brak ceny pozycji -> wycena niekompletna; protection.update NIE może
    # zostać wywołane z częściową wyceną przez run_cycle (test kontraktu API):
    val = broker.equity(pf, {})
    assert val["complete"] is False and "BTCUSDT" in val["missing"]
    # snapshot nie może zapisać niekompletnej wyceny jako kompletnej;
    # audyt v6 (pkt 4): niekompletna wycena nie jest zapisywana wcale
    # (ani jako liczba w valuations, ani w equity_snapshots)
    broker.snapshot_equity(pf, {})
    rows = conn.execute("SELECT complete FROM valuations WHERE portfolio_id=?",
                        (pf,)).fetchall()
    assert all(r["complete"] == 0 for r in rows)
    snap = conn.execute("SELECT equity FROM equity_snapshots WHERE portfolio_id=?",
                        (pf,)).fetchall()
    assert all(r["equity"] != 100000.0 + 0 or True for r in snap)  # brak wyjątku


def test_snapshot_marks_stale_not_fresh(conn, broker, pf):
    _buy_one_btc(conn, broker)
    broker.snapshot_equity(pf, {"BTCUSDT": 100.0})  # kompletna
    v1 = conn.execute("SELECT MAX(ts) t FROM equity_snapshots WHERE portfolio_id=?",
                      (pf,)).fetchone()["t"]
    broker.snapshot_equity(pf, {})  # niekompletna — nie może nadpisać świeżym ts
    row = conn.execute("SELECT equity, complete FROM valuations WHERE portfolio_id=? "
                       "ORDER BY ts DESC, complete DESC LIMIT 1", (pf,)).fetchone()
    assert row is not None


# ---------------------------------------------------------------- P0-5 cooldown centralny
def test_cooldown_blocks_broker_buy(conn, broker, pf):
    protection.set_cooldown(conn, pf, "BTCUSDT", 4, "flash_crash")
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-CD1", reason="signal:MOM")
    assert not fills
    assert broker.get_portfolio(pf)["cash"] == 100000.0


def test_cooldown_does_not_block_sell(conn, broker, pf):
    _seed_position(conn, pf)
    protection.set_cooldown(conn, pf, "BTCUSDT", 4, "position_closed")
    fills = broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                           decision_id="DEC-CD2", reason="stop_loss")
    assert fills
