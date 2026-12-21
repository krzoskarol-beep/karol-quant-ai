"""ETAP 2 audytu — silnik wykonania po rzeczywistym order booku."""
import pytest

import auditor
import db
import execution_engine as ee
from money import D

def _book():
    # audyt v3 (P0-3): plan_fills wymaga świeżego timestampu książki
    import time
    return {"bids": [(99.0, 1.0), (98.0, 2.0), (97.0, 5.0)],
            "asks": [(100.0, 1.0), (101.0, 2.0), (102.0, 5.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}


def test_buy_walks_asks_vwap():
    plan = ee.plan_fills(_book(), "BUY", notional=250, exchange="binance")
    # budżet 250 z prowizją 0,1%: poziom 100 (1.0) + reszta po 101
    assert plan["status"] in ("FILLED", "PARTIAL")
    assert len(plan["fills"]) == 2
    total_qty = sum(D(fl["qty"]) for fl in plan["fills"])
    total_cost = sum(D(fl["gross"]) + D(fl["fee"]) for fl in plan["fills"])
    assert total_cost <= D("250.01")
    vwap = sum(D(fl["gross"]) for fl in plan["fills"]) / total_qty
    assert D("100") < vwap < D("101")
    assert abs(D(plan["vwap"]) - vwap) < D("0.01")


def test_sell_walks_bids():
    plan = ee.plan_fills(_book(), "SELL", qty=2.0, exchange="binance")
    assert plan["status"] == "FILLED"
    assert len(plan["fills"]) == 2  # 1.0 po 99 + 1.0 po 98
    assert plan["fills"][0]["price"] == 99.0
    assert plan["fills"][1]["price"] == 98.0


def test_partial_when_book_thin():
    plan = ee.plan_fills(_book(), "SELL", qty=100.0, exchange="binance")
    assert plan["status"] == "PARTIAL"
    assert plan["unfilled_qty"] == pytest.approx(100.0 - 8.0)  # cała głębokość = 8


def test_zero_liquidity_rejected():
    # Audyt v2 (P0-2): pusta książka jest ODRZUCANA wyjątkiem przez
    # data_quality.validate_book — plan_fills nie zwraca już cicho pustego
    # planu. Na poziomie brokera wyjątek silnika = odrzucenie zlecenia
    # (scenariusz end-to-end: test_stage12_scenarios.test_zero_liquidity_rejected).
    import pytest
    import time
    empty = {"bids": [], "asks": [], "ts": int(time.time()), "exchange": "binance", "symbol": "X"}
    with pytest.raises(ValueError):
        ee.plan_fills(empty, "BUY", notional=1000, exchange="binance")


def test_fees_per_exchange():
    for exch, rate in (("binance", "0.001"), ("kraken", "0.004"), ("coinbase", "0.006")):
        plan = ee.plan_fills(_book(), "BUY", qty=1.0, exchange=exch)
        fl = plan["fills"][0]
        assert abs(D(fl["fee"]) - D(fl["gross"]) * D(rate)) < D("0.01"), exch


def test_spread_and_depth_stats():
    st = ee.book_stats(_book())
    assert st["best_bid"] == 99.0 and st["best_ask"] == 100.0
    assert st["spread_pct"] == pytest.approx(1.0 / 99.5 * 100, rel=0.01)


def test_min_order_rejected():
    plan = ee.plan_fills(_book(), "BUY", notional=5, exchange="binance")  # min 10 USD
    assert plan["fills"] == []


def test_latency_model_present():
    plan = ee.plan_fills(_book(), "BUY", qty=0.5, exchange="kraken")
    assert plan["latency_ms"] == 150


def test_broker_uses_orderbook_model(conn, broker, pf):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=250, price=100,
                           decision_id=db.new_decision_id(), book=_book())
    assert fills and len(fills) == 2  # poziomy książki, NIE równe chunki
    model = conn.execute("SELECT execution_model, status FROM orders WHERE portfolio_id=?",
                         (pf,)).fetchone()
    assert model["execution_model"] == "orderbook"
    assert auditor.reconcile(conn, pf)["ok"]


def test_broker_fallback_legacy_marked(conn_legacy, broker_legacy, pf_legacy):
    broker, pf = broker_legacy, pf_legacy
    conn = conn_legacy
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=250, price=100,
                           decision_id=db.new_decision_id(), book=None)
    assert fills
    model = conn.execute("SELECT execution_model FROM orders WHERE portfolio_id=?",
                         (pf,)).fetchone()["execution_model"]
    assert model == "legacy"


def test_broker_partial_sell_keeps_remainder(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000, price=100,
                   decision_id=db.new_decision_id())
    pos = broker.get_position(pf, "BTCUSDT")
    fills = broker.execute(pf, "BTCUSDT", "SELL", qty=pos["qty"], price=99,
                           decision_id=db.new_decision_id(), book=_book())
    assert fills  # książka ma tylko 8 jednostek po stronie bid
    left = broker.get_position(pf, "BTCUSDT")
    assert left is not None and left["qty"] > 0  # reszta pozycji zostaje (partial)
    assert auditor.reconcile(conn, pf)["ok"]


@pytest.mark.network
def test_live_books_all_exchanges():
    for exch, sym in (("binance", "BTCUSDT"), ("kraken", "BTCUSDT"),
                      ("coinbase", "BTCUSDT")):
        try:
            book = ee.fetch_book(exch, sym, limit=10)
        except Exception as e:  # źródło chwilowo niedostępne — pomijamy, nie fail
            pytest.skip(f"{exch}: {e}")
        assert book["bids"] and book["asks"]
        assert book["asks"][0][0] >= book["bids"][0][0]
