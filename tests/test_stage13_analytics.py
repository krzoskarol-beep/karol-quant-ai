"""Etap 13 audytu: Analytics Plus — 15 ulepszeń na zaseedowanych danych
o znanych własnościach (każda funkcja weryfikowana na liczbach)."""
import numpy as np
import pandas as pd
import pytest

import analytics_plus as ap
import config
import db
import market_data

T0 = 1_700_000_000 - (1_700_000_000 % 3600)


def _candles(conn, symbol, closes, interval="1h", step=3600):
    closes = np.asarray(closes, dtype=float)
    df = pd.DataFrame({
        "open_time": [T0 + i * step for i in range(len(closes))],
        "open": closes, "high": closes * 1.001, "low": closes * 0.999,
        "close": closes, "volume": np.full(len(closes), 100.0)})
    market_data.store_candles(conn, symbol, interval, df)
    return df


def _decision(conn, did, pid, symbol, action, source, ts):
    db.log_decision(conn, did, pid, symbol, action, 0.5, {}, source)
    conn.execute("UPDATE decisions SET ts=? WHERE decision_id=?", (ts, did))
    conn.commit()


def _portfolio(conn, pid="main_core", family="CORE", cash=10000.0):
    conn.execute("INSERT INTO portfolios(id, kind, name, family, version, params,"
                 " risk_rules, initial_capital, cash, created_at) VALUES "
                 "(?,?,?,?,?,?,?,?,?,?)",
                 (pid, "main", pid, family, "v1", "{}", "{}", 10000.0, cash, T0))
    conn.commit()


def test_trend_change_detected(conn):
    closes = list(np.linspace(100, 80, 40)) + list(np.linspace(80, 120, 40))
    _candles(conn, "BTCUSDT", closes)
    changes = ap.trend_changes(conn, "BTCUSDT")
    assert changes and changes[-1]["to"] == "up"


def test_missed_opportunity(conn):
    _candles(conn, "ETHUSDT", [100.0] * 10 + [130.0] * 30)  # +30% po decyzji
    _portfolio(conn)
    _decision(conn, "D-hold", "main_core", "ETHUSDT", "HOLD",
              "strategy:MOM", T0 + 9 * 3600)
    out = ap.missed_opportunities(conn)
    assert len(out) == 1 and out[0]["move_pct"] > 20


def test_premature_sell(conn):
    _candles(conn, "SOLUSDT", [50.0] * 10 + [60.0] * 30)  # +20% po sprzedaży
    _portfolio(conn)
    conn.execute("INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross,"
                 " fee, slippage, ts, reason) VALUES ('main_core','SOLUSDT','SELL',"
                 "1,50,50,0.05,0,?,'x')", (T0 + 9 * 3600,))
    conn.commit()
    out = ap.premature_sells(conn)
    assert len(out) == 1 and out[0]["move_after_pct"] > 15


def test_false_breakout(conn):
    _candles(conn, "LINKUSDT", [20.0] * 10 + [18.0] * 20)  # -10% po kupnie
    _portfolio(conn)
    _decision(conn, "D-brk", "main_core", "LINKUSDT", "BUY",
              "strategy:BRK", T0 + 9 * 3600)
    conn.execute("INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross,"
                 " fee, slippage, ts, reason, decision_id) VALUES "
                 "('main_core','LINKUSDT','BUY',1,20,20,0.02,0,?,'x','D-brk')",
                 (T0 + 9 * 3600,))
    conn.commit()
    out = ap.false_breakouts(conn)
    assert len(out) == 1 and out[0]["max_drop_pct"] < -5


def test_news_impact_counts(conn):
    _candles(conn, "BTCUSDT", [100.0] * 10 + [110.0] * 30)
    _portfolio(conn)
    _decision(conn, "D-nws", "main_core", "BTCUSDT", "BUY",
              "strategy:NWS news", T0 + 9 * 3600)
    out = ap.news_impact(conn)
    assert out["BUY"]["n"] == 1 and out["BUY"]["mean_move_pct"] > 5


def test_sector_ranking_and_flows(conn):
    _candles(conn, "BTCUSDT", list(np.linspace(100, 110, 200)))
    _candles(conn, "ETHUSDT", list(np.linspace(100, 90, 200)))
    _portfolio(conn)
    conn.execute("INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross,"
                 " fee, slippage, ts, reason) VALUES ('main_core','BTCUSDT','BUY',"
                 "1,100,1000,1,0,?,'x')", (T0,))
    conn.execute("INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross,"
                 " fee, slippage, ts, reason) VALUES ('main_core','BTCUSDT','SELL',"
                 "0.5,110,400,0.4,0,?,'x')", (T0 + 3600,))
    conn.commit()
    sectors = ap.sector_ranking(conn)
    l1 = [s for s in sectors if s["sector"] == "L1"]
    assert l1 and l1[0]["symbols"] == 2
    flows = ap.capital_flows(conn)
    assert flows[0]["symbol"] == "BTCUSDT" and flows[0]["net_flow_usd"] == 600.0


