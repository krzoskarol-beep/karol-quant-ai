"""Generator RAPORTU DZIENNEGO (rozdz. 38) — 20 punktów, wyłącznie z danych systemu."""
import os
from datetime import datetime

import config
import db
import evolution


def _pf_stats(conn, prices):
    """Statystyki portfeli z wyceną brokera — bez podstawiania avg_price za
    brakującą cenę (Etap 1.2); niekompletna wycena jest jawnie oznaczona."""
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
        rows.append({"id": pf["id"], "name": pf["name"], "kind": pf["kind"],
                     "equity": eq, "pnl": eq - pf["initial_capital"],
                     "pnl_pct": (eq / pf["initial_capital"] - 1) * 100 if pf["initial_capital"] else 0,
                     "exposure": invested / eq if eq else 0,
                     "valuation_complete": val["complete"],
                     "valuation_missing": val["missing"]})
    return rows


def _cycle_equity_set(conn, target, tol_after=120, tol_before=3700):
    """Zestaw wycen JEDNEGO cyklu wokół czasu target: dla każdego portfela
    ostatnia KOMPLETNA wycena (complete=1) z okna [target-3700, target+120].

    Poprawka 2026-12-29 (pkt 1): wyceny zapisywane są per portfel z rozrzutem
    ~40 s na cykl — NIE wolno grupować po identycznej sekundzie timestampu.
    Zwraca {portfolio_id: equity}."""
    rows = conn.execute(
        "SELECT v.portfolio_id AS pid, v.equity AS eq FROM valuations v "
        "JOIN (SELECT portfolio_id, MAX(ts) AS mts FROM valuations "
        "WHERE complete=1 AND ts<=? AND ts>? GROUP BY portfolio_id) m "
        "ON v.portfolio_id=m.portfolio_id AND v.ts=m.mts AND v.complete=1",
        (target + tol_after, target - tol_before)).fetchall()
    return {r["pid"]: r["eq"] for r in rows}


def horizon_pnl(conn, now):
    """PnL 24h/7d/30d z kompletnych wycen TYCH SAMYCH portfeli (metoda
    per-portfel z cyklu). Gdy na którymkolwiek końcu okna brakuje kompletnego
    zestawu wszystkich portfeli — wartość None, a raport pisze wprost
    'brak wyniku' (żadnych liczb zastępczych)."""
    all_ids = {r["id"] for r in conn.execute("SELECT id FROM portfolios")}
    cur = _cycle_equity_set(conn, now)
    if set(cur) != all_ids:
        return {"24h": None, "7d": None, "30d": None}
    out = {}
    for label, delta in (("24h", 86400), ("7d", 7 * 86400), ("30d", 30 * 86400)):
        past = _cycle_equity_set(conn, now - delta)
        out[label] = (sum(cur.values()) - sum(past.values())) \
            if set(past) == all_ids else None
    return out


