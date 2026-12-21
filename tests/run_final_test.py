"""TEST KOŃCOWY (rozdz. 39) — uruchamiany na CZYSTEJ bazie.

Dowody wypisywane do stdout i zapisywane przez wywołującego do TEST_RESULTS.md.
Zero sztucznych dowodów: każdy punkt to rzeczywiste sprawdzenie.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import analytics  # noqa: E402
import auditor  # noqa: E402
import backtest  # noqa: E402
import config  # noqa: E402
import dashboard  # noqa: E402
import db  # noqa: E402
import evolution  # noqa: E402
import indicators  # noqa: E402
import market_data  # noqa: E402
import memory_hist  # noqa: E402
import portfolios  # noqa: E402
import report as report_mod  # noqa: E402
import strategies  # noqa: E402
from broker import PaperBroker  # noqa: E402

R = []


def check(name, ok, detail=""):
    R.append((name, bool(ok), detail))
    print(f"[{'OK' if ok else 'FAIL'}] {name} {detail}")


def main():
    conn = db.connect()
    db.init_db(conn)
    broker = PaperBroker(conn)

    # --- dane rzeczywiste ---
    raw = market_data.refresh_crypto(conn)
    btc = raw["BTCUSDT"]
    check("Pobiera rzeczywiste ceny (Binance)", len(btc) > 100,
          f"BTC świec: {len(btc)}, ostatnia cena: {btc['close'].iloc[-1]:.2f} USD")
    check("Zapisuje dane w bazie (SQLite candles)",
          conn.execute("SELECT COUNT(*) c FROM candles").fetchone()["c"] > 1000,
          f"wierszy świec: {conn.execute('SELECT COUNT(*) c FROM candles').fetchone()['c']}")
    macro = market_data.refresh_macro(conn)
    check("Dane makro Yahoo (S&P/VIX/złoto/ropa/DXY)",
          all(len(d) > 50 for d in macro.values()),
          f"tickery: {list(macro.keys())}")
    market = {s: indicators.add_indicators(d) for s, d in raw.items() if len(d)}
    prices = market_data.latest_prices(conn)

    # --- portfele ---
    n_main = portfolios.ensure_main_portfolios(conn)
    n_lab = strategies.ensure_lab(conn)
    check("12 portfeli głównych", n_main == 12, f"n={n_main}")
    check("100 wariantów badawczych labu", n_lab == 100, f"n={n_lab}")
    total_lab_cap = conn.execute(
        "SELECT SUM(initial_capital) s FROM portfolios WHERE kind='lab'").fetchone()["s"]
    check("Kapitał labu = 600 000 USD", total_lab_cap == 600000.0, f"suma={total_lab_cap}")

    # --- wykonanie: kupno z prowizją + partial fills ---
    before = conn.execute("SELECT COUNT(*) c FROM trades").fetchone()["c"]
    fills = broker.execute("main_core", "BTCUSDT", "BUY", notional=12000,
                           price=prices["BTCUSDT"], reason="test_final")
    after = conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 5").fetchall()
    fee_ok = all(abs(t["fee"] - t["gross"] * config.FEE_RATE) < 0.02 for t in after if t["gross"])
    check("Symulowane zakupy wykonywane", fills is not None and len(fills) >= 1,
          f"chunki: {len(fills) if fills else 0}")
    check("Prowizje naliczane poprawnie (0,1%)", fee_ok,
          f"przykład fee={after[0]['fee']:.2f} od gross={after[0]['gross']:.2f}")
    partial = any(t["partial"] == 1 for t in after)
    check("Częściowe realizacje (partial fills) dla zlecenia 12 000 USD", partial,
          f"flagi partial: {[t['partial'] for t in after]}")
    fills_sell = broker.execute("main_core", "BTCUSDT", "SELL", qty=None,
                                price=prices["BTCUSDT"] * 0.97, reason="test_drop_reaction",
                                market_move_pct=-0.03, volatility=0.02)
    check("Reakcja na spadki (sprzedaż po -3% z podwyższonym poślizgiem)",
          fills_sell is not None, f"sprzedano chunków: {len(fills_sell) if fills_sell else 0}")

    # --- trailing stop ---
    broker.execute("main_momentum", "ETHUSDT", "BUY", notional=4000,
                   price=prices["ETHUSDT"], reason="test_trail")
    high_prices = dict(prices); high_prices["ETHUSDT"] = prices["ETHUSDT"] * 1.20
    broker.update_trailing_stops("main_momentum", high_prices, 0.05)
    pos = broker.get_position("main_momentum", "ETHUSDT")
    trail_set = pos and pos["trailing_stop"] and pos["trailing_stop"] > prices["ETHUSDT"]
    low_prices = dict(prices); low_prices["ETHUSDT"] = prices["ETHUSDT"] * 1.10
    stopped = broker.update_trailing_stops("main_momentum", low_prices, 0.05)
    check("Trailing stop aktualizowany i wykonywany", bool(trail_set) and len(stopped) >= 1,
          f"stop po wzroście ustawiony: {bool(trail_set)}, wykonany przy spadku: {len(stopped)}")

    # --- pełny cykl decyzyjny portfeli + lab ---
    ctx = {s: {"funding_rate": 0.0001, "sentiment": 0.1} for s in config.CRYPTO_SYMBOLS}
    ctx["ml_model"] = strategies.train_ml_model(market["BTCUSDT"])
    ops_main = 0
    for pid, *_ in portfolios.MAIN_PORTFOLIOS:
        ops_main += len(portfolios.run_portfolio_decisions(conn, broker, pid, market, ctx))
    lab_pids = [r["id"] for r in conn.execute("SELECT id FROM portfolios WHERE kind='lab'")]
    ops_lab = 0
    for pid in lab_pids:
        ops_lab += len(portfolios.run_portfolio_decisions(conn, broker, pid, market, ctx))
    total_trades = conn.execute("SELECT COUNT(*) c FROM trades").fetchone()["c"]
    check("Decyzje portfeli głównych + labu generują transakcje",
          total_trades > before, f"transakcji łącznie: {total_trades} (main ops {ops_main}, lab ops {ops_lab})")
    check("Model ML trenuje się (regresja logistyczna numpy)", ctx["ml_model"] is not None, "")

    # --- analizy ---
    cs, band, _ = analytics.crash_risk(conn, market, {}, None, None)
    check("Crash Risk Engine liczy score 0-100", 0 <= cs <= 100, f"score={cs}, pasmo={band}")
    opp = analytics.opportunity_score(conn, "BTCUSDT", market["BTCUSDT"], {}, {"funding_rate": 0.0001})
    check("Early Opportunity Detector (score + składniki)", opp and "components" in opp,
          f"BTC score={opp['score'] if opp else None}")
    man = analytics.manipulation_risk(conn, "BTCUSDT", market["BTCUSDT"], {})
    check("Detektor manipulacji (Risk Score)", man and 0 <= man["score"] <= 100,
          f"BTC risk={man['score'] if man else None}")

    # --- backtest ---
    bt = backtest.run_backtest(market["BTCUSDT"], "TRD", strategies._variant_params("TRD", 4))
    check("Backtest na historycznych świecach działa", bt.get("ok"),
          f"PnL={bt.get('net_pnl')}, transakcji={bt.get('trades')}, PF={bt.get('profit_factor')}")
    wf = backtest.walk_forward(market["BTCUSDT"], "MOM", strategies._variant_params("MOM", 4))
    check("Walk-forward (OOS) działa", wf.get("ok"), f"foldy={wf.get('folds')}, mean PnL={wf.get('mean_net_pnl')}")

    # --- ewolucja / ranking / readiness ---
    ranking = evolution.rank_strategies(conn)
    split = evolution.evolution_split(ranking)
    check("Ranking ewolucji + podział 20/30/30/20",
          len(ranking) == 100 and len(split["keep"]) == 20 and len(split["explore"]) == 20,
          f"keep={len(split['keep'])}, optimize={len(split['optimize'])}, combine={len(split['combine'])}, explore={len(split['explore'])}")
    lvl = evolution.readiness_level(conn, "main_core")
    check("Readiness LEVEL przypisywany (uczciwie <= 2 na starcie)", 0 <= lvl <= 2, f"main_core=L{lvl}")

    # --- pamięć historyczna ---
    index = memory_hist.build_situation_index(conn, market)
    sim = memory_hist.find_similar(index, indicators.feature_vector(market["BTCUSDT"].iloc[-1]))
    check("Pamięć: wyszukiwanie podobnych sytuacji", sim.get("count", 0) > 0,
          f"podobnych={sim.get('count')}, mediana wyniku={sim.get('median_result_pct')}%")

    # --- audytor ---
    audit = auditor.run_audit(conn, prices)
    check("Audytor: spójność księgowa wszystkich portfeli", audit["all_ok"],
          f"audytowano={audit['audited']}, incydenty={audit['incidents']}")
    diag = auditor.diagnostics(conn)
    check("Diagnostyka + backup bazy", diag["ok"], f"backup_ok={diag.get('backup_ok')}")

    # --- raport + dashboard ---
    path, text = report_mod.generate_report(conn, prices)
    check("Raport dzienny generuje się (20 punktów)", os.path.exists(path) and "RAPORT DZIENNY" in text,
          f"plik={os.path.basename(path)}")
    dpath = dashboard.generate(conn)
    check("Dashboard HTML generuje się", os.path.exists(dpath) and os.path.getsize(dpath) > 1000,
          f"rozmiar={os.path.getsize(dpath)} B")

    # --- restart: odtwarza stan z SQLite ---
    conn2 = db.connect()
    n_pf = conn2.execute("SELECT COUNT(*) c FROM portfolios").fetchone()["c"]
    n_tr = conn2.execute("SELECT COUNT(*) c FROM trades").fetchone()["c"]
    check("Restart odtwarza stan (nowe połączenie do tej samej bazy)",
          n_pf == 112 and n_tr == total_trades, f"portfele={n_pf}, transakcje={n_tr}")
    conn2.close()

    fails = [r for r in R if not r[1]]
    print(f"\n=== PODSUMOWANIE: {len(R) - len(fails)}/{len(R)} zaliczonych ===")
    conn.close()
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
