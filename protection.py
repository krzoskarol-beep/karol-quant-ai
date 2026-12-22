"""AI CAPITAL PROTECTION (rozdz. 25 + Etap 4 audytu).

Zmiany po audycie:
- WSZYSTKIE warianty A–H działają RÓWNOLEGLE jako niezależne trackery
  (stan utrwalony w tabeli protection_state). Tylko wariant aktywny portfela
  wykonuje wyjścia; pozostałe rejestrują shadow-triggery do porównania
  skuteczności (bez zakładania z góry, który wariant jest najlepszy).
- Dodatkowe mechanizmy na poziomie pozycji i portfela:
  * trailing stop pozycji (broker) i portfela (trackery wariantów),
  * dynamiczny stop ATR per pozycja,
  * break-even z uwzględnieniem prowizji,
  * częściowa realizacja zysku (partial take-profit),
  * ochrona przed flash-crash (gwałtowny spadek),
  * limit dziennej i tygodniowej straty,
  * limit korelacji ekspozycji,
  * blokada ponownego wejścia po zamknięciu pozycji (cooldown per symbol).

Wzór bazowy (jak w specyfikacji):
  peak_profit      = max(previous_peak_profit, current_equity - initial_capital)
  protected_profit = peak_profit * protection_ratio
  exit_threshold   = initial_capital + protected_profit
Próg nigdy nie jest obniżany w aktywnym cyklu; ochrona aktywna dopiero
po minimalnym zysku.
"""
import json

import numpy as np

import config
import db

MIN_PROFIT_ACTIVATION = 0.02  # aktywacja po zysku >= 2% kapitału początkowego
VARIANTS = {"A": 0.50, "B": 0.60, "C": 0.70, "D": 0.80, "E": 0.90,
            "F": None, "G": None, "H": None}  # None = dynamiczne
ACTIVE_VARIANT = "C"  # wariant wykonujący wyjścia (pozostałe = shadow)

# domyślne parametry mechanizmów pozycyjnych (nadpisywalne przez risk_rules)
POS_DEFAULTS = {"atr_mult": 2.0, "breakeven_trigger_pct": 0.03,
                "take_profit_pct": 0.15, "take_profit_frac": 0.5,
                "flash_crash_pct": 0.07, "cooldown_hours": 4,
                "daily_loss_limit_pct": 0.05, "weekly_loss_limit_pct": 0.10,
                "correlation_limit": 0.90}


def _ratio(variant, ctx):
    if variant in ("A", "B", "C", "D", "E"):
        return VARIANTS[variant]
    if variant == "F":  # ATR: im większy ATR względem ceny, tym luźniejsza ochrona
        atr_rel = ctx.get("atr_rel", 0.01)
        return max(0.40, min(0.90, 0.90 - atr_rel * 8))
    if variant == "G":  # zmienność
        vol = ctx.get("volatility", 0.01)
        return max(0.40, min(0.92, 0.92 - vol * 6))
    if variant == "H":  # model ryzyka: crash score podnosi ochronę
        crash = ctx.get("crash_score", 20)
        return max(0.50, min(0.97, 0.55 + crash / 200.0))
    return 0.70


def _load_state(conn, pid, variant):
    row = conn.execute(
        "SELECT * FROM protection_state WHERE portfolio_id=? AND variant=?",
        (pid, variant)).fetchone()
    if row:
        return dict(row)
    return {"portfolio_id": pid, "variant": variant, "peak_profit": 0.0,
            "exit_threshold": None, "active": 0, "triggered_count": 0,
            "last_trigger_ts": None}


def _save_state(conn, st):
    conn.execute(
        "INSERT OR REPLACE INTO protection_state(portfolio_id, variant, peak_profit,"
        " exit_threshold, active, triggered_count, last_trigger_ts, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (st["portfolio_id"], st["variant"], st["peak_profit"], st["exit_threshold"],
         1 if st["active"] else 0, st["triggered_count"], st["last_trigger_ts"],
         db.now()))


