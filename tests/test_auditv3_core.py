"""Audyt v3 CORE — testy reprodukcyjne P0-1/P0-2/P0-3/P0-4/P0-6.

Każdy test odtwarza błąd z audytu v3; przed poprawkami CORE padały.
Tryb domyślny = orderbook (fixture conn z conftest instaluje
deterministycznego syntetycznego providera książki).
"""
import json
import time

import pytest

import broker as broker_mod
import config
import copy_trading as ct
import db
import execution_engine as ee
from conftest import make_portfolio


def _seed_position(conn, pid, qty=1.0, avg=100.0, sym="BTCUSDT"):
    conn.execute(
        "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at,"
        " decision_id) VALUES (?,?,?,?,?,?)",
        (pid, sym, qty, avg, db.now(), "DEC-SEED"))
    conn.commit()


def _no_provider(monkeypatch):
    monkeypatch.setattr(broker_mod, "_book_provider",
                        lambda exchange, symbol, ref_price: None)


def _raising_provider(monkeypatch):
    def boom(exchange, symbol, ref_price):
        raise ConnectionError("brak książki (provider padł)")
    monkeypatch.setattr(broker_mod, "_book_provider", boom)


# ============================================================ P0-1: provider
def test_p01_copy_buy_executes_orderbook_via_provider(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V3-COPYBUY", reason="copy:hyperliquid")
    assert fills
    row = conn.execute("SELECT execution_model, status FROM orders WHERE "
                       "decision_id='DEC-V3-COPYBUY'").fetchone()
    assert row["execution_model"] == "orderbook"
    assert broker.get_position(pf, "BTCUSDT") is not None


def test_p01_capital_protection_sell_via_provider(conn, broker, pf):
    _seed_position(conn, pf)
    fills = broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                           decision_id="DEC-V3-CP", reason="capital_protection")
    assert fills
    assert broker.get_position(pf, "BTCUSDT") is None


def test_p01_cp_stream_sell_via_provider(conn, broker, pf):
    _seed_position(conn, pf)
    fills = broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                           decision_id="DEC-V3-CPSTREAM",
                           reason="capital_protection_stream")
    assert fills
    assert broker.get_position(pf, "BTCUSDT") is None


def test_p01_trailing_stop_sell_via_provider(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=5000.0, price=100.0,
                           decision_id="DEC-V3-TSBUY", reason="signal")
    assert fills
    broker.update_trailing_stops(pf, {"BTCUSDT": 130.0}, 0.06)
    stops = broker.update_trailing_stops(pf, {"BTCUSDT": 121.0}, 0.06)
    assert len(stops) == 1
    assert broker.get_position(pf, "BTCUSDT") is None


def test_p01_no_provider_rejects_buy_and_sell(conn, broker, pf, monkeypatch):
    _no_provider(monkeypatch)
    _seed_position(conn, pf)
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id="DEC-V3-NP-BUY", reason="copy:hyperliquid")
    assert not broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                              decision_id="DEC-V3-NP-SELL", reason="capital_protection")
    assert broker.get_portfolio(pf)["cash"] == 100000.0
    assert broker.get_position(pf, "BTCUSDT") is not None  # pozycja NIE zamknięta


def test_p01_raising_provider_rejects(conn, broker, pf, monkeypatch):
    _raising_provider(monkeypatch)
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id="DEC-V3-RP", reason="test")
    assert broker.get_portfolio(pf)["cash"] == 100000.0
    row = conn.execute("SELECT reason FROM orders WHERE decision_id='DEC-V3-RP'"
                       ).fetchone()
    assert "provider" in row["reason"] or "książk" in row["reason"]


