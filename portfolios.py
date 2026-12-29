"""12 portfeli głównych paper trading (rdzeń) + logika cyklu decyzyjnego portfeli.

Każdy portfel: własny kapitał startowy, reguły ryzyka i strategia sygnałowa
(mapowana na rodziny z AI QUANT LAB). Decyzje przechodzą przez filtr Crash Risk
oraz Capital Protection, zanim trafią do Paper Brokera.
"""
import json

import config
import db
import protection
import strategies
import trade_guards

MAIN_PORTFOLIOS = [
    # id, nazwa, kapitał, rodzina sygnałowa, opis reguł
    ("main_core", "Core BTC/ETH", 50000.0, "TRD", "tylko BTC/ETH, trend 50/200, niskie ryzyko"),
    ("main_momentum", "Momentum", 20000.0, "MOM", "EMA cross + momentum 10 barów"),
    ("main_trend", "Trend Following", 20000.0, "TRD", "EMA 20/50 nad EMA200"),
    ("main_meanrev", "Mean Reversion", 20000.0, "MRV", "Bollinger + RSI oversold/overbought"),
    ("main_breakout", "Breakout", 20000.0, "BRK", "Donchian breakout z potwierdzeniem wolumenu"),
    ("main_whale", "Whale Tracking", 15000.0, "WHL", "anomalie wolumenu + funding"),
    ("main_copy", "Copy Trading", 15000.0, "CPY", "kopiuje najlepszą rodzinę labu (MOM)"),
    ("main_news", "News & Sentiment", 15000.0, "NWS", "sentyment RSS + potwierdzenie ceny"),
    ("main_ml", "Machine Learning", 15000.0, "MLX", "regresja logistyczna na cechach wskaźników"),
    ("main_dynamic", "Dynamic Portfolio", 25000.0, "DPM", "rotacja do najsilniejszych trendów"),
    ("main_hybrid", "Hybrid AI", 25000.0, "HYB", "głosowanie MOM+MRV+BRK"),
    ("main_defensive", "Cash / Defensive", 30000.0, "MRV", "tylko skrajne wyprzedanie; większość w gotówce"),
]

MAIN_RISK = {"max_position_pct": 0.25, "stop_loss_pct": 0.10,
             "trail_pct": 0.06, "max_positions": 4}


def ensure_main_portfolios(conn):
    for pid, name, capital, family, desc in MAIN_PORTFOLIOS:
        if not conn.execute("SELECT 1 FROM portfolios WHERE id=?", (pid,)).fetchone():
            params = strategies._variant_params(family, 4)
            params["family_ref"] = family
            params["description"] = desc
            conn.execute(
                "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
                " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (pid, "main", name, family, f"{family}-MAIN v1",
                 json.dumps(params), json.dumps(MAIN_RISK), capital, capital, db.now()))
    conn.commit()
    return conn.execute("SELECT COUNT(*) c FROM portfolios WHERE kind='main'").fetchone()["c"]


