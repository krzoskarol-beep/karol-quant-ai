"""Testy regresji poprawek 2026-12-29 (audyt kosztów i jakości danych).

Pkt 1: PnL 24h/7d/30d z kompletnych wycen tych samych portfeli (metoda
per-portfel z cyklu, nie grupowanie po sekundzie); brak zestawu = brak wyniku.
Pkt 2: blokada zleceń zerowych, poniżej minimum giełdy i duplikatów;
zero-fille z silnika order book (regresja: 58 877 zerowych transakcji).
Pkt 3: strażnicy anty-nadmiarowi (limit dobowy, odstęp, min. przewaga).
Pkt 4: weryfikacja świeżości cen i zgodności z niezależnym feedem (fail-closed).
"""
import time

import pytest

import config
import db
import execution_engine
import market_data
import report as report_mod
import trade_guards
from conftest import make_portfolio


# ---------------------------------------------------------------- pkt 2
def _book(levels, side_levels="asks"):
    book = {"bids": [], "asks": [], "ts": int(time.time()),
            "exchange": "binance", "symbol": "XRPUSDT"}
    book[side_levels] = levels
    return book


def test_plan_fills_no_zero_fills_after_budget_exhausted():
    # Pierwszy poziom zjada (niemal) cały budżet; kolejne 49 poziomów
    # NIE może wygenerować filli qty=0 (dokładnie ten błąd był w produkcji).
    asks = [(100.0, 1.0)] + [(100.0 + 0.1 * i, 5.0) for i in range(1, 50)]
    plan = execution_engine.plan_fills(_book(asks), "BUY", notional=100.50,
                                       exchange="binance")
    assert plan["fills"], "plan powinien mieć realne fille"
    assert all(float(f["qty"]) > 0 and float(f["gross"]) > 0 for f in plan["fills"])
    # poziom 1 (100,00) + ewentualna realna resztka z poziomu 2 — i KONIEC;
    # przed poprawką plan zwracał 50 filli, w tym 48 zerowych
    assert len(plan["fills"]) <= 2
    spent = sum(float(f["gross"]) + float(f["fee"]) for f in plan["fills"])
    assert spent <= 100.50 + 1e-6


def test_plan_fills_sell_no_zero_fills():
    bids = [(100.0, 0.5)] + [(99.9 - 0.1 * i, 5.0) for i in range(1, 30)]
    plan = execution_engine.plan_fills(_book(bids, "bids"), "SELL", qty=0.5,
                                       exchange="binance")
    assert all(float(f["qty"]) > 0 and float(f["gross"]) > 0 for f in plan["fills"])


def test_broker_rejects_zero_and_below_min(conn, broker, pf):
    assert broker.execute(pf, "BTCUSDT", "BUY", notional=0, price=50000) is None
    assert broker.execute(pf, "BTCUSDT", "BUY", qty=0, price=50000) is None
    assert broker.execute(pf, "BTCUSDT", "BUY", notional=3.0, price=50000) is None  # < min giełdy 5
    assert broker.execute(pf, "BTCUSDT", "SELL", qty=0, price=50000) is None
    n_trades = conn.execute("SELECT COUNT(*) c FROM trades WHERE portfolio_id=?",
                            (pf,)).fetchone()["c"]
    assert n_trades == 0
    n_rej = conn.execute(
        "SELECT COUNT(*) c FROM orders WHERE portfolio_id=? AND status='REJECTED'",
        (pf,)).fetchone()["c"]
    assert n_rej == 4


def test_broker_orderbook_path_records_no_zero_trades(conn, broker, pf):
    asks = [(100.0, 1.0)] + [(100.0 + 0.1 * i, 5.0) for i in range(1, 50)]
    fills = broker.execute(pf, "XRPUSDT", "BUY", notional=100.50, price=100.0,
                           decision_id=db.new_decision_id(), book=_book(asks))
    assert fills
    zero = conn.execute("SELECT COUNT(*) c FROM trades WHERE portfolio_id=? AND qty<=0",
                        (pf,)).fetchone()["c"]
    assert zero == 0


def test_broker_duplicate_decision_single_order(conn, broker, pf):
    did = db.new_decision_id()
    f1 = broker.execute(pf, "BTCUSDT", "BUY", notional=2000, price=50000, decision_id=did)
    f2 = broker.execute(pf, "BTCUSDT", "BUY", notional=2000, price=50000, decision_id=did)
    assert f1 and f2 and [x["fill_id"] for x in f1] == [x["fill_id"] for x in f2]
    assert conn.execute("SELECT COUNT(*) c FROM orders WHERE portfolio_id=?",
                        (pf,)).fetchone()["c"] == 1


# ---------------------------------------------------------------- pkt 1
def _valuation(conn, pid, ts, equity):
    conn.execute(
        "INSERT INTO valuations(portfolio_id, ts, equity, cash, complete, missing) "
        "VALUES (?,?,?,?,1,'[]')", (pid, ts, equity, equity))
    conn.commit()


