"""WIELOAGENTOWY SYSTEM DECYZYJNY (rozdz. 33 + Etap 8 audytu).

12 agentów + niezależny agent krytyczny (Devil's Advocate). Każdy zwraca
BUY / SELL / HOLD / ABSTAIN + pewność, dowody, źródła, ryzyka i warunki
unieważnienia. Głosy są zapisywane w agent_votes POWIĄZANE z decision_id
i pełnym uzasadnieniem (JSON), dla KAŻDEGO obsługiwanego instrumentu.

- Wagi głosów: dynamiczne, z historycznej skuteczności poza próbą
  (evaluate_votes uzupełnia pole correct po horyzoncie; agent_weights liczy
  wagi z ocenionych głosów).
- Analiza konfliktów: dyspersja głosów względem konsensusu (low/medium/high).
- Risk Manager ma WETO egzekwowane w brokerze (broker.set_veto_fn +
  tabela risk_state) — nie tylko w podsumowaniu.
- Strategie benchmarkowe NIE korzystają z agentów (niezależność zachowana);
  z konsensusu korzystają strategie z flagą use_agents (rodzina HYB).
Agenci to deterministyczne algorytmy — brak płatnych LLM.
"""
import json

import numpy as np

import db

AGENTS = ["Technical Analyst", "Fundamental Analyst", "Whale Tracker",
          "News Analyst", "Macro Analyst", "Risk Manager", "Liquidity Analyst",
          "Market Manipulation Detector", "Machine Learning Analyst",
          "Portfolio Manager", "Contrarian Analyst", "Independent Auditor"]
CRITIC = "Devil's Advocate"
ALL_AGENTS = AGENTS + [CRITIC]
VOTE_HORIZON_SEC = 4 * 3600


def _vote(agent, action, conf, evidence, risks, invalid_if):
    return {"agent": agent, "vote": action, "confidence": round(conf, 3),
            "evidence": evidence, "sources": ["market_data_engine"],
            "risks": risks, "invalidation": invalid_if}


