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
    ("main_defensive", "Cash / Defensive", 30000.0, "DEF", "DEF: dołki w trendzie wzrostowym, bramka ATR, maks. 30% ekspozycji / min. 70% gotówki"),
]

MAIN_RISK = {"max_position_pct": 0.25, "stop_loss_pct": 0.10,
             "trail_pct": 0.06, "max_positions": 4}

# Audyt v6 pkt 1: reguły ryzyka portfela defensywnego. Twardy limit
# max_exposure_pct=0.30 / min_cash_pct=0.70 jest EGZEKWOWANY w ścieżce
# decyzyjnej (sizing zakupów + przycinanie ekspozycji w
# run_portfolio_decisions), a nie tylko zapisany tutaj. Szeroki stop-loss
# (0.15 vs 0.10 w pozostałych) — DEF kupuje dołki w trendzie, więc pozycja
# dostaje więcej miejsca na szum; ryzyko ogranicza limit ekspozycji.
DEFENSIVE_RISK = {"max_position_pct": 0.10, "stop_loss_pct": 0.15,
                  "trail_pct": 0.08, "max_positions": 3,
                  "max_exposure_pct": 0.30, "min_cash_pct": 0.70}


def _defensive_payload(desc):
    params = strategies.defensive_params()
    params["family_ref"] = "DEF"
    params["description"] = desc
    return params, dict(DEFENSIVE_RISK)


def _migrate_defensive(conn):
    """Idempotentna migracja istniejącego main_defensive (audyt v6 pkt 1).

    Stare bazy mają main_defensive jako klon MRV (rodzina MRV, parametry
    _variant_params("MRV", 4), MAIN_RISK). Aktualizujemy WYŁĄCZNIE rodzinę,
    wersję, parametry i reguły ryzyka — gotówka, kapitał początkowy,
    status i historia zostają nietknięte.
    """
    row = conn.execute("SELECT family, params, risk_rules FROM portfolios"
                       " WHERE id='main_defensive'").fetchone()
    if not row:
        return
    desc = next(x[4] for x in MAIN_PORTFOLIOS if x[0] == "main_defensive")
    params, risk = _defensive_payload(desc)
    try:
        cur_params = json.loads(row["params"])
        cur_risk = json.loads(row["risk_rules"])
    except Exception:
        cur_params, cur_risk = {}, {}
    if (row["family"] == "DEF" and cur_params == params and cur_risk == risk):
        return  # już po migracji — nic nie ruszamy (idempotencja)
    conn.execute(
        "UPDATE portfolios SET family='DEF', version='DEF-MAIN v1', params=?,"
        " risk_rules=? WHERE id='main_defensive'",
        (json.dumps(params), json.dumps(risk)))


def ensure_main_portfolios(conn):
    for pid, name, capital, family, desc in MAIN_PORTFOLIOS:
        if not conn.execute("SELECT 1 FROM portfolios WHERE id=?", (pid,)).fetchone():
            if pid == "main_defensive":
                params, risk = _defensive_payload(desc)
            else:
                params = strategies._variant_params(family, 4)
                params["family_ref"] = family
                params["description"] = desc
                risk = MAIN_RISK
            conn.execute(
                "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
                " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (pid, "main", name, family, f"{family}-MAIN v1",
                 json.dumps(params), json.dumps(risk), capital, capital, db.now()))
    _migrate_defensive(conn)
    conn.commit()
    return conn.execute("SELECT COUNT(*) c FROM portfolios WHERE kind='main'").fetchone()["c"]


def _invested_value(broker, pid, prices):
    """Wartość rynkowa otwartych pozycji; None, gdy brakuje ceny którejś."""
    total = 0.0
    for p in broker.positions(pid):
        pr = prices.get(p["symbol"])
        if pr is None:
            return None
        total += float(p["qty"]) * float(pr)
    return total