def test_horizon_pnl_staggered_cycle_timestamps(conn):
    p1 = make_portfolio(conn, "pf_a", 10000.0)
    p2 = make_portfolio(conn, "pf_b", 20000.0)
    now = 1_800_000_000
    # cykl sprzed 24h: timestampy rozjechane o 35 s (jak w produkcji)
    _valuation(conn, p1, now - 86400 - 20, 10100.0)
    _valuation(conn, p2, now - 86400 + 15, 19800.0)
    # cykl bieżący: też rozjechany
    _valuation(conn, p1, now - 30, 10200.0)
    _valuation(conn, p2, now + 5, 19900.0)
    h = report_mod.horizon_pnl(conn, now)
    assert h["24h"] == pytest.approx((10200.0 + 19900.0) - (10100.0 + 19800.0))
    assert h["7d"] is None   # brak kompletnego zestawu sprzed 7 dni
    assert h["30d"] is None  # brak danych sprzed 30 dni


def test_horizon_pnl_missing_portfolio_is_no_result(conn):
    p1 = make_portfolio(conn, "pf_a", 10000.0)
    p2 = make_portfolio(conn, "pf_b", 20000.0)
    now = 1_800_000_000
    _valuation(conn, p1, now - 86400, 10100.0)  # pf_b bez wyceny w starym cyklu
    _valuation(conn, p1, now, 10200.0)
    _valuation(conn, p2, now, 19900.0)
    h = report_mod.horizon_pnl(conn, now)
    assert h["24h"] is None


# ---------------------------------------------------------------- pkt 4
def _candle(conn, symbol, open_time, close):
    # jawna lista kolumn: schemat candles ma od migracji 6 (2026-12-31)
    # dodatkową kolumnę taker_buy_volume (tu NULL — test dotyczy cen)
    conn.execute("INSERT OR REPLACE INTO candles "
                 "(symbol, interval, open_time, open, high, low, close, volume) "
                 "VALUES (?,?,?,?,?,?,?,?)",
                 (symbol, "1h", open_time, close, close, close, close, 1.0))
    conn.commit()


def test_validate_prices_fresh_and_cross_ok(conn):
    now = int(time.time())
    _candle(conn, "BTCUSDT", now - 1800, 50000.0)
    v = market_data.validate_prices(conn, now=now, cross_check=lambda s: 50100.0)
    assert v["BTCUSDT"]["ok"]


def test_validate_prices_stale_fails_closed(conn):
    now = int(time.time())
    _candle(conn, "BTCUSDT", now - config.PRICE_MAX_AGE_SEC - 600, 50000.0)
    v = market_data.validate_prices(conn, now=now, cross_check=lambda s: 50000.0)
    assert not v["BTCUSDT"]["ok"]
    assert any("nieaktualna" in p for p in v["BTCUSDT"]["problems"])


def test_validate_prices_cross_divergence_fails(conn):
    now = int(time.time())
    _candle(conn, "BTCUSDT", now - 600, 50000.0)
    v = market_data.validate_prices(conn, now=now, cross_check=lambda s: 45000.0)
    assert not v["BTCUSDT"]["ok"]


def test_validate_prices_cross_feed_down_fails_closed(conn):
    now = int(time.time())
    _candle(conn, "BTCUSDT", now - 600, 50000.0)

    def boom(sym):
        raise RuntimeError("coingecko 429")

    v = market_data.validate_prices(conn, now=now, cross_check=boom)
    assert not v["BTCUSDT"]["ok"]


# ---------------------------------------------------------------- pkt 3
def _trade(conn, pid, symbol, ts, gross=100.0):
    conn.execute(
        "INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross, fee, "
        "slippage, partial, decision_id, reason, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, symbol, "BUY", 1.0, 100.0, gross, 0.1, 0.05, 0, None, "signal:T", ts))
    conn.commit()


def test_guard_daily_cap(conn, pf):
    now = int(time.time())
    for _ in range(3):
        _trade(conn, pf, "BTCUSDT", now - 60)
    ok, why = trade_guards.check_signal_trade(
        conn, {"max_trades_per_day": 3}, pf, "ETHUSDT", 0.9, now=now)
    assert not ok and "daily_cap" in why
    ok2, _ = trade_guards.check_signal_trade(
        conn, {"max_trades_per_day": 4}, pf, "ETHUSDT", 0.9, now=now)
    assert ok2


def test_guard_min_interval(conn, pf):
    now = int(time.time())
    _trade(conn, pf, "BTCUSDT", now - 600)
    ok, why = trade_guards.check_signal_trade(
        conn, {"min_interval_min": 30}, pf, "BTCUSDT", 0.9, now=now)
    assert not ok and "min_interval" in why
    ok2, _ = trade_guards.check_signal_trade(
        conn, {"min_interval_min": 30}, pf, "ETHUSDT", 0.9, now=now)
    assert ok2  # inny symbol — odstęp nie dotyczy


def test_guard_min_edge(conn, pf):
    now = int(time.time())
    # koszt rundy = 2*(0,1%+0,05%)*100 + spread 0,02 = 0,32%; x2 = 0,64%
    ok, why = trade_guards.check_signal_trade(
        conn, {"min_edge_cost_mult": 2.0}, pf, "BTCUSDT", 0.5,
        spread_pct=0.02, now=now)
    assert not ok and "min_edge" in why  # edge 0,50% < 0,64%
    ok2, _ = trade_guards.check_signal_trade(
        conn, {"min_edge_cost_mult": 2.0}, pf, "BTCUSDT", 0.9,
        spread_pct=0.02, now=now)
    assert ok2  # edge 0,90% >= 0,64%


def test_guard_disabled_without_params(conn, pf):
    ok, why = trade_guards.check_signal_trade(conn, {}, pf, "BTCUSDT", 0.1)
    assert ok and why is None
