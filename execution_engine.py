"""Silnik wykonania po RZECZYWISTYM order booku (Etap 2 audytu).

Zastępuje formułowy model poślizgu i równe chunki partial fills:
- pobiera prawdziwą książkę zleceń (Binance / Kraken / Coinbase — publiczne
  endpointy bez klucza),
- kupuje po asks, sprzedaje po bids, CHODZI po poziomach głębokości,
- częściowe realizacje wynikają z głębokości poziomów (nie z równego podziału),
- liczy VWAP wykonania, rzeczywisty spread i koszt poślizgu względem best bid/ask,
- modeluje opóźnienie wykonania per giełda (wartość zapisywana w metadanych),
- prowizje konfigurowalne per giełda (config.EXCHANGE_FEES; referencyjnie
  Kraken 0,4%, Binance 0,1%, Coinbase 0,6%),
- minimalne wielkości zleceń per giełda,
- brak płynności => status PARTIAL/REJECTED z jawna kwotą niewykonaną.

Paper trading: silnik wyłącznie planuje realizacje; księgowanie robi broker.
"""
import logging
import time
from decimal import Decimal

import requests

import config
import data_quality
import precision as precision_mod
from money import D, q_money, q_price, q_qty

log = logging.getLogger("quant.execution")

_session = requests.Session()
_session.headers.update(config.HTTP_HEADERS)

KRAKEN_PAIRS = {"BTCUSDT": "XBTUSD", "ETHUSDT": "ETHUSD", "SOLUSDT": "SOLUSD",
                "XRPUSDT": "XRPUSD", "DOGEUSDT": "DOGEUSD", "ADAUSDT": "ADAUSD",
                "LINKUSDT": "LINKUSD", "AVAXUSDT": "AVAXUSD"}

# Audyt v5 (P0): dopuszczalne klucze `result` odpowiedzi Krakena dla danego
# symbolu. Kraken zwraca książkę pod KANONICZNĄ nazwą pary (np. XXBTZUSD
# dla XBTUSD, XETHZUSD dla ETHUSD), a niekoniecznie pod nazwą zapytaną —
# obie formy są poprawne, ale WYŁĄCZNIE dla właściwego symbolu. Klucz
# spoza tego zbioru = cudza książka (np. XETHZUSD przy zapytaniu o BTC)
# i pobranie musi zostać odrzucone, nigdy użyte.
KRAKEN_RESULT_PAIRS = {
    "BTCUSDT": ("XBTUSD", "XXBTZUSD"),
    "ETHUSDT": ("ETHUSD", "XETHZUSD"),
    "SOLUSDT": ("SOLUSD",),
    "XRPUSDT": ("XRPUSD", "XXRPZUSD"),
    "DOGEUSDT": ("DOGEUSD", "XDGUSD", "XXDGZUSD"),
    "ADAUSDT": ("ADAUSD",),
    "LINKUSDT": ("LINKUSD",),
    "AVAXUSDT": ("AVAXUSD",),
}


