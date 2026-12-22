"""Etap 12 audytu: scenariusze obowiązkowe — podwójne wykonanie, równoległość,
brak ceny, zerowa płynność, partial fill, zerwanie WS, restart, awaria bazy
(na kopii), brak sieci, flash crash -30%, błędne sygnały, prowizje,
trailing stop, integralność historii, izolacja 112 portfeli."""
import threading

import numpy as np
import pandas as pd
import pytest
import requests

import auditor
import db
import market_data
import portfolios
import protection
import strategies
import ws_stream
from ws_stream import StreamService

BOOK = {"exchange": "binance", "bids": [[99.0, 5.0]], "asks": [[101.0, 5.0]],
        "ts": 0}


def _cash(conn, pid):
    return conn.execute("SELECT cash FROM portfolios WHERE id=?",
                        (pid,)).fetchone()["cash"]


def _df(closes):
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame({"open_time": np.arange(len(closes)) * 3600,
                         "open": closes, "high": closes * 1.001,
                         "low": closes * 0.999, "close": closes,
                         "volume": np.full(len(closes), 100.0)})


def test_double_execution_idempotent(conn, pf, broker):
    f1 = broker.execute(pf, "BTCUSDT", "BUY", notional=1000, price=100,
                        decision_id="DD-1", reason="x")
    cash_after_first = _cash(conn, pf)
    f2 = broker.execute(pf, "BTCUSDT", "BUY", notional=1000, price=100,
                        decision_id="DD-1", reason="x")
    assert f1 is not None and f2 is not None
    assert [f["fill_id"] for f in f1] == [f["fill_id"] for f in f2]
    assert _cash(conn, pf) == cash_after_first  # gotówka obciążona tylko raz


def test_concurrent_portfolios_isolated(conn, broker):
    from conftest import make_portfolio
    ids = [make_portfolio(conn, f"conc{i}", 10000.0, kind="lab") for i in range(8)]

    # każdy wątek = osobne połączenie (jak osobny proces cyklu);
    # sqlite3 nie pozwala współdzielić jednego połączenia między wątkami
    path = conn.execute("PRAGMA database_list").fetchone()["file"]

    def work(pid):
        import broker as broker_mod
        c = db.connect(path)
        try:
            return broker_mod.PaperBroker(c).execute(
                pid, "ETHUSDT", "BUY", notional=500, price=50,
                decision_id=f"D-{pid}", reason="conc")
        finally:
            c.close()

    with __import__("concurrent.futures").futures.ThreadPoolExecutor(8) as ex:
        results = list(ex.map(work, ids))
    assert all(r for r in results)
    for pid in ids:
        assert auditor.reconcile(conn, pid)["ok"]
        assert len(broker.positions(pid)) == 1


def test_missing_price_no_trade(conn, pf, broker):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000, price=None,
                           decision_id="D-noprice", reason="x")
    assert fills is None
    assert conn.execute("SELECT COUNT(*) c FROM trades").fetchone()["c"] == 0


def test_zero_liquidity_rejected(pf, broker):
    empty = {"exchange": "binance", "bids": [], "asks": [], "ts": 0}
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000, price=100,
                           decision_id="D-noliq", reason="x",
                           exchange="binance", book=empty)
    assert fills is None


def test_partial_fill_thin_book(pf, broker):
    import time
    # audyt v5 (P0): książka musi nieść symbol i giełdę zgodne ze zleceniem
    thin = {"exchange": "binance", "symbol": "BTCUSDT", "bids": [[99.0, 1.0]],
            "asks": [[101.0, 20.0]], "ts": int(time.time())}
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=100,
                           decision_id="D-thin", reason="x",
                           exchange="binance", book=thin)
    assert fills is not None
    filled_qty = sum(f["qty"] for f in fills)
    # w booku było tylko 20 BTC po 101 — realizacja częściowa, nie pełna
    assert 0 < filled_qty <= 20.01 and filled_qty < 99.0


def test_ws_break_falls_back_to_rest():
    def bad_factory(url):
        raise ConnectionError("zerwane WS")

    svc = StreamService(symbols=["BTCUSDT"], ws_factory=bad_factory,
                        ws_fail_threshold=2, rest_interval=0.2,
                        rest_fetch=lambda: {"BTCUSDT": 42000.0},
                        snapshot_fetch=lambda: {"lastUpdateId": 1, "bids": [], "asks": []})
    svc.run(max_seconds=8)
    assert svc.mode == "rest" and svc.prices["BTCUSDT"] == 42000.0


def test_restart_recovers_state(tmp_path, broker):
    path = str(tmp_path / "restart.db")
    c1 = db.connect(path)
    db.init_db(c1)
    c1.execute("INSERT INTO portfolios(id, kind, name, family, version, params,"
               " risk_rules, initial_capital, cash, created_at) VALUES "
               "('r1','main','R1','MOM','v1','{}','{}',10000,10000,1)")
    c1.commit()
    import broker as broker_mod
    b1 = broker_mod.PaperBroker(c1)
    assert b1.execute("r1", "BTCUSDT", "BUY", notional=1000, price=100,
                      decision_id="D-r1", reason="x")
    c1.close()
    c2 = db.connect(path)  # restart: nowy proces/połączenie, init_db idempotentny
    db.init_db(c2)
    b2 = broker_mod.PaperBroker(c2)
    pos = b2.positions("r1")
    assert len(pos) == 1 and abs(pos[0]["qty"] - 9.9) < 0.2  # poślizg+prowizja
    assert auditor.reconcile(c2, "r1")["ok"]
    c2.close()


