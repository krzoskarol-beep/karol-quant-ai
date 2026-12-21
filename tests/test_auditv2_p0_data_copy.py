"""Audyt v2 — P0-2 (świeżość danych), P0-6/P0-7 (copy trading).

Testy odtwarzające błędy:
- P0-2: brak centralnej walidacji świeżości/jakości cen i książek zleceń
  (ceny z przyszłości, NaN, stare świece, crossed/pusta książka przechodziły).
- P0-6: awaria snapshotu inwestora była traktowana jak zamknięcie pozycji
  (fałszywe COPY_SELL); usunięcie inwestora z rankingu też zamykało pozycje.
- P0-7: limit 25% equity liczony per inwestor, bez agregacji per symbol
  (5 inwestorów x ten sam symbol = do 125% equity).
Sieć w pełni mockowana.
"""
import time

import pandas as pd
import pytest

import copy_trading as ct
import data_quality as dq
import execution_engine as ee
import market_data
from conftest import make_portfolio

NOW = 1_800_000_000  # stały punkt w czasie dla testów jednostkowych walidacji


# ============================================================ P0-2: validate_price
def test_price_from_future_rejected():
    st = dq.validate_price("BTCUSDT", 100.0, NOW + 3600, "test", now=NOW)
    assert not st.ok and "future" in st.reason


def test_price_nan_rejected():
    st = dq.validate_price("BTCUSDT", float("nan"), NOW, "test", now=NOW)
    assert not st.ok


def test_price_inf_and_nonpositive_rejected():
    assert not dq.validate_price("BTCUSDT", float("inf"), NOW, "t", now=NOW).ok
    assert not dq.validate_price("BTCUSDT", 0.0, NOW, "t", now=NOW).ok
    assert not dq.validate_price("BTCUSDT", -5.0, NOW, "t", now=NOW).ok


def test_price_negative_volume_rejected():
    st = dq.validate_price("BTCUSDT", 100.0, NOW, "t", now=NOW, volume=-1.0)
    assert not st.ok


def test_price_stale_rejected_and_fresh_ok():
    stale = dq.validate_price("BTCUSDT", 100.0, NOW - 3 * 3600, "t", now=NOW,
                              ttl_sec=2 * 3600)
    assert not stale.ok and "stale" in stale.reason
    fresh = dq.validate_price("BTCUSDT", 100.0, NOW - 600, "t", now=NOW,
                              ttl_sec=2 * 3600)
    assert fresh.ok


# ============================================================ P0-2: validate_book
def _book(ts=NOW, bids=((99.0, 1.0),), asks=((100.0, 1.0),)):
    return {"bids": list(bids), "asks": list(asks), "ts": ts,
            "exchange": "binance", "symbol": "BTCUSDT"}


def test_book_crossed_rejected():
    st = dq.validate_book(_book(bids=((101.0, 1.0),), asks=((100.0, 1.0),)), now=NOW)
    assert not st.ok and "crossed" in st.reason


def test_book_empty_rejected():
    assert not dq.validate_book(_book(bids=(), asks=((100.0, 1.0),)), now=NOW).ok
    assert not dq.validate_book(_book(bids=(), asks=()), now=NOW).ok
    assert not dq.validate_book({"ts": NOW}, now=NOW).ok  # brak kluczy bids/asks


def test_book_stale_and_future_rejected():
    assert not dq.validate_book(_book(ts=NOW - 3600), now=NOW).ok
    assert not dq.validate_book(_book(ts=NOW + 3600), now=NOW).ok


def test_book_bad_levels_rejected():
    assert not dq.validate_book(_book(bids=((0.0, 1.0),)), now=NOW).ok
    assert not dq.validate_book(_book(asks=((100.0, -1.0),)), now=NOW).ok
    assert not dq.validate_book(_book(asks=((float("nan"), 1.0),)), now=NOW).ok


def test_book_valid_ok():
    st = dq.validate_book(_book(), now=NOW)
    assert st.ok