def test_p01_explicit_book_has_priority_over_provider(conn, broker, pf, monkeypatch):
    # jawna książka wygrywa nawet gdy provider zwraca None
    _no_provider(monkeypatch)
    book = {"bids": [(99.0, 10.0)], "asks": [(101.0, 10.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V3-EXPLICIT", reason="test", book=book)
    assert fills and fills[0]["price"] == 101.0


def test_p01_book_sync_top_has_fresh_ts():
    from ws_stream import BookSync
    b = BookSync()
    b.reset({"lastUpdateId": 1, "bids": [["99.0", "1.0"]], "asks": [["100.0", "1.0"]]})
    top = b.top()
    assert "ts" in top and abs(top["ts"] - int(time.time())) <= 5
    assert b.apply_diff(2, 2, [["99.5", "0.5"]], [])
    top2 = b.top()
    assert top2["ts"] >= top["ts"]


def test_p01_run_cycle_cp_helper_closed_failed_partial(conn, broker, pf, monkeypatch):
    import run_cycle
    _seed_position(conn, pf, qty=1.0)
    # brak providera/książki -> failed, pozycja zostaje, NIE 'closed'
    _no_provider(monkeypatch)
    assert run_cycle.close_all_for_protection(broker, pf, {"BTCUSDT": 100.0}) == "failed"
    assert broker.get_position(pf, "BTCUSDT") is not None
    # cienka książka -> partial: sprzedane 0.4 z 1.0, reszta zostaje
    thin = {"bids": [(99.0, 0.4)], "asks": [(101.0, 10.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}
    monkeypatch.setattr(broker_mod, "_book_provider",
                        lambda exchange, symbol, ref_price: thin)
    assert run_cycle.close_all_for_protection(broker, pf, {"BTCUSDT": 100.0}) == "partial"
    pos = broker.get_position(pf, "BTCUSDT")
    assert pos is not None and pos["qty"] == pytest.approx(0.6)
    # głęboka książka -> closed
    deep = {"bids": [(99.0, 100.0)], "asks": [(101.0, 100.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}
    monkeypatch.setattr(broker_mod, "_book_provider",
                        lambda exchange, symbol, ref_price: deep)
    assert run_cycle.close_all_for_protection(broker, pf, {"BTCUSDT": 100.0}) == "closed"
    assert broker.get_position(pf, "BTCUSDT") is None


# ============================================================ P0-2: limit ekspozycji
def test_p02_buy_60k_trimmed_to_25pct(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=60000.0, price=100.0,
                           decision_id="DEC-V3-EXP1", reason="test")
    assert fills
    pos = broker.get_position(pf, "BTCUSDT")
    # wartość po cenie wykonania (formuła limitu z audytu): qty * price
    value = pos["qty"] * 100.0
    assert 20000.0 < value <= 25000.0 + 1.0  # <= 25% ze 100 000, nie 60 000


def test_p02_topup_above_limit_trimmed(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=20000.0, price=100.0,
                   decision_id="DEC-V3-EXP2A", reason="test")
    broker.execute(pf, "BTCUSDT", "BUY", notional=20000.0, price=100.0,
                   decision_id="DEC-V3-EXP2B", reason="test")
    pos = broker.get_position(pf, "BTCUSDT")
    assert pos["qty"] * 100.0 <= 25000.0 + 1.0


def test_p02_at_limit_buy_rejected_with_reason(conn, broker, pf):
    # pozycja warta dokładnie 25% equity (250 * 100), cash 75 000 ->
    # equity_ref = 100 000, allowance = 0 < MIN_ORDER_USD -> reject
    _seed_position(conn, pf, qty=250.0, avg=100.0)
    conn.execute("UPDATE portfolios SET cash=75000.0 WHERE id=?", (pf,))
    conn.commit()
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=5000.0, price=100.0,
                           decision_id="DEC-V3-EXP3B", reason="test")
    assert not fills
    row = conn.execute("SELECT status, reason FROM orders WHERE "
                       "decision_id='DEC-V3-EXP3B'").fetchone()
    assert row["status"] == "REJECTED" and "limit ekspozycji" in row["reason"]


def test_p02_qty_order_trimmed(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", qty=600.0, price=100.0,
                           decision_id="DEC-V3-EXP4", reason="test")
    assert fills
    pos = broker.get_position(pf, "BTCUSDT")
    assert pos["qty"] * 100.0 <= 25000.0 + 1.0


# ============================================================ P0-3: plan_fills ts
def _book(ts_marker, **kw):
    book = {"bids": [(99.0, 5.0)], "asks": [(100.0, 5.0)],
            "exchange": "binance", "symbol": "BTCUSDT"}
    if ts_marker != "MISSING":
        book["ts"] = ts_marker
    book.update(kw)
    return book


def test_p03_plan_fills_rejects_ts_zero():
    with pytest.raises(ValueError):
        ee.plan_fills(_book(0), "BUY", notional=1000.0)


def test_p03_plan_fills_rejects_missing_ts():
    with pytest.raises(ValueError):
        ee.plan_fills(_book("MISSING"), "BUY", notional=1000.0)


def test_p03_plan_fills_rejects_stale_ts():
    with pytest.raises(ValueError):
        ee.plan_fills(_book(int(time.time()) - 3600), "BUY", notional=1000.0)


def test_p03_plan_fills_accepts_fresh_ts():
    plan = ee.plan_fills(_book(int(time.time())), "BUY", notional=1000.0)
    assert plan["fills"]


# ============================================================ P0-4: copy {}
class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise ct.requests.HTTPError(f"HTTP {self.status_code}")


def test_p04_empty_object_response_is_error(monkeypatch):
    monkeypatch.setattr(ct.requests, "post", lambda *a, **k: _Resp({}))
    with pytest.raises(ValueError):
        ct.fetch_hyperliquid_positions("0xA")


def test_p04_empty_asset_positions_is_confirmed_zero(monkeypatch):
    monkeypatch.setattr(ct.requests, "post",
                        lambda *a, **k: _Resp({"assetPositions": []}))
    assert ct.fetch_hyperliquid_positions("0xA") == []


def test_p04_empty_object_snapshot_does_not_close_copy(conn, broker, monkeypatch):
    make_portfolio(conn, "main_copy", 100000.0)
    row = {"ethAddress": "0xA", "accountValue": "1000000",
           "windowPerformances": [
               ["day", {"pnl": "10", "roi": "0.01", "vlm": "1"}],
               ["week", {"pnl": "10", "roi": "0.02", "vlm": "1"}],
               ["month", {"pnl": "10", "roi": "0.03", "vlm": "1"}],
               ["allTime", {"pnl": "1000", "roi": "0.5", "vlm": "1"}]]}
    ct.store_hyperliquid_ranking(conn, ct.rank_hyperliquid([row]))
    payload = {"assetPositions": [{"position": {
        "coin": "BTC", "szi": "1.0", "entryPx": "50000",
        "positionValue": "250000", "unrealizedPnl": "0"}}]}
    monkeypatch.setattr(ct.requests, "post", lambda *a, **k: _Resp(payload))
    ops = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert any(o["op"] == "COPY_BUY" for o in ops)
    assert broker.get_position("main_copy", "BTCUSDT") is not None
    # odpowiedź {} = błąd snapshotu (ERROR), NIE potwierdzone zamknięcie
    monkeypatch.setattr(ct.requests, "post", lambda *a, **k: _Resp({}))
    ops2 = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert not any(o["op"] == "COPY_SELL" for o in ops2)
    assert broker.get_position("main_copy", "BTCUSDT") is not None


# ============================================================ P0-6: stop fail-closed
def _set_stop_raw(conn, value):
    conn.execute("INSERT OR REPLACE INTO risk_state VALUES ('global_stop',?,?)",
                 (value, db.now()))
    conn.commit()


def test_p06_corrupt_json_stop_blocks_buy(conn, broker, pf):
    _set_stop_raw(conn, "{uszkodzony json")
    assert broker_mod.global_stop_active(conn) is True
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id="DEC-V3-STOP1", reason="test")
    assert broker.get_portfolio(pf)["cash"] == 100000.0


def test_p06_stop_value_not_dict_blocks(conn, broker, pf):
    _set_stop_raw(conn, json.dumps("active"))
    assert broker_mod.global_stop_active(conn) is True


def test_p06_stop_missing_active_key_blocks(conn, broker, pf):
    _set_stop_raw(conn, json.dumps({"reason": "test"}))
    assert broker_mod.global_stop_active(conn) is True


def test_p06_stop_inactive_allows_and_no_row_allows(conn, broker, pf):
    assert broker_mod.global_stop_active(conn) is False  # brak wiersza
    _set_stop_raw(conn, json.dumps({"active": False}))
    assert broker_mod.global_stop_active(conn) is False
    assert broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                          decision_id="DEC-V3-STOP-OK", reason="test")


def test_p06_stop_read_error_blocks(conn, broker, pf):
    conn.execute("DROP TABLE risk_state")
    conn.commit()
    assert broker_mod.global_stop_active(conn) is True
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id="DEC-V3-STOP-ERR", reason="test")
