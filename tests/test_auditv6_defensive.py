"""Audyt v6 pkt 1 — CASH / DEFENSIVE: prawdziwa strategia defensywna (DEF).

Przed poprawką testy te PADAJĄ: main_defensive był klonem main_meanrev
(rodzina MRV, _variant_params("MRV", 4), te same reguły ryzyka) — różnił
się wyłącznie opisem tekstowym i nie miał żadnego limitu ekspozycji.

Po poprawce:
- main_defensive ma własną rodzinę sygnałową DEF (strategies.signal_for)
  o logice istotnie różnej od MRV (dołki w trendzie wzrostowym + bramka
  zmienności ATR%),
- twardy limit ryzyka: max_exposure_pct=0.30 / min_cash_pct=0.70
  egzekwowany w run_portfolio_decisions (sizing + przycinanie),
- ensure_main_portfolios migruje istniejący portfel main_defensive.
"""
import json

import numpy as np
import pandas as pd

import db
import indicators
import portfolios
import strategies


# ------------------------------------------------------------------ dane
def _df(closes, range_pct=0.002):
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    df = pd.DataFrame({
        "open_time": np.arange(1_700_000_000, 1_700_000_000 + n * 3600, 3600),
        "open": np.roll(closes, 1),
        "high": closes * (1 + range_pct),
        "low": closes * (1 - range_pct),
        "close": closes,
        "volume": np.full(n, 100.0)})
    df.loc[0, "open"] = closes[0]
    return indicators.add_indicators(df)


def _uptrend_then_dip(n_up=400, dip_bars=9, dip_pct=0.011, range_pct=0.002,
                      seed=7):
    """Długi trend wzrostowy 100 -> 260, potem gładki spadek (wyprzedanie)
    przy NISKIEJ zmienności wewnątrzbarowej (wąskie high/low)."""
    up = np.linspace(100.0, 260.0, n_up)
    dip = up[-1] * (1 - dip_pct) ** np.arange(1, dip_bars + 1)
    return _df(np.concatenate([up, dip]), range_pct=range_pct)


def _row(conn, pid):
    r = conn.execute("SELECT * FROM portfolios WHERE id=?", (pid,)).fetchone()
    return dict(r)


# ------------------------------------------------- (a) to NIE jest klon MRV
def test_defensive_is_not_meanrev_clone(conn):
    portfolios.ensure_main_portfolios(conn)
    d = _row(conn, "main_defensive")
    m = _row(conn, "main_meanrev")
    assert d["family"] == "DEF"
    assert d["family"] != m["family"]
    dp, mp = json.loads(d["params"]), json.loads(m["params"])
    core_d = {k: v for k, v in dp.items() if k not in ("family_ref", "description")}
    core_m = {k: v for k, v in mp.items() if k not in ("family_ref", "description")}
    assert core_d != core_m
    risk = json.loads(d["risk_rules"])
    assert risk["max_exposure_pct"] == 0.30
    assert risk["min_cash_pct"] == 0.70


def test_defensive_params_come_from_def_family(conn):
    portfolios.ensure_main_portfolios(conn)
    d = _row(conn, "main_defensive")
    params = json.loads(d["params"])
    assert params["family_ref"] == "DEF"
    # parametry DEF istnieją jako osobna funkcja parametryzacji
    assert strategies.defensive_params() == {
        k: v for k, v in params.items() if k not in ("family_ref", "description")}


def test_migration_updates_existing_defensive(conn):
    # stary portfel w stanie sprzed poprawki (klon MRV, gotówka częściowo użyta)
    old_params = strategies._variant_params("MRV", 4)
    old_params["family_ref"] = "MRV"
    old_params["description"] = "tylko skrajne wyprzedanie; większość w gotówce"
    conn.execute(
        "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
        " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("main_defensive", "main", "Cash / Defensive", "MRV", "MRV-MAIN v1",
         json.dumps(old_params), json.dumps(portfolios.MAIN_RISK),
         30000.0, 27123.0, db.now()))
    conn.commit()
    portfolios.ensure_main_portfolios(conn)
    d = _row(conn, "main_defensive")
    assert d["family"] == "DEF"
    assert json.loads(d["params"])["family_ref"] == "DEF"
    assert json.loads(d["risk_rules"])["max_exposure_pct"] == 0.30
    # migracja NIE rusza pieniędzy ani kapitału początkowego
    assert d["cash"] == 27123.0 and d["initial_capital"] == 30000.0
    # idempotencja: drugi przebieg niczego nie zmienia
    portfolios.ensure_main_portfolios(conn)
    assert _row(conn, "main_defensive") == d


# ------------------------------------------------------- logika sygnału DEF
def test_def_buys_deep_dip_in_uptrend_low_vol():
    df = _uptrend_then_dip()
    params = strategies.defensive_params()
    action, conf, ev = strategies.signal_for("DEF", params, df, {})
    assert action == "BUY", ev
    assert ev["atr_pct"] <= params["atr_pct_max"]
    assert ev["rsi"] <= params["rsi_buy"]


def test_def_sells_on_moderate_rebound():
    closes = np.concatenate([
        np.linspace(100.0, 260.0, 400),
        260.0 * 0.99 ** np.arange(1, 10),          # dołek
        260.0 * 0.99 ** 9 * 1.03 ** np.arange(1, 7)])  # odbicie
    df = _df(closes)
    action, _, ev = strategies.signal_for(
        "DEF", strategies.defensive_params(), df, {})
    assert action == "SELL", ev