# ============================================================ P0-2: latest_prices quality
def _store_candle(conn, symbol, open_time, close, volume=10.0):
    df = pd.DataFrame([{"open_time": open_time, "open": close, "high": close,
                        "low": close, "close": close, "volume": volume}])
    market_data.store_candles(conn, symbol, "1h", df)


def test_latest_prices_with_quality_skips_stale_candle(conn):
    now = int(time.time())
    _store_candle(conn, "BTCUSDT", now - 600, 100.0)          # świeża (TTL 2h)
    _store_candle(conn, "ETHUSDT", now - 3 * 3600, 50.0)      # stara > TTL
    prices, quality = market_data.latest_prices_with_quality(
        conn, ["BTCUSDT", "ETHUSDT"])
    assert prices.get("BTCUSDT") == 100.0
    assert "ETHUSDT" not in prices  # stara świeca pominięta, nie użyta jako cena
    assert quality["ETHUSDT"].ok is False
    assert "stale" in quality["ETHUSDT"].reason
    assert quality["BTCUSDT"].ok is True
    # istniejące wywołania latest_prices też nie dostają nieświeżej ceny
    assert "ETHUSDT" not in market_data.latest_prices(conn, ["BTCUSDT", "ETHUSDT"])


# ============================================================ P0-2: fetch_book / plan_fills
def test_fetch_book_rejects_empty_response(monkeypatch):
    monkeypatch.setattr(ee, "_get", lambda *a, **k: {"bids": [], "asks": []})
    with pytest.raises(Exception):
        ee.fetch_book("binance", "BTCUSDT")


def test_fetch_book_rejects_missing_keys(monkeypatch):
    monkeypatch.setattr(ee, "_get", lambda *a, **k: {"unexpected": 1})
    with pytest.raises(Exception):
        ee.fetch_book("binance", "BTCUSDT")


def test_fetch_book_rejects_nan_levels(monkeypatch):
    monkeypatch.setattr(ee, "_get", lambda *a, **k: {
        "bids": [["99.0", "1.0"]], "asks": [["nan", "1.0"]]})
    with pytest.raises(Exception):
        ee.fetch_book("binance", "BTCUSDT")


def test_fetch_book_valid_response_ok(monkeypatch):
    monkeypatch.setattr(ee, "_get", lambda *a, **k: {
        "bids": [["99.0", "1.0"]], "asks": [["100.0", "2.0"]]})
    book = ee.fetch_book("binance", "BTCUSDT")
    assert book["bids"] == [(99.0, 1.0)] and book["asks"] == [(100.0, 2.0)]
    assert dq.validate_book(book).ok


def test_plan_fills_rejects_crossed_book():
    with pytest.raises(ValueError):
        ee.plan_fills(_book(ts=int(time.time()), bids=((101.0, 1.0),),
                            asks=((100.0, 1.0),)), "BUY", notional=100.0)


def test_plan_fills_rejects_empty_book():
    with pytest.raises(ValueError):
        ee.plan_fills(_book(ts=int(time.time()), bids=(), asks=()),
                      "BUY", notional=100.0)


def test_plan_fills_rejects_stale_book():
    stale = _book(ts=int(time.time()) - 3600)
    with pytest.raises(ValueError):
        ee.plan_fills(stale, "BUY", notional=100.0)


# ============================================================ P0-6/P0-7: copy trading
def _hl_row(addr, account=1_000_000):
    return {"ethAddress": addr, "accountValue": str(account),
            "windowPerformances": [
                ["day", {"pnl": "10", "roi": "0.01", "vlm": "1"}],
                ["week", {"pnl": "10", "roi": "0.02", "vlm": "1"}],
                ["month", {"pnl": "10", "roi": "0.03", "vlm": "1"}],
                ["allTime", {"pnl": "1000", "roi": "0.5", "vlm": "1"}]]}


def _pos(coin="BTC", value=250_000.0):
    # value/account = 250k/1M = 0.25 -> share = 0.25 (cap)
    return {"coin": coin, "side": "LONG", "qty": 1.0, "entry_px": 50000.0,
            "position_value": value, "unrealized_pnl": 0.0}


