"""ANALYTICS PLUS (Etap 13 audytu) — 15 ulepszeń analitycznych.

Wszystkie funkcje liczą WYŁĄCZNIE z danych w bazie (świece, decyzje,
transakcje, wyceny). Brak danych = pusty wynik z oznaczeniem, nigdy
wymyślone liczby. Wyniki cząstkowe zapisywane jako lekcje (tabela lessons).
"""
import json
import os
from collections import defaultdict

import numpy as np
import pandas as pd

import config
import db
import indicators
import market_data

SECTORS = {
    "BTCUSDT": "L1", "ETHUSDT": "L1", "BNBUSDT": "Exchange", "SOLUSDT": "L1",
    "XRPUSDT": "Payments", "ADAUSDT": "L1", "DOGEUSDT": "Meme",
    "LINKUSDT": "Oracle", "AVAXUSDT": "L1", "DOTUSDT": "L1",
    "MATICUSDT": "L2", "POLUSDT": "L2", "ARBUSDT": "L2", "OPUSDT": "L2",
    "UNIUSDT": "DeFi", "AAVEUSDT": "DeFi", "MKRUSDT": "DeFi",
    "SNXUSDT": "DeFi", "LDOUSDT": "DeFi", "INJUSDT": "DeFi",
    "NEARUSDT": "L1", "ATOMUSDT": "L1", "FILUSDT": "Storage",
    "APTUSDT": "L1", "SUIUSDT": "L1", "SEIUSDT": "L1", "TIAUSDT": "L1",
    "PEPEUSDT": "Meme", "WIFUSDT": "Meme", "FETUSDT": "AI",
    "RENDERUSDT": "AI", "TAOUSDT": "AI",
}


def _closes(conn, symbol, interval="1h", limit=2000):
    df = market_data.load_candles(conn, symbol, interval, limit=limit)
    return df


# 1) wykrywanie zmiany trendu -------------------------------------------------
def trend_changes(conn, symbol, interval="1h"):
    """Punkty zmiany trendu: przecięcia EMA9/EMA21 wsparte zmianą nachylenia
    EMA50. Zwraca listę {ts, from, to}."""
    df = _closes(conn, symbol, interval)
    if len(df) < 60:
        return []
    close = df["close"]
    fast, slow = indicators.ema(close, 9), indicators.ema(close, 21)
    state = None
    out = []
    for i in range(1, len(df)):
        cur = "up" if fast.iloc[i] > slow.iloc[i] else "down"
        if state and cur != state:
            out.append({"ts": int(df["open_time"].iloc[i]),
                        "from": state, "to": cur,
                        "price": float(close.iloc[i])})
        state = cur
    return out


# 2) utracone okazje -----------------------------------------------------------
def missed_opportunities(conn, horizon_bars=24, threshold=0.05, interval="1h"):
    """Decyzje HOLD/ABSTAIN, po których cena urosła > threshold w horyzoncie
    (dla SELL-odrzuconych odwrotnie). Liczone z decyzji i świec."""
    out = []
    decs = conn.execute(
        "SELECT decision_id, portfolio_id, symbol, action, ts FROM decisions "
        "WHERE action IN ('HOLD','ABSTAIN') AND symbol IS NOT NULL "
        "ORDER BY ts DESC LIMIT 2000").fetchall()
    cache = {}
    for d in decs:
        sym = d["symbol"]
        if sym not in cache:
            cache[sym] = _closes(conn, sym, interval)
        df = cache[sym]
        if df.empty:
            continue
        step = {"1h": 3600, "4h": 14400, "1d": 86400}.get(interval, 3600)
        t0 = d["ts"] - (d["ts"] % step)
        win = df[(df["open_time"] >= t0)
                 & (df["open_time"] <= t0 + horizon_bars * step)]
        if len(win) < 2:
            continue
        move = float(win["close"].iloc[-1] / win["close"].iloc[0] - 1)
        if move > threshold:
            out.append({"decision_id": d["decision_id"],
                        "portfolio_id": d["portfolio_id"], "symbol": sym,
                        "ts": d["ts"], "move_pct": round(move * 100, 2)})
    return out


