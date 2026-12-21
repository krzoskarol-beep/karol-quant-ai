"""ALTERNATYWNE DECYZJE — Counterfactual Engine (rozdz. 26).

Każda decyzja BUY/SELL generuje hipotetyczne scenariusze zapisywane jako zadania
ewaluacji w tabeli experiments. Oceny dojrzewają z czasem (5m -> 30d) i są
przeliczane przy kolejnych przebiegach cyklu. Wyników z przyszłości NIE wolno
używać do zmiany historycznych decyzji — służą wyłącznie klasyfikacji błędów.
"""
import db

BUY_SCENARIOS = [  # (nazwa, opóźnienie s, korekta ceny %)
    ("buy_+5m", 300, 0.0), ("buy_+15m", 900, 0.0), ("buy_+1h", 3600, 0.0),
    ("buy_-1pct", 0, -1.0), ("buy_-3pct", 0, -3.0), ("buy_none", 0, None),
]
SELL_SCENARIOS = [
    ("sell_hold", 0, 1.0), ("sell_25pct", 0, 0.25), ("sell_50pct", 0, 0.50),
    ("sell_trailing", 0, -1.0), ("sell_earlier", -3600, 0.0),
]
HORIZONS_SEC = [300, 900, 3600, 4 * 3600, 12 * 3600, 24 * 3600,
                3 * 86400, 7 * 86400, 30 * 86400]


def register_for_decision(conn, decision_id, portfolio_id, symbol, side, price):
    """Tworzy zadania ewaluacji dla jednej decyzji (horyzont bazowy: 24h)."""
    n = 0
    if side == "BUY":
        for name, delay, adj in BUY_SCENARIOS:
            conn.execute(
                "INSERT INTO experiments(kind, ref_id, portfolio_id, symbol, scenario,"
                " base_price, base_ts, eval_after_sec) VALUES (?,?,?,?,?,?,?,?)",
                ("counterfactual", decision_id, portfolio_id, symbol, name,
                 price, db.now(), 24 * 3600 + delay))
            n += 1
    elif side == "SELL":
        for name, _, _ in SELL_SCENARIOS:
            conn.execute(
                "INSERT INTO experiments(kind, ref_id, portfolio_id, symbol, scenario,"
                " base_price, base_ts, eval_after_sec) VALUES (?,?,?,?,?,?,?,?)",
                ("counterfactual", decision_id, portfolio_id, symbol, name,
                 price, db.now(), 24 * 3600))
            n += 1
    conn.commit()
    return n


def evaluate_due(conn, prices_now):
    """Przelicza dojrzałe eksperymenty. Zwraca liczbę ocenionych.

    Wynik scenariusza = hipotetyczna przewaga/niedobór względem decyzji bazowej
    w % (dla BUY: ile taniej/drożej kupiłby scenariusz licząc do bieżącej ceny).
    """
    now = db.now()
    rows = conn.execute(
        "SELECT * FROM experiments WHERE evaluated=0 AND base_ts + eval_after_sec <= ?",
        (now,)).fetchall()
    done = 0
    for r in rows:
        cur = prices_now.get(r["symbol"])
        if cur is None or not r["base_price"]:
            continue
        scen = r["scenario"]
        base_ret = cur / r["base_price"] - 1  # zwrot z decyzji bazowej
        if scen.startswith("buy_"):
            if scen == "buy_none":
                result = -base_ret * 100  # brak zakupu: 'wynik' = uniknięty zwrot
            else:
                adj = {"buy_-1pct": -0.01, "buy_-3pct": -0.03}.get(scen, 0.0)
                scen_price = r["base_price"] * (1 + adj)
                result = (cur / scen_price - 1 - base_ret) * 100
        elif scen == "sell_hold":
            result = base_ret * 100  # trzymanie dalej dałoby ten zwrot
        elif scen in ("sell_25pct", "sell_50pct"):
            frac = 0.25 if scen == "sell_25pct" else 0.50
            result = base_ret * 100 * (1 - frac) * -1
        else:
            result = 0.0
        conn.execute(
            "UPDATE experiments SET evaluated=1, result_pct=?, eval_ts=? WHERE id=?",
            (round(result, 4), now, r["id"]))
        done += 1
    conn.commit()
    return done


def costliest_error_types(conn, limit=10):
    """Klasyfikacja: które typy decyzji/scenariuszy kosztują najwięcej (rozdz. 26)."""
    rows = conn.execute(
        "SELECT scenario, COUNT(*) n, AVG(result_pct) avg_result, SUM(result_pct) total "
        "FROM experiments WHERE evaluated=1 GROUP BY scenario ORDER BY total ASC LIMIT ?",
        (limit,)).fetchall()
    return [dict(r) for r in rows]