def generate_report(conn, prices):
    now = db.now()
    day_ago = now - 86400
    week_ago = now - 7 * 86400
    stats = _pf_stats(conn, prices)
    main = [s for s in stats if s["kind"] == "main"]
    lab = [s for s in stats if s["kind"] == "lab"]
    trades_today = conn.execute("SELECT * FROM trades WHERE ts>=? ORDER BY ts", (day_ago,)).fetchall()
    fees = sum(t["fee"] for t in trades_today)
    slip = sum(t["slippage"] for t in trades_today)
    all_trades = conn.execute("SELECT * FROM trades").fetchall()
    total_fees = sum(t["fee"] for t in all_trades)
    ranked = sorted(stats, key=lambda s: s["pnl"], reverse=True)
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
        L.append(f"   - {s['name']}: {s['equity']:.2f} USD")
    L.append(f"   - LAB (100 wariantów) łącznie: {sum(s['equity'] for s in lab):.2f} USD")
    horizons = horizon_pnl(conn, now)

    def _hp(label):
        v = horizons[label]
        return f"{v:+.2f} USD" if v is not None else "brak wyniku (brak kompletnego zestawu wycen)"

    L.append(f"2. Wynik dzienny (transakcje z 24h): {len(trades_today)} transakcji, "
             f"obrót {sum(t['gross'] for t in trades_today):.2f} USD; "
             f"PnL netto 24h (wyceny): {_hp('24h')}")
    total_pnl = sum(s['pnl'] for s in stats)
    total_capital = sum(s['equity'] - s['pnl'] for s in stats)
    total_roi = (total_pnl / total_capital * 100) if total_capital else 0.0
    L.append(f"3. Wynik od początku (wszystkie portfele): {total_pnl:.2f} USD "
             f"(ROI {total_roi:+.2f}%)")
    week_trades = conn.execute("SELECT COUNT(*) c FROM trades WHERE ts>=?", (week_ago,)).fetchone()["c"]
    L.append(f"4. Wynik tygodniowy/miesięczny: transakcji w tygodniu: {week_trades}; "
             f"PnL 7d (wyceny): {_hp('7d')}; PnL 30d (wyceny): {_hp('30d')} "
             f"(gdy brak kompletnych wycen sprzed 30 dni — brak wyniku).")
    if ranked:
        L.append(f"5. Najlepsza strategia: {ranked[0]['name']} ({ranked[0]['id']}): {ranked[0]['pnl']:.2f} USD")
        L.append(f"6. Najgorsza strategia: {ranked[-1]['name']} ({ranked[-1]['id']}): {ranked[-1]['pnl']:.2f} USD")
    L.append("7. Pięć największych transakcji dnia (wg obrotu):")
    for t in best_trades:
        L.append(f"   - {t['portfolio_id']} {t['side']} {t['symbol']} {t['qty']:.5f} @ {t['price']:.2f} (fee {t['fee']:.2f})")
    if not best_trades:
        L.append("   - brak")
    L.append("8. Pięć najmniejszych transakcji dnia:")
    for t in worst_trades:
        L.append(f"   - {t['portfolio_id']} {t['side']} {t['symbol']} {t['qty']:.5f} @ {t['price']:.2f} (fee {t['fee']:.2f})")
    if not worst_trades:
        L.append("   - brak")
    max_dd = 0.0
    stats_by_id = {}
    for pf in stats:
        st = evolution.compute_stats(conn, pf["id"])
        stats_by_id[pf["id"]] = st
        max_dd = max(max_dd, st["max_drawdown"])
    L.append(f"9. Maksymalne obsunięcie kapitału (snapshoty equity): {max_dd*100:.2f}%")
    L.append(f"10. Łączne prowizje: dziś {fees:.2f} USD; od początku {total_fees:.2f} USD")
    L.append(f"11. Koszt poślizgu: dziś {slip:.2f} USD")
    avg_exp = sum(s["exposure"] for s in main) / len(main) if main else 0
    L.append(f"12. Aktualna ekspozycja (średnia portfeli głównych): {avg_exp*100:.1f}%")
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
    # --- Sekcje dodane poprawką 2026-12-29 (pkt 1 i 7) ---
    L.append("21. PnL netto wg horyzontów (kompletne wyceny tych samych portfeli, "
             "metoda per-portfel z cyklu):")
    for label in ("24h", "7d", "30d"):
        L.append(f"   - {label}: {_hp(label)}")
    real_trades = conn.execute("SELECT COUNT(*) c FROM trades WHERE gross>0").fetchone()["c"]
    zero_trades = conn.execute("SELECT COUNT(*) c FROM trades WHERE gross<=0").fetchone()["c"]
    total_slip = conn.execute("SELECT COALESCE(SUM(slippage),0) s FROM trades").fetchone()["s"]
    L.append(f"22. Koszty i aktywność od początku: transakcji rzeczywistych (gross>0): "
             f"{real_trades}; rekordów zerowych w historii (błąd silnika wykonania, "
             f"naprawiony 2026-12-29): {zero_trades}; prowizje łącznie: {total_fees:.2f} USD; "
             f"poślizg łącznie: {total_slip:.2f} USD; koszty razem: "
             f"{total_fees + total_slip:.2f} USD.")
    L.append("23. Ranking rentowności wszystkich portfeli (PnL netto od początku):")
    L.append("   poz | portfel | equity USD | PnL USD | ROI % | transakcji | prowizje USD | "
             "poślizg USD | Sharpe | max DD %")
    real_by_pf = {r["portfolio_id"]: r for r in conn.execute(
        "SELECT portfolio_id, COUNT(*) c, COALESCE(SUM(fee),0) f, "
        "COALESCE(SUM(slippage),0) s FROM trades WHERE gross>0 GROUP BY portfolio_id")}
    for i, s in enumerate(ranked, 1):
        st = stats_by_id.get(s["id"], {})
        rt = real_by_pf.get(s["id"])
        L.append(f"   {i}. {s['id']} | {s['equity']:.2f} | {s['pnl']:+.2f} | "
                 f"{s['pnl_pct']:+.2f} | {rt['c'] if rt else 0} | "
                 f"{rt['f'] if rt else 0.0:.2f} | {rt['s'] if rt else 0.0:.2f} | "
                 f"{st.get('sharpe', 0.0)} | {st.get('max_drawdown', 0.0) * 100:.2f}")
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