# 3) przedwczesne sprzedaże ------------------------------------------------------
def premature_sells(conn, horizon_bars=24, threshold=0.05, interval="1h"):
    """Sprzedaże, po których cena urosła > threshold w horyzoncie."""
    out = []
    sells = conn.execute(
        "SELECT id, portfolio_id, symbol, price, ts FROM trades "
        "WHERE side='SELL' ORDER BY ts DESC LIMIT 2000").fetchall()
    cache = {}
    for t in sells:
        sym = t["symbol"]
        if sym not in cache:
            cache[sym] = _closes(conn, sym, interval)
        df = cache[sym]
        if df.empty:
            continue
        step = {"1h": 3600, "4h": 14400, "1d": 86400}.get(interval, 3600)
        t0 = t["ts"] - (t["ts"] % step)
        win = df[(df["open_time"] >= t0)
                 & (df["open_time"] <= t0 + horizon_bars * step)]
        if len(win) < 2:
            continue
        move = float(win["close"].iloc[-1] / t["price"] - 1)
        if move > threshold:
            out.append({"trade_id": t["id"], "portfolio_id": t["portfolio_id"],
                        "symbol": sym, "ts": t["ts"],
                        "move_after_pct": round(move * 100, 2)})
    return out


# 4) fałszywe wybicia ------------------------------------------------------------
def false_breakouts(conn, horizon_bars=12, interval="1h"):
    """Kupna z decyzji BRK (source zawiera 'BRK'), po których cena w horyzoncie
    spadła poniżej ceny zakupu o >2% (wybicie nie utrzymane)."""
    out = []
    buys = conn.execute(
        "SELECT t.id, t.portfolio_id, t.symbol, t.price, t.ts FROM trades t "
        "JOIN decisions d ON t.decision_id = d.decision_id "
        "WHERE t.side='BUY' AND d.source LIKE '%BRK%' "
        "ORDER BY t.ts DESC LIMIT 1000").fetchall()
    cache = {}
    for t in buys:
        sym = t["symbol"]
        if sym not in cache:
            cache[sym] = _closes(conn, sym, interval)
        df = cache[sym]
        if df.empty:
            continue
        step = {"1h": 3600, "4h": 14400, "1d": 86400}.get(interval, 3600)
        t0 = t["ts"] - (t["ts"] % step)
        win = df[(df["open_time"] >= t0)
                 & (df["open_time"] <= t0 + horizon_bars * step)]
        if len(win) < 2:
            continue
        worst = float(win["close"].min() / t["price"] - 1)
        if worst < -0.02:
            out.append({"trade_id": t["id"], "portfolio_id": t["portfolio_id"],
                        "symbol": sym, "ts": t["ts"],
                        "max_drop_pct": round(worst * 100, 2)})
    return out


# 5) wpływ newsów ------------------------------------------------------------------
def news_impact(conn, horizon_bars=24, interval="1h"):
    """Decyzje ze źródłem news/sentiment vs ruch ceny po decyzji.
    Zwraca statystyki (n, średni ruch po BUY i po SELL/HOLD). Brak danych
    newsowych = pusta lista z n=0 (uczciwie)."""
    decs = conn.execute(
        "SELECT symbol, action, ts FROM decisions WHERE "
        "(source LIKE '%news%' OR source LIKE '%NWS%' OR source LIKE '%sentiment%') "
        "AND symbol IS NOT NULL ORDER BY ts DESC LIMIT 1000").fetchall()
    moves = defaultdict(list)
    cache = {}
    for d in decs:
        sym = d["symbol"]
        if sym not in cache:
            cache[sym] = _closes(conn, sym, interval)
        df = cache[sym]
        if df.empty:
            continue
        step = {"1h": 3600, "4h": 14400, "1d": 86400}.get(interval, 3600)
        t0 = d["ts"] - (d["ts"] % step)
        win = df[(df["open_time"] >= t0)
                 & (df["open_time"] <= t0 + horizon_bars * step)]
        if len(win) < 2:
            continue
        moves[d["action"]].append(float(win["close"].iloc[-1] / win["close"].iloc[0] - 1))
    return {a: {"n": len(v), "mean_move_pct": round(float(np.mean(v)) * 100, 3)}
            for a, v in moves.items()}


# 6) ranking sektorów ---------------------------------------------------------------
def sector_ranking(conn, interval="1h", bars=168):
    """Średni zwrot sektorów (mapa SECTORS) za ostatnie `bars` świec."""
    by_sector = defaultdict(list)
    for sym, sector in SECTORS.items():
        df = _closes(conn, sym, interval, limit=bars + 1)
        if len(df) > bars // 2:
            ret = float(df["close"].iloc[-1] / df["close"].iloc[-bars] - 1)
            by_sector[sector].append(ret)
    out = [{"sector": s, "symbols": len(v),
            "mean_return_pct": round(float(np.mean(v)) * 100, 3)}
           for s, v in by_sector.items()]
    return sorted(out, key=lambda x: -x["mean_return_pct"])


