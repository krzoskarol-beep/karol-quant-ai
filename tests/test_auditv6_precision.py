"""AUDYT V6, pkt 3 — mikrotransakcje / precyzja giełdy.

Regresja: system generował wykonania-dust, np. fill 0,00000008 ADA —
resztka budżetu po pierwszym poziomie książki przechodziła na kolejny
poziom jako osobny fill o wartości ~4e-8 USD. Brakowało reguł precyzji
giełdy (step size / tick size / min notional) dla symboli uniwersum.

Testy napisane PRZED poprawką (na kodzie po V5 padają — patrz raport V6).
"""
import time
from decimal import Decimal

import pytest

import config
import db
import execution_engine as ee
import universe
from money import D


def _book(symbol, asks, bids=None):
    return {"bids": list(bids if bids is not None else [(0.01, 1000000.0)]),
            "asks": list(asks), "ts": int(time.time()),
            "exchange": "binance", "symbol": symbol}


# ------------------------------------------------------------ dust ADA
def test_dust_residual_fill_ada_not_executed(conn, broker, pf):
    """Odtworzenie dust-filla 0,00000008 ADA: budżet 10,01000004 USD,
    poziom 1 książki (20 ADA @ 0,50 + prowizja) zostawia resztę budżetu
    4e-8 USD, z której stary plan_fills robił fill 0,00000008 ADA."""
    book = _book("ADAUSDT", asks=[(0.5, 20.0), (0.5, 1000.0)],
                 bids=[(0.49, 1000.0)])
    fills = broker.execute(pf, "ADAUSDT", "BUY", notional=10.01000004,
                           price=0.5, decision_id=db.new_decision_id(),
                           book=book)
    assert fills, "wykonanie z poziomu 1 powinno przejść"
    for fl in fills:
        assert D(fl["qty"]) != D("0.00000008"), "dust-fill 8e-8 ADA wykonany!"
        assert D(fl["qty"]) >= D("0.1"), "fill poniżej step size ADA (0,1)"
        assert D(fl["qty"]) * D(fl["price"]) >= D("5"), \
            "fill poniżej min notional ADA"
    pos = broker.get_position(pf, "ADAUSDT")
    assert pos is not None
    assert D(pos["qty"]) == D("20"), "pozycja ma być dokładnie 20 ADA, bez resztki dust"


def test_plan_fills_drops_dust_residual():
    """Ten sam scenariusz na poziomie silnika wykonania."""
    book = _book("ADAUSDT", asks=[(0.5, 20.0), (0.5, 1000.0)],
                 bids=[(0.49, 1000.0)])
    plan = ee.plan_fills(book, "BUY", notional=10.01000004, exchange="binance")
    assert plan["fills"], "plan z poziomu 1 powinien istnieć"
    for fl in plan["fills"]:
        assert D(fl["qty"]) >= D("0.1")
        assert D(fl["gross"]) >= D("5")


# ------------------------------------------------------------ każdy symbol uniwersum
ALL_SYMBOLS = list(config.CRYPTO_SYMBOLS) + list(universe.EQUITY_TICKERS)


@pytest.mark.parametrize("symbol", ALL_SYMBOLS)
def test_precision_rules_exist_for_symbol(symbol):
    import precision
    prec = precision.get_precision(symbol)
    assert prec is not None
    assert D(prec.step_size) > 0
    assert D(prec.tick_size) > 0
    assert D(prec.min_qty) >= D(prec.step_size)
    assert D(prec.min_notional) > 0