def test_seasonality_shape(conn):
    rng = np.random.default_rng(3)
    closes = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, 500)))
    _candles(conn, "BTCUSDT", closes)
    out = ap.seasonality(conn, "BTCUSDT")
    assert 0 <= out["best_hour_utc"] <= 23 and len(out["by_hour_pct"]) == 24


def test_benchmarks_and_monte_carlo(conn):
    _portfolio(conn)
    _candles(conn, "BTCUSDT", list(np.linspace(100, 120, 100)))
    _candles(conn, "SPY", list(np.linspace(400, 420, 100)), interval="1d",
             step=86400)
    for i in range(30):
        conn.execute("INSERT INTO valuations(portfolio_id, ts, equity, cash,"
                     " complete) VALUES ('main_core',?,?,?,1)",
                     (T0 + i * 3600, 10000 * (1 + 0.001 * i), 9000.0))
    conn.commit()
    b = ap.benchmarks(conn, "main_core")
    assert b["portfolio_return_pct"] > 0 and b["BTC"] is not None
    mc = ap.monte_carlo(conn, "main_core", n_sims=100)
    assert mc["p5"] <= mc["p50"] <= mc["p95"] and 0 <= mc["prob_loss_pct"] <= 100


def test_stress_and_costs(conn):
    _portfolio(conn, cash=4000.0)
    conn.execute("INSERT INTO positions(portfolio_id, symbol, qty, avg_price,"
                 " opened_at) VALUES ('main_core','BTCUSDT',0.1,50000,?)", (T0,))
    conn.execute("INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross,"
                 " fee, slippage, ts, reason) VALUES ('main_core','BTCUSDT','BUY',"
                 "0.1,50000,5000,5,2,?,'x')", (T0,))
    conn.commit()
    st = ap.stress_test(conn, "main_core", {"BTCUSDT": 60000.0})
    assert st["base_equity"] == 10000.0  # 4000 + 0.1*60000
    assert st["shock_-30%"] == 4000.0 + 6000.0 * 0.7
    costs = ap.decision_costs(conn)
    assert costs[0]["total_cost"] == 7.0 and costs[0]["fees"] == 5.0


def test_deterioration_flags(conn):
    _portfolio(conn, "p_old", family="MOM")
    _portfolio(conn, "p_new", family="TRD")
    # MOM: wzrost potem spadek (pogorszenie), TRD: stabilny wzrost
    for i, e in enumerate([10000, 11000, 12000, 11000, 10000]):
        conn.execute("INSERT INTO valuations(portfolio_id, ts, equity, cash,"
                     " complete) VALUES ('p_old',?,?,?,1)", (T0 + i * 86400, e, e))
    for i, e in enumerate([10000, 10200, 10400, 10600, 10800]):
        conn.execute("INSERT INTO valuations(portfolio_id, ts, equity, cash,"
                     " complete) VALUES ('p_new',?,?,?,1)", (T0 + i * 86400, e, e))
    conn.commit()
    out = {r["family"]: r for r in ap.strategy_deterioration(conn)}
    assert out["MOM"]["deteriorating"] is True
    assert out["TRD"]["deteriorating"] is False


def test_lessons_and_weekly_report(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "REPORTS_DIR", str(tmp_path))
    _candles(conn, "ETHUSDT", [100.0] * 10 + [130.0] * 30)
    _portfolio(conn)
    conn.execute("INSERT INTO valuations(portfolio_id, ts, equity, cash,"
                 " complete) VALUES ('main_core',?,?,?,1)", (T0, 10100.0, 9000.0))
    conn.commit()
    _decision(conn, "D-hold2", "main_core", "ETHUSDT", "HOLD",
              "strategy:MOM", T0 + 9 * 3600)
    res = ap.record_lessons(conn)
    assert res["lessons_written"] >= 1
    n = conn.execute("SELECT COUNT(*) c FROM lessons WHERE "
                     "kind='missed_opportunity'").fetchone()["c"]
    assert n == 1
    rep = ap.weekly_report(conn)
    assert rep["path"].startswith(str(tmp_path))
    text = open(rep["path"]).read()
    assert "Raport tygodniowy" in text and "main_core" in text


def test_run_all_smoke(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "REPORTS_DIR", str(tmp_path))
    _candles(conn, "BTCUSDT", list(np.linspace(100, 110, 300)))
    _portfolio(conn)
    for i in range(15):
        conn.execute("INSERT INTO valuations(portfolio_id, ts, equity, cash,"
                     " complete) VALUES ('main_core',?,?,?,1)",
                     (T0 + i * 3600, 10000 + i * 10, 9000.0))
    conn.commit()
    rep = ap.run_all(conn, prices={"BTCUSDT": 110.0})
    for key in ("trend_changes_btc", "missed_opportunities", "sector_ranking",
                "monte_carlo_main_core", "stress_main_core", "weekly_report",
                "lessons", "decision_costs_top", "news_impact"):
        assert key in rep