def agent_votes(conn, symbol, df, ctx, decision_id=None):
    """Głosy wszystkich agentów dla symbolu; zapis do agent_votes
    z decision_id i uzasadnieniem (dowody+ryzyka+unieważnienie+cena ref)."""
    if df is None or len(df) < 30:
        votes = [_vote(a, "ABSTAIN", 0.0, {"reason": "brak danych"}, [],
                       "dane dostępne") for a in ALL_AGENTS]
        _store_votes(conn, symbol, votes, decision_id, None)
        return votes
    r = df.iloc[-1]
    close, rsi = float(r["close"]), float(r["rsi"])
    votes = []
    # 01 Technical
    if r["ema_fast"] > r["ema_slow"] and close > r["ema_50"]:
        votes.append(_vote(AGENTS[0], "BUY", 0.7, {"ema_fast>sma_slow": True, "rsi": rsi},
                           ["przeciwny trend krótkoterminowy"], "EMA cross w dół"))
    elif r["ema_fast"] < r["ema_slow"] and close < r["ema_50"]:
        votes.append(_vote(AGENTS[0], "SELL", 0.7, {"ema_fast<ema_slow": True, "rsi": rsi},
                           ["możliwe wyprzedanie"], "EMA cross w górę"))
    else:
        votes.append(_vote(AGENTS[0], "HOLD", 0.5, {"rsi": rsi}, [], "wyraźny cross EMA"))
    # 02 Fundamental (trend długi jako proxy fundamentów sieci)
    long_trend = close / float(df["close"].iloc[-min(200, len(df) - 1)]) - 1
    votes.append(_vote(AGENTS[1], "BUY" if long_trend > 0.05 else "SELL" if long_trend < -0.05 else "HOLD",
                       0.55, {"long_trend": round(long_trend, 3)}, ["wycena względna nieznana"],
                       "odwrócenie trendu długiego"))
    # 03 Whale — Etap 6/8: prawdziwy sygnał on-chain, gdy dostępny
    ws = ctx.get("whale_signal")
    if ws:
        votes.append(_vote(AGENTS[2], ws["direction"], 0.4 + 0.5 * ws.get("strength", 0),
                           {"whale_source": ws["source"], "strength": ws.get("strength"),
                            "observations": ws.get("observations")},
                           ["etykiety giełd niepełne"], "odwrócenie przepływów on-chain"))
    else:
        vol_ratio = float(r["volume"]) / (float(r["vol_sma"]) + 1e-9)
        if vol_ratio > 2.0:
            votes.append(_vote(AGENTS[2], "BUY" if close > float(r["open"]) else "SELL", 0.65,
                               {"vol_ratio": round(vol_ratio, 2)}, ["możliwy wash trading"],
                               "wolumen wraca do normy"))
        else:
            votes.append(_vote(AGENTS[2], "HOLD", 0.4, {"vol_ratio": round(vol_ratio, 2)},
                               ["brak danych on-chain w tym cyklu"], "spike wolumenu"))
    # 04 News
    sent = ctx.get("sentiment", 0.0)
    votes.append(_vote(AGENTS[3], "BUY" if sent > 0.25 else "SELL" if sent < -0.25 else "HOLD",
                       0.5 + abs(sent) / 2, {"sentiment": sent}, ["szum informacyjny"],
                       "odwrócenie sentymentu"))
    # 05 Macro
    regime = ctx.get("regime", "neutral")
    votes.append(_vote(AGENTS[4], {"risk-on": "BUY", "risk-off": "SELL"}.get(regime, "HOLD"),
                       0.6, {"regime": regime, "vix": ctx.get("vix")}, ["szok makro"],
                       "zmiana reżimu"))
    # 06 Risk Manager (WETO)
    crash_band = ctx.get("crash_band", "niskie")
    veto = crash_band in ("wysokie", "krytyczne") or ctx.get("manipulation_score", 0) > 70
    votes.append(_vote(AGENTS[5], "SELL" if veto else "HOLD", 0.9 if veto else 0.5,
                       {"crash_band": crash_band, "veto": veto},
                       ["veto blokuje zakupy"], "ryzyko wraca do norm"))
    votes[-1]["veto"] = veto
    # 07 Liquidity
    spread = (ctx.get("depth") or {}).get("spread_pct", 0.05)
    votes.append(_vote(AGENTS[6], "ABSTAIN" if spread > 0.3 else "HOLD", 0.55,
                       {"spread_pct": spread}, ["poślizg"], "spread < 0.1%"))
    # 08 Manipulation Detector
    ms = ctx.get("manipulation_score", 0)
    votes.append(_vote(AGENTS[7], "SELL" if ms > 70 else "HOLD", 0.7 if ms > 70 else 0.45,
                       {"manipulation_score": ms}, ["anomalia != dowód manipulacji"],
                       "score < 40"))
    # 09 ML — champion z ml_engine (Etap 7), z prawem do ABSTAIN
    pred = ctx.get("ml_prediction")
    if pred is not None and pred.get("p_up") is not None:
        p = pred["p_up"]
        votes.append(_vote(AGENTS[8], pred["action"], abs(p - 0.5) * 2,
                           {"p_up": p, "model": pred.get("model_version")},
                           ["dryf modelu"], "p wraca do 0.5"))
    else:
        p = ctx.get("ml_p", 0.5)
        votes.append(_vote(AGENTS[8], "BUY" if p > 0.6 else "SELL" if p < 0.4 else "HOLD",
                           abs(p - 0.5) * 2, {"p_up": round(p, 3)}, ["dryf modelu"],
                           "p wraca do 0.5"))
    # 10 Portfolio Manager
    exp = ctx.get("exposure", 0.0)
    votes.append(_vote(AGENTS[9], "HOLD" if exp > 0.7 else "BUY" if regime == "risk-on" else "HOLD",
                       0.5, {"exposure": round(exp, 3)}, ["koncentracja"], "ekspozycja > 85%"))
    # 11 Contrarian
    votes.append(_vote(AGENTS[10], "BUY" if rsi < 28 else "SELL" if rsi > 75 else "HOLD",
                       0.58, {"rsi": rsi}, ["łapanie spadającego noża"], "RSI wraca do 40-60"))
    # 12 Auditor (integralność)
    votes.append(_vote(AGENTS[11], "HOLD", 0.5, {"audit": "patrz auditor.py"},
                       ["niespójność księgowa wstrzymuje handel"], "audyt OK"))
    # 13 Agent krytyczny (Devil's Advocate) — szuka argumentów PRZECIW większości
    votes.append(_critic_vote(votes, r, ctx))
    _store_votes(conn, symbol, votes, decision_id, close)
    return votes