def test_def_holds_in_high_volatility_where_mrv_buys():
    # ten sam dołek w trendzie, ale szerokie zakresy wewnątrzbarowe
    # (ATR% powyżej progu DEF) — MRV ignoruje ATR i kupuje, DEF trzyma gotówkę
    df = _uptrend_then_dip(range_pct=0.06)
    mrv_params = strategies._variant_params("MRV", 4)
    def_params = strategies.defensive_params()
    a_mrv, _, ev_mrv = strategies.signal_for("MRV", mrv_params, df, {})
    a_def, _, ev_def = strategies.signal_for("DEF", def_params, df, {})
    assert a_mrv == "BUY", ev_mrv
    assert a_def == "HOLD", ev_def
    assert ev_def["reason"] == "volatility_gate"
    assert ev_def["atr_pct"] > def_params["atr_pct_max"]


def test_def_no_buy_below_long_trend():
    # głębokie wyprzedanie, ale cena POD długą średnią (spadający nóż):
    # MRV kupuje, DEF odmawia — brak trendu wzrostowego
    closes = np.linspace(260.0, 100.0, 400)
    closes = np.concatenate([closes, [closes[-1] * 0.85]])  # finalny krach -15%
    df = _df(closes)
    a_def, _, ev = strategies.signal_for(
        "DEF", strategies.defensive_params(), df, {})
    assert a_def == "HOLD", ev
    a_mrv, _, _ = strategies.signal_for(
        "MRV", strategies._variant_params("MRV", 4), df, {})
    assert a_mrv == "BUY"


# ------------------------------------------- (b) twardy limit 30/70 w symulacji
def _exposure(broker, pid, prices):
    val = broker.equity(pid, prices)
    invested = sum(p["qty"] * prices[p["symbol"]] for p in broker.positions(pid))
    return invested / val["equity"], val["cash"] / val["equity"]


def test_defensive_exposure_never_exceeds_30pct_simulation(conn, broker):
    portfolios.ensure_main_portfolios(conn)
    pid = "main_defensive"
    # syntetyczna historia: trend wzrostowy + powtarzalne cykle dołek/odbicie
    t = np.arange(640)
    base_btc = 100 * np.exp(0.0016 * t) * (1 + 0.07 * np.sin(t / 9.0))
    base_eth = 100 * np.exp(0.0014 * t) * (1 + 0.08 * np.sin(t / 7.0 + 1.0))
    closes = {"BTCUSDT": base_btc, "ETHUSDT": base_eth}
    max_exp, min_cash = 0.0, 1.0
    for step in range(300, 640, 4):
        market = {s: _df(c[:step]) for s, c in closes.items()}
        prices = {s: float(c[step - 1]) for s, c in closes.items()}
        portfolios.run_portfolio_decisions(conn, broker, pid, market, {})
        exp, cash_pct = _exposure(broker, pid, prices)
        max_exp, min_cash = max(max_exp, exp), min(min_cash, cash_pct)
        assert exp <= 0.30 + 1e-9, f"krok {step}: ekspozycja {exp:.4f} > 0.30"
        assert cash_pct >= 0.70 - 1e-9, f"krok {step}: gotówka {cash_pct:.4f} < 0.70"
    # symulacja ma w ogóle handlować (inaczej test limitu byłby pusty)
    n_buys = conn.execute(
        "SELECT COUNT(*) c FROM orders WHERE portfolio_id=? AND side='BUY'"
        " AND status IN ('FILLED','PARTIAL')", (pid,)).fetchone()["c"]
    assert n_buys >= 1
    assert max_exp > 0.0 and min_cash < 1.0


def test_exposure_cap_sizes_multiple_positions(conn, broker, monkeypatch):
    # wymuszony sygnał BUY na 5 symbolach naraz: bez limitu byłoby to
    # 5 x max_position_pct; warstwa ryzyka DEF ma ściąć łączną ekspozycję do 30%
    portfolios.ensure_main_portfolios(conn)
    pid = "main_defensive"
    row = _row(conn, pid)
    params = json.loads(row["params"])
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"]
    params["symbol_pool"] = syms
    conn.execute("UPDATE portfolios SET params=? WHERE id=?",
                 (json.dumps(params), pid))
    conn.commit()
    monkeypatch.setattr(portfolios.strategies, "signal_for",
                        lambda code, p, df, ctx: ("BUY", 0.9, {}))
    df = _df(np.linspace(100, 120, 300))
    market = {s: df for s in syms}
    prices = {s: 120.0 for s in syms}
    for _ in range(3):
        portfolios.run_portfolio_decisions(conn, broker, pid, market, {})
        exp, cash_pct = _exposure(broker, pid, prices)
        assert exp <= 0.30 + 1e-9, exp
        assert cash_pct >= 0.70 - 1e-9, cash_pct
    assert len(broker.positions(pid)) >= 2  # kilka pozycji naraz, nadal <= 30%


def test_def_time_exit_closes_old_position(conn, broker):
    portfolios.ensure_main_portfolios(conn)
    pid = "main_defensive"
    params = json.loads(_row(conn, pid)["params"])
    old = db.now() - int(params["max_hold_hours"] * 3600) - 60
    conn.execute(
        "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at,"
        " decision_id) VALUES (?,?,?,?,?,?)",
        (pid, "BTCUSDT", 0.5, 100.0, old, "DEC-V6-SEED"))
    conn.execute("UPDATE portfolios SET cash=cash-5000 WHERE id=?", (pid,))
    conn.commit()
    df = _df(np.full(300, 100.0) + np.sin(np.arange(300) / 20.0))
    ops = portfolios.run_portfolio_decisions(
        conn, broker, pid, {"BTCUSDT": df}, {})
    assert any(o["op"] == "def_time_exit" for o in ops), ops
    assert broker.get_position(pid, "BTCUSDT") is None
