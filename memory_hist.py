"""HISTORYCZNA PAMIĘĆ SYSTEMU (rozdz. 36).

Wszystko w SQLite (decyzje z Decision ID, transakcje, sygnały, eksperymenty).
Wyszukiwanie podobnych historycznych sytuacji rynkowych po wektorze cech:
ile razy wystąpiła, medianowy wynik, najgorszy wynik, obsunięcie, skuteczność
po kosztach.
"""
import numpy as np

import db
import indicators


def build_situation_index(conn, market):
    """Buduje indeks sytuacji: dla każdego symbolu i świecy — wektor cech + wynik 24h."""
    index = []
    for sym, df in market.items():
        if df is None or len(df) < 60:
            continue
        for i in range(35, len(df) - 24):
            vec = indicators.feature_vector(df.iloc[i])
            fwd = df["close"].iloc[i + 24] / df["close"].iloc[i] - 1
            window = df["close"].iloc[i:i + 24]
            peak = window.cummax()
            dd = float(((peak - window) / peak).max())
            index.append({"symbol": sym, "ts": int(df["open_time"].iloc[i]),
                          "vec": vec, "fwd_ret": float(fwd), "max_dd": dd})
    return index


def find_similar(index, query_vec, top_k=30, cost_rate=0.002):
    """Zwraca statystyki podobnych sytuacji (wynik po kosztach transakcyjnych)."""
    if not index:
        return {"count": 0, "note": "brak indeksu historycznego"}
    dists = [(float(np.linalg.norm(e["vec"] - query_vec)), e) for e in index]
    dists.sort(key=lambda x: x[0])
    near = [e for _, e in dists[:top_k]]
    rets = np.array([e["fwd_ret"] - cost_rate for e in near])  # po kosztach
    wins = float(np.mean(rets > 0)) if len(rets) else 0.0
    return {
        "count": len(near),
        "median_result_pct": round(float(np.median(rets)) * 100, 3) if len(rets) else None,
        "worst_result_pct": round(float(np.min(rets)) * 100, 3) if len(rets) else None,
        "best_result_pct": round(float(np.max(rets)) * 100, 3) if len(rets) else None,
        "max_drawdown_pct": round(max(e["max_dd"] for e in near) * 100, 3) if near else None,
        "win_rate_after_costs": round(wins, 3),
    }


def decision_history(conn, limit=50):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM decisions ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()]


def decision_detail(conn, decision_id):
    d = conn.execute("SELECT * FROM decisions WHERE decision_id=?",
                     (decision_id,)).fetchone()
    if not d:
        return None
    trades = conn.execute("SELECT * FROM trades WHERE decision_id=?",
                          (decision_id,)).fetchall()
    return {"decision": dict(d), "trades": [dict(t) for t in trades]}
