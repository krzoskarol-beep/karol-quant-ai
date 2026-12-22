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


def close_all_for_protection(broker, pid, prices, reason="capital_protection"):
    """Zamyka wszystkie pozycje portfela na Capital Protection (audyt v3,
    P0-1): zamknięcie jest zgłaszane TYLKO po faktycznych fillach i
    faktycznym zniknięciu/zmniejszeniu pozycji. Zwraca:
    'closed' (wszystkie pozycje zamknięte), 'partial' (coś zamknięto, ale
    reszta pozycji zostaje), 'failed' (żaden fill), 'no_positions'."""
    positions = broker.positions(pid)
    if not positions:
        return "no_positions"
    closed_any = False
    all_closed = True
    for pos in positions:
        before = pos["qty"]
        fills = broker.execute(pid, pos["symbol"], "SELL",
                               price=prices.get(pos["symbol"]), reason=reason)
        after_pos = broker.get_position(pid, pos["symbol"])
        after = after_pos["qty"] if after_pos else 0.0
        if fills and after < before:
            closed_any = True
            if after > 0:
                all_closed = False
        else:
            all_closed = False
    if all_closed:
        return "closed"
    return "partial" if closed_any else "failed"


# --- Audyt v3 (P10): równoległe pobieranie kontekstu per symbol ---------
# Osobne funkcje pomocnicze (izolowany diff): pobieranie sieciowe
# (depth/funding/książka) leci równolegle <=8 wątków, executor.map
# zachowuje kolejność symboli, a błędy są izolowane per symbol
# (depth -> {}, książka -> None), dokładnie jak w wersji sekwencyjnej.
def _fetch_symbol_context(sym):
    import execution_engine
    try:
        depth = market_data.fetch_depth(sym)
    except Exception:
        depth = {}
    foi = market_data.fetch_funding_oi(sym)
    book = None
    try:
        book = execution_engine.fetch_book(
            config.DEFAULT_EXECUTION_EXCHANGE, sym, limit=50)
    except Exception as e:
        print(f"order book {sym} niedostępny: {e} "
              f"(tryb {config.EXECUTION_MODE}: brak wykonania bez książki)")
    return sym, {"depth": depth, "book": book,
                 "funding_rate": foi["funding_rate"], "funding": foi}


def fetch_all_contexts(symbols=None):
    from concurrent.futures import ThreadPoolExecutor
    symbols = list(symbols or config.CRYPTO_SYMBOLS)
    with ThreadPoolExecutor(max_workers=8) as ex:
        pairs = list(ex.map(_fetch_symbol_context, symbols))
    return {sym: ctx for sym, ctx in pairs}


def decision_market(market, prices):
    """Audyt v4 (V4-INFRA-7): rynek DECYZYJNY cyklu — tylko symbole ze
    ŚWIEŻĄ, zwalidowaną ceną (market_data.latest_prices pomija świece
    nieświeże/uszkodzone). Wcześniej portfele (główne i lab) dostawały
    pełny `market` z cache świec bez kontroli świeżości: gdy pobranie
    padło, refresh_crypto podstawiał stare świece z cache, a decyzje,
    trailing stopy i mechanizmy ochronne liczyły na nich jak na
    bieżących cenach. Symbol bez świeżej ceny wypada z decyzji tego
    cyklu (fail-closed); analizy/raporty nadal widzą pełny market."""
    prices = prices or {}
    return {s: d for s, d in (market or {}).items() if s in prices}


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
    # Audyt v4 (V4-INFRA-7): decyzje portfeli tylko na symbolach ze swieza
    # cena — reszta (stale cache przy padnietym pobraniu) wypada z rynku
    # decyzyjnego, choc zostaje w analizach/raporcie.
    dmarket = decision_market(market, prices)
    _dropped = sorted(set(market) - set(dmarket))
    if _dropped:
        print(f"decyzje: pomijam symbole bez swiezej ceny: {_dropped}")
    stable = market_data.fetch_stablecoin_share()

    # 2) KONTEKST per symbol: depth, funding, sentyment, model ML, książka
    # zleceń — pobieranie równoległe (Audyt v3 P10, fetch_all_contexts)
    context = fetch_all_contexts()
    depths = {sym: context[sym]["depth"] for sym in config.CRYPTO_SYMBOLS}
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

    # 3d) POLITYCY (Audyt v3, P10): odświeżenie źródeł co >=6h (jak copy),
    # flaga QUANT_POLITICIANS_ENABLED=0 wyłącza. Agregat point-in-time
    # (tylko ujawnione transakcje) trafia do kontekstu jako kontekst MAKRO
    # per ticker akcji — NIE jest sygnałem dla symboli krypto.
    try:
        import politicians
        if politicians.ENABLED:
            last_pol = conn.execute(
                "SELECT MAX(ts) m FROM audit_log WHERE kind='politicians_refresh'"
            ).fetchone()["m"]
            if not last_pol or db.now() - last_pol > 6 * 3600:
                pol_status = politicians.fetch_and_store(conn)
                print(f"politicians refresh: ok={pol_status['ok']} "
                      f"new={pol_status['stored_new']}")
            context["politicians"] = politicians.aggregate_activity(conn)
    except Exception as e:
        print(f"politicians błąd: {e}")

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
            val = broker.equity(pid, prices)
            if not val["complete"]:
                # P0-3: Capital Protection NIE działa na wycenie częściowej
                print(f"pomijam Capital Protection {pid}: wycena niekompletna "
                      f"(brak cen: {val['missing']})")
                summary["main_ops"][pid] = []
                continue
            eq = val["equity"]
            prot = protection.update(
                conn, pid, eq, pf["initial_capital"], variant="C",
                ctx={"volatility": float(market["BTCUSDT"]["volatility"].iloc[-1] or 0)
                     if "BTCUSDT" in market else 0.01,
                     "crash_score": crash_score})
            if prot["triggered"]:
                # zamknięcie cyklu (rozdz. 25) — zgłaszane tylko po
                # faktycznych fillach (audyt v3, P0-1); partial != closed
                status = close_all_for_protection(broker, pid, prices)
                if status == "closed":
                    summary["protection_triggered"].append(pid)
                elif status in ("partial", "failed"):
                    summary.setdefault("protection_partial", []).append(
                        {"portfolio": pid, "status": status})
                continue
            allow = crash_actions["allow_buys"]
            ops = portfolios.run_portfolio_decisions(conn, broker, pid, dmarket, context,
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
            val_c = broker.equity("main_copy", prices)
            if not val_c["complete"]:
                raise RuntimeError(
                    f"wycena main_copy niekompletna (brak: {val_c['missing']})")
            eq_c = val_c["equity"]
            prot_c = protection.update(
                conn, "main_copy", eq_c, pf_c["initial_capital"], variant="C",
                ctx={"crash_score": crash_score})
            if prot_c["triggered"]:
                status_c = close_all_for_protection(broker, "main_copy", prices)
                if status_c == "closed":
                    summary["protection_triggered"].append("main_copy")
                elif status_c in ("partial", "failed"):
                    summary.setdefault("protection_partial", []).append(
                        {"portfolio": "main_copy", "status": status_c})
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
        ops = portfolios.run_portfolio_decisions(conn, broker, pid, dmarket, context,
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