def _update_variant(conn, pid, equity, initial_capital, variant, ctx):
    st = _load_state(conn, pid, variant)
    profit = equity - initial_capital
    st["peak_profit"] = max(st["peak_profit"] or 0.0, profit)
    if st["peak_profit"] >= MIN_PROFIT_ACTIVATION * initial_capital:
        st["active"] = 1
    triggered = False
    if st["active"]:
        ratio = _ratio(variant, ctx)
        new_threshold = initial_capital + st["peak_profit"] * ratio
        if st["exit_threshold"] is None or new_threshold > st["exit_threshold"]:
            st["exit_threshold"] = new_threshold  # próg nigdy w dół
        if equity <= st["exit_threshold"]:
            triggered = True
            st["triggered_count"] = (st["triggered_count"] or 0) + 1
            st["last_trigger_ts"] = db.now()
            db.log_audit(conn, "protection", True,
                         {"portfolio": pid, "variant": variant, "equity": equity,
                          "threshold": st["exit_threshold"], "triggered": True,
                          "shadow": variant != ACTIVE_VARIANT})
            st["peak_profit"] = 0.0
            st["exit_threshold"] = None
            st["active"] = 0
    _save_state(conn, st)
    return {**st, "active": bool(st["active"]), "triggered": triggered,
            "current_profit": profit}


def update(conn, pid, equity, initial_capital, variant=None, ctx=None):
    """Aktualizuje WSZYSTKIE warianty A–H równolegle (trackery w bazie).
    Zwraca stan wariantu aktywnego (parametr variant zachowany dla zgodności;
    domyślnie ACTIVE_VARIANT) — tylko jego trigger jest wykonawczy."""
    ctx = ctx or {}
    active = variant or ACTIVE_VARIANT
    results = {}
    for v in VARIANTS:
        results[v] = _update_variant(conn, pid, equity, initial_capital, v, ctx)
    conn.commit()
    out = results[active]
    out["variants"] = {v: {"triggered": r["triggered"], "active": r["active"],
                           "peak_profit": r["peak_profit"],
                           "exit_threshold": r["exit_threshold"]}
                       for v, r in results.items()}
    return out


def state(conn, pid):
    """Pełny stan trackerów portfela (wszystkie warianty) z bazy."""
    return {r["variant"]: dict(r) for r in conn.execute(
        "SELECT * FROM protection_state WHERE portfolio_id=?", (pid,)).fetchall()}


# ------------------------------------------------------------ cooldown (re-entry)
def set_cooldown(conn, pid, symbol, hours, reason=""):
    until = db.now() + int(hours * 3600)
    conn.execute("INSERT OR REPLACE INTO cooldowns VALUES (?,?,?,?)",
                 (pid, symbol, until, reason))
    conn.commit()
    return until


def in_cooldown(conn, pid, symbol):
    """Audyt v4 (V4-INFRA-4): FAIL-CLOSED jak broker._cooldown_active
    (v3 P0-6) — błąd odczytu = cooldown aktywny (blokada re-entry),
    nigdy wyjątek propagowany do wywołującego ani ciche False."""
    try:
        row = conn.execute("SELECT until_ts FROM cooldowns WHERE portfolio_id=? AND symbol=?",
                           (pid, symbol)).fetchone()
    except Exception:
        return True
    return bool(row and row["until_ts"] > db.now())


# ------------------------------------------------------------ pozycje: ATR/BE/TP/flash
def _pos_state(conn, pid, symbol):
    row = conn.execute(
        "SELECT * FROM position_protection WHERE portfolio_id=? AND symbol=?",
        (pid, symbol)).fetchone()
    if row:
        return dict(row)
    return {"portfolio_id": pid, "symbol": symbol, "peak_price": 0.0,
            "atr_stop": None, "breakeven_armed": 0, "tp_done": 0}


def _save_pos_state(conn, st):
    conn.execute(
        "INSERT OR REPLACE INTO position_protection VALUES (?,?,?,?,?,?,?)",
        (st["portfolio_id"], st["symbol"], st["peak_price"], st["atr_stop"],
         1 if st["breakeven_armed"] else 0, 1 if st["tp_done"] else 0, db.now()))