def _setup_copy(conn, broker, addrs, capital=100000.0):
    make_portfolio(conn, "main_copy", capital)
    ct.store_hyperliquid_ranking(
        conn, ct.rank_hyperliquid([_hl_row(a) for a in addrs]))


def _mock_fetch(monkeypatch, behavior):
    """behavior: addr -> lista pozycji albo wyjątek (instancja)."""
    def fake(addr):
        b = behavior[addr]
        if isinstance(b, Exception):
            raise b
        return b
    monkeypatch.setattr(ct, "fetch_hyperliquid_positions", fake)


def test_copy_snapshot_error_is_not_a_close(conn, broker, monkeypatch):
    _setup_copy(conn, broker, ["0xA"])
    behavior = {"0xA": [_pos()]}
    _mock_fetch(monkeypatch, behavior)
    ops = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert any(o["op"] == "COPY_BUY" for o in ops)
    # awaria API (timeout/429) w kolejnym cyklu NIE jest zamknięciem pozycji
    behavior["0xA"] = TimeoutError("hyperliquid timeout")
    ops2 = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert not any(o["op"] == "COPY_SELL" for o in ops2)
    assert broker.get_position("main_copy", "BTCUSDT") is not None


def test_copy_confirmed_empty_snapshot_closes(conn, broker, monkeypatch):
    _setup_copy(conn, broker, ["0xA"])
    behavior = {"0xA": [_pos()]}
    _mock_fetch(monkeypatch, behavior)
    ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    behavior["0xA"] = []  # potwierdzone zero pozycji = prawdziwe zamknięcie
    ops2 = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 51000.0})
    assert any(o["op"] == "COPY_SELL" for o in ops2)
    assert broker.get_position("main_copy", "BTCUSDT") is None


def test_copy_investor_dropped_from_ranking_no_sell(conn, broker, monkeypatch):
    _setup_copy(conn, broker, ["0xA"])
    behavior = {"0xA": [_pos()], "0xB": []}
    _mock_fetch(monkeypatch, behavior)
    ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert broker.get_position("main_copy", "BTCUSDT") is not None
    # inwestor A znika z rankingu; w rankingu zostaje tylko B (bez pozycji)
    conn.execute("DELETE FROM investors WHERE investor_id='0xA'")
    ct.store_hyperliquid_ranking(conn, ct.rank_hyperliquid([_hl_row("0xB")]))
    conn.commit()
    ops2 = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert not any(o["op"] == "COPY_SELL" for o in ops2)
    assert broker.get_position("main_copy", "BTCUSDT") is not None
    assert any(o["op"] == "investor_dropped_no_action" and o["symbol"] == "BTCUSDT"
               for o in ops2)


def test_copy_one_investor_error_other_closed_no_sell(conn, broker, monkeypatch):
    _setup_copy(conn, broker, ["0xA", "0xB"])
    behavior = {"0xA": [_pos()], "0xB": [_pos()]}
    _mock_fetch(monkeypatch, behavior)
    ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert broker.get_position("main_copy", "BTCUSDT") is not None
    # A: awaria snapshotu; B: potwierdza brak pozycji.
    # Nie wolno sprzedawać: nie wiadomo, czy A nadal trzyma BTC.
    behavior["0xA"] = ConnectionError("HTTP 429")
    behavior["0xB"] = []
    ops2 = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert not any(o["op"] == "COPY_SELL" for o in ops2)
    assert broker.get_position("main_copy", "BTCUSDT") is not None


def test_copy_aggregate_cap_25pct_per_symbol(conn, broker, monkeypatch):
    addrs = [f"0x{i}" for i in range(5)]
    _setup_copy(conn, broker, addrs, capital=100000.0)
    behavior = {a: [_pos()] for a in addrs}  # każdy share=0.25, ten sam BTC
    _mock_fetch(monkeypatch, behavior)
    ops = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0}, top_k=5)
    bought = sum(o["notional"] for o in ops if o["op"] == "COPY_BUY")
    assert 0 < bought <= 25000.0 + 1.0  # <= 25% equity, NIE 5 x 25%