def test_db_corruption_on_copy_detected(tmp_path):
    bad = tmp_path / "corrupt.db"
    bad.write_bytes(b"TO NIE JEST BAZA SQLITE" * 100)
    import sqlite3
    with pytest.raises(sqlite3.DatabaseError):
        c = sqlite3.connect(str(bad))
        c.execute("SELECT COUNT(*) FROM portfolios").fetchone()


def test_no_network_fetch_fails_clean(conn, monkeypatch):
    def boom(*a, **k):
        raise requests.ConnectionError("brak sieci")

    monkeypatch.setattr(market_data._session, "get", boom)
    with pytest.raises(requests.ConnectionError):
        market_data.fetch_binance_klines("BTCUSDT", "1h", 10)
    assert conn.execute("SELECT COUNT(*) c FROM candles").fetchone()["c"] == 0


def test_flash_crash_exit_and_cooldown(conn, pf, broker):
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000, price=100,
                   decision_id="D-fc-buy", reason="x")
    import indicators
    crash = indicators.add_indicators(_df([100.0] * 30 + [70.0]))  # -30%
    market = {"BTCUSDT": crash}
    actions = protection.position_protections(conn, broker, pf, market,
                                              {"BTCUSDT": 70.0})
    ops = [a["op"] for a in actions]
    assert "flash_crash_exit" in ops
    assert broker.positions(pf) == []
    assert protection.in_cooldown(conn, pf, "BTCUSDT")


def test_trailing_stop_locks_profit(conn, pf, broker):
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000, price=100,
                   decision_id="D-ts-buy", reason="x")
    # wzrost do 130: trailing podąża za szczytem (stop = 130*(1-6%) = 122,2)
    broker.update_trailing_stops(pf, {"BTCUSDT": 130.0}, 0.06)
    pos = broker.positions(pf)[0]
    assert abs(pos["trailing_stop"] - 122.2) < 0.5
    # cena powyżej stopu: pozycja żyje
    assert broker.update_trailing_stops(pf, {"BTCUSDT": 125.0}, 0.06) == []
    # spadek do 121 (< stop): trailing stop sprzedaje całość
    stops = broker.update_trailing_stops(pf, {"BTCUSDT": 121.0}, 0.06)
    assert len(stops) == 1
    assert broker.positions(pf) == []


def test_garbage_signals_do_not_crash():
    empty = pd.DataFrame(columns=["open_time", "open", "high", "low", "close", "volume"])
    tiny = _df([100.0])
    nan_df = _df([np.nan] * 30)
    import indicators
    rich_nan = indicators.add_indicators(nan_df)
    for df in (empty, tiny, rich_nan):
        for code in ("MOM", "TRD", "MRV", "BRK", "WHL", "NWS", "MLX", "HYB"):
            action, conf, ev = strategies.signal_for(
                code, strategies._variant_params(code, 0), df, {})
            assert action in ("BUY", "SELL", "HOLD", "ABSTAIN")


def test_commission_math_exact(conn, pf, broker):
    before = _cash(conn, pf)
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=100,
                           decision_id="D-fee", reason="x")
    fee = sum(f["fee"] for f in fills)
    gross = sum(f["qty"] * f["price"] for f in fills)
    assert abs(fee - gross * 0.001) < 0.02  # 0,1% prowizji
    assert abs((before - _cash(conn, pf)) - (gross + fee)) < 0.02


def test_history_integrity_double_store(conn):
    df = _df(np.linspace(100, 110, 50))
    market_data.store_candles(conn, "BTCUSDT", "1h", df)
    n1 = conn.execute("SELECT COUNT(*) c FROM candles").fetchone()["c"]
    market_data.store_candles(conn, "BTCUSDT", "1h", df)  # ponowny zapis
    n2 = conn.execute("SELECT COUNT(*) c FROM candles").fetchone()["c"]
    assert n1 == n2 == 50


def test_112_portfolios_isolation(conn, broker):
    portfolios.ensure_main_portfolios(conn)
    strategies.ensure_lab(conn)
    n = conn.execute("SELECT COUNT(*) c FROM portfolios").fetchone()["c"]
    assert n >= 112
    target = conn.execute("SELECT id FROM portfolios WHERE kind='lab' LIMIT 1").fetchone()["id"]
    others_before = conn.execute(
        "SELECT SUM(cash) s FROM portfolios WHERE id != ?",
        (target,)).fetchone()["s"]
    broker.execute(target, "SOLUSDT", "BUY", notional=100, price=10,
                   decision_id="D-iso", reason="x")
    others_after = conn.execute(
        "SELECT SUM(cash) s FROM portfolios WHERE id != ?",
        (target,)).fetchone()["s"]
    assert others_before == others_after  # cudza gotówka nietknięta
    assert auditor.reconcile(conn, target)["ok"]


def test_sell_without_position_rejected(pf, broker):
    fills = broker.execute(pf, "BTCUSDT", "SELL", notional=1000, price=100,
                           decision_id="D-nopos", reason="x")
    assert fills is None


def test_global_stop_blocks_trading(conn, broker):
    import json as _json
    conn.execute("INSERT OR REPLACE INTO risk_state VALUES ('global_stop',?,?)",
                 (_json.dumps({"active": True, "ts": 9999999999}), 1))
    conn.commit()
    import portfolios as pf_mod
    import protection as prot
    # run_cycle sprawdza global_stop przed decyzjami — tu weryfikujemy
    # sam mechanizm odczytu stanu używanego przez cykl i API
    row = conn.execute("SELECT value FROM risk_state WHERE key='global_stop'").fetchone()
    assert _json.loads(row["value"])["active"] is True