def position_protections(conn, broker, pid, market, prices, risk_rules=None):
    """Mechanizmy pozycyjne wykonywane w cyklu decyzyjnym. Zwraca listę akcji.
    market: {symbol: df po wskaźnikach}; prices: {symbol: cena}."""
    risk = {**POS_DEFAULTS, **(risk_rules or {})}
    actions = []
    fee_rt = config.FEE_RATE
    for pos in broker.positions(pid):
        sym = pos["symbol"]
        price = prices.get(sym)
        if price is None:
            continue  # brak ceny — brak decyzji (Etap 1.2)
        df = market.get(sym)
        st = _pos_state(conn, pid, sym)
        st["peak_price"] = max(st["peak_price"] or 0.0, price, pos["avg_price"])

        # flash-crash: gwałtowny spadek na ostatnich świecach -> wyjście + cooldown
        if df is not None and len(df) >= 3:
            drop3 = float(df["close"].iloc[-1] / df["close"].iloc[-4] - 1) \
                if len(df) >= 4 else float(df["ret_1"].iloc[-1] or 0)
            if drop3 <= -risk["flash_crash_pct"]:
                did = db.new_decision_id()
                db.log_decision(conn, did, pid, sym, "SELL", 1.0,
                                {"trigger": "flash_crash", "drop": drop3},
                                "protection:flash_crash")
                fills = broker.execute(pid, sym, "SELL", price=price,
                                       decision_id=did, reason="flash_crash")
                if fills:
                    set_cooldown(conn, pid, sym, risk["cooldown_hours"], "flash_crash")
                    actions.append({"op": "flash_crash_exit", "symbol": sym,
                                    "drop": round(drop3, 4)})
                    conn.execute("DELETE FROM position_protection "
                                 "WHERE portfolio_id=? AND symbol=?", (pid, sym))
                    conn.commit()
                continue

        # dynamiczny stop ATR: floor dla trailing stopu brokera
        if df is not None and len(df) and df["atr"].iloc[-1] and not np.isnan(df["atr"].iloc[-1]):
            atr_stop = st["peak_price"] - risk["atr_mult"] * float(df["atr"].iloc[-1])
            st["atr_stop"] = atr_stop
            cur = conn.execute(
                "SELECT trailing_stop FROM positions WHERE portfolio_id=? AND symbol=?",
                (pid, sym)).fetchone()
            if cur and (cur["trailing_stop"] is None or atr_stop > cur["trailing_stop"]):
                conn.execute(
                    "UPDATE positions SET trailing_stop=? WHERE portfolio_id=? AND symbol=?",
                    (atr_stop, pid, sym))

        # break-even z prowizjami: po +X% podłoga stopu na avg*(1+2*fee)
        gain = price / pos["avg_price"] - 1 if pos["avg_price"] else 0.0
        if gain >= risk["breakeven_trigger_pct"] and not st["breakeven_armed"]:
            be_price = pos["avg_price"] * (1 + 2 * fee_rt)
            cur = conn.execute(
                "SELECT trailing_stop FROM positions WHERE portfolio_id=? AND symbol=?",
                (pid, sym)).fetchone()
            if cur and (cur["trailing_stop"] is None or be_price > cur["trailing_stop"]):
                conn.execute(
                    "UPDATE positions SET trailing_stop=? WHERE portfolio_id=? AND symbol=?",
                    (be_price, pid, sym))
            st["breakeven_armed"] = 1
            actions.append({"op": "breakeven_armed", "symbol": sym,
                            "be_price": round(be_price, 4)})

        # częściowa realizacja zysku: jednorazowo tp_frac pozycji po +tp_pct
        if gain >= risk["take_profit_pct"] and not st["tp_done"]:
            sell_qty = pos["qty"] * risk["take_profit_frac"]
            did = db.new_decision_id()
            db.log_decision(conn, did, pid, sym, "SELL", 0.8,
                            {"trigger": "take_profit_partial", "gain": gain},
                            "protection:take_profit")
            fills = broker.execute(pid, sym, "SELL", qty=sell_qty, price=price,
                                   decision_id=did, reason="take_profit_partial")
            if fills:
                st["tp_done"] = 1
                actions.append({"op": "take_profit_partial", "symbol": sym,
                                "qty": sell_qty, "gain": round(gain, 4)})
        _save_pos_state(conn, st)
    conn.commit()
    return actions


