"""Generator RAPORTU DZIENNEGO (rozdz. 38) — wyłącznie z danych systemu.

Audyt v6 (pkt 2): ROZDZIAŁ POJĘĆ — raport NIGDY nie nazywa wierszy tabeli
`trades` „transakcjami" bez kwalifikatora. Obowiązujące definicje:
(a) DECYZJE — wiersze tabeli `decisions` z okresu: wszystkie zapisane
    decyzje strategii, WŁĄCZNIE z HOLD i ABSTAIN (to też decyzje);
    raport podaje dodatkowo, ile z nich to BUY/SELL.
(b) ZLECENIA — wiersze tabeli `orders` utworzone w okresie.
(c) WYKONANIA — wiersze tabeli `trades` (fille zapisane przez brokera);
    CZĘŚCIOWE WYKONANIA — wykonania z flagą trades.partial=1 (broker
    oznacza tak fille zleceń realizowanych w chunkach / status PARTIAL);
    raport podaje też liczbę odrębnych zleceń wykonanych częściowo.
(d) ZAMKNIĘTE TRANSAKCJE — pozycje w pełni zamknięte w okresie:
    round-trip, tj. SELL domykający pozycję (FIFO, ledger.full_close_events)
    do zera. Częściowa redukcja pozycji NIE jest zamkniętą transakcją.

Audyt v6 (pkt 5): rzeczywisty PnL 24h/7d/30d ze snapshotów equity,
ROI od początku, gotówka łączna, ekspozycja ważona kapitałem, benchmarki
(definicje benchmarks.py / verify_edge_v5), Sharpe/Sortino/Profit Factor
oraz ranking WSZYSTKICH portfeli. Brak danych = jawny komunikat
„brak danych", nigdy zero udające wynik.

BLOKADA PUBLIKACJI (pkt 4, część raportowa): gdy wycena któregokolwiek
portfela jest niekompletna (broker.equity: complete=False / missing),
zbiorczy wynik NIE jest publikowany jako liczba — raport pisze
„WYNIK ZBIORCZY NIEKOMPLETNY — brak cen: <symbole>" w miejscu wyniku.
"""
import os
from datetime import datetime

import numpy as np

import benchmarks
import config
import db
import evolution
import ledger

_EPS = 1e-9
BENCHMARK_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]  # jak verify_edge_v5


def _pf_stats(conn, prices):
    """Statystyki portfeli z wyceną brokera — bez podstawiania avg_price za
    brakującą cenę (Etap 1.2); niekompletna wycena jest jawnie oznaczona
    (flagi valuation_complete / valuation_missing z broker.equity)."""
    from broker import PaperBroker
    broker = PaperBroker(conn)
    rows = []
    for pf in conn.execute("SELECT * FROM portfolios").fetchall():
        val = broker.equity(pf["id"], prices)
        eq = val["equity"]
        pos = conn.execute(
            "SELECT symbol, qty FROM positions WHERE portfolio_id=? AND qty>0",
            (pf["id"],)).fetchall()
        invested = sum(p["qty"] * prices[p["symbol"]] for p in pos
                       if prices.get(p["symbol"]))
        # Audyt v6 integracja: broker.equity zwraca equity=None przy
        # niekompletnej wycenie (pkt 4) — pnl/pnl_pct też None, raport
        # publikuje wtedy blokadę zamiast liczby (sekcje 1/3/23/26).
        rows.append({"id": pf["id"], "name": pf["name"], "kind": pf["kind"],
                     "equity": eq, "cash": pf["cash"],
                     "initial_capital": pf["initial_capital"],
                     "invested": invested,
                     "pnl": (eq - pf["initial_capital"]) if eq is not None else None,
                     "pnl_pct": ((eq / pf["initial_capital"] - 1) * 100
                                 if eq is not None and pf["initial_capital"] else 0),
                     "exposure": invested / eq if eq else 0,
                     "valuation_complete": val["complete"],
                     "valuation_missing": val["missing"]})
    return rows


