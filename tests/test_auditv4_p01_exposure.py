"""Audyt v4 CORE — P0-1: limit ekspozycji egzekwowany na OSTATECZNYM
planie fills (rzeczywista cena wykonania / VWAP + prowizje), a nie na
cenie referencyjnej zlecenia.

Scenariusz audytu: kapitał 100 000 USD, limit pozycji 25%, cena
referencyjna 100 USD, rzeczywisty ask 120 USD, BUY qty=600.
Wersja v3 przycinała ilość do 250 jednostek po cenie referencyjnej,
po czym realizowała zakup za 30 000 USD — ponad limit 25 000 USD.
"""
import time

import db


def _book_ask120():
    return {"bids": [(119.0, 10000.0)], "asks": [(120.0, 10000.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}


def _cost(fills):
    return sum(f["qty"] * f["price"] + f["fee"] for f in fills)


def _seed_position(conn, pid, qty, avg, sym="BTCUSDT"):
    conn.execute(
        "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at,"
        " decision_id) VALUES (?,?,?,?,?,?)",
        (pid, sym, qty, avg, db.now(), "DEC-V4-SEED"))
    conn.commit()


def test_p01_scenario_qty600_ask120_cost_within_25pct(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", qty=600.0, price=100.0,
                           decision_id="DEC-V4-P01-1", reason="test",
                           book=_book_ask120())
    assert fills, "zlecenie w limicie ma się wykonać (przycięte), nie zniknąć"
    cost = _cost(fills)
    assert cost <= 25000.0 + 1e-6, f"koszt fills {cost} > 25% ze 100 000"
    pos = broker.get_position(pf, "BTCUSDT")
    assert pos["qty"] * 120.0 <= 25000.0 + 1e-6


def test_p01_existing_position_in_symbol_counted(conn, broker, pf):
    # istniejąca pozycja 100 BTC; equity bieżące = cash + pozycja po
    # rzeczywistej cenie wykonania (VWAP planu = 120)
    _seed_position(conn, pf, qty=100.0, avg=100.0)
    fills = broker.execute(pf, "BTCUSDT", "BUY", qty=600.0, price=100.0,
                           decision_id="DEC-V4-P01-2", reason="test",
                           book=_book_ask120())
    assert fills
    cost = _cost(fills)
    equity_now = 100000.0 + 100.0 * 120.0
    # wartość pozycji po zakupie (po VWAP) + prowizje <= 25% equity
    assert 100.0 * 120.0 + cost <= 0.25 * equity_now + 1e-6


def test_p01_stale_complete_valuation_not_used(conn, broker, pf):
    # stara KOMPLETNA wycena 1 000 000 USD w bazie NIE może podnieść limitu:
    # ryzyko liczymy z bieżącego stanu (cash = 100 000), nie z wyceny historycznej
    conn.execute("INSERT OR REPLACE INTO valuations VALUES (?,?,?,?,?,?)",
                 (pf, db.now(), 1000000.0, 1000000.0, 1, "[]"))
    conn.commit()
    fills = broker.execute(pf, "BTCUSDT", "BUY", qty=600.0, price=100.0,
                           decision_id="DEC-V4-P01-3", reason="test",
                           book=_book_ask120())
    assert fills
    assert _cost(fills) <= 25000.0 + 1e-6


def test_p01_avg_price_fallback_not_used(conn, broker, pf):
    # pozycja w INNYM symbolu wyceniona po avg_price (1000 ETH x 100 USD)
    # NIE może podnieść equity odniesienia — brak bieżącej ceny ETH w execute
    _seed_position(conn, pf, qty=1000.0, avg=100.0, sym="ETHUSDT")
    fills = broker.execute(pf, "BTCUSDT", "BUY", qty=600.0, price=100.0,
                           decision_id="DEC-V4-P01-4", reason="test",
                           book=_book_ask120())
    assert fills
    assert _cost(fills) <= 25000.0 + 1e-6


def test_p01_notional_scenario_ask120(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=60000.0, price=100.0,
                           decision_id="DEC-V4-P01-5", reason="test",
                           book=_book_ask120())
    assert fills
    assert _cost(fills) <= 25000.0 + 1e-6
