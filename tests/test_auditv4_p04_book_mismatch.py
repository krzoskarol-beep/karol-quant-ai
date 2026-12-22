"""Audyt v4 CORE — P0-4: niezgodność order book ze zleceniem.

Wersja v3: broker akceptował BUY BTCUSDT z książką dla ETHUSDT —
plan_fills nie sprawdzał, czyja to książka. Weryfikacja v4 (przed
wykonaniem, bez fallbacku): symbol książki == symbol zlecenia (symbol
niesie instrument i walutę kwotowaną, np. BTCUSDT = BTC kwotowany
w USDT) oraz giełda książki == giełda zlecenia — w zakresie pól, które
książka niesie (symbol/exchange z fetch_book i providera v3).
Brak zgodności = REJECTED.
"""
import time

import broker as broker_mod
import db


def _book(symbol="BTCUSDT", exchange="binance"):
    return {"bids": [(99.0, 100.0)], "asks": [(101.0, 100.0)],
            "ts": int(time.time()), "exchange": exchange, "symbol": symbol}


def _seed_position(conn, pid, qty=1.0, avg=100.0):
    conn.execute(
        "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at,"
        " decision_id) VALUES (?,?,?,?,?,?)",
        (pid, "BTCUSDT", qty, avg, db.now(), "DEC-V4-SEED"))
    conn.commit()


def _order_status(conn, did):
    row = conn.execute("SELECT status, reason FROM orders WHERE decision_id=?",
                       (did,)).fetchone()
    return row["status"], row["reason"]


def test_p04_symbol_mismatch_buy_rejected(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V4-P04-1", reason="test",
                           book=_book(symbol="ETHUSDT"))
    assert not fills
    status, reason = _order_status(conn, "DEC-V4-P04-1")
    assert status == "REJECTED"
    assert "ETHUSDT" in reason and "BTCUSDT" in reason
    assert broker.get_portfolio(pf)["cash"] == 100000.0
    assert broker.get_position(pf, "BTCUSDT") is None


def test_p04_symbol_mismatch_sell_rejected(conn, broker, pf):
    _seed_position(conn, pf)
    fills = broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                           decision_id="DEC-V4-P04-2", reason="test",
                           book=_book(symbol="ETHUSDT"))
    assert not fills
    status, _ = _order_status(conn, "DEC-V4-P04-2")
    assert status == "REJECTED"
    assert broker.get_position(pf, "BTCUSDT") is not None  # pozycja NIE zamknięta


def test_p04_exchange_mismatch_rejected(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V4-P04-3", reason="test",
                           exchange="binance", book=_book(exchange="kraken"))
    assert not fills
    status, reason = _order_status(conn, "DEC-V4-P04-3")
    assert status == "REJECTED"
    assert "kraken" in reason and "binance" in reason
    assert broker.get_portfolio(pf)["cash"] == 100000.0


def test_p04_quote_currency_mismatch_rejected(conn, broker, pf):
    # BTCUSDC != BTCUSDT: inny instrument kwotowania (waluta kwotowana)
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V4-P04-4", reason="test",
                           book=_book(symbol="BTCUSDC"))
    assert not fills
    status, _ = _order_status(conn, "DEC-V4-P04-4")
    assert status == "REJECTED"


def test_p04_matching_book_passes_buy_and_sell(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V4-P04-5", reason="test",
                           book=_book())
    assert fills and fills[0]["price"] == 101.0
    fills = broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                           decision_id="DEC-V4-P04-6", reason="test",
                           book=_book())
    assert fills
    assert broker.get_position(pf, "BTCUSDT") is None


def test_p04_provider_book_symbol_mismatch_rejected(conn, broker, pf, monkeypatch):
    # provider książki (ścieżka bez jawnej książki) zwraca książkę ETH
    # dla zlecenia BTC — broker ma to wykryć przed wykonaniem
    monkeypatch.setattr(broker_mod, "_book_provider",
                        lambda exchange, symbol, ref_price: _book(symbol="ETHUSDT"))
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V4-P04-7", reason="test")
    assert not fills
    status, _ = _order_status(conn, "DEC-V4-P04-7")
    assert status == "REJECTED"
    assert broker.get_portfolio(pf)["cash"] == 100000.0


def test_p04_provider_book_exchange_mismatch_rejected(conn, broker, pf, monkeypatch):
    monkeypatch.setattr(broker_mod, "_book_provider",
                        lambda exchange, symbol, ref_price: _book(exchange="coinbase"))
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V4-P04-8", reason="test")
    assert not fills
    status, _ = _order_status(conn, "DEC-V4-P04-8")
    assert status == "REJECTED"
