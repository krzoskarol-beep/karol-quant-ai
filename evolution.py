"""SYSTEM EWOLUCJI STRATEGII (rozdz. 24) + statystyki + READINESS (rozdz. 37).

Ranking tygodniowy ze wzoru wagowego:
 25% wynik netto po kosztach, 20% max drawdown, 15% Sortino, 10% Profit Factor,
 10% stabilność, 10% odporność na koszty, 10% skuteczność poza próbą (OOS).
Normalizacja min-max składowych, minimalna liczebność próby, deflated Sharpe.
Podział populacji: 20% zachowaj / 30% optymalizuj / 30% kombinuj / 20% eksploruj.
Nowe wersje = nowe ID (lab_g2_NNN), bez przepisywania historycznych zysków.
Każda zmiana parametrów zapisana w param_changes.
"""
import json
import math

import numpy as np

import config
import db
import strategies

WEIGHTS = {"net": 0.25, "dd": 0.20, "sortino": 0.15, "pf": 0.10,
           "stability": 0.10, "cost_resist": 0.10, "oos": 0.10}
MIN_TRADES = 5


def compute_stats(conn, pid):
    """Statystyki skuteczności strategii z equity_snapshots i trades (rozdz. 23/37)."""
    snaps = conn.execute(
        "SELECT equity FROM equity_snapshots WHERE portfolio_id=? ORDER BY ts", (pid,)).fetchall()
    eq = np.array([s["equity"] for s in snaps], float)
    pf_row = conn.execute("SELECT initial_capital FROM portfolios WHERE id=?", (pid,)).fetchone()
    init = pf_row["initial_capital"]
    net = (eq[-1] - init) if len(eq) else 0.0
    dd = 0.0
    rets = np.array([])
    if len(eq) > 2:
        peak = np.maximum.accumulate(eq)
        dd = float(np.max((peak - eq) / np.maximum(peak, 1e-9)))
        rets = np.diff(eq) / np.maximum(eq[:-1], 1e-9)
    trades = conn.execute("SELECT * FROM trades WHERE portfolio_id=?", (pid,)).fetchall()
    # Audyt v6 (pkt 2): `trades` z tabeli trades to WYKONANIA (fille), nie
    # „transakcje zamknięte". Zamknięta transakcja = round-trip domknięty
    # do zera (ledger.full_close_events). Liczba zdarzeń SELL jest osobną
    # wielkością (sell_events) i NIE jest liczbą zamknięć ani wygranych.
    buys = sum(t["gross"] + t["fee"] for t in trades if t["side"] == "BUY")
    sells = sum(t["gross"] - t["fee"] for t in trades if t["side"] == "SELL")
    closed_pnl = sells - buys  # niedokładne przy otwartych pozycjach — korygowane equity
    sell_events = sum(1 for t in trades if t["side"] == "SELL")
    sortino = 0.0
    sharpe = 0.0
    if len(rets) > 5 and np.std(rets) > 0:
        downside = rets[rets < 0]
        sortino = float(np.mean(rets) / (np.std(downside) + 1e-12) * np.sqrt(24 * 365)) if len(downside) else 0.0
        sharpe = float(np.mean(rets) / np.std(rets) * np.sqrt(24 * 365))
    fees = sum(t["fee"] for t in trades)
    pf_factor = 0.0
    if buys > 0:
        pf_factor = max(0.0, sells / buys)
    # Audyt v2 (P2-18): komplet metryk netto — Calmar, win rate (z FIFO
    # zamknięć), turnover, przedział ufności expectancy (normal approx).
    # Audyt v6 (pkt 2): win rate / expectancy / CI liczone z W PEŁNI
    # ZAMKNIĘTYCH transakcji (round-trip do zera), nie z każdego SELL-a.
    import ledger as _ledger
    closed_pnls = _ledger.closed_trade_pnls_full(conn, pid)
    n_closed = len(closed_pnls)
    wins = sum(1 for p in closed_pnls if p > 0)
    win_rate = (wins / n_closed) if n_closed else 0.0
    expectancy = float(np.mean(closed_pnls)) if n_closed else 0.0
    if n_closed >= 2:
        se = float(np.std(closed_pnls, ddof=1)) / math.sqrt(n_closed)
        ci = (round(expectancy - 1.96 * se, 2), round(expectancy + 1.96 * se, 2))
    else:
        ci = (round(expectancy, 2), round(expectancy, 2))
    total_return = (float(net) / init) if init else 0.0
    calmar = round(total_return / dd, 3) if dd > 1e-9 else 0.0
    # "trades" zostaje jako alias zgodności (rankingi/readiness używają go
    # jako miary aktywności = liczby wykonań); jawne nazwy v6 obok.
    stats = {"trades": len(trades), "executions": len(trades),
             "sell_events": sell_events, "closed_trades": n_closed,
             "net_pnl": round(float(net), 2),
             "max_drawdown": round(dd, 4), "sortino": round(sortino, 3),
             "sharpe": round(sharpe, 3), "profit_factor": round(pf_factor, 3),
             "fees_paid": round(fees, 2),
             "expectancy": round(expectancy, 2),
             "expectancy_ci95": ci,
             "win_rate": round(win_rate, 4),
             "calmar": calmar,
             "turnover": _ledger.turnover(conn, pid),
             "independent_trades": n_closed,
             "stability": round(1.0 - dd, 4),
             "cost_resist": round(1.0 - min(0.9, fees / (abs(net) + fees + 1e-9)), 4) if trades else 0.5,
             "oos": 0.5}  # OOS uzupełnia backtest walk-forward; 0.5 = brak danych (neutralnie)
    conn.execute(
        "INSERT OR REPLACE INTO strategy_stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, stats["trades"], wins, max(0.0, closed_pnl), min(0.0, closed_pnl),
         stats["net_pnl"], dd, sortino, sharpe, pf_factor, stats["expectancy"], db.now()))
    conn.commit()
    return stats