# ------------------------------------------------------------ pkt 2: liczniki
def activity_counts(conn, since_ts, until_ts=None):
    """Liczniki aktywności z okresu [since_ts, until_ts] wg definicji
    z nagłówka modułu (Audyt v6, pkt 2). Zwraca dict:
    decisions, decisions_buy_sell, decisions_hold, orders, executions,
    partial_fills, partially_filled_orders, closed_transactions."""
    def _period(col):
        sql = f"{col}>=?"
        args = [since_ts]
        if until_ts is not None:
            sql += f" AND {col}<=?"
            args.append(until_ts)
        return sql, tuple(args)

    w, a = _period("ts")
    decisions = conn.execute(f"SELECT COUNT(*) c FROM decisions WHERE {w}", a).fetchone()["c"]
    buy_sell = conn.execute(
        f"SELECT COUNT(*) c FROM decisions WHERE {w} AND action IN ('BUY','SELL')",
        a).fetchone()["c"]
    hold = conn.execute(
        f"SELECT COUNT(*) c FROM decisions WHERE {w} AND action='HOLD'",
        a).fetchone()["c"]
    w, a = _period("created_at")
    orders = conn.execute(f"SELECT COUNT(*) c FROM orders WHERE {w}", a).fetchone()["c"]
    partial_orders = {r["order_id"] for r in conn.execute(
        f"SELECT order_id FROM orders WHERE {w} AND status='PARTIAL'", a)}
    w, a = _period("ts")
    executions = conn.execute(f"SELECT COUNT(*) c FROM trades WHERE {w}", a).fetchone()["c"]
    partial_fills = conn.execute(
        f"SELECT COUNT(*) c FROM trades WHERE {w} AND partial=1", a).fetchone()["c"]
    partial_orders |= {r["order_id"] for r in conn.execute(
        f"SELECT DISTINCT order_id FROM trades WHERE {w} AND partial=1 "
        "AND order_id IS NOT NULL", a)}
    closed = [e for e in ledger.full_close_events(conn)
              if e["ts"] >= since_ts and (until_ts is None or e["ts"] <= until_ts)]
    return {"decisions": decisions, "decisions_buy_sell": buy_sell,
            "decisions_hold": hold, "orders": orders,
            "executions": executions, "partial_fills": partial_fills,
            "partially_filled_orders": len(partial_orders),
            "closed_transactions": len(closed)}


# ------------------------------------------------------------ pkt 5: snapshoty
def aggregate_equity_series(conn):
    """Zbiorcza seria equity: suma equity_snapshots wszystkich portfeli
    per znacznik czasu (snapshoty powstają tylko z kompletnych wycen —
    broker.snapshot_equity, audyt v2 P0-3). Lista (ts, total) rosnąco."""
    rows = conn.execute(
        "SELECT ts, SUM(equity) total FROM equity_snapshots "
        "GROUP BY ts ORDER BY ts").fetchall()
    return [(r["ts"], float(r["total"])) for r in rows]


def snapshot_pnl(conn, horizon_sec, now_ts=None):
    """Rzeczywisty PnL za horyzont ze snapshotów equity: najnowszy
    snapshot zbiorczy minus ostatni snapshot sprzed horyzontu.
    None, gdy brak danych dla horyzontu (raport pisze „brak danych" —
    nigdy zero ani zgadywanie)."""
    now_ts = db.now() if now_ts is None else now_ts
    series = aggregate_equity_series(conn)
    past = [(ts, v) for ts, v in series if ts <= now_ts]
    if not past:
        return None
    latest_ts, latest = past[-1]
    base = [(ts, v) for ts, v in past if ts <= now_ts - horizon_sec]
    if not base:
        return None
    base_ts, base_val = base[-1]
    if base_ts >= latest_ts or base_val <= 0:
        return None
    return {"pnl": latest - base_val,
            "pnl_pct": (latest / base_val - 1.0) * 100.0,
            "baseline_ts": base_ts, "latest_ts": latest_ts,
            "baseline": base_val, "latest": latest}


