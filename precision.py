"""Reguły precyzji giełdy (AUDYT V6, pkt 3).

Każdy symbol uniwersum systemu ma zdefiniowane:
- step_size   — krok ilości (LOT_SIZE stepSize): ilość wykonania musi być
                jego wielokrotnością; normalizacja zawsze W DÓŁ,
- tick_size   — krok ceny (PRICE_FILTER tickSize): cena wykonania musi być
                jego wielokrotnością; normalizacja zawsze W DÓŁ,
- min_qty     — minimalna ilość wykonania (LOT_SIZE minQty),
- min_notional — minimalna wartość wykonania (MIN_NOTIONAL) w USD/USDT.

Źródła / założenia:
- Pary USDT z config.CRYPTO_SYMBOLS: wartości wzorowane na filtrach
  Binance Spot exchangeInfo dla tych par (LOT_SIZE / PRICE_FILTER /
  MIN_NOTIONAL; snapshot reguł znanych z dokumentacji Binance, min_notional
  5 USDT dla par USDT). To paper trading — reguły są egzekwowane lokalnie,
  nie pobierane na żywo; przy rozbieżności z bieżącym exchangeInfo
  rozstrzyga ostrożniejsza (większa) wartość z tej tabeli.
- Pozostałe pary *USDT (dynamiczne uniwersum top-100 z Binance,
  universe.fetch_top_usdt_pairs): konserwatywny odpowiednik DEFAULT_USDT
  (step 0,0001, tick 0,0001, min_notional 10 USDT) — ostrzejszy niż
  typowy MIN_NOTIONAL Binance, żeby resztki po zaokrągleniach nigdy nie
  przeszły jako dust.
- Akcje/ETF USA (universe.EQUITY_TICKERS) i tickery makro: rynek USA nie
  ma step/tick w sensie Binance; przyjęto konserwatywnie handel całymi
  akcjami (step 1, min_qty 1), tick 0,01 USD (cent — standardowy
  przyrost cen akcji USA) i min_notional 10 USD. Indeksy/makro (^GSPC
  itd.) nie są bezpośrednio handlowalne — reguła jest placeholderem
  ostrożnościowym, gdyby taki symbol trafił do brokera.
- Symbol nieznany: DEFAULT_USDT dla par *USDT, w pozostałych przypadkach
  reguła akcyjna (całe jednostki, tick 0,01, min_notional 10).

Egzekwowanie: execution_engine.plan_fills (ścieżka orderbook) oraz
broker.PaperBroker (normalizacja zlecenia, plan legacy, przycinanie do
limitu ekspozycji i ostateczna bramka filli przed zapisem). Fill poniżej
min_qty / min_notional albo po normalizacji = 0 NIE jest wykonywany —
jest odrzucany/pomijany z jawnym powodem w rekordzie zlecenia.
"""
from decimal import Decimal, ROUND_DOWN
from typing import NamedTuple

from money import D


class SymbolPrecision(NamedTuple):
    step_size: Decimal
    tick_size: Decimal
    min_qty: Decimal
    min_notional: Decimal
    source: str = ""


def _p(step, tick, min_qty, min_notional, source):
    return SymbolPrecision(D(step), D(tick), D(min_qty), D(min_notional), source)


# --- Binance Spot (exchangeInfo: LOT_SIZE / PRICE_FILTER / MIN_NOTIONAL) ---
BINANCE_USDT = {
    "BTCUSDT":  _p("0.00001", "0.01",   "0.00001", "5",  "binance exchangeInfo"),
    "ETHUSDT":  _p("0.0001",  "0.01",   "0.0001",  "5",  "binance exchangeInfo"),
    "SOLUSDT":  _p("0.001",   "0.01",   "0.001",   "5",  "binance exchangeInfo"),
    "XRPUSDT":  _p("0.1",     "0.0001", "0.1",     "5",  "binance exchangeInfo"),
    "DOGEUSDT": _p("1",       "0.0001", "1",       "5",  "binance exchangeInfo"),
    "ADAUSDT":  _p("0.1",     "0.0001", "0.1",     "5",  "binance exchangeInfo"),
    "LINKUSDT": _p("0.01",    "0.001",  "0.01",    "5",  "binance exchangeInfo"),
    "AVAXUSDT": _p("0.01",    "0.01",   "0.01",    "5",  "binance exchangeInfo"),
}

