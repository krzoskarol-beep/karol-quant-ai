"""ETAP 4 audytu — ochrona zysków: warianty A–H równolegle, mechanizmy
pozycyjne (ATR, break-even, partial TP, flash-crash), limity i cooldown."""
import numpy as np
import pandas as pd

import db
import protection


def _market(prices, atr=100.0):
    n = len(prices)
    df = pd.DataFrame({
        "open_time": range(n), "open": prices, "high": [p * 1.01 for p in prices],
        "low": [p * 0.99 for p in prices], "close": prices,
        "volume": [100.0] * n, "atr": [atr] * n,
        "ret_1": [0.0] + [prices[i] / prices[i - 1] - 1 for i in range(1, n)],
    })
    return {"BTCUSDT": df}


def test_all_variants_tracked_in_parallel(conn, broker, pf):
    out = protection.update(conn, pf, equity=12000, initial_capital=100000)
    assert set(out["variants"]) == set("ABCDEFGH")
    rows = conn.execute("SELECT COUNT(*) c FROM protection_state WHERE portfolio_id=?",
                        (pf,)).fetchone()["c"]
    assert rows == 8


def test_shadow_variant_triggers_without_being_active(conn, broker, pf):
    # peak profit 60k. Progi: A(50%)=130k, C(70%)=142k, E(90%)=154k.
    # Equity 145k: triggeruje tylko E (najwyższa ochrona = najwcześniejsze wyjście),
    # A jeszcze nie — warianty działają niezależnie i równolegle.
    protection.update(conn, pf, equity=160000, initial_capital=100000)
    out = protection.update(conn, pf, equity=145000, initial_capital=100000)
    assert out["variants"]["E"]["triggered"] is True
    assert out["variants"]["A"]["triggered"] is False
    st = protection.state(conn, pf)
    assert st["E"]["triggered_count"] == 1 and st["A"]["triggered_count"] == 0


def test_threshold_never_decreases(conn, broker, pf):
    protection.update(conn, pf, equity=150000, initial_capital=100000,
                      ctx={"volatility": 0.001})
    t1 = protection.state(conn, pf)["G"]["exit_threshold"]
    protection.update(conn, pf, equity=149000, initial_capital=100000,
                      ctx={"volatility": 0.09})  # gorsza zmienność nie obniża progu
    t2 = protection.state(conn, pf)["G"]["exit_threshold"]
    assert t1 is not None and t2 >= t1


def test_no_activation_below_min_profit(conn, broker, pf):
    out = protection.update(conn, pf, equity=101000, initial_capital=100000)
    assert out["active"] is False  # zysk 1% < 2% aktywacji


def test_cooldown_set_and_checked(conn, pf):
    assert protection.in_cooldown(conn, pf, "BTCUSDT") is False
    protection.set_cooldown(conn, pf, "BTCUSDT", hours=4, reason="test")
    assert protection.in_cooldown(conn, pf, "BTCUSDT") is True
    assert protection.in_cooldown(conn, pf, "ETHUSDT") is False


def test_flash_crash_exit_and_cooldown(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=50000,
                   decision_id=db.new_decision_id())
    prices_seq = [50000.0] * 6 + [45000.0]  # -10% na ostatnich świecach
    market = _market(prices_seq)
    actions = protection.position_protections(
        conn, broker, pf, market, {"BTCUSDT": 45000.0}, {})
    assert any(a["op"] == "flash_crash_exit" for a in actions)
    assert broker.get_position(pf, "BTCUSDT") is None
    assert protection.in_cooldown(conn, pf, "BTCUSDT") is True


def test_partial_take_profit_once(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=50000,
                   decision_id=db.new_decision_id())
    qty0 = broker.get_position(pf, "BTCUSDT")["qty"]
    market = _market([60000.0] * 6)  # +20% zysku
    a1 = protection.position_protections(conn, broker, pf, market,
                                         {"BTCUSDT": 60000.0}, {})
    assert any(a["op"] == "take_profit_partial" for a in a1)
    qty1 = broker.get_position(pf, "BTCUSDT")["qty"]
    assert qty1 == pytest_approx(qty0 * 0.5)
    a2 = protection.position_protections(conn, broker, pf, market,
                                         {"BTCUSDT": 60000.0}, {})
    assert not any(a["op"] == "take_profit_partial" for a in a2)  # tylko raz


def pytest_approx(x, rel=0.02):
    class A:
        def __eq__(self, other):
            return abs(other - x) <= rel * x
    return A()


def test_breakeven_arms_and_atr_floor(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=10000, price=50000,
                   decision_id=db.new_decision_id())
    market = _market([52000.0] * 6, atr=500.0)  # +4% zysku, ATR=500
    actions = protection.position_protections(
        conn, broker, pf, market, {"BTCUSDT": 52000.0}, {})
    assert any(a["op"] == "breakeven_armed" for a in actions)
    pos = broker.get_position(pf, "BTCUSDT")
    assert pos["trailing_stop"] is not None
    assert pos["trailing_stop"] >= 50000 * 1.002 - 1  # co najmniej break-even z prowizją


def test_daily_loss_limit_blocks_buys(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=20000, price=50000,
                   decision_id=db.new_decision_id())
    # snapshot "dobę temu" z wyższym equity + bieżąca strata > 5% kapitału
    old_ts = db.now() - 90000
    conn.execute("INSERT OR REPLACE INTO equity_snapshots VALUES (?,?,?,?,?)",
                 (pf, old_ts, 106000.0, 86000.0, 0.2))
    conn.commit()
    market = _market([40000.0] * 6)  # pozycja mocno pod wodą
    out = protection.risk_limits_check(conn, broker, pf, market, {"BTCUSDT": 40000.0})
    assert out["allow_buys"] is False
    assert any(b["limit"] == "daily_loss" for b in out["breaches"])


def test_correlation_limit_blocks_buys(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000, price=50000,
                   decision_id=db.new_decision_id())
    broker.execute(pf, "ETHUSDT", "BUY", notional=5000, price=3000,
                   decision_id=db.new_decision_id())
    rng = np.random.default_rng(7)
    base = np.cumsum(rng.normal(0, 1, 60)) + 100
    m = {}
    for sym, scale in (("BTCUSDT", 500.0), ("ETHUSDT", 30.0)):
        closes = base * scale
        m[sym] = pd.DataFrame({"close": closes, "open_time": range(60),
                               "open": closes, "high": closes, "low": closes,
                               "volume": [1.0] * 60, "atr": [1.0] * 60,
                               "ret_1": pd.Series(closes).pct_change().fillna(0).values})
    prices = {"BTCUSDT": float(m["BTCUSDT"]["close"].iloc[-1]),
              "ETHUSDT": float(m["ETHUSDT"]["close"].iloc[-1])}
    out = protection.risk_limits_check(conn, broker, pf, m, prices)
    assert out["allow_buys"] is False
    assert any(b["limit"] == "correlation" for b in out["breaches"])


def test_variant_backtest_shapes():
    import protection_backtest as pb
    rng = np.random.default_rng(3)
    closes = 50000 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, 400)))
    df = pd.DataFrame({"open_time": range(400), "open": closes,
                       "high": closes * 1.01, "low": closes * 0.99,
                       "close": closes, "volume": [1.0] * 400})
    for v in "ABCDE":
        r = pb.simulate(df, v)
        assert r["variant"] == v and "final_equity" in r
