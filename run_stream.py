"""Uruchomienie usługi strumienia 24/7 z podpiętą ochroną kapitału.

Ochrona (co ~10 s): trailing stopy portfeli głównych + Capital Protection
na najnowszych cenach ze strumienia — niezależnie od godzinnego cyklu analiz.
Analiza (co ~300 s): tylko zapis stanu (pełna analiza = run_cycle.py co godzinę).

Użycie: ./stream.sh start   (albo: .venv/bin/python run_stream.py)
"""
import logging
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


def main():
    conn = db.connect()
    db.init_db(conn)
    broker = PaperBroker(conn)

    def on_protection(prices):
        if not prices:
            return
        for pid, name, *_ in portfolios.MAIN_PORTFOLIOS:
            pf = broker.get_portfolio(pid)
            if not pf or pf["status"] != "active":
                continue
            import json
            risk = json.loads(pf["risk_rules"])
            stops = broker.update_trailing_stops(pid, prices, risk.get("trail_pct", 0.06))
            for s in stops:
                log.warning("TRAILING STOP %s %s @ %s", pid, s["symbol"], s["price"])
            val = broker.equity(pid, prices)
            if val["complete"]:
                prot = protection.update(conn, pid, val["equity"],
                                         pf["initial_capital"], variant="C", ctx={})
                if prot["triggered"]:
                    # audyt v3 (P0-1): zamknięcie zgłaszane tylko po
                    # faktycznych fillach i zniknięciu pozycji
                    for pos in broker.positions(pid):
                        fills = broker.execute(
                            pid, pos["symbol"], "SELL",
                            price=prices.get(pos["symbol"]),
                            reason="capital_protection_stream")
                        if fills and not broker.get_position(pid, pos["symbol"]):
                            log.warning("CAPITAL PROTECTION %s: zamknięto %s",
                                        pid, pos["symbol"])
                        elif fills:
                            log.warning("CAPITAL PROTECTION %s: %s zamknięte "
                                        "CZĘŚCIOWO — reszta pozycji zostaje",
                                        pid, pos["symbol"])
                        else:
                            log.warning("CAPITAL PROTECTION %s: NIE zamknięto "
                                        "%s (brak filli)", pid, pos["symbol"])

    def on_analysis(prices):
        log.info("stream analysis tick: %d cen, tryb=%s", len(prices), svc.mode)

    svc = StreamService(on_protection=on_protection, on_analysis=on_analysis)
    signal.signal(signal.SIGTERM, lambda *_: svc.stop())
    signal.signal(signal.SIGINT, lambda *_: svc.stop())
    log.info("start usługi strumienia (symbole: %s)", config.CRYPTO_SYMBOLS)
    svc.run()


if __name__ == "__main__":
    main()