# ------------------------------------------------------------ limity portfela
def risk_limits_check(conn, broker, pid, market, prices):
    """Limity: dzienna/tygodniowa strata i korelacja ekspozycji.
    Zwraca {allow_buys, breaches: [...]}. Przekroczenie 2x limitu straty
    zwraca close_all=True (decyzję wykonawczą podejmuje wywołujący)."""
    pf = broker.get_portfolio(pid)
    # Audyt v4 (V4-INFRA-3): FAIL-CLOSED. Brak portfela albo niekompletna
    # wycena = zakupy zablokowane (allow_buys False). Wczesniej obie sciezki
    # zwracaly allow_buys=True (fail-open): limitow nie da sie ocenic, wiec
    # nie wolno udawac, ze jest bezpiecznie. close_all zostaje False —
    # bez pelnej wyceny nie wymuszamy tez zamkniec na slepo.
    if not pf:
        return {"allow_buys": False, "breaches": [{"limit": "portfolio_missing"}],
                "close_all": False}
    risk = {**POS_DEFAULTS}
    try:
        risk.update(json.loads(pf["risk_rules"]))
    except Exception:
        pass
    out = {"allow_buys": True, "breaches": [], "close_all": False}
    val = broker.equity(pid, prices)
    if not val["complete"]:
        out["allow_buys"] = False
        out["breaches"].append({"limit": "valuation_incomplete",
                                "missing": val.get("missing", [])})
        return out
    eq = val["equity"]
    init = pf["initial_capital"]
    now = db.now()
    for label, secs, limit in (("daily", 86400, risk["daily_loss_limit_pct"]),
                               ("weekly", 7 * 86400, risk["weekly_loss_limit_pct"])):
        row = conn.execute(
            "SELECT equity FROM equity_snapshots WHERE portfolio_id=? AND ts<=? "
            "ORDER BY ts DESC LIMIT 1", (pid, now - secs)).fetchone()
        if row and row["equity"]:
            loss = (row["equity"] - eq) / init
            if loss > limit:
                out["allow_buys"] = False
                out["breaches"].append({"limit": f"{label}_loss", "loss_pct": round(loss, 4),
                                        "limit_pct": limit})
                db.log_audit(conn, "protection", False,
                             {"portfolio": pid, "breach": f"{label}_loss_limit",
                              "loss_pct": round(loss, 4)})
            if loss > 2 * limit:
                out["close_all"] = True
    # korelacja ekspozycji: średnia korelacja zwrotów trzymanych symboli
    held = [p["symbol"] for p in broker.positions(pid)]
    if len(held) >= 2:
        rets = []
        for sym in held:
            df = market.get(sym)
            if df is not None and len(df) > 30:
                rets.append(df["close"].pct_change().iloc[-48:].values)
        if len(rets) >= 2:
            cors = []
            for i in range(len(rets)):
                for j in range(i + 1, len(rets)):
                    a, b = rets[i], rets[j]
                    n = min(len(a), len(b))
                    if np.std(a[-n:]) > 0 and np.std(b[-n:]) > 0:
                        cors.append(np.corrcoef(a[-n:], b[-n:])[0, 1])
            if cors and float(np.nanmean(cors)) > risk["correlation_limit"]:
                out["allow_buys"] = False
                out["breaches"].append({"limit": "correlation",
                                        "avg_corr": round(float(np.nanmean(cors)), 3),
                                        "limit_corr": risk["correlation_limit"]})
    conn.commit()
    return out