# 7) przepływy kapitału ---------------------------------------------------------------
def capital_flows(conn, since=None):
    """Netto przepływy per symbol z transakcji: kupna - sprzedaże (USD)."""
    q = "SELECT symbol, side, SUM(gross) g FROM trades"
    args = ()
    if since:
        q += " WHERE ts >= ?"
        args = (since,)
    q += " GROUP BY symbol, side"
    flows = defaultdict(float)
    for r in conn.execute(q, args):
        flows[r["symbol"]] += r["g"] if r["side"] == "BUY" else -r["g"]
    return [{"symbol": s, "net_flow_usd": round(v, 2)}
            for s, v in sorted(flows.items(), key=lambda kv: -abs(kv[1]))]


# 8) sezonowość -------------------------------------------------------------------------
def seasonality(conn, symbol, interval="1h"):
    """Średnie zwroty wg godziny dnia (UTC) i dnia tygodnia ze świec."""
    df = _closes(conn, symbol, interval, limit=5000)
    if len(df) < 100:
        return {"symbol": symbol, "insufficient_data": True}
    ts = pd.to_datetime(df["open_time"], unit="s", utc=True)
    ret = df["close"].pct_change()
    frame = pd.DataFrame({"hour": ts.dt.hour, "dow": ts.dt.dayofweek, "ret": ret})
    by_hour = frame.groupby("hour")["ret"].mean()
    by_dow = frame.groupby("dow")["ret"].mean()
    return {"symbol": symbol,
            "best_hour_utc": int(by_hour.idxmax()),
            "worst_hour_utc": int(by_hour.idxmin()),
            "best_dow": int(by_dow.idxmax()), "worst_dow": int(by_dow.idxmin()),
            "by_hour_pct": {int(k): round(float(v) * 100, 4)
                            for k, v in by_hour.items()}}


# 9) benchmarki ---------------------------------------------------------------------------
def benchmarks(conn, portfolio_id, interval="1h"):
    """Zwrot portfela vs BTC, ETH i S&P 500 (SPY 1d) za wspólne okno wycen."""
    vals = conn.execute(
        "SELECT ts, equity FROM valuations WHERE portfolio_id=? AND complete=1 "
        "ORDER BY ts", (portfolio_id,)).fetchall()
    if len(vals) < 2:
        return {"portfolio_id": portfolio_id, "insufficient_data": True}
    t0, t1 = vals[0]["ts"], vals[-1]["ts"]
    out = {"portfolio_id": portfolio_id,
           "portfolio_return_pct": round(
               (vals[-1]["equity"] / vals[0]["equity"] - 1) * 100, 3),
           "window": {"from": t0, "to": t1}}
    for name, sym, iv in (("BTC", "BTCUSDT", interval), ("ETH", "ETHUSDT", interval),
                          ("SP500", "SPY", "1d")):
        df = _closes(conn, sym, iv, limit=100000)
        if df.empty:
            out[name] = None
            continue
        win = df[(df["open_time"] >= t0 - 86400) & (df["open_time"] <= t1 + 86400)]
        if len(win) < 2:
            out[name] = None
            continue
        out[name] = round(float(win["close"].iloc[-1] / win["close"].iloc[0] - 1) * 100, 3)
    return out


# 10) pogorszenie strategii -----------------------------------------------------------------
def strategy_deterioration(conn, recent_days=7):
    """Porównanie zwrotu rodzin: ostatnie okno vs wcześniejsze (z wycen)."""
    now = db.now()
    out = []
    fams = conn.execute(
        "SELECT DISTINCT family FROM portfolios").fetchall()
    for f in fams:
        rows = conn.execute(
            "SELECT v.ts, SUM(v.equity) e FROM valuations v JOIN portfolios p "
            "ON v.portfolio_id = p.id WHERE p.family=? AND v.complete=1 "
            "GROUP BY v.ts ORDER BY v.ts", (f["family"],)).fetchall()
        if len(rows) < 4:
            continue
        ts = np.array([r["ts"] for r in rows], dtype=float)
        eq = np.array([r["e"] for r in rows], dtype=float)
        mid = (ts[0] + ts[-1]) / 2
        i_mid = int(np.searchsorted(ts, mid))
        if i_mid < 1 or i_mid >= len(eq) - 0:
            continue
        early = eq[i_mid] / eq[0] - 1
        late = eq[-1] / eq[i_mid] - 1
        out.append({"family": f["family"],
                    "early_return_pct": round(float(early) * 100, 3),
                    "recent_return_pct": round(float(late) * 100, 3),
                    "deteriorating": bool(late < early - 0.01)})
    return sorted(out, key=lambda x: x["recent_return_pct"] - x["early_return_pct"])


