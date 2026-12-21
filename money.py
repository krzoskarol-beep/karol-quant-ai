"""Reprezentacja finansowa oparta o Decimal (Etap 1 audytu).

Polityka precyzji:
- pieniądze (USD): kwantyzacja do 1e-8 przy zapisie, arytmetyka w Decimal;
  uzgadnianie salda (reconcile) liczy wyłącznie w Decimal z tolerancją 0,01 USD,
- ilości aktywów: kwantyzacja do 1e-8,
- ceny: kwantyzacja do 1e-8.

Powód: float64 nie reprezentuje dokładnie kwot dziesiętnych; suma wielu
transakcji we float dryfuje. Decimal(str(x)) odtwarza zapisaną wartość
dziesiętną bez dryfu, bo wszystkie zapisy przechodzą przez kwantyzację tutaj.
"""
from decimal import Decimal, ROUND_HALF_UP

Q8 = Decimal("0.00000001")
CENT = Decimal("0.01")


def D(x):
    """Dowolna wartość liczbowa -> Decimal bez artefaktów float."""
    if isinstance(x, Decimal):
        return x
    if x is None:
        return Decimal("0")
    return Decimal(str(x))


def q_money(x):
    return D(x).quantize(Q8, rounding=ROUND_HALF_UP)


def q_qty(x):
    return D(x).quantize(Q8, rounding=ROUND_HALF_UP)


def q_price(x):
    return D(x).quantize(Q8, rounding=ROUND_HALF_UP)


def f(x):
    """Decimal -> float do zapisu w SQLite REAL (wartość po kwantyzacji)."""
    return float(D(x))
