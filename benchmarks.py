"""BENCHMARKI STRATEGII (Audyt v2, P2-17).

Każdy portfel porównywany na tym samym oknie i tych samych danych świec:
- buy_and_hold: równoważony koszyk wszystkich symboli od startu portfela,
- btc: sam BTC od startu,
- equal_weight: koszyk z rebalansowaniem do równych wag na każdej świecy
  (przybliżenie: średnia stopa zwrotu symboli per świeca),
- cash: 0%,
- simple_baseline: prosta reguła SMA(10/30) na BTC (dług tylko, bez kosztów
  w benchmarku bazowym — koszty strategii są w jej wyniku netto).

Wyniki benchmarków liczone z tabeli candles (te same dane, które widzi
strategia) od created_at portfela do ostatniej świecy. Brak danych =
 jawny status 'no_data', nigdy zero udające wynik.
"""
import pandas as pd

import config
import market_data


def _series(conn, symbol, since_ts):
    rows = conn.execute(
        "SELECT open_time, close FROM candles WHERE symbol=? AND open_time>=? "
        "ORDER BY open_time", (symbol, since_ts)).fetchall()
    if not rows:
        return None
    return pd.Series([r["close"] for r in rows],
                     index=[r["open_time"] for r in rows], dtype=float)


def _ret(series):
    if series is None or len(series) < 2 or series.iloc[0] <= 0:
        return None
    return float(series.iloc[-1] / series.iloc[0] - 1.0)


def _sma_baseline_return(series, fast=10, slow=30):
    if series is None or len(series) <= slow + 1:
        return None
    sma_f = series.rolling(fast).mean()
    sma_s = series.rolling(slow).mean()
    pos = (sma_f > sma_s).astype(float).shift(1).fillna(0.0)
    rets = series.pct_change().fillna(0.0)
    strat = (pos * rets).cumprod()
    return float(strat.iloc[-1] - 1.0)


def benchmark_report(conn, pid, prices=None):
    pf = conn.execute("SELECT created_at, initial_capital FROM portfolios "
                      "WHERE id=?", (pid,)).fetchone()
    if not pf:
        return {"error": "brak portfela"}
    since = pf["created_at"]
    series = {s: _series(conn, s, since) for s in config.CRYPTO_SYMBOLS}
    btc = _ret(series.get("BTCUSDT"))
    per_symbol = {s: _ret(v) for s, v in series.items()}
    avail = {s: r for s, r in per_symbol.items() if r is not None}
    bah = sum(avail.values()) / len(avail) if avail else None
    # equal weight z rebalansowaniem: średnia dziennych (per-świeca) zwrotów
    ew = None
    frames = [v.pct_change() for v in series.values() if v is not None]
    if frames:
        import numpy as np
        aligned = pd.concat(frames, axis=1)
        port_ret = aligned.mean(axis=1).fillna(0.0)
        ew = float((1 + port_ret).prod() - 1.0)
    out = {
        "buy_and_hold": bah, "btc": btc, "equal_weight": ew,
        "cash": 0.0, "simple_baseline": _sma_baseline_return(series.get("BTCUSDT")),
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