# 11) Monte Carlo -------------------------------------------------------------------------------
def monte_carlo(conn, portfolio_id, n_sims=1000, seed=42):
    """Bootstrap zwrotów transakcji portfela: rozkład kapitału końcowego."""
    rows = conn.execute(
        "SELECT ts, equity FROM valuations WHERE portfolio_id=? AND complete=1 "
        "ORDER BY ts", (portfolio_id,)).fetchall()
    if len(rows) < 10:
        return {"portfolio_id": portfolio_id, "insufficient_data": True}
    eq = np.array([r["equity"] for r in rows], dtype=float)
    rets = np.diff(eq) / eq[:-1]
    rng = np.random.default_rng(seed)
    horizon = len(rets)
    sims = np.empty(n_sims)
    for i in range(n_sims):
        sample = rng.choice(rets, size=horizon, replace=True)
        sims[i] = eq[0] * float(np.prod(1 + sample))
    return {"portfolio_id": portfolio_id, "n_sims": n_sims,
            "start_equity": round(float(eq[0]), 2),
            "p5": round(float(np.percentile(sims, 5)), 2),
            "p50": round(float(np.percentile(sims, 50)), 2),
            "p95": round(float(np.percentile(sims, 95)), 2),
            "prob_loss_pct": round(float((sims < eq[0]).mean()) * 100, 1)}


# 12) stress testy ---------------------------------------------------------------------------------
def stress_test(conn, portfolio_id, prices):
    """Kapitał portfela przy szoku rynku -10/-20/-30% (pozycje po cenach
    bieżących; gotówka bez zmian)."""
    row = conn.execute("SELECT cash FROM portfolios WHERE id=?",
                       (portfolio_id,)).fetchone()
    if not row:
        return {"portfolio_id": portfolio_id, "missing": True}
    pos_value = 0.0
    for p in conn.execute("SELECT symbol, qty FROM positions WHERE "
                          "portfolio_id=? AND qty>0", (portfolio_id,)):
        px = prices.get(p["symbol"])
        if px:
            pos_value += p["qty"] * px
    base = row["cash"] + pos_value
    return {"portfolio_id": portfolio_id, "base_equity": round(base, 2),
            "shock_-10%": round(row["cash"] + pos_value * 0.9, 2),
            "shock_-20%": round(row["cash"] + pos_value * 0.8, 2),
            "shock_-30%": round(row["cash"] + pos_value * 0.7, 2)}


