"""Uruchomienie usługi strumienia 24/7 z podpiętą ochroną kapitału.

Ochrona (co ~10 s): trailing stopy portfeli głównych + Capital Protection
na najnowszych cenach ze strumienia — niezależnie od godzinnego cyklu analiz.
Analiza (co ~300 s): tylko zapis stanu (pełna analiza = run_cycle.py co godzinę).

Audyt v4 (P0-3): ścieżka ochrony używa WYŁĄCZNIE świeżych cen. Handler
pobiera ceny przez get_fresh_prices (StreamService.fresh_prices — TTL per
instrument, odrzucenie stale/out-of-order/future/NaN), a nie z surowego
słownika cen; przy braku świeżej ceny dla pozycji nie wykonuje ŻADNEJ
akcji (fail-safe), w szczególności nie sprzedaje. Wykonanie sprzedaży
nadal idzie po aktualnej książce zleceń brokera (provider REST/book) —
książka jest źródłem ceny wykonania, nigdy ceny-stale ze strumienia.

Użycie: ./stream.sh start   (albo: .venv/bin/python run_stream.py)
"""
import json
import logging
import math
import signal

import config
import db
import portfolios
import protection
from broker import PaperBroker
from ws_stream import StreamService

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("quant.run_stream")


def _only_valid(prices):
    """Defensywnie: z zestawu cen zostają tylko skończone i dodatnie."""
    out = {}
    for sym, p in (prices or {}).items():
        try:
            p = float(p)
        except (TypeError, ValueError):
            continue
        if math.isfinite(p) and p > 0:
            out[sym] = p
    return out


def make_on_protection(broker, conn, get_fresh_prices=None, portfolio_ids=None):
    """Buduje callback ochrony dla StreamService.

    get_fresh_prices: callable zwracający TYLKO świeże ceny (w main:
    StreamService.fresh_prices). Gdy podany, argument `prices` callbacku
    jest ignorowany na rzecz świeżego zestawu pobranego w chwili wywołania
    (i odświeżanego przed każdym wykonaniem capital protection).
    Zwracany handler zwraca listę wykonanych akcji (do testów/logów).
    """
    ids = portfolio_ids or [pid for pid, *_ in portfolios.MAIN_PORTFOLIOS]

    def on_protection(prices=None):
        if get_fresh_prices is not None:
            fresh = _only_valid(get_fresh_prices())
        else:
            fresh = _only_valid(prices)
        if not fresh:
            return []  # brak świeżej ceny = brak akcji (fail-safe)
        actions = []
        for pid in ids:
            pf = broker.get_portfolio(pid)
            if not pf or pf["status"] != "active":
                continue
            risk = json.loads(pf["risk_rules"])
            stops = broker.update_trailing_stops(
                pid, fresh, risk.get("trail_pct", 0.06))
            for s in stops:
                log.warning("TRAILING STOP %s %s @ %s", pid, s["symbol"], s["price"])
                actions.append({"op": "trailing_stop", "portfolio": pid, **s})
            val = broker.equity(pid, fresh)
            if not val["complete"]:
                continue  # wycena na niepełnych/świeżych cenach — bez ochrony kapitału
            prot = protection.update(conn, pid, val["equity"],
                                     pf["initial_capital"], variant="C", ctx={})
            if prot["triggered"]:
                # audyt v3 (P0-1): zamknięcie zgłaszane tylko po
                # faktycznych fillach i zniknięciu pozycji
                for pos in broker.positions(pid):
                    # audyt v4 (P0-3): świeżość sprawdzana PONOWNIE tuż
                    # przed wykonaniem — pozycja bez świeżej ceny jest
                    # pomijana, nigdy sprzedawana po cenie historycznej.
                    current = _only_valid(get_fresh_prices()) \
                        if get_fresh_prices is not None else fresh
                    exec_price = current.get(pos["symbol"])
                    if exec_price is None:
                        log.warning("CAPITAL PROTECTION %s: pomijam %s — "
                                    "brak świeżej ceny", pid, pos["symbol"])
                        continue
                    fills = broker.execute(
                        pid, pos["symbol"], "SELL",
                        price=exec_price,
                        reason="capital_protection_stream")
                    if fills and not broker.get_position(pid, pos["symbol"]):
                        log.warning("CAPITAL PROTECTION %s: zamknięto %s",
                                    pid, pos["symbol"])
                        actions.append({"op": "capital_protection",
                                        "portfolio": pid,
                                        "symbol": pos["symbol"]})
                    elif fills:
                        log.warning("CAPITAL PROTECTION %s: %s zamknięte "
                                    "CZĘŚCIOWO — reszta pozycji zostaje",
                                    pid, pos["symbol"])
                    else:
                        log.warning("CAPITAL PROTECTION %s: NIE zamknięto "
                                    "%s (brak filli)", pid, pos["symbol"])
        return actions

    return on_protection


def main():
    conn = db.connect()
    db.init_db(conn)
    broker = PaperBroker(conn)

    holder = {}

    def on_analysis(prices):
        log.info("stream analysis tick: %d cen, tryb=%s",
                 len(prices), holder["svc"].mode)

    on_protection = make_on_protection(
        broker, conn,
        get_fresh_prices=lambda: holder["svc"].fresh_prices())
    svc = StreamService(on_protection=on_protection, on_analysis=on_analysis)
    holder["svc"] = svc
    signal.signal(signal.SIGTERM, lambda *_: svc.stop())
    signal.signal(signal.SIGINT, lambda *_: svc.stop())
    log.info("start usługi strumienia (symbole: %s)", config.CRYPTO_SYMBOLS)
    svc.run()


if __name__ == "__main__":
    main()