def benchmarks_for_window(conn, horizon_sec, now_ts=None):
    """Benchmarki NETTO za dokładnie ten sam okres co PnL, definicje
    benchmarks.py (te same co verify_edge_v5): B&H BTC/ETH/SOL osobno,
    portfel EW (BTC/ETH/SOL, rebalans co świecę), SMA(10/30) na BTC,
    gotówka = 0. Brak świec dla horyzontu -> None („brak danych")."""
    now_ts = db.now() if now_ts is None else now_ts
    since = now_ts - horizon_sec
    series = {s: benchmarks._series(conn, s, since) for s in BENCHMARK_SYMBOLS}
    return {"btc": benchmarks._net_ret(series.get("BTCUSDT")),
            "eth": benchmarks._net_ret(series.get("ETHUSDT")),
            "sol": benchmarks._net_ret(series.get("SOLUSDT")),
            "equal_weight": benchmarks._equal_weight_net(series),
            "sma": benchmarks._sma_baseline_return(series.get("BTCUSDT")),
            "cash": 0.0}


def aggregate_metrics(conn):
    """Sharpe/Sortino ze zwrotów zbiorczej serii snapshotów equity
    (annualizacja jak evolution.compute_stats: sqrt(24*365)) oraz
    Profit Factor z W PEŁNI ZAMKNIĘTYCH transakcji (ledger, FIFO).
    Za mała próba / brak danych -> None (raport: „brak danych").
    Min. próba Sharpe/Sortino: 5 zwrotów; PF: min. 1 zamknięta transakcja
    i co najmniej jedna stratna (inaczej PF jest nieskończony/nieokreślony
    dla samych strat raportujemy 0.00 przez wzór)."""
    series = aggregate_equity_series(conn)
    eq = np.array([v for _, v in series], float)
    sharpe = sortino = None
    if len(eq) >= 6:
        rets = np.diff(eq) / np.maximum(eq[:-1], 1e-9)
        if len(rets) >= 5 and np.std(rets) > 0:
            sharpe = float(np.mean(rets) / np.std(rets) * np.sqrt(24 * 365))
            downside = rets[rets < 0]
            if len(downside) and np.std(downside) > 0:
                sortino = float(np.mean(rets) / np.std(downside) * np.sqrt(24 * 365))
    pnls = [e["pnl"] for e in ledger.full_close_events(conn)]
    pf = None
    if pnls:
        gross_profit = sum(p for p in pnls if p > 0)
        gross_loss = abs(sum(p for p in pnls if p < 0))
        if gross_loss > 0:
            pf = gross_profit / gross_loss
        elif gross_profit > 0:
            pf = float("inf")
    return {"sharpe": sharpe, "sortino": sortino, "profit_factor": pf,
            "closed_transactions_total": len(pnls)}


def _fmt_pct(v):
    return "brak danych" if v is None else f"{v * 100:+.2f}%"


