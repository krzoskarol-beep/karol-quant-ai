"""Centralna walidacja jakości i świeżości danych rynkowych (audyt v2, P0-2).

Zasada: żadna cena ani książka zleceń nie wchodzi do decyzji bez walidacji
— znacznik czasu, źródło, TTL. Dane nieświeże, z przyszłości, NaN/inf,
<= 0 albo strukturalnie uszkodzone są ODRZUCANE z jawnym powodem, nigdy
po cichu podstawiane.

Stałe TTL mieszkają tutaj (config.py jest zamrożony dla tego zadania):
- cena ze świec: TTL = 2 x interwał świecy (świeca 1h -> 7200 s),
- książka zleceń: TTL 60 s,
- tolerancja zegara dla timestampów z przyszłości: 60 s.

Uwaga o książkach bez znacznika czasu: część producentów książek
(ws_stream.BookSync.top(), książki syntetyczne w testach) nie niesie pola
ts. Dla nich validate_book przy require_timestamp=False nie egzekwuje
świeżości (nie da się jej zweryfikować), ale PEŁNA walidacja strukturalna
(pustość, crossed, poziomy <= 0, NaN) obowiązuje zawsze. Książki z
fetch_book zawsze mają ts i są sprawdzane także pod kątem świeżości.
"""
import math
import time
from dataclasses import dataclass, field

FUTURE_TOLERANCE_SEC = 60
BOOK_TTL_SEC = 60
CANDLE_TTL_MULTIPLIER = 2

INTERVAL_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600, "12h": 43200,
    "1d": 86400, "1w": 604800,
}


def candle_ttl_sec(interval):
    """TTL ceny ze świecy = 2 x interwał świecy (nieznany interwał -> 1h)."""
    return CANDLE_TTL_MULTIPLIER * INTERVAL_SECONDS.get(interval, 3600)


@dataclass
class QualityStatus:
    ok: bool
    reason: str = "ok"
    symbol: str | None = None
    source: str | None = None
    ts: float | None = None
    age_sec: float | None = None
    detail: dict = field(default_factory=dict)

    def __bool__(self):
        return self.ok


def _is_finite_number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) \
        and math.isfinite(float(x))


def validate_price(symbol, price, ts, source="unknown", now=None,
                   ttl_sec=None, volume=None):
    """Waliduje pojedynczą cenę. Zwraca QualityStatus (ok=False + powód
    przy odrzuceniu): NaN/inf, cena <= 0, wolumen < 0, brak timestampu,
    timestamp z przyszłości (> now + tolerancja) albo starszy niż TTL."""
    now = time.time() if now is None else now
    if ttl_sec is None:
        ttl_sec = candle_ttl_sec("1h")
    base = {"symbol": symbol, "source": source, "ts": ts}
    if not _is_finite_number(price):
        return QualityStatus(False, "price_not_finite", **base)
    if float(price) <= 0:
        return QualityStatus(False, "price_not_positive", **base)
    if volume is not None:
        if not _is_finite_number(volume):
            return QualityStatus(False, "volume_not_finite", **base)
        if float(volume) < 0:
            return QualityStatus(False, "volume_negative", **base)
    if ts is None or not _is_finite_number(ts):
        return QualityStatus(False, "missing_timestamp", **base)
    age = now - float(ts)
    if age < -FUTURE_TOLERANCE_SEC:
        return QualityStatus(False, "future_timestamp", age_sec=age, **base)
    if age > ttl_sec:
        return QualityStatus(False, "stale", age_sec=age,
                             detail={"ttl_sec": ttl_sec}, **base)
    return QualityStatus(True, "ok", age_sec=age, **base)


def _validate_levels(levels, side):
    """Zwraca powód odrzucenia poziomów albo None, gdy poziomy są poprawne."""
    if not isinstance(levels, (list, tuple)) or len(levels) == 0:
        return f"empty_{side}"
    for lvl in levels:
        try:
            price, qty = float(lvl[0]), float(lvl[1])
        except (TypeError, ValueError, IndexError):
            return f"malformed_level_{side}"
        if not math.isfinite(price) or not math.isfinite(qty):
            return f"non_finite_level_{side}"
        if price <= 0:
            return f"non_positive_price_{side}"
        if qty <= 0:
            return f"non_positive_qty_{side}"
    return None


def validate_book(book, now=None, ttl_sec=BOOK_TTL_SEC, require_timestamp=False):
    """Waliduje książkę zleceń {bids, asks, ts, ...}. Odrzuca: brak kluczy,
    puste strony, poziomy z ceną <= 0 / ilością <= 0 / NaN, crossed book
    (best bid >= best ask), timestamp z przyszłości oraz — gdy książka ma
    ts — wiek powyżej TTL. Brak ts odrzuca tylko przy require_timestamp."""
    now = time.time() if now is None else now
    if not isinstance(book, dict):
        return QualityStatus(False, "book_not_a_dict")
    if "bids" not in book or "asks" not in book:
        return QualityStatus(False, "missing_book_keys",
                             symbol=book.get("symbol"))
    for side in ("bids", "asks"):
        reason = _validate_levels(book[side], side)
        if reason:
            return QualityStatus(False, reason, symbol=book.get("symbol"))
    best_bid = max(float(l[0]) for l in book["bids"])
    best_ask = min(float(l[0]) for l in book["asks"])
    if best_bid >= best_ask:
        return QualityStatus(False, "crossed_book", symbol=book.get("symbol"),
                             detail={"best_bid": best_bid, "best_ask": best_ask})
    ts = book.get("ts")
    if ts is None or not _is_finite_number(ts) or float(ts) <= 0:
        if require_timestamp:
            return QualityStatus(False, "missing_timestamp",
                                 symbol=book.get("symbol"))
        return QualityStatus(True, "ok_no_timestamp", symbol=book.get("symbol"))
    age = now - float(ts)
    if age < -FUTURE_TOLERANCE_SEC:
        return QualityStatus(False, "future_timestamp", ts=float(ts),
                             age_sec=age, symbol=book.get("symbol"))
    if age > ttl_sec:
        return QualityStatus(False, "stale_book", ts=float(ts), age_sec=age,
                             symbol=book.get("symbol"),
                             detail={"ttl_sec": ttl_sec})
    return QualityStatus(True, "ok", ts=float(ts), age_sec=age,
                         symbol=book.get("symbol"))
