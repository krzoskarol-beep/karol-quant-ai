"""Audyt v2 — P3-28: testy własnościowe (property-based) brokera.

Dla dowolnej sekwencji losowych operacji BUY/SELL (legacy i order book):
- gotówka nigdy nie jest ujemna,
- pozycje nigdy nie są ujemne ani nie przekraczają tego, co kupiono,
- reconcile (dziennik vs stan) zawsze zgodny,
- suma sprzedanej ilości <= suma kupionej.
"""
import random

import auditor

def _book():
    # audyt v3 (P0-3): świeży timestamp książki
    import time
    return {"bids": [(99.0, 10.0), (98.0, 10.0)], "asks": [(101.0, 10.0), (102.0, 10.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}


def _run_sequence(conn, broker, pf, seed, totals):
    rng = random.Random(seed)
    bought, sold = totals
    price = 100.0
    for i in range(40):
        price = max(1.0, price * (1 + rng.uniform(-0.2, 0.2)))
        side = rng.choice(["BUY", "SELL", "SELL"])
        notional = rng.uniform(100, 20000)
        qty = rng.uniform(0.01, 2.0) if side == "SELL" else None
        use_book = rng.random() < 0.5
        fills = broker.execute(
            pf, "BTCUSDT", side, qty=qty, notional=notional if side == "BUY" else None,
            price=price, decision_id=f"DEC-PROP-{seed}-{i}", reason="property",
            book=_book() if use_book else None)
        for f in fills or []:
            if side == "BUY":
                bought += f["qty"]
            else:
                sold += f["qty"]
        pf_row = broker.get_portfolio(pf)
        assert pf_row["cash"] >= -0.01, f"ujemna gotówka seed={seed} i={i}"
        pos = broker.get_position(pf, "BTCUSDT")
        assert pos is None or pos["qty"] > 0
    assert sold <= bought + 1e-9, f"sprzedano więcej niż kupiono: {sold} > {bought}"
    rec = auditor.reconcile(conn, pf)
    assert rec["ok"], rec
    return bought, sold


def test_property_random_sequences_legacy_and_book(conn, broker, pf):
    totals = (0.0, 0.0)  # pozycja przechodzi między sekwencjami — liczniki kumulatywne
    for seed in (1, 7, 42):
        totals = _run_sequence(conn, broker, pf, seed, totals)


def test_property_repeated_decision_never_doubles(conn, broker, pf):
    # ta sama decyzja ponawiana wielokrotnie = jedno wykonanie (idempotencja)
    for _ in range(5):
        broker.execute(pf, "BTCUSDT", "BUY", notional=5000.0, price=100.0,
                       decision_id="DEC-PROP-IDEM", reason="property")
    n = conn.execute("SELECT COUNT(DISTINCT order_id) c FROM trades "
                     "WHERE portfolio_id=? AND decision_id='DEC-PROP-IDEM'",
                     (pf,)).fetchone()["c"]
    assert n == 1
    assert auditor.reconcile(conn, pf)["ok"]