def deflated_sharpe(sharpe, n_trades, n_trials=100):
    """Uproszczony deflated Sharpe: kara za wielokrotne testowanie hipotez (rozdz. 24)."""
    if n_trades < 2:
        return 0.0
    expected_max = math.sqrt(2 * math.log(max(2, n_trials)))
    return round(sharpe - expected_max / math.sqrt(n_trades), 3)


def rank_strategies(conn):
    """Ranking labu wg wzoru wagowego z normalizacją. Zwraca listę posortowaną malejąco."""
    pids = [r["id"] for r in conn.execute(
        "SELECT id FROM portfolios WHERE kind='lab'").fetchall()]
    raw = {pid: compute_stats(conn, pid) for pid in pids}

    def norm(key, invert=False):
        vals = np.array([raw[p][key] for p in pids], float)
        lo, hi = vals.min(), vals.max()
        out = {}
        for p in pids:
            v = (raw[p][key] - lo) / (hi - lo) if hi > lo else 0.5
            out[p] = 1 - v if invert else v
        return out

    n_net = norm("net_pnl")
    n_dd = norm("max_drawdown", invert=True)
    n_sort = norm("sortino")
    n_pf = norm("profit_factor")
    n_stab = norm("stability")
    n_cost = norm("cost_resist")
    n_oos = norm("oos")
    ranking = []
    for pid in pids:
        s = raw[pid]
        if s["trades"] < MIN_TRADES:  # minimalna liczebność próby
            score = -1.0
        else:
            score = (WEIGHTS["net"] * n_net[pid] + WEIGHTS["dd"] * n_dd[pid] +
                     WEIGHTS["sortino"] * n_sort[pid] + WEIGHTS["pf"] * n_pf[pid] +
                     WEIGHTS["stability"] * n_stab[pid] + WEIGHTS["cost_resist"] * n_cost[pid] +
                     WEIGHTS["oos"] * n_oos[pid])
        ranking.append({"portfolio": pid, "score": round(float(score), 4),
                        "deflated_sharpe": deflated_sharpe(s["sharpe"], s["trades"]),
                        **s})
    ranking.sort(key=lambda x: x["score"], reverse=True)
    return ranking


def evolution_split(ranking):
    """Podział 20/30/30/20 populacji badawczej (rozdz. 24)."""
    n = len(ranking)
    a = int(n * 0.20); b = a + int(n * 0.30); c = b + int(n * 0.30)
    return {"keep": ranking[:a], "optimize": ranking[a:b],
            "combine": ranking[b:c], "explore": ranking[c:]}


def spawn_new_version(conn, parent_pid, new_params, reason):
    """Tworzy NOWY portfel (nowe ID, świeży kapitał 6000) jako kolejną generację.

    Historyczne wyniki poprzednika NIE są przepisywane (rozdz. 24).
    """
    parent = conn.execute("SELECT * FROM portfolios WHERE id=?", (parent_pid,)).fetchone()
    gen = conn.execute(
        "SELECT COUNT(*) c FROM portfolios WHERE family=? AND kind='lab'",
        (parent["family"],)).fetchone()["c"]
    new_id = f"lab_g{gen}_{parent_pid.split('_')[-1]}"
    if conn.execute("SELECT 1 FROM portfolios WHERE id=?", (new_id,)).fetchone():
        return None
    old_version = parent["version"]
    base = old_version.split(" v")[0]
    try:
        vnum = int(old_version.split(" v")[-1]) + 1
    except Exception:
        vnum = 2
    new_version = f"{base} v{vnum}"
    conn.execute(
        "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
        " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (new_id, "lab", parent["name"] + f" (gen {gen})", parent["family"], new_version,
         json.dumps(new_params), parent["risk_rules"],
         config.LAB_CAPITAL_EACH, config.LAB_CAPITAL_EACH, db.now()))
    conn.execute(
        "INSERT INTO param_changes(portfolio_id, old_version, new_version, old_params,"
        " new_params, reason, ts) VALUES (?,?,?,?,?,?,?)",
        (parent_pid, old_version, new_version, parent["params"],
         json.dumps(new_params), reason, db.now()))
    conn.commit()
    return new_id


# ------------------------------------------------------------ rozdz. 37: readiness
def readiness_level(conn, pid, stats=None):
    """LEVEL 0-5 wg kryteriów badawczych specyfikacji. Uczciwie: L5 wymaga
    min. 90 dni forward — niemożliwe na starcie, więc sufit początkowy to L1/L2."""
    stats = stats or compute_stats(conn, pid)
    created = conn.execute("SELECT created_at FROM portfolios WHERE id=?",
                           (pid,)).fetchone()["created_at"]
    age_days = (db.now() - created) / 86400
    level = 0
    if stats["trades"] >= 1:
        level = 1  # poprawna implementacja + pierwsze transakcje papierowe
    if stats["trades"] >= 20 and stats["profit_factor"] > 1.0 and stats["net_pnl"] > 0:
        level = 2
    if stats["trades"] >= 50 and stats["profit_factor"] > 1.15 and stats["max_drawdown"] < 0.25:
        level = 3
    if age_days >= 30 and stats["profit_factor"] > 1.3 and stats["net_pnl"] > 0:
        level = 4
    if (age_days >= 90 and stats["profit_factor"] > 1.3 and stats["net_pnl"] > 0
            and stats["max_drawdown"] < 0.20):
        level = 5
    conn.execute("UPDATE portfolios SET readiness_level=? WHERE id=?", (level, pid))
    conn.commit()
    return level