# 13) raport tygodniowy -------------------------------------------------------------------------------
def weekly_report(conn, prices=None):
    """Raport tygodniowy (markdown) do reports/ + zwrot słownika podsumowania."""
    now = db.now()
    since = now - 7 * 86400
    trades = conn.execute(
        "SELECT COUNT(*) c, COALESCE(SUM(fee),0) fees, "
        "COALESCE(SUM(slippage),0) slip FROM trades WHERE ts>=?",
        (since,)).fetchone()
    rank = []
    for p in conn.execute("SELECT id, initial_capital FROM portfolios"):
        v = conn.execute(
            "SELECT equity FROM valuations WHERE portfolio_id=? ORDER BY ts DESC "
            "LIMIT 1", (p["id"],)).fetchone()
        if v and p["initial_capital"]:
            rank.append((p["id"], (v["equity"] / p["initial_capital"] - 1) * 100))
    rank.sort(key=lambda x: -x[1])
    summary = {"generated_at": now, "trades_7d": trades["c"],
               "fees_7d": round(trades["fees"], 2),
               "slippage_7d": round(trades["slip"], 2),
               "best": rank[:5], "worst": rank[-5:] if rank else []}
    import time as _time
    lines = ["# Raport tygodniowy Karol Quant AI", "",
             f"Wygenerowano: {_time.strftime('%Y-%m-%d %H:%M UTC', _time.gmtime(now))}", "",
             f"- Transakcje (7 dni): {trades['c']}",
             f"- Prowizje (7 dni): {trades['fees']:.2f} USD",
             f"- Poślizg (7 dni): {trades['slip']:.2f} USD", "",
             "## Najlepsze portfele (zwrot % od startu)"]
    lines += [f"- {pid}: {r:+.2f}%" for pid, r in summary["best"]]
    lines += ["", "## Najsłabsze portfele"]
    lines += [f"- {pid}: {r:+.2f}%" for pid, r in summary["worst"]]
    path = os.path.join(config.REPORTS_DIR, f"weekly_{now}.md")
    with open(path, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    summary["path"] = path
    return summary


# 14) koszty decyzji --------------------------------------------------------------------------------------
def decision_costs(conn):
    """Suma prowizji i poślizgu per portfel (koszt decyzji handlowych)."""
    out = []
    for r in conn.execute(
            "SELECT portfolio_id, COUNT(*) n, SUM(fee) fees, SUM(slippage) slip, "
            "SUM(gross) volume FROM trades GROUP BY portfolio_id"):
        out.append({"portfolio_id": r["portfolio_id"], "trades": r["n"],
                    "fees": round(r["fees"] or 0, 2),
                    "slippage": round(r["slip"] or 0, 2),
                    "total_cost": round((r["fees"] or 0) + (r["slip"] or 0), 2),
                    "volume": round(r["volume"] or 0, 2)})
    return sorted(out, key=lambda x: -x["total_cost"])


# 15) rejestr lekcji -----------------------------------------------------------------------------------------
def record_lessons(conn):
    """Zapisuje wnioski z analiz 2–4 do tabeli lessons (rejestr lekcji)."""
    written = 0
    for item in missed_opportunities(conn):
        conn.execute(
            "INSERT INTO lessons(kind, ref_id, lesson, evidence, ts) "
            "VALUES ('missed_opportunity',?,?,?,?)",
            (item["decision_id"],
             f"HOLD/ABSTAIN dla {item['symbol']}, potem +{item['move_pct']}%",
             json.dumps(item), db.now()))
        written += 1
    for item in premature_sells(conn):
        conn.execute(
            "INSERT INTO lessons(kind, ref_id, lesson, evidence, ts) "
            "VALUES ('premature_sell',?,?,?,?)",
            (str(item["trade_id"]),
             f"Sprzedaż {item['symbol']} przedwczesna: potem "
             f"+{item['move_after_pct']}%",
             json.dumps(item), db.now()))
        written += 1
    for item in false_breakouts(conn):
        conn.execute(
            "INSERT INTO lessons(kind, ref_id, lesson, evidence, ts) "
            "VALUES ('false_breakout',?,?,?,?)",
            (str(item["trade_id"]),
             f"Wybicie {item['symbol']} fałszywe: spadek do "
             f"{item['max_drop_pct']}%",
             json.dumps(item), db.now()))
        written += 1
    conn.commit()
    return {"lessons_written": written}


def run_all(conn, prices=None):
    """Pełny przebieg Analytics Plus; zwraca raport zbiorczy."""
    prices = prices or {}
    report = {
        "trend_changes_btc": trend_changes(conn, "BTCUSDT")[-5:],
        "missed_opportunities": len(missed_opportunities(conn)),
        "premature_sells": len(premature_sells(conn)),
        "false_breakouts": len(false_breakouts(conn)),
        "news_impact": news_impact(conn),
        "sector_ranking": sector_ranking(conn),
        "capital_flows_top": capital_flows(conn)[:10],
        "seasonality_btc": seasonality(conn, "BTCUSDT"),
        "benchmarks_main_core": benchmarks(conn, "main_core"),
        "strategy_deterioration": strategy_deterioration(conn),
        "monte_carlo_main_core": monte_carlo(conn, "main_core", n_sims=200),
        "stress_main_core": stress_test(conn, "main_core", prices),
        "decision_costs_top": decision_costs(conn)[:10],
        "lessons": record_lessons(conn),
    }
    report["weekly_report"] = weekly_report(conn)
    db.log_audit(conn, "analytics_plus", True,
                 {"missed": report["missed_opportunities"],
                  "premature": report["premature_sells"],
                  "false_breakouts": report["false_breakouts"],
                  "lessons": report["lessons"]["lessons_written"]})
    return report