def generate_report(conn, prices):
    prices = prices or {}
    now = db.now()
    day_ago = now - 86400
    week_ago = now - 7 * 86400
    stats = _pf_stats(conn, prices)
    main = [s for s in stats if s["kind"] == "main"]
    lab = [s for s in stats if s["kind"] == "lab"]
    # BLOKADA PUBLIKACJI (pkt 4/5): niekompletna wycena choć jednego portfela
    incomplete = [s for s in stats if not s["valuation_complete"]]
    missing_symbols = sorted({sym for s in incomplete
                              for sym in (s["valuation_missing"] or [])})
    blocked = bool(incomplete)
    block_msg = ("WYNIK ZBIORCZY NIEKOMPLETNY — brak cen: "
                 + (", ".join(missing_symbols) if missing_symbols else "?")
                 + f" (portfele: {', '.join(s['id'] for s in incomplete)})")
    trades_today = conn.execute("SELECT * FROM trades WHERE ts>=? ORDER BY ts", (day_ago,)).fetchall()
    fees = sum(t["fee"] for t in trades_today)
    slip = sum(t["slippage"] for t in trades_today)
    all_trades = conn.execute("SELECT * FROM trades").fetchall()
    total_fees = sum(t["fee"] for t in all_trades)
    complete_stats = [s for s in stats if s["valuation_complete"]]
    ranked = sorted(complete_stats, key=lambda s: s["pnl"], reverse=True)
    crash = conn.execute("SELECT * FROM signals WHERE source='crash' ORDER BY ts DESC LIMIT 1").fetchone()
    opps = conn.execute("SELECT * FROM signals WHERE source='opportunity' ORDER BY score DESC LIMIT 5").fetchall()
    manips = conn.execute("SELECT * FROM signals WHERE source='manipulation' AND score>50 ORDER BY score DESC LIMIT 5").fetchall()
    incidents = conn.execute("SELECT COUNT(*) c FROM audit_log WHERE kind='incident'").fetchone()["c"]
    audits_ok = conn.execute("SELECT COUNT(*) c FROM audit_log WHERE kind='audit' AND ok=1").fetchone()["c"]
    audits_all = conn.execute("SELECT COUNT(*) c FROM audit_log WHERE kind='audit'").fetchone()["c"]
    cf = evolution_ok = conn.execute("SELECT COUNT(*) c FROM experiments WHERE evaluated=1").fetchone()["c"]
    errors = counterfactual_errors(conn)
    news_rows = conn.execute("SELECT COUNT(*) c FROM news").fetchone()["c"]
    best_trades = sorted(trades_today, key=lambda t: t["gross"], reverse=True)[:5]
    worst_trades = sorted(trades_today, key=lambda t: t["gross"])[:5]

    L = []
    L.append("KAROL QUANT AI — RAPORT DZIENNY")
    L.append(f"Data: {datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M')} (czas lokalny serwera)")
    L.append("Tryb: PAPER TRADING — kapitał wyłącznie symulacyjny.")
    L.append("")
    L.append("1. Łączna wartość portfeli:")
    for s in main:
        if s["valuation_complete"]:
            L.append(f"   - {s['name']}: {s['equity']:.2f} USD")
        else:
            L.append(f"   - {s['name']}: brak wyceny — wycena niekompletna "
                     f"(brak cen: {', '.join(s['valuation_missing'] or [])})")
    lab_incomplete = [s for s in lab if not s["valuation_complete"]]
    if lab_incomplete:
        L.append(f"   - LAB ({len(lab)} wariantów) łącznie: wycena niekompletna "
                 f"({len(lab_incomplete)} portfeli bez kompletu cen) — suma niepublikowana")
    else:
        L.append(f"   - LAB ({len(lab)} wariantów) łącznie: {sum(s['equity'] for s in lab):.2f} USD")
    L.append(f"2. Wynik dzienny (wykonania z 24h): {len(trades_today)} wykonań "
             f"(wiersze trades — fille, nie zamknięte transakcje), "
             f"obrót {sum(t['gross'] for t in trades_today):.2f} USD")
    if blocked:
        L.append(f"3. Wynik od początku (wszystkie portfele): {block_msg}")
    else:
        total_pnl = sum(s['pnl'] for s in stats)
        L.append(f"3. Wynik od początku (wszystkie portfele): {total_pnl:.2f} USD")
    week_exec = conn.execute("SELECT COUNT(*) c FROM trades WHERE ts>=?", (week_ago,)).fetchone()["c"]
    L.append(f"4. Wynik tygodniowy/miesięczny: wykonań w tygodniu: {week_exec}; "
             f"miesiąc = od początku działania systemu (brak dłuższego horyzontu).")
    if ranked:
        L.append(f"5. Najlepsza strategia: {ranked[0]['name']} ({ranked[0]['id']}): {ranked[0]['pnl']:.2f} USD")
        L.append(f"6. Najgorsza strategia: {ranked[-1]['name']} ({ranked[-1]['id']}): {ranked[-1]['pnl']:.2f} USD")
    else:
        L.append("5. Najlepsza strategia: brak danych (brak kompletnej wyceny)")
        L.append("6. Najgorsza strategia: brak danych (brak kompletnej wyceny)")
    L.append("7. Pięć największych wykonań dnia (wg obrotu):")
    for t in best_trades:
        L.append(f"   - {t['portfolio_id']} {t['side']} {t['symbol']} {t['qty']:.5f} @ {t['price']:.2f} (fee {t['fee']:.2f})")
    if not best_trades:
        L.append("   - brak")
    L.append("8. Pięć najmniejszych wykonań dnia:")
    for t in worst_trades:
        L.append(f"   - {t['portfolio_id']} {t['side']} {t['symbol']} {t['qty']:.5f} @ {t['price']:.2f} (fee {t['fee']:.2f})")
    if not worst_trades:
        L.append("   - brak")
    max_dd = 0.0
    for pf in stats:
        st = evolution.compute_stats(conn, pf["id"])
        max_dd = max(max_dd, st["max_drawdown"])
    L.append(f"9. Maksymalne obsunięcie kapitału (snapshoty equity): {max_dd*100:.2f}%")
    L.append(f"10. Łączne prowizje: dziś {fees:.2f} USD; od początku {total_fees:.2f} USD")
    L.append(f"11. Koszt poślizgu: dziś {slip:.2f} USD")
    # ekspozycja WAŻONA KAPITAŁEM (pkt 5): suma zainwestowana / suma equity
    # portfeli z kompletną wyceną — NIE średnia arytmetyczna portfeli.
    tot_eq = sum(s["equity"] for s in complete_stats)
    tot_inv = sum(s["invested"] for s in complete_stats)
    if tot_eq > 0:
        L.append(f"12. Aktualna ekspozycja (ważona kapitałem): {tot_inv / tot_eq * 100:.1f}%")
    else:
        L.append("12. Aktualna ekspozycja (ważona kapitałem): brak danych")
    if crash:
        import json as _j
        payload = _j.loads(crash["payload"])
        L.append(f"13. Poziom ryzyka (Crash Risk): {payload['score']}/100 — {payload['band']}")
    else:
        L.append("13. Poziom ryzyka: brak danych w tym okresie")
    L.append("14. Najciekawsze wykryte okazje (Opportunity Score):")
    for o in opps:
        L.append(f"   - {o['symbol']}: {o['score']}/100")
    if not opps:
        L.append("   - brak")
    L.append("15. Wykryte zagrożenia (Manipulation Risk > 50):")
    for m in manips:
        L.append(f"   - {m['symbol']}: {m['score']}/100")
    if not manips:
        L.append("   - brak istotnych")
    L.append(f"16. Błędy AI / incydenty audytora: {incidents} incydentów; "
             f"najdroższe typy błędów (counterfactual): {errors}")
    L.append(f"17. Czego system nauczył się dzisiaj: oceniono {cf} eksperymentów counterfactual/news; "
             f"w bazie {news_rows} wiadomości; wagi agentów aktualizowane z głosów OOS.")
    L.append("18. Hipotezy zweryfikowane: patrz experiments (scenariusze alternatywne po horyzontach).")
    improved = [s for s in ranked if s["pnl"] > 0][:3]
    L.append(f"19. Modele/strategie z dodatnim wynikiem: {[s['id'] for s in improved] or 'brak'}")
    L.append(f"20. Stan techniczny: audyty OK {audits_ok}/{audits_all}; dane Binance/Yahoo/CoinGecko; "
             f"backup SQLite wykonywany w diagnostyce.")

    # ------------------------------------------------ Audyt v6, pkt 2
    counts = activity_counts(conn, day_ago, now)
    L.append("21. Aktywność ostatnich 24h — rozdzielone pojęcia (Audyt v6, pkt 2):")
    L.append(f"   - Decyzje (wiersze decisions z okresu; wszystkie zapisane decyzje, "
             f"w tym HOLD/ABSTAIN): {counts['decisions']} "
             f"(w tym BUY/SELL: {counts['decisions_buy_sell']}, HOLD: {counts['decisions_hold']})")
    L.append(f"   - Zlecenia (wiersze orders utworzone w okresie): {counts['orders']}")
    L.append(f"   - Wykonania (wiersze trades — fille brokera; NIE są to zamknięte "
             f"transakcje): {counts['executions']}")
    L.append(f"   - Częściowe wykonania (wykonania z flagą partial): {counts['partial_fills']}; "
             f"zlecenia wykonane częściowo: {counts['partially_filled_orders']}")
    L.append(f"   - Zamknięte transakcje (round-trip: SELL domykający pozycję do zera, "
             f"FIFO): {counts['closed_transactions']}")

    # ------------------------------------------------ Audyt v6, pkt 5
    L.append("22. Rzeczywisty PnL ze snapshotów equity (zbiorczo, wszystkie portfele):")
    for label, horizon in (("24h", 86400), ("7d", 7 * 86400), ("30d", 30 * 86400)):
        res = snapshot_pnl(conn, horizon, now)
        if res is None:
            L.append(f"   - PnL {label} (snapshoty equity): brak danych "
                     f"(brak snapshotów dla tego horyzontu)")
        else:
            L.append(f"   - PnL {label} (snapshoty equity): {res['pnl']:+.2f} USD "
                     f"({res['pnl_pct']:+.2f}%)")
    total_initial = sum(s["initial_capital"] for s in stats)
    total_cash = sum(s["cash"] for s in stats)
    L.append("23. Kapitał, gotówka i ekspozycja (Audyt v6, pkt 5):")
    if blocked:
        L.append(f"   - ROI od początku: {block_msg}")
    elif total_initial > 0:
        total_pnl = sum(s['pnl'] for s in stats)
        L.append(f"   - ROI od początku: {total_pnl / total_initial * 100:+.2f}% "
                 f"(PnL {total_pnl:+.2f} USD / kapitał początkowy {total_initial:.2f} USD)")
    else:
        L.append("   - ROI od początku: brak danych")
    L.append(f"   - Gotówka łączna: {total_cash:.2f} USD")
    if tot_eq > 0:
        L.append(f"   - Ekspozycja łączna (ważona kapitałem): {tot_inv / tot_eq * 100:.1f}%")
    else:
        L.append("   - Ekspozycja łączna (ważona kapitałem): brak danych")
    L.append("24. Benchmarki za ten sam okres co PnL (netto po kosztach, "
             "definicje benchmarks.py / verify_edge_v5):")
    for label, horizon in (("24h", 86400), ("7d", 7 * 86400), ("30d", 30 * 86400)):
        b = benchmarks_for_window(conn, horizon, now)
        L.append(f"   - {label}: B&H BTC: {_fmt_pct(b['btc'])}; B&H ETH: {_fmt_pct(b['eth'])}; "
                 f"B&H SOL: {_fmt_pct(b['sol'])}; portfel EW: {_fmt_pct(b['equal_weight'])}; "
                 f"SMA BTC: {_fmt_pct(b['sma'])}; gotówka: {_fmt_pct(b['cash'])}")
    metrics = aggregate_metrics(conn)
    L.append("25. Metryki zbiorcze (Audyt v6, pkt 5):")
    L.append("   - Sharpe (snapshoty equity): "
             + (f"{metrics['sharpe']:.3f}" if metrics["sharpe"] is not None
                else "brak danych (za mała próba snapshotów)"))
    L.append("   - Sortino (snapshoty equity): "
             + (f"{metrics['sortino']:.3f}" if metrics["sortino"] is not None
                else "brak danych (za mała próba snapshotów)"))
    pf_val = metrics["profit_factor"]
    if pf_val is None:
        L.append("   - Profit Factor (zamknięte transakcje): brak danych "
                 "(brak zamkniętych transakcji)")
    elif pf_val == float("inf"):
        L.append("   - Profit Factor (zamknięte transakcje): inf "
                 "(brak stratnych zamkniętych transakcji)")
    else:
        L.append(f"   - Profit Factor (zamknięte transakcje): {pf_val:.2f}")
    L.append(f"26. RANKING WSZYSTKICH PORTFELI ({len(stats)}; sortowanie po PnL malejąco):")
    place = 0
    for s in ranked:
        place += 1
        L.append(f"   #{place} {s['name']} ({s['id']}): {s['pnl']:+.2f} USD ({s['pnl_pct']:+.2f}%)")
    for s in sorted(incomplete, key=lambda x: x["id"]):
        place += 1
        L.append(f"   #{place} {s['name']} ({s['id']}): brak wyceny — wycena niekompletna "
                 f"(brak cen: {', '.join(s['valuation_missing'] or [])})")
    text = "\n".join(L)
    os.makedirs(config.REPORTS_DIR, exist_ok=True)
    path = os.path.join(config.REPORTS_DIR,
                        f"raport_{datetime.fromtimestamp(now).strftime('%Y-%m-%d_%H%M')}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path, text


def counterfactual_errors(conn):
    rows = conn.execute(
        "SELECT scenario, AVG(result_pct) a FROM experiments WHERE evaluated=1 "
        "GROUP BY scenario ORDER BY a ASC LIMIT 3").fetchall()
    return ", ".join(f"{r['scenario']}: {r['a']:.2f}%" for r in rows) or "brak ocenionych"
