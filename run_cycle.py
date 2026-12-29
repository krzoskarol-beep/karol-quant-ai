"""Runner pełnego cyklu KAROL QUANT AI (paper trading).

Jeden cykl: pobierz dane RAZ (Market Data Engine) -> analizy (okazje, manipulacje,
crash, global intel, news) -> konsensus agentów -> Capital Protection ->
decyzje 12 portfeli głównych + 100 wariantów labu -> ewaluacja eksperymentów ->
audytor -> diagnostyka -> zapis stanu (SQLite, odporny na restart).

Użycie: python3 run_cycle.py [--skip-news] [--lab-only]
"""
import argparse
import json
import sys
import time

import analytics
import agents
import auditor
import config
import copy_trading
import counterfactual
import db
import indicators
import market_data
import news_engine
import portfolios
import protection
import strategies
from broker import PaperBroker


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-news", action="store_true")
    ap.add_argument("--lab-only", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    try:
        import logconfig
        logconfig.setup()
    except Exception:
        pass
    conn = db.connect()
    db.init_db(conn)
    n_main = portfolios.ensure_main_portfolios(conn)
    n_lab = strategies.ensure_lab(conn)
    broker = PaperBroker(conn)

    # 1) DANE — jedno pobranie per instrument (współdzielone przez wszystko)
    raw = market_data.refresh_crypto(conn)
    macro_raw = market_data.refresh_macro(conn)
    market = {s: indicators.add_indicators(d) for s, d in raw.items() if d is not None and len(d)}
    macro = {s: indicators.add_indicators(d) if d is not None and len(d) > 60 else d
             for s, d in macro_raw.items()}
    prices = market_data.latest_prices(conn)
    # 1b) WERYFIKACJA CEN (poprawka 2026-12-29, pkt 4): świeżość + zgodność
    # z niezależnym feedem. Symbole, które nie przejdą, są WYŁĄCZONE z handlu
    # w tym cyklu (fail-closed); incydent trafia do audit_log.
    validation = market_data.validate_prices(conn)
    bad_symbols = {s for s, v in validation.items() if not v["ok"]}
    if bad_symbols:
        db.log_audit(conn, "incident", False,
                     {"kind": "price_validation_failed",
                      "symbols": {s: validation[s]["problems"] for s in bad_symbols}})
        print(f"CENY: fail-closed dla {sorted(bad_symbols)} "
              f"({[validation[s]['problems'] for s in sorted(bad_symbols)]})")
    trade_market = {s: d for s, d in market.items() if s not in bad_symbols}
    stable = market_data.fetch_stablecoin_share()

    # 2) KONTEKST per symbol: depth, funding, sentyment, model ML, książka zleceń
    import execution_engine
    context = {}
    depths = {}
    for sym in config.CRYPTO_SYMBOLS:
        try:
            depths[sym] = market_data.fetch_depth(sym)
        except Exception:
            depths[sym] = {}
        foi = market_data.fetch_funding_oi(sym)
        book = None
        try:
            book = execution_engine.fetch_book(
                config.DEFAULT_EXECUTION_EXCHANGE, sym, limit=50)
        except Exception as e:
            print(f"order book {sym} niedostępny: {e} (fallback legacy)")
        context[sym] = {"depth": depths[sym], "book": book,
                        "funding_rate": foi["funding_rate"], "funding": foi}
    news_stats = {"count": 0, "mean_sentiment": 0.0}
    if not args.skip_news:
        news_engine.fetch_feeds(conn, prices)
        news_stats = news_engine.aggregate_sentiment(conn)
    ml_model = strategies.train_ml_model(market.get("BTCUSDT"))
    context["ml_model"] = ml_model
    # Etap 7 audytu: silnik ML — trening kandydatów przy nowych danych
    # (throttle w środku) + predykcje championa per symbol (z ABSTAIN)
    try:
        import ml_engine
        ml_report = ml_engine.train_candidates(conn, raw)
        if ml_report.get("trained"):
            print(f"ML trening: {ml_report.get('challenger')} "
                  f"promoted={ml_report.get('promoted')}")
        ml_engine.rollback(conn)
        for sym in config.CRYPTO_SYMBOLS:
            pred = ml_engine.predict_for_symbol(conn, raw.get(sym))
            context[sym]["ml_prediction"] = pred
            if pred.get("p_up") is not None:
                context[sym]["ml_p"] = pred["p_up"]
    except Exception as e:
        print(f"ML engine błąd: {e}")
    for sym in config.CRYPTO_SYMBOLS:
        context[sym]["sentiment"] = news_stats["mean_sentiment"]

    # 3) ANALIZY
    known_symbols = market_data.fetch_exchange_info_symbols() if False else None
    opp, manip = {}, {}
    for sym, df in market.items():
        o = analytics.opportunity_score(conn, sym, df, depths.get(sym),
                                        context[sym].get("funding"), known_symbols)
        m = analytics.manipulation_risk(conn, sym, df, depths.get(sym))
        if o: opp[sym] = o["score"]
        if m: manip[sym] = m["score"]
    crash_score, crash_band_name, crash_payload = analytics.crash_risk(
        conn, market, depths, stable.get("stablecoin_share_pct") if stable else None, None)
    crash_actions = analytics.CRASH_ACTIONS[crash_band_name]
    gmi = analytics.global_intelligence(conn, market, macro, stable)
    for sym in config.CRYPTO_SYMBOLS:
        context[sym].update({"manipulation_score": manip.get(sym, 0),
                             "crash_band": crash_band_name,
                             "regime": gmi["regime"], "vix": gmi.get("vix")})

    # 3b) COPY TRADING (Etap 5): odświeżenie źródeł co >=6h + sygnały kopiowania
    last_copy = conn.execute(
        "SELECT MAX(ts) m FROM audit_log WHERE kind='copy_trading'").fetchone()["m"]
    if not last_copy or db.now() - last_copy > 6 * 3600:
        copy_status = copy_trading.refresh_all(conn)
        print(f"copy trading refresh: {copy_status}")
    for sym in config.CRYPTO_SYMBOLS:
        context[sym]["copy_signal"] = copy_trading.copy_signal_for_symbol(conn, sym)

    # 3c) WHALE TRACKING (Etap 6): odświeżenie źródeł blockchain co >=1h
    try:
        import whale
        last_whale = conn.execute(
            "SELECT MAX(ts) m FROM audit_log WHERE kind='whale_tracking'").fetchone()["m"]
        if not last_whale or db.now() - last_whale > 3600:
            whale_status = whale.refresh_whale_events(conn)
            print(f"whale tracking refresh: {whale_status}")
        for sym in config.CRYPTO_SYMBOLS:
            context[sym]["whale_signal"] = whale.whale_signal_for_symbol(conn, sym)
    except Exception as e:
        print(f"whale tracking błąd: {e}")

    # 4) KONSENSUS AGENTÓW dla KAŻDEGO instrumentu (Etap 8) — głosy z decision_id
    # i uzasadnieniami w bazie; weto Risk Managera egzekwowane w brokerze.
    import broker as broker_mod
    broker_mod.set_veto_fn(agents.broker_veto_fn)
    consensus_by_symbol = {}
    for sym in config.CRYPTO_SYMBOLS:
        agents.refresh_veto_state(conn, sym, context[sym])
        act, conf, votes, meta = agents.consensus(
            conn, sym, market.get(sym), context[sym])
        consensus_by_symbol[sym] = (act, conf)
        context[sym]["agent_consensus"] = {
            "action": act, "confidence": conf, "conflict": meta["conflict"],
            "vote_rows": [v.get("row_id") for v in votes]}
    consensus_action, consensus_conf = consensus_by_symbol.get(
        "BTCUSDT", ("HOLD", 0.0))
    evaluated_votes = agents.evaluate_votes(conn, prices)

    # 5) PORTFELE GŁÓWNE + CAPITAL PROTECTION
    summary = {"main_ops": {}, "lab_ops": 0, "protection_triggered": []}
    if not args.lab_only:
        for pid, name, *_ in portfolios.MAIN_PORTFOLIOS:
            if pid == "main_copy":
                continue  # main_copy prowadzi run_copy_cycle (Etap 5), nie sygnały CPY
            pf = broker.get_portfolio(pid)
            eq = broker.equity(pid, prices)["equity"]
            prot = protection.update(
                conn, pid, eq, pf["initial_capital"], variant="C",
                ctx={"volatility": float(market["BTCUSDT"]["volatility"].iloc[-1] or 0)
                     if "BTCUSDT" in market else 0.01,
                     "crash_score": crash_score})
            if prot["triggered"]:
                for pos in broker.positions(pid):  # zamknięcie cyklu (rozdz. 25)
                    if pos["symbol"] in bad_symbols:
                        continue  # fail-closed: brak handlu na niezweryfikowanej cenie
                    broker.execute(pid, pos["symbol"], "SELL",
                                   price=prices.get(pos["symbol"]), reason="capital_protection")
                summary["protection_triggered"].append(pid)
                continue
            allow = crash_actions["allow_buys"]
            ops = portfolios.run_portfolio_decisions(conn, broker, pid, trade_market, context,
                                                     allow_buys=allow)
            summary["main_ops"][pid] = ops
            for op in ops:
                if op.get("op") in ("BUY", "SELL"):
                    did = db.new_decision_id()
                    counterfactual.register_for_decision(
                        conn, did, pid, op["symbol"], op["op"],
                        prices.get(op["symbol"], 0))

    # 5b) COPY: papierowe kopiowanie top inwestorów do main_copy
    if not args.lab_only:
        try:
            pf_c = broker.get_portfolio("main_copy")
            eq_c = broker.equity("main_copy", prices)["equity"]
            prot_c = protection.update(
                conn, "main_copy", eq_c, pf_c["initial_capital"], variant="C",
                ctx={"crash_score": crash_score})
            if prot_c["triggered"]:
                for pos in broker.positions("main_copy"):
                    if pos["symbol"] in bad_symbols:
                        continue  # fail-closed jak wyżej
                    broker.execute("main_copy", pos["symbol"], "SELL",
                                   price=prices.get(pos["symbol"]),
                                   reason="capital_protection")
                summary["protection_triggered"].append("main_copy")
            else:
                summary["copy_ops"] = copy_trading.run_copy_cycle(conn, broker, prices)
            broker.snapshot_equity("main_copy", prices)
        except Exception as e:
            summary["copy_ops"] = []
            print(f"copy cycle błąd: {e}")

    # 5c) UNIVERSE (Etap 9): odświeżenie top100 par + akcji co >=12h
    try:
        import universe
        last_uni = conn.execute(
            "SELECT MAX(ts) m FROM audit_log WHERE kind='universe_refresh'").fetchone()["m"]
        if not last_uni or db.now() - last_uni > config.UNIVERSE_REFRESH_SEC:
            uni = universe.refresh_universe(conn)
            eq = universe.refresh_equities(conn)
            print(f"universe refresh: {uni}; equities ok: "
                  f"{sum(1 for v in eq.values() if isinstance(v, int))}/{len(eq)}")
    except Exception as e:
        print(f"universe refresh błąd: {e}")

    # 6) LAB — 100 wariantów na tych samych danych (zero dodatkowych pobrań)
    lab_pids = [r["id"] for r in conn.execute(
        "SELECT id FROM portfolios WHERE kind='lab'").fetchall()]
    for pid in lab_pids:
        ops = portfolios.run_portfolio_decisions(conn, broker, pid, trade_market, context,
                                                 allow_buys=crash_actions["allow_buys"])
        summary["lab_ops"] += len(ops)

    # 7) EKSPERYMENTY: ewaluacja dojrzałych counterfactual + news impact
    cf_done = counterfactual.evaluate_due(conn, prices)
    ni_done = news_engine.evaluate_news_impacts(conn, prices)

    # 8) AUDYTOR + DIAGNOSTYKA
    audit = auditor.run_audit(conn, prices)
    diag = auditor.diagnostics(conn)

    out = {
        "cycle_seconds": round(time.time() - t0, 1),
        "main_portfolios": n_main, "lab_variants": n_lab,
        "prices": prices, "crash": {"score": crash_score, "band": crash_band_name},
        "regime": gmi["regime"], "consensus_btc": [consensus_action, consensus_conf],
        "news": news_stats, "opportunities": opp, "manipulation": manip,
        "counterfactual_evaluated": cf_done, "news_impacts_evaluated": ni_done,
        "audit_all_ok": audit["all_ok"], "audit_incidents": audit["incidents"],
        "diagnostics_ok": diag["ok"],
        "market_data": market_data.stats(),
        "summary": summary,
    }
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