def _critic_vote(votes, r, ctx):
    """Krytyk głosuje PRZECIW dominującemu kierunkowi, siła głosu rośnie
    z liczbą kontrargumentów (wykupienie, manipulacja, skrajny funding,
    napływ wielorybów na giełdy). Bez kontrargumentów: ABSTAIN."""
    buys = sum(1 for v in votes if v["vote"] == "BUY")
    sells = sum(1 for v in votes if v["vote"] == "SELL")
    majority = "BUY" if buys > sells else "SELL" if sells > buys else None
    counter = []
    rsi = float(r["rsi"])
    if majority == "BUY" and rsi > 70:
        counter.append(f"RSI {rsi:.0f} — wykupienie")
    if majority == "SELL" and rsi < 30:
        counter.append(f"RSI {rsi:.0f} — wyprzedanie, możliwy short squeeze")
    if ctx.get("manipulation_score", 0) > 50:
        counter.append("podwyższony score manipulacji")
    funding = ctx.get("funding_rate")
    if funding is not None and abs(funding) > 0.0008:
        counter.append(f"skrajny funding {funding:.4%} — przepełnione pozycje")
    ws = ctx.get("whale_signal")
    if ws and majority and ws["direction"] not in (majority, "HOLD"):
        counter.append("przepływy on-chain przeciwne do większości")
    if majority is None or not counter:
        return _vote(CRITIC, "ABSTAIN", 0.3,
                     {"majority": majority, "counterarguments": counter},
                     ["krytyk bez kontrargumentów milczy"], "pojawią się kontrargumenty")
    return _vote(CRITIC, "SELL" if majority == "BUY" else "BUY",
                 min(0.85, 0.4 + 0.15 * len(counter)),
                 {"majority": majority, "counterarguments": counter},
                 ["głos krytyka to celowa kontrteza, nie konsensus"],
                 "kontrargumenty znikną")


def _store_votes(conn, symbol, votes, decision_id, ref_price):
    for v in votes:
        just = {"evidence": v["evidence"], "risks": v["risks"],
                "invalidation": v["invalidation"], "sources": v["sources"],
                "ref_price": ref_price, "veto": v.get("veto", False)}
        cur = conn.execute(
            "INSERT INTO agent_votes(agent, symbol, vote, confidence, ts,"
            " decision_id, justification) VALUES (?,?,?,?,?,?,?)",
            (v["agent"], symbol, v["vote"], v["confidence"], db.now(),
             decision_id, json.dumps(just, ensure_ascii=False)))
        v["row_id"] = cur.lastrowid
    conn.commit()


def link_votes_to_decision(conn, row_ids, decision_id):
    """Powiązuje wcześniej zapisane głosy z decyzją strategii, która z nich
    skorzystała (pełna ścieżka audytu decyzji)."""
    for rid in row_ids or []:
        conn.execute("UPDATE agent_votes SET decision_id=? "
                     "WHERE id=? AND decision_id IS NULL", (decision_id, rid))
    conn.commit()


def conflict_level(votes, consensus_action):
    """Dyspersja: udział ważonej pewności głosów NIEZGODNYCH z konsensusem."""
    num = den = 0.0
    for v in votes:
        if v["vote"] == "ABSTAIN":
            continue
        den += v["confidence"]
        if v["vote"] != consensus_action:
            num += v["confidence"]
    disp = num / den if den else 0.0
    level = "high" if disp > 0.45 else "medium" if disp > 0.25 else "low"
    return {"dispersion": round(disp, 3), "level": level}


def agent_weights(conn):
    """Wagi z historycznej skuteczności OOS; <10 ocenionych głosów = waga 1.0,
    potem waga rośnie/maleje z trafnością (0.5 + accuracy)."""
    w = {}
    for a in ALL_AGENTS:
        row = conn.execute(
            "SELECT COUNT(*) n, SUM(CASE WHEN correct=1 THEN 1 ELSE 0 END) ok "
            "FROM agent_votes WHERE agent=? AND correct IS NOT NULL", (a,)).fetchone()
        if row["n"] and row["n"] >= 10:
            w[a] = 0.5 + (row["ok"] / row["n"])
        else:
            w[a] = 1.0
    return w