def _get(url, params=None, timeout=config.REQUEST_TIMEOUT):
    r = _session.get(url, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _norm(levels):
    """Normalizuje poziomy książki z odpowiedzi API. Uszkodzony poziom
    (nieparsowalny, NaN/inf, cena <= 0, ilość <= 0) = błąd całej książki,
    NIE ciche przefiltrowanie — śmieci z API nie wolno zamieniać w książkę."""
    out = []
    for lvl in levels:
        try:
            price, qty = float(lvl[0]), float(lvl[1])
        except (TypeError, ValueError, IndexError) as e:
            raise ValueError(f"uszkodzony poziom książki: {lvl!r}") from e
        if price != price or qty != qty or price in (float("inf"), float("-inf")) \
                or qty in (float("inf"), float("-inf")):
            raise ValueError(f"nieliczbowy poziom książki: {lvl!r}")
        if price <= 0 or qty <= 0:
            raise ValueError(f"poziom książki <= 0: {lvl!r}")
        out.append((price, qty))
    return out


def fetch_book(exchange, symbol, limit=100):
    """Pobiera znormalizowaną książkę: {bids: [(price, qty)], asks: [...], ts, exchange}.
    Rzuca wyjątek, gdy źródło niedostępne (broker przechodzi wtedy na fallback)."""
    if exchange == "binance":
        d = _get(f"{config.BINANCE_BASE}/api/v3/depth",
                 {"symbol": symbol, "limit": limit})
        if not isinstance(d, dict) or "bids" not in d or "asks" not in d:
            raise ValueError(f"binance: odpowiedź depth bez bids/asks dla {symbol}")
        bids, asks = _norm(d["bids"]), _norm(d["asks"])
    elif exchange == "kraken":
        pair = KRAKEN_PAIRS.get(symbol)
        if not pair:
            raise ValueError(f"kraken: brak mapowania dla {symbol}")
        d = _get("https://api.kraken.com/0/public/Depth",
                 {"pair": pair, "count": limit})
        if not isinstance(d, dict) or d.get("error"):
            raise RuntimeError(f"kraken: {d.get('error') if isinstance(d, dict) else d}")
        if not d.get("result") or not isinstance(d.get("result"), dict):
            raise ValueError(f"kraken: pusta odpowiedź depth dla {symbol}")
        # Audyt v5 (P0): NIE bierzemy pierwszego elementu `result` —
        # wybieramy wyłącznie wpis, którego para odpowiada zapytanemu
        # symbolowi. Brak takiego wpisu = odrzucenie pobrania.
        result = {str(k).upper(): v for k, v in d["result"].items()}
        expected = KRAKEN_RESULT_PAIRS.get(symbol, (pair,))
        returned_pair = next((p for p in expected if p in result), None)
        if returned_pair is None:
            raise ValueError(
                f"kraken: niezgodność pary — zapytano {symbol} ({pair}), "
                f"odpowiedź zawiera {sorted(result)}, oczekiwano jednej z "
                f"{list(expected)}")
        book = result[returned_pair]
        if not isinstance(book, dict) or "bids" not in book or "asks" not in book:
            raise ValueError(f"kraken: odpowiedź depth bez bids/asks dla {symbol}")
        bids = _norm([(p, q) for p, q, *_ in book["bids"]])
        asks = _norm([(p, q) for p, q, *_ in book["asks"]])
    elif exchange == "coinbase":
        product = symbol.replace("USDT", "-USD")
        d = _get(f"https://api.exchange.coinbase.com/products/{product}/book",
                 {"level": 2})
        if not isinstance(d, dict) or "bids" not in d or "asks" not in d:
            raise ValueError(f"coinbase: odpowiedź book bez bids/asks dla {symbol}")
        bids = _norm([(p, q) for p, q, *_ in d["bids"]])
        asks = _norm([(p, q) for p, q, *_ in d["asks"]])
    else:
        raise ValueError(f"nieznana giełda: {exchange}")
    book = {"bids": bids, "asks": asks, "ts": int(time.time()),
            "exchange": exchange, "symbol": symbol}
    st = data_quality.validate_book(book, require_timestamp=True)
    if not st.ok:
        raise ValueError(f"książka {exchange}/{symbol} odrzucona: {st.reason}")
    return book


def book_stats(book):
    bids, asks = book["bids"], book["asks"]
    best_bid = bids[0][0] if bids else 0.0
    best_ask = asks[0][0] if asks else 0.0
    mid = (best_bid + best_ask) / 2 if best_bid and best_ask else 0.0
    spread_pct = ((best_ask - best_bid) / mid * 100) if mid else 0.0
    return {"best_bid": best_bid, "best_ask": best_ask, "mid": mid,
            "spread_pct": spread_pct,
            "bid_depth_usd": sum(p * q for p, q in bids),
            "ask_depth_usd": sum(p * q for p, q in asks)}


def plan_fills(book, side, notional=None, qty=None, exchange="binance",
               symbol=None):
    """Planuje realizacje zlecenia po poziomach książki.

    Zwraca {fills: [{qty, price, gross, fee, slippage}], status, vwap,
    spread_pct, latency_ms, filled_qty, unfilled_qty, unfilled_usd}.
    Każdy poziom książki = osobny fill (częściowe realizacje z głębokości).
    Książka nieświeża albo uszkodzona (pusta, crossed, poziomy <= 0 / NaN,
    timestamp z przyszłości lub starszy niż TTL) => ValueError; planowanie
    na śmieciach jest gorsze niż brak planu (broker odrzuca wtedy zlecenie).

    Audyt v6 (pkt 3): precyzja giełdy (precision.py) — cena każdego filla
    jest normalizowana W DÓŁ do tick size symbolu, ilość W DÓŁ do step
    size, a fill, który po normalizacji spada poniżej min_qty albo
    min_notional symbolu, NIE powstaje (dust — np. resztka budżetu
    0,00000008 ADA — jest odrzucany, nie wykonywany). Symbol: jawny
    argument albo pole 'symbol' książki.
    """
    # Audyt v3 (P0-3): timestamp jest OBOWIĄZKOWY — książka z ts=0 albo
    # bez ts nie przechodzi już jako ok_no_timestamp.
    st = data_quality.validate_book(book, require_timestamp=True)
    if not st.ok:
        raise ValueError(f"plan_fills: książka odrzucona: {st.reason}")
    symbol = symbol or (book.get("symbol") if isinstance(book, dict) else None)
    prec = precision_mod.get_precision(symbol) if symbol \
        else precision_mod.DEFAULT_USDT
    fee_rate = D(str(config.EXCHANGE_FEES.get(exchange, config.FEE_RATE)))
    min_order = max(
        D(str(config.EXCHANGE_MIN_ORDER_USD.get(exchange, config.MIN_ORDER_USD))),
        D(prec.min_notional))
    latency_ms = config.EXECUTION_LATENCY_MS.get(exchange, 100)
    stats = book_stats(book)
    levels = book["asks"] if side == "BUY" else book["bids"]
    best = stats["best_ask"] if side == "BUY" else stats["best_bid"]
    fills = []
    filled_qty = D(0)
    spent = D(0)  # gross+fee dla BUY / gross dla SELL

    if side == "BUY":
        budget = None
        if notional is not None:
            budget = D(notional)
        target_qty = D(qty) if qty is not None else None
        for price_s, avail in levels:
            price = precision_mod.floor_to_tick(D(str(price_s)), prec)
            avail = D(str(avail))
            if price <= 0:
                continue
            limited_by_order = False  # take < avail, bo kończy się budżet/cel
            if target_qty is not None:
                take_raw = min(avail, target_qty - filled_qty)
                if take_raw <= 0:
                    break
                limited_by_order = take_raw < avail
            else:
                # ile możemy kupić na tym poziomie w ramach budżetu (z prowizją)
                room = budget - spent
                if room <= 0:
                    break
                max_qty_by_budget = room / (price * (Decimal(1) + fee_rate)) \
                    if config.INCLUDE_FEE_IN_BUDGET else room / price
                take_raw = min(avail, max_qty_by_budget)
                if take_raw <= 0:
                    break
                limited_by_order = take_raw < avail
            # V6: normalizacja do step size (w dół); resztka poniżej
            # min_qty/min_notional NIE jest wykonywana jako dust.
            take = precision_mod.floor_to_step(take_raw, prec)
            if take <= 0:
                if limited_by_order:
                    break
                continue
            gross = q_money(take * price)
            fee = q_money(gross * fee_rate)
            if target_qty is None and config.INCLUDE_FEE_IN_BUDGET \
                    and gross + fee > budget - spent:
                take = precision_mod.floor_to_step(
                    (budget - spent) / (price * (Decimal(1) + fee_rate)), prec)
                if take <= 0:
                    break
                gross = q_money(take * price)
                fee = q_money(gross * fee_rate)
            ok, _why = precision_mod.fill_ok(take, price, prec)
            if not ok:
                # poziom-dust (cały poziom poniżej minimum) pomijamy;
                # resztka ograniczona budżetem/celem kończy planowanie.
                if limited_by_order:
                    break
                continue
            slip = q_money(abs(price - D(str(best))) * take) if best else D(0)
            fills.append({"qty": q_qty(take), "price": q_price(price),
                          "gross": gross, "fee": fee, "slippage": slip})
            filled_qty += take
            spent += gross + fee
            if target_qty is not None and filled_qty >= target_qty:
                break
            if budget is not None and spent >= budget:
                break
    else:  # SELL
        target_qty = D(qty) if qty is not None else None
        if target_qty is None and notional is not None and best:
            target_qty = D(notional) / D(str(best))
        if target_qty is None:
            return {"fills": [], "status": "REJECTED", "reason": "brak qty/notional"}
        for price_s, avail in levels:
            price = precision_mod.floor_to_tick(D(str(price_s)), prec)
            avail = D(str(avail))
            if price <= 0:
                continue
            take_raw = min(avail, target_qty - filled_qty)
            if take_raw <= 0:
                break
            # V6: normalizacja do step size (w dół) + minima jak po stronie BUY.
            take = precision_mod.floor_to_step(take_raw, prec)
            if take <= 0:
                if take_raw < avail:
                    break
                continue
            gross = q_money(take * price)
            fee = q_money(gross * fee_rate)
            ok, _why = precision_mod.fill_ok(take, price, prec)
            if not ok:
                if take_raw < avail:
                    break
                continue
            slip = q_money(abs(D(str(best)) - price) * take) if best else D(0)
            fills.append({"qty": q_qty(take), "price": q_price(price),
                          "gross": gross, "fee": fee, "slippage": slip})
            filled_qty += take
            if filled_qty >= target_qty:
                break

    total_gross = sum((fl["gross"] for fl in fills), D(0))
    total_qty = sum((fl["qty"] for fl in fills), D(0))
    vwap = q_price(total_gross / total_qty) if total_qty > 0 else D(0)
    if not fills or total_gross < min_order:
        status = "REJECTED" if not fills else "PARTIAL"
        if total_gross < min_order and fills:
            fills = []  # poniżej minimum giełdy — zlecenie niewykonane
        return {"fills": fills, "status": status, "vwap": 0.0,
                "spread_pct": stats["spread_pct"], "latency_ms": latency_ms,
                "filled_qty": 0.0, "reason": "poniżej min. zlecenia lub brak płynności"}
    unfilled_qty = None
    if side == "SELL" or qty is not None:
        want = D(qty) if qty is not None else (D(notional) / D(str(best)) if best else D(0))
        unfilled_qty = max(D(0), want - total_qty)
    status = "FILLED"
    if unfilled_qty is not None and unfilled_qty > D("0.00000001"):
        status = "PARTIAL"
    if side == "BUY" and notional is not None and qty is None:
        # budżet niewykorzystany w całości przy wyczerpanej książce = partial
        if spent < D(notional) * D("0.999") and len(fills) == len(levels):
            status = "PARTIAL"
    return {"fills": fills, "status": status, "vwap": float(vwap),
            "spread_pct": stats["spread_pct"], "latency_ms": latency_ms,
            "filled_qty": float(total_qty),
            "unfilled_qty": float(unfilled_qty) if unfilled_qty is not None else None,
            "total_gross": float(total_gross)}