def test_copy_aggregate_cap_counts_existing_position(conn, broker, monkeypatch):
    addrs = [f"0x{i}" for i in range(5)]
    _setup_copy(conn, broker, addrs, capital=100000.0)
    # istniejąca pozycja ~20% equity
    broker.execute("main_copy", "BTCUSDT", "BUY", notional=20000.0,
                   price=50000.0, decision_id="D-pre", reason="pre")
    pos = broker.get_position("main_copy", "BTCUSDT")
    assert pos and pos["qty"] * 50000.0 == pytest.approx(20000.0, abs=100.0)
    behavior = {a: [_pos()] for a in addrs}
    _mock_fetch(monkeypatch, behavior)
    ops = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0}, top_k=5)
    bought = sum(o["notional"] for o in ops if o["op"] == "COPY_BUY")
    assert 0 < bought <= 5000.0 + 150.0  # dokup tylko do limitu 25% (zostało ~5%)


def test_copy_no_price_skips_buys(conn, broker, monkeypatch):
    addrs = [f"0x{i}" for i in range(5)]
    _setup_copy(conn, broker, addrs, capital=100000.0)
    behavior = {a: [_pos()] for a in addrs}
    _mock_fetch(monkeypatch, behavior)
    ops = ct.run_copy_cycle(conn, broker, {}, top_k=5)  # brak ceny BTC
    assert not any(o["op"] == "COPY_BUY" for o in ops)


# ============================================================ P0-6: fetch_hyperliquid_positions walidacja
class _Resp:
    def __init__(self, payload=None, json_error=False, status=200):
        self._payload = payload
        self._json_error = json_error
        self.status_code = status

    def json(self):
        if self._json_error:
            raise ValueError("nieparsowalny JSON")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise ct.requests.HTTPError(f"HTTP {self.status_code}")


def test_hl_positions_missing_asset_positions_is_error(monkeypatch):
    # Audyt v3 (P0-4): brak klucza assetPositions = odpowiedź niewiarygodna
    # (błąd snapshotu), NIE potwierdzone zero pozycji. Potwierdzone zero
    # to wyłącznie jawne {'assetPositions': []}.
    monkeypatch.setattr(ct.requests, "post",
                        lambda *a, **k: _Resp({"marginSummary": {}}))
    with pytest.raises(ValueError):
        ct.fetch_hyperliquid_positions("0xA")
    monkeypatch.setattr(ct.requests, "post",
                        lambda *a, **k: _Resp({"assetPositions": []}))
    assert ct.fetch_hyperliquid_positions("0xA") == []


def test_hl_positions_unparsable_json_is_error(monkeypatch):
    monkeypatch.setattr(ct.requests, "post",
                        lambda *a, **k: _Resp(json_error=True))
    with pytest.raises(Exception):
        ct.fetch_hyperliquid_positions("0xA")


def test_hl_positions_malformed_entry_is_error(monkeypatch):
    monkeypatch.setattr(ct.requests, "post", lambda *a, **k: _Resp(
        {"assetPositions": [{"position": {"coin": "BTC"}}]}))  # brak szi
    with pytest.raises(Exception):
        ct.fetch_hyperliquid_positions("0xA")


def test_hl_positions_valid_parse(monkeypatch):
    monkeypatch.setattr(ct.requests, "post", lambda *a, **k: _Resp(
        {"assetPositions": [{"position": {"coin": "BTC", "szi": "0.5",
                                          "entryPx": "50000",
                                          "positionValue": "25000",
                                          "unrealizedPnl": "10"}}]}))
    out = ct.fetch_hyperliquid_positions("0xA")
    assert len(out) == 1 and out[0]["coin"] == "BTC" and out[0]["side"] == "LONG"