# Konserwatywny odpowiednik dla par USDT spoza tabeli (dynamiczne
# uniwersum Binance) i symboli nieznanych kwotowanych w USDT.
DEFAULT_USDT = _p("0.0001", "0.0001", "0.0001", "10",
                  "konserwatywny odpowiednik Binance (V6)")

# Akcje/ETF USA i makro: całe akcje, tick 1 cent, min 10 USD.
EQUITY_DEFAULT = _p("1", "0.01", "1", "10",
                    "US equities: whole shares, tick 0.01 (założenie V6)")

# Tickery akcyjne/makro używane w systemie (universe.EQUITY_TICKERS,
# config.MACRO_TICKERS, universe.EXTRA_MACRO) — reguła akcyjna powyżej.
EQUITY_SYMBOLS = {
    "SPY", "QQQ", "DIA", "IWM", "VTI",
    "PSX", "MU", "OKTA", "AAPL", "PANW", "JPM", "LLY", "EW",
    "BA", "BE", "CAT", "AVAV", "MP", "V", "SMCI", "CHTR",
    "WDC", "AMAT", "SNDK", "AVGO", "XYZ",
    "^GSPC", "^IXIC", "^VIX", "GC=F", "CL=F", "DX-Y.NYB", "^TNX",
}

PRECISION = dict(BINANCE_USDT)
PRECISION.update({s: EQUITY_DEFAULT for s in EQUITY_SYMBOLS})


def get_precision(symbol):
    """Reguły precyzji dla symbolu — zawsze zwraca SymbolPrecision
    (nieznany symbol dostaje regułę konserwatywną, nigdy brak reguł)."""
    if symbol in PRECISION:
        return PRECISION[symbol]
    if isinstance(symbol, str) and symbol.endswith("USDT"):
        return DEFAULT_USDT
    return EQUITY_DEFAULT


def floor_to_step(qty, prec):
    """Ilość zaokrąglona W DÓŁ do wielokrotności step_size."""
    qty, step = D(qty), D(prec.step_size)
    if step <= 0:
        return D(qty)
    return (qty / step).quantize(Decimal("1"), rounding=ROUND_DOWN) * step


def floor_to_tick(price, prec):
    """Cena zaokrąglona W DÓŁ do wielokrotności tick_size."""
    price, tick = D(price), D(prec.tick_size)
    if tick <= 0:
        return D(price)
    return (price / tick).quantize(Decimal("1"), rounding=ROUND_DOWN) * tick


def fill_ok(qty, price, prec):
    """Czy wykonanie spełnia reguły precyzji: qty >= min_qty, qty
    wielokrotnością step, cena wielokrotnością tick, wartość >=
    min_notional. Zwraca (ok, powód) — powód jawny do rekordu zlecenia."""
    qty, price = D(qty), D(price)
    if qty <= 0:
        return False, "qty=0 po normalizacji do step size"
    if qty < D(prec.min_qty):
        return False, f"qty {qty} < min_qty {prec.min_qty}"
    if floor_to_step(qty, prec) != qty:
        return False, f"qty {qty} nie jest wielokrotnością step {prec.step_size}"
    if price <= 0:
        return False, "cena <= 0"
    if floor_to_tick(price, prec) != price:
        return False, f"cena {price} nie jest wielokrotnością tick {prec.tick_size}"
    if qty * price < D(prec.min_notional):
        return False, (f"notional {qty * price} < min_notional "
                       f"{prec.min_notional}")
    return True, ""


def normalize_fill(qty, price, prec):
    """Normalizuje (qty w dół do step, cena w dół do tick) i sprawdza
    minima. Zwraca (qty, price) po normalizacji albo None, gdy po
    normalizacji wykonanie spada poniżej minimum (dust — nie wykonywać)."""
    q = floor_to_step(qty, prec)
    p = floor_to_tick(price, prec)
    ok, _ = fill_ok(q, p, prec)
    return (q, p) if ok else None
