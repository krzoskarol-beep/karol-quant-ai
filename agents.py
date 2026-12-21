"""WIELOAGENTOWY SYSTEM DECYZYJNY (rozdz. 33) — 12 niezależnych agentów.

Każdy zwraca: BUY / SELL / HOLD / ABSTAIN + pewność, dowody, źródła, ryzyka,
warunki unieważnienia. Risk Manager ma prawo WETA. Wagi głosów pochodzą
z historycznej skuteczności poza próbą (tabela agent_votes, pole correct).
Agenci są deterministycznymi algorytmami — brak płatnych LLM.
"""
import numpy as np

import db

AGENTS = ["Technical Analyst", "Fundamental Analyst", "Whale Tracker",
          "News Analyst", "Macro Analyst", "Risk Manager", "Liquidity Analyst",
          "Market Manipulation Detector", "Machine Learning Analyst",
          "Portfolio Manager", "Contrarian Analyst", "Independent Auditor"]


def _vote(agent, action, conf, evidence, risks, invalid_if):
    return {"agent": agent, "vote": action, "confidence": round(conf, 3),
            "evidence": evidence, "sources": ["market_data_engine"],
            "risks": risks, "invalidation": invalid_if}


def agent_votes(conn, symbol, df, ctx):
    """ctx: depth, funding, sentiment, manipulation_score, crash_band, ml_p, exposure."""
    if df is None or len(df) < 30:
        return [_vote(a, "ABSTAIN", 0.0, {"reason": "brak danych"}, [], "dane dostępne")
                for a in AGENTS]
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
    # 02 Fundamental (heurystyka: kapitalizacja/aktywa sieci ~ trend długi + funding)
    long_trend = close / float(df["close"].iloc[-min(200, len(df) - 1)]) - 1
    votes.append(_vote(AGENTS[1], "BUY" if long_trend > 0.05 else "SELL" if long_trend < -0.05 else "HOLD",
                       0.55, {"long_trend": round(long_trend, 3)}, ["wycena względna nieznana"],
                       "odwrócenie trendu długiego"))
    # 03 Whale
    vol_ratio = float(r["volume"]) / (float(r["vol_sma"]) + 1e-9)
    if vol_ratio > 2.0:
        votes.append(_vote(AGENTS[2], "BUY" if close > float(r["open"]) else "SELL", 0.65,
                           {"vol_ratio": round(vol_ratio, 2)}, ["możliwy wash trading"],
                           "wolumen wraca do normy"))
    else:
        votes.append(_vote(AGENTS[2], "HOLD", 0.4, {"vol_ratio": round(vol_ratio, 2)}, [], "spike wolumenu"))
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
    # 09 ML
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
    # 12 Auditor (głosuje tylko o integralności)
    votes.append(_vote(AGENTS[11], "HOLD", 0.5, {"audit": "patrz auditor.py"},
                       ["niespójność księgowa wstrzymuje handel"], "audyt OK"))
    for v in votes:
        conn.execute("INSERT INTO agent_votes(agent, symbol, vote, confidence, ts)"
                     " VALUES (?,?,?,?,?)",
                     (v["agent"], symbol, v["vote"], v["confidence"], db.now()))
    conn.commit()
    return votes


def agent_weights(conn):
    """Wagi głosów z historycznej skuteczności OOS; brak historii = waga równa."""
    w = {}
    for a in AGENTS:
        row = conn.execute(
            "SELECT COUNT(*) n, SUM(CASE WHEN correct=1 THEN 1 ELSE 0 END) ok "
            "FROM agent_votes WHERE agent=? AND correct IS NOT NULL", (a,)).fetchone()
        if row["n"] and row["n"] >= 10:
            w[a] = 0.5 + (row["ok"] / row["n"])
        else:
            w[a] = 1.0
    return w


def consensus(conn, symbol, df, ctx):
    """Ważony konsensus z wetem Risk Managera. Zwraca (akcja, pewność, głosy)."""
    votes = agent_votes(conn, symbol, df, ctx)
    weights = agent_weights(conn)
    risk = next(v for v in votes if v["agent"] == "Risk Manager")
    if risk.get("veto"):
        return "SELL", 0.9, votes  # weto: brak zakupów, redukcja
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
    return action, round(abs(norm), 3), votes