def consensus(conn, symbol, df, ctx, decision_id=None):
    """Ważony konsensus z wetem Risk Managera i analizą konfliktów.
    Zwraca (akcja, pewność, głosy, meta). Głosy zapisywane w bazie."""
    votes = agent_votes(conn, symbol, df, ctx, decision_id=decision_id)
    weights = agent_weights(conn)
    meta = {"weights": weights}
    risk = next(v for v in votes if v["agent"] == "Risk Manager")
    if risk.get("veto"):
        meta["conflict"] = conflict_level(votes, "SELL")
        meta["veto"] = True
        return "SELL", 0.9, votes, meta  # weto: brak zakupów, redukcja
    score = 0.0
    total = 0.0
    for v in votes:
        if v["vote"] == "ABSTAIN" or v["agent"] in ("Risk Manager", "Independent Auditor"):
            continue
        val = {"BUY": 1, "SELL": -1, "HOLD": 0}[v["vote"]]
        wgt = weights.get(v["agent"], 1.0) * v["confidence"]
        score += val * wgt
        total += wgt
    norm = score / total if total else 0.0
    action = "BUY" if norm > 0.25 else "SELL" if norm < -0.25 else "HOLD"
    meta["conflict"] = conflict_level(votes, action)
    meta["veto"] = False
    if meta["conflict"]["level"] == "high":
        db.log_signal(conn, "agent:conflict", symbol, meta["conflict"]["dispersion"],
                      {"consensus": action, "conflict": meta["conflict"]})
    return action, round(abs(norm), 3), votes, meta


# ------------------------------------------------------------------ weto (broker)
def refresh_veto_state(conn, symbol, ctx):
    """Zapisuje aktualny stan weta Risk Managera dla symbolu w risk_state.
    Broker egzekwuje je przy każdym zakupie (Etap 8)."""
    crash_band = ctx.get("crash_band", "niskie")
    veto = crash_band in ("wysokie", "krytyczne") or \
        ctx.get("manipulation_score", 0) > 70
    key = f"veto:{symbol}"
    val = json.dumps({"veto": veto, "ts": db.now(),
                      "reason": f"crash={crash_band}, manip={ctx.get('manipulation_score', 0)}"})
    conn.execute("INSERT OR REPLACE INTO risk_state VALUES (?,?,?)",
                 (key, val, db.now()))
    conn.commit()
    return veto


def broker_veto_fn(conn, symbol):
    """Callback dla broker.set_veto_fn: (True, powód) gdy zakup zablokowany.
    Stan weta ważny 2 h; po tym czasie traktowany jako nieaktywny."""
    for key in (f"veto:{symbol}", "veto:ALL"):
        row = conn.execute("SELECT value FROM risk_state WHERE key=?", (key,)).fetchone()
        if not row:
            continue
        try:
            st = json.loads(row["value"])
        except Exception:
            continue
        if st.get("veto") and db.now() - st.get("ts", 0) < 2 * 3600:
            return True, f"{key}: {st.get('reason')}"
    return False, ""


# ------------------------------------------------------------------ ewaluacja OOS
def evaluate_votes(conn, prices, horizon_sec=VOTE_HORIZON_SEC):
    """Uzupełnia correct dla głosów starszych niż horyzont: BUY trafny, gdy
    cena wzrosła >0,1%; SELL, gdy spadła >0,1%; HOLD, gdy |ruch| <= 0,5%.
    Cena odniesienia z uzasadnienia głosu (ref_price)."""
    due = conn.execute(
        "SELECT id, vote, justification FROM agent_votes "
        "WHERE correct IS NULL AND ts <= ? AND justification IS NOT NULL",
        (db.now() - horizon_sec,)).fetchall()
    n = 0
    for row in due:
        try:
            just = json.loads(row["justification"] or "{}")
        except Exception:
            continue
        ref = just.get("ref_price")
        # symbol z rekordu
        sym = conn.execute("SELECT symbol FROM agent_votes WHERE id=?",
                           (row["id"],)).fetchone()["symbol"]
        cur = (prices or {}).get(sym)
        if not ref or not cur:
            continue
        move = cur / ref - 1
        if row["vote"] == "BUY":
            correct = 1 if move > 0.001 else 0
        elif row["vote"] == "SELL":
            correct = 1 if move < -0.001 else 0
        elif row["vote"] == "HOLD":
            correct = 1 if abs(move) <= 0.005 else 0
        else:
            continue  # ABSTAIN bez oceny
        conn.execute("UPDATE agent_votes SET correct=? WHERE id=?",
                     (correct, row["id"]))
        n += 1
    conn.commit()
    return n