def run_portfolio_decisions(conn, broker, pid, market, context, allow_buys=True):
    """Jeden przebieg decyzyjny portfela na współdzielonych danych rynkowych.

    market: {symbol: df po wskaźnikach}; context: {symbol: {funding_rate, sentiment, ml_model}}
    Zwraca listę wykonanych operacji.
    """
    pf = broker.get_portfolio(pid)
    if not pf or pf["status"] != "active":
        return []
    params = json.loads(pf["params"])
    risk = json.loads(pf["risk_rules"])
    code = pf["family"]
    prices = {s: float(d["close"].iloc[-1]) for s, d in market.items() if len(d)}
    valuation = broker.equity(pid, prices)
    equity = valuation["equity"]
    if not valuation["complete"]:
        # wycena niekompletna: decyzje zależne od equity są zablokowane (Etap 1.2)
        allow_buys = False
    ops = []

    # trailing stopy najpierw (reakcja na spadki niezależna od sygnałów)
    stops = broker.update_trailing_stops(pid, prices, risk.get("trail_pct", 0.06))
    ops.extend({"op": "trailing_stop", **s} for s in stops)

    # mechanizmy pozycyjne ochrony (Etap 4): ATR stop, break-even, partial TP,
    # flash-crash — przed decyzjami sygnałowymi
    prot_actions = protection.position_protections(conn, broker, pid, market, prices, risk)
    ops.extend(prot_actions)

    # limity portfela (Etap 4): dzienna/tygodniowa strata, korelacja ekspozycji
    limits = protection.risk_limits_check(conn, broker, pid, market, prices)
    if not limits["allow_buys"]:
        allow_buys = False
    if limits["close_all"]:
        for p in broker.positions(pid):
            if prices.get(p["symbol"]):
                broker.execute(pid, p["symbol"], "SELL", price=prices[p["symbol"]],
                               decision_id=db.new_decision_id(),
                               reason="loss_limit_close_all")
                ops.append({"op": "loss_limit_close_all", "symbol": p["symbol"]})
        broker.snapshot_equity(pid, prices)
        conn.commit()
        return ops

    pool = params.get("symbol_pool", config.CRYPTO_SYMBOLS)
    if pid == "main_core":
        pool = ["BTCUSDT", "ETHUSDT"]
    held = {p["symbol"] for p in broker.positions(pid)}

    for sym in pool:
        df = market.get(sym)
        if df is None or len(df) < 30:
            continue
        price = prices.get(sym)
        if price is None:
            continue  # brak ceny = decyzja dla tego symbolu zablokowana (Etap 1.2)
        ctx = dict(context.get(sym, {}))
        ctx["ml_model"] = context.get("ml_model")
        action, conf, ev = strategies.signal_for(code, params, df, ctx)
        did = db.new_decision_id()
        db.log_decision(conn, did, pid, sym, action, conf, ev, f"strategy:{pf['version']}")
        # Etap 8 audytu: strategie z use_agents (rodzina HYB) konsultują
        # konsensus agentów — konsensus SELL blokuje zakup, głosy są linkowane
        # do decyzji. Strategie benchmarkowe NIE korzystają z agentów.
        if code == "HYB" or params.get("use_agents"):
            ac = ctx.get("agent_consensus") or {}
            if ac:
                import agents as agents_mod
                agents_mod.link_votes_to_decision(conn, ac.get("vote_rows"), did)
                ev["agent_consensus"] = ac.get("action")
                if action == "BUY" and ac.get("action") == "SELL":
                    ops.append({"op": "agent_consensus_block", "symbol": sym})
                    continue
        pos = broker.get_position(pid, sym)
        last = df.iloc[-1]
        move = float(last["ret_1"] or 0.0)
        vol = float(last["volatility"] or 0.0)

        # stop-loss twardy
        if pos and price < pos["avg_price"] * (1 - risk.get("stop_loss_pct", 0.10)):
            fills = broker.execute(pid, sym, "SELL", price=price, decision_id=did,
                                   reason="stop_loss", market_move_pct=move, volatility=vol,
                                   book=ctx.get("book"))
            if fills:
                ops.append({"op": "stop_loss", "symbol": sym})
            continue

        if action == "BUY" and allow_buys and sym not in held:
            if protection.in_cooldown(conn, pid, sym):
                continue  # blokada re-entry po zamknięciu pozycji (Etap 4)
            if len(held) >= risk.get("max_positions", 4):
                continue
            # strażnicy anty-nadmiarowi (poprawka 2026-12-29) — tylko gdy
            # portfel ma ustawione parametry guard w params
            ok_g, why_g = trade_guards.check_signal_trade(
                conn, params, pid, sym, conf,
                spread_pct=(ctx.get("depth") or {}).get("spread_pct", 0.0))
            if not ok_g:
                ops.append({"op": "guard_block", "symbol": sym, "reason": why_g})
                continue
            notional = min(equity * risk.get("max_position_pct", 0.25),
                           broker.get_portfolio(pid)["cash"])
            fills = broker.execute(pid, sym, "BUY", notional=notional, price=price,
                                   decision_id=did, reason=f"signal:{code}",
                                   market_move_pct=move, volatility=vol,
                                   book=ctx.get("book"))
            if fills:
                ops.append({"op": "BUY", "symbol": sym, "notional": notional})
                held.add(sym)
        elif action == "SELL" and pos:
            ok_g, why_g = trade_guards.check_signal_trade(
                conn, params, pid, sym, conf,
                spread_pct=(ctx.get("depth") or {}).get("spread_pct", 0.0))
            if not ok_g:
                ops.append({"op": "guard_block", "symbol": sym, "reason": why_g})
                continue
            fills = broker.execute(pid, sym, "SELL", price=price, decision_id=did,
                                   reason=f"signal:{code}",
                                   market_move_pct=move, volatility=vol,
                                   book=ctx.get("book"))
            if fills:
                ops.append({"op": "SELL", "symbol": sym})
                held.discard(sym)
                if not broker.get_position(pid, sym):
                    protection.set_cooldown(
                        conn, pid, sym,
                        protection.POS_DEFAULTS["cooldown_hours"], "position_closed")
    broker.snapshot_equity(pid, prices)
    conn.commit()
    return ops