def _enforce_exposure_cap(conn, broker, pid, prices, context, risk, equity):
    """Twardy limit ekspozycji (audyt v6 pkt 1): gdy wartość pozycji —
    np. po wzroście cen — przekracza max_exposure_pct * equity, przytnij
    największe pozycje do limitu (z 0,2% buforem na prowizje). Działa dla
    każdego portfela, którego risk_rules mają max_exposure_pct (dziś tylko
    main_defensive: 0.30). Zwraca listę operacji przycinania."""
    max_exp = risk.get("max_exposure_pct")
    if max_exp is None or equity <= 0:
        return []
    invested = _invested_value(broker, pid, prices)
    if invested is None:
        return []
    target = float(max_exp) * equity - 0.002 * equity
    excess = invested - target
    if excess <= 0:
        return []
    ops = []
    positions = sorted(broker.positions(pid),
                       key=lambda p: float(p["qty"]) * float(prices.get(p["symbol"], 0)),
                       reverse=True)
    for p in positions:
        if excess <= 0:
            break
        price = prices.get(p["symbol"])
        if not price:
            continue
        sell_value = min(excess, float(p["qty"]) * float(price))
        fills = broker.execute(pid, p["symbol"], "SELL", qty=sell_value / float(price),
                               price=price, decision_id=db.new_decision_id(),
                               reason="exposure_cap_trim",
                               book=(context.get(p["symbol"], {}) or {}).get("book"))
        if fills:
            ops.append({"op": "exposure_cap_trim", "symbol": p["symbol"],
                        "value": sell_value})
            excess -= sell_value
    return ops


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
                fills = broker.execute(pid, p["symbol"], "SELL",
                                       price=prices[p["symbol"]],
                                       decision_id=db.new_decision_id(),
                                       reason="loss_limit_close_all")
                # audyt v3 (P0-1): op tylko po faktycznych fillach;
                # częściowa realizacja zgłaszana jako partial
                if fills:
                    remaining = broker.get_position(pid, p["symbol"])
                    ops.append({"op": "loss_limit_close_all",
                                "symbol": p["symbol"],
                                "partial": bool(remaining)})
        broker.snapshot_equity(pid, prices)
        conn.commit()
        return ops

    # twardy limit ekspozycji z risk_rules (audyt v6 pkt 1): przytnij pozycje,
    # gdyby sam wzrost cen wypchnął ekspozycję ponad limit — jeszcze przed
    # jakimikolwiek nowymi decyzjami sygnałowymi
    if risk.get("max_exposure_pct") is not None and valuation["complete"]:
        ops.extend(_enforce_exposure_cap(conn, broker, pid, prices, context,
                                          risk, equity))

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

        # wyjście po czasie (audyt v6 pkt 1, rodzina DEF): pozycja starsza
        # niż max_hold_hours z parametrów strategii jest zamykana niezależnie
        # od bieżącego sygnału — signal_for nie zna opened_at pozycji
        if code == "DEF" and pos:
            max_hold = float(params.get("max_hold_hours", 72)) * 3600
            if db.now() - int(pos["opened_at"]) >= max_hold:
                fills = broker.execute(pid, sym, "SELL", price=price, decision_id=did,
                                       reason="def_time_exit",
                                       market_move_pct=move, volatility=vol,
                                       book=ctx.get("book"))
                if fills:
                    ops.append({"op": "def_time_exit", "symbol": sym})
                    held.discard(sym)
                continue

        if action == "BUY" and allow_buys and sym not in held:
            if protection.in_cooldown(conn, pid, sym):
                continue  # blokada re-entry po zamknięciu pozycji (Etap 4)
            if len(held) >= risk.get("max_positions", 4):
                continue
            notional = min(equity * risk.get("max_position_pct", 0.25),
                           broker.get_portfolio(pid)["cash"])
            # twardy limit ekspozycji / minimalnej gotówki z risk_rules
            # (audyt v6 pkt 1): rozmiar zakupu ścinany do budżetu, jaki
            # zostaje do limitu przy BIEŻĄCEJ wycenie i BIEŻĄCYCH pozycjach
            # (więc kilka pozycji naraz też nie przekroczy limitu);
            # bufor 0,1% equity na prowizje i poślizg wykonania
            if risk.get("max_exposure_pct") is not None or risk.get("min_cash_pct") is not None:
                fresh = broker.equity(pid, prices)
                if not fresh["complete"]:
                    continue
                eq_now = fresh["equity"]
                cash_now = broker.get_portfolio(pid)["cash"]
                invested_now = _invested_value(broker, pid, prices)
                if invested_now is None:
                    continue
                budget = notional
                if risk.get("max_exposure_pct") is not None:
                    budget = min(budget, float(risk["max_exposure_pct"]) * eq_now
                                 - invested_now)
                if risk.get("min_cash_pct") is not None:
                    budget = min(budget, cash_now - float(risk["min_cash_pct"]) * eq_now)
                budget -= 0.001 * eq_now
                if budget < config.MIN_ORDER_USD:
                    ops.append({"op": "exposure_cap_block", "symbol": sym})
                    continue
                notional = min(notional, budget)
            fills = broker.execute(pid, sym, "BUY", notional=notional, price=price,
                                   decision_id=did, reason=f"signal:{code}",
                                   market_move_pct=move, volatility=vol,
                                   book=ctx.get("book"))
            if fills:
                ops.append({"op": "BUY", "symbol": sym, "notional": notional})
                held.add(sym)
        elif action == "SELL" and pos:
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