@pytest.mark.parametrize("symbol", list(config.CRYPTO_SYMBOLS))
def test_no_fill_below_min_notional_or_step_for_symbol(conn, broker, pf, symbol):
    """Dla KAŻDEGO symbolu krypto z uniwersum: wykonanie po cenie
    niebędącej wielokrotnością ticka ma dać fille wyłącznie zgodne
    z regułami: qty wielokrotnością step i >= min_qty, gross >=
    min_notional, cena wielokrotnością tick size."""
    import precision
    prec = precision.get_precision(symbol)
    step, tick = D(prec.step_size), D(prec.tick_size)
    book = _book(symbol, asks=[(100.071234, 100000.0)],
                 bids=[(99.9, 100000.0)])
    fills = broker.execute(pf, symbol, "BUY", notional=1000.0,
                           price=100.071234,
                           decision_id=db.new_decision_id(), book=book)
    assert fills, f"{symbol}: brak filli dla poprawnego zlecenia"
    for fl in fills:
        q, p = D(fl["qty"]), D(fl["price"])
        assert q >= D(prec.min_qty), f"{symbol}: qty {q} < min_qty"
        assert q % step == 0, f"{symbol}: qty {q} nie jest wielokrotnością step {step}"
        assert p % tick == 0, f"{symbol}: cena {p} nie jest wielokrotnością tick {tick}"
        assert q * p >= D(prec.min_notional), \
            f"{symbol}: fill {q}@{p} poniżej min_notional {prec.min_notional}"


# ------------------------------------------------------------ normalizacja
def test_price_normalized_down_to_tick():
    """Cena poziomu książki 100,129 przy ticku BTC 0,01 -> fill po 100,12."""
    book = _book("BTCUSDT", asks=[(100.129, 10.0)], bids=[(99.0, 10.0)])
    plan = ee.plan_fills(book, "BUY", notional=500.0, exchange="binance")
    assert plan["fills"]
    assert D(plan["fills"][0]["price"]) == D("100.12")


def test_qty_normalized_down_to_step(conn, broker, pf):
    """Zlecenie qty=0,123456789 BTC przy step 0,00001 -> wykonane 0,12345."""
    book = _book("BTCUSDT", asks=[(100.0, 10.0)], bids=[(99.0, 10.0)])
    fills = broker.execute(pf, "BTCUSDT", "BUY", qty=0.123456789, price=100.0,
                           decision_id=db.new_decision_id(), book=book)
    assert fills
    total = sum((D(fl["qty"]) for fl in fills), D(0))
    assert total == D("0.12345")


def test_below_step_qty_rejected(conn, broker, pf):
    """qty poniżej jednego kroku (ADA: 0,05 < step 0,1) = odrzucenie,
    nie wykonanie po zaokrągleniu w górę ani dust."""
    book = _book("ADAUSDT", asks=[(0.5, 10000.0)], bids=[(0.49, 10000.0)])
    fills = broker.execute(pf, "ADAUSDT", "BUY", qty=0.05, price=0.5,
                           decision_id=db.new_decision_id(), book=book)
    assert not fills
    assert broker.get_position(pf, "ADAUSDT") is None


def test_below_min_notional_rejected_with_explicit_reason(conn, broker, pf):
    """Zlecenie poniżej min notional: REJECTED z jawnym powodem precyzji."""
    book = _book("ADAUSDT", asks=[(0.5, 10000.0)], bids=[(0.49, 10000.0)])
    fills = broker.execute(pf, "ADAUSDT", "BUY", notional=1.0, price=0.5,
                           decision_id=db.new_decision_id(), book=book)
    assert not fills
    row = conn.execute("SELECT status, reason FROM orders WHERE portfolio_id=? "
                       "ORDER BY created_at DESC LIMIT 1", (pf,)).fetchone()
    assert row["status"] == "REJECTED"
    assert "min_notional" in (row["reason"] or "") or \
        "MIN_NOTIONAL" in (row["reason"] or "")


def test_legacy_chunks_below_min_notional_not_executed(conn_legacy, broker_legacy,
                                                      pf_legacy, monkeypatch):
    """Ścieżka legacy: partial-fill chunki o wartości poniżej min
    notional nie mogą być wykonywane jako mikro-fille."""
    monkeypatch.setattr(config, "PARTIAL_FILL_CHUNKS", 10000)
    fills = broker_legacy.execute(pf_legacy, "BTCUSDT", "BUY", notional=10000.0,
                                  price=100.0, decision_id=db.new_decision_id())
    if fills:
        for fl in fills:
            assert D(fl["qty"]) * D(fl["price"]) >= D("5"), \
                "legacy chunk-fill poniżej min notional"
    trades = conn_legacy.execute(
        "SELECT qty, price FROM trades WHERE portfolio_id=?", (pf_legacy,)).fetchall()
    for t in trades:
        assert D(t["qty"]) * D(t["price"]) >= D("5")
