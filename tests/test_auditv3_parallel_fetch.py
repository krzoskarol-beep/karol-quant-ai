"""Audyt v3 (P10, rekomendacja PERFORMANCE_REPORT nr 1): równoległe
pobieranie świec/ksiąg per symbol.

Wymagania: deterministyczna kolejność wyników (kolejność wejściowa),
izolacja błędów per symbol (jeden padający symbol nie wywraca reszty)
i realne przyspieszenie przy latencji sieci (stub time.sleep).
"""
import time

import pandas as pd

import config
import execution_engine
import market_data
import run_cycle

LAT = 0.25


def _df(close):
    return pd.DataFrame([{"open_time": 1700000000, "open": close, "high": close,
                          "low": close, "close": close, "volume": 1.0}])


def test_refresh_crypto_parallel_order_and_speed(conn, monkeypatch):
    def fake_klines(sym, interval="1h", limit=500):
        time.sleep(LAT)
        return _df(float(config.CRYPTO_SYMBOLS.index(sym) + 1))
    monkeypatch.setattr(market_data, "fetch_binance_klines", fake_klines)
    t0 = time.time()
    out = market_data.refresh_crypto(conn)
    elapsed = time.time() - t0
    assert list(out) == list(config.CRYPTO_SYMBOLS)  # kolejność wejściowa
    for i, sym in enumerate(config.CRYPTO_SYMBOLS):
        assert float(out[sym].iloc[-1]["close"]) == float(i + 1)
        assert out[sym].attrs["source"] == "binance"
    seq = LAT * len(config.CRYPTO_SYMBOLS)
    assert elapsed < seq * 0.6, f"brak przyspieszenia: {elapsed:.2f}s vs sekw. {seq:.2f}s"


def test_refresh_crypto_error_isolated(conn, monkeypatch):
    def fake_klines(sym, interval="1h", limit=500):
        if sym == "ETHUSDT":
            raise ConnectionError("binance down")
        return _df(7.0)
    def fake_gecko(sym, days=21):
        raise ConnectionError("gecko down")
    monkeypatch.setattr(market_data, "fetch_binance_klines", fake_klines)
    monkeypatch.setattr(market_data, "fetch_coingecko_klines", fake_gecko)
    out = market_data.refresh_crypto(conn)
    assert list(out) == list(config.CRYPTO_SYMBOLS)
    assert float(out["BTCUSDT"].iloc[-1]["close"]) == 7.0
    assert out["ETHUSDT"].empty  # fallback: pusty cache, bez wyjątku


def test_fetch_all_contexts_parallel_order_and_isolation(monkeypatch):
    def fake_depth(sym, limit=20):
        time.sleep(LAT)
        return {"best_bid": 1.0, "sym": sym}
    def fake_foi(sym):
        time.sleep(LAT)
        return {"funding_rate": 0.001, "open_interest": 5.0}
    def fake_book(exchange, sym, limit=50):
        time.sleep(LAT)
        if sym == "SOLUSDT":
            raise ConnectionError("no book")
        return {"bids": [], "asks": [], "sym": sym}
    monkeypatch.setattr(market_data, "fetch_depth", fake_depth)
    monkeypatch.setattr(market_data, "fetch_funding_oi", fake_foi)
    monkeypatch.setattr(execution_engine, "fetch_book", fake_book)
    t0 = time.time()
    ctx = run_cycle.fetch_all_contexts()
    elapsed = time.time() - t0
    assert list(ctx) == list(config.CRYPTO_SYMBOLS)
    assert ctx["BTCUSDT"]["depth"]["sym"] == "BTCUSDT"
    assert ctx["BTCUSDT"]["funding_rate"] == 0.001
    assert ctx["SOLUSDT"]["book"] is None  # błąd książki izolowany
    assert ctx["ETHUSDT"]["book"]["sym"] == "ETHUSDT"
    seq = LAT * 3 * len(config.CRYPTO_SYMBOLS)
    assert elapsed < seq * 0.5, f"brak przyspieszenia: {elapsed:.2f}s vs sekw. {seq:.2f}s"
