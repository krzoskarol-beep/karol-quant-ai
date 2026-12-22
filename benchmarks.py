"""BENCHMARKI STRATEGII (Audyt v2, P2-17; koszty: audyt v4, zad. 9).

Każdy portfel porównywany na tym samym oknie i tych samych danych świec:
- buy_and_hold: równoważony koszyk wszystkich symboli od startu portfela,
- btc: sam BTC od startu,
- equal_weight: koszyk rebalansowany do równych wag na każdej świecy,
- cash: 0%,
- simple_baseline: prosta reguła SMA(10/30) na BTC (long tylko).

KOSZTY (audyt v4, zad. 9): WSZYSTKIE benchmarki są NETTO — z tymi samymi
założeniami co backtest.py, broker (model legacy) i ml_engine:
jedna strona transakcji kosztuje config.FEE_RATE + config.SLIPPAGE_RATE
(per_side_cost_rate()), round-trip = 2x tyle. Wcześniej benchmarki były
liczone bez kosztów przy wyniku strategii netto — porównanie zawyżało
benchmarki. B&H/BTC: koszt wejścia i wyjścia. Equal-weight: koszt
wejścia/wyjścia + koszt każdego rebalansowania (turnover x stawka
jednej strony). SMA: koszt przy każdej zmianie pozycji (turnover).
Silnik orderbook brokera ma prowizję per giełda
(config.EXCHANGE_FEES[giełda domyślna] == config.FEE_RATE) i rzeczywisty
spread książki zamiast formułowego poślizgu — to model wykonania, nie
założenie kosztowe benchmarków; spójność stawek pilnuje
tests/test_auditv4_costs.py.

Wyniki benchmarków liczone z tabeli candles (te same dane, które widzi
strategia) od created_at portfela do ostatniej świecy. Brak danych =
 jawny status 'no_data', nigdy zero udające wynik.
"""
import numpy as np
import pandas as pd

import config
import market_data


def per_side_cost_rate():
    """Koszt JEDNEJ strony transakcji — jedyne źródło: config."""
    return config.FEE_RATE + config.SLIPPAGE_RATE


def _series(conn, symbol, since_ts):
    rows = conn.execute(
        "SELECT open_time, close FROM candles WHERE symbol=? AND open_time>=? "
        "ORDER BY open_time", (symbol, since_ts)).fetchall()
    if not rows:
        return None
    return pd.Series([r["close"] for r in rows],
                     index=[r["open_time"] for r in rows], dtype=float)


def _ret(series):
    """Zwrot brutto (pomocniczy; raportowane benchmarki są netto)."""
    if series is None or len(series) < 2 or series.iloc[0] <= 0:
        return None
    return float(series.iloc[-1] / series.iloc[0] - 1.0)


def _net_ret(series):
    """Zwrot buy-and-hold NETTO: wejście i wyjście po koszcie jednej
    strony (prowizja + poślizg z config) — jak w backtest.py."""
    gross_ratio = None
    if series is not None and len(series) >= 2 and series.iloc[0] > 0:
        gross_ratio = float(series.iloc[-1] / series.iloc[0])
    if gross_ratio is None:
        return None
    c = per_side_cost_rate()
    return float((1 - c) ** 2 * gross_ratio - 1.0)


def _sma_baseline_return(series, fast=10, slow=30):
    """SMA(fast/slow) long-only NETTO: koszt jednej strony przy każdej
    zmianie pozycji (wejście/wyjście), stawka z config."""
    if series is None or len(series) <= slow + 1:
        return None
    sma_f = series.rolling(fast).mean()
    sma_s = series.rolling(slow).mean()
    pos = (sma_f > sma_s).astype(float).shift(1).fillna(0.0)
    rets = series.pct_change().fillna(0.0)
    turnover = pos.diff().abs().fillna(pos.iloc[0] if len(pos) else 0.0)
    c = per_side_cost_rate()
    strat_ret = pos * rets - turnover * c
    strat = (1 + strat_ret).cumprod()
    return float(strat.iloc[-1] - 1.0)


def _equal_weight_net(series_map):
    """Equal-weight z rebalansowaniem co świecę, NETTO: symulacja wag —
    koszt wejścia (turnover=1), koszt rebalansowania na każdej świecy
    (turnover x stawka jednej strony) i koszt wyjścia na końcu okna."""
    frames = [v for v in series_map.values() if v is not None and len(v) >= 2]
    if not frames:
        return None
    aligned = pd.concat(frames, axis=1).dropna()
    if len(aligned) < 2:
        return None
    rets = aligned.pct_change().fillna(0.0).values
    n_assets = aligned.shape[1]
    target = np.full(n_assets, 1.0 / n_assets)
    weights = target.copy()
    c = per_side_cost_rate()
    equity = 1.0 * (1 - c)  # wejście: zakup całego koszyka
    for row in rets[1:]:
        port_ret = float(weights @ row)
        equity *= (1 + port_ret)
        if 1 + port_ret <= 0:
            return float(equity - 1.0)
        drifted = weights * (1 + row) / (1 + port_ret)
        turnover = float(np.abs(target - drifted).sum())
        equity *= (1 - turnover * c)
        weights = target.copy()
    equity *= (1 - c)  # wyjście: likwidacja koszyka na końcu okna
    return float(equity - 1.0)


def benchmark_report(conn, pid, prices=None):
    pf = conn.execute("SELECT created_at, initial_capital FROM portfolios "
                      "WHERE id=?", (pid,)).fetchone()
    if not pf:
        return {"error": "brak portfela"}
    since = pf["created_at"]
    series = {s: _series(conn, s, since) for s in config.CRYPTO_SYMBOLS}
    btc = _net_ret(series.get("BTCUSDT"))
    per_symbol = {s: _net_ret(v) for s, v in series.items()}
    avail = {s: r for s, r in per_symbol.items() if r is not None}
    bah = sum(avail.values()) / len(avail) if avail else None
    ew = _equal_weight_net(series)
    out = {
        "buy_and_hold": bah, "btc": btc, "equal_weight": ew,
        "cash": 0.0, "simple_baseline": _sma_baseline_return(series.get("BTCUSDT")),
        "cost_per_side": per_side_cost_rate(),
        "window_start": since,
        "status": "ok" if avail else "no_data",
    }
    # wynik strategii netto (z equity_snapshots) dla porównania
    snap = conn.execute(
        "SELECT equity FROM equity_snapshots WHERE portfolio_id=? ORDER BY ts DESC "
        "LIMIT 1", (pid,)).fetchone()
    out["strategy_net"] = (float(snap["equity"]) / float(pf["initial_capital"]) - 1.0
                           if snap else None)
    return out
