"""Etap 9 audytu: universe 100+ par, paginacja historii, akcje/ETF z Yahoo,
jakość danych (luki, duplikaty, spike'i). Mocki + testy live."""
import numpy as np
import pandas as pd

import market_data
import universe


class FakeResp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


def _fake_binance(monkeypatch, n_pairs=130):
    symbols = [{"symbol": f"C{i}USDT", "baseAsset": f"C{i}", "status": "TRADING"}
               for i in range(n_pairs)]
    symbols.append({"symbol": "USDCUSDT", "baseAsset": "USDC", "status": "TRADING"})
    symbols.append({"symbol": "BTCUPUSDT", "baseAsset": "BTCUP", "status": "TRADING"})
    tickers = [{"symbol": f"C{i}USDT", "quoteVolume": str(1e6 * (n_pairs - i))}
               for i in range(n_pairs)]
    tickers.append({"symbol": "USDCUSDT", "quoteVolume": "999999999"})
    tickers.append({"symbol": "BTCUPUSDT", "quoteVolume": "999999998"})

    def fake_get(url, timeout=None):
        if "exchangeInfo" in url:
            return FakeResp({"symbols": symbols})
        if "ticker/24hr" in url:
            return FakeResp(tickers)
        raise AssertionError(url)

    monkeypatch.setattr(universe._session, "get", fake_get)


def test_top_pairs_ranking_and_exclusions(monkeypatch):
    _fake_binance(monkeypatch)
    top = universe.fetch_top_usdt_pairs(100)
    assert len(top) == 100
    assert top[0] == "C0USDT"  # największy wolumen pierwszy
    assert "USDCUSDT" not in top and "BTCUPUSDT" not in top  # wykluczenia działają


def test_pagination_merges_pages(monkeypatch):
    calls = {"n": 0}

    def fake_get(url, params=None, timeout=None):
        calls["n"] += 1
        start = 1_700_000_000 - calls["n"] * 1000 * 3600
        rows = [[(start + i * 3600) * 1000, "1", "2", "0.5", "1.5", "10"]
                for i in range(params["limit"])]
        return FakeResp(rows)

    monkeypatch.setattr(universe._session, "get", fake_get)
    df = universe.fetch_klines_paginated("BTCUSDT", "1h", total=2500)
    assert len(df) == 2500
    assert df["open_time"].is_monotonic_increasing
    assert df["open_time"].duplicated().sum() == 0


def test_quality_detects_gap_dup_spike():
    ts = [1000, 4600, 8200, 15400, 19000]  # krok 3600; luka po 8200 (brak 11800)
    df = pd.DataFrame({"open_time": ts + [19000],  # duplikat 19000
                       "open": [100.0] * 6,
                       "high": [101.0] * 6, "low": [99.0] * 6,
                       "close": [100.0, 100.0, 100.0, 100.0, 100.0, 140.0],  # spike +40%
                       "volume": [1.0] * 6})
    q = universe.check_frame_quality(df, "1h")
    assert q["gaps"] == 1 and q["duplicates"] == 1 and q["spikes"] == 1


def test_quality_clean_frame():
    ts = list(range(1000, 1000 + 10 * 3600, 3600))
    df = pd.DataFrame({"open_time": ts, "open": [100.0] * 10,
                       "high": [101.0] * 10, "low": [99.0] * 10,
                       "close": [100.5] * 10, "volume": [1.0] * 10})
    q = universe.check_frame_quality(df, "1h")
    assert q == {"rows": 10, "gaps": 0, "duplicates": 0, "spikes": 0}


def test_quality_check_writes_report(conn):
    df = pd.DataFrame({"open_time": [1000, 4600, 11800],
                       "open": [1.0] * 3, "high": [1.0] * 3, "low": [1.0] * 3,
                       "close": [1.0] * 3, "volume": [1.0] * 3})
    market_data.store_candles(conn, "TESTUSDT", "1h", df)
    q = universe.quality_check(conn, "TESTUSDT", "1h")
    assert q["gaps"] == 1
    row = conn.execute("SELECT * FROM data_quality WHERE symbol='TESTUSDT'").fetchone()
    assert row is not None and row["gaps"] == 1


def test_equity_tickers_cover_karol_portfolio():
    for t in ("SPY", "QQQ", "DIA", "IWM", "VTI", "AAPL", "AVGO", "PANW",
              "MU", "SNDK", "XYZ", "LLY", "JPM"):
        assert t in universe.EQUITY_TICKERS
    assert "^TNX" in universe.EXTRA_MACRO


def test_live_top_pairs_at_least_100():
    top = universe.fetch_top_usdt_pairs(100)
    assert len(top) >= 100
    assert "BTCUSDT" in top[:5]


def test_live_equities_refresh(conn):
    out = universe.refresh_equities(conn)
    ok = sum(1 for v in out.values() if isinstance(v, int))
    assert ok >= 25  # większość tickerów Yahoo odpowiada
    df = market_data.load_candles(conn, "SPY", "1d")
    assert len(df) > 200
