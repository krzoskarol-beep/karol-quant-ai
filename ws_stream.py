"""Usługa strumienia rynku 24/7 (Etap 3 audytu) — zastępuje jednorazowy probe.

Funkcje:
- ciągły strumień WebSocket (Binance combined streams: miniTicker + depth),
- automatyczne ponowne połączenie z backoffem wykładniczym,
- heartbeat (ping/pong websocket-client + znacznik czasu ostatniej wiadomości),
- wykrywanie luk w sekwencji depth (U/u) i synchronizacja order booku
  (snapshot REST + delty, resync przy luce),
- walidacja danych (JSON, pola, ceny > 0),
- automatyczny fallback REST po serii nieudanych reconnectów; okresowa próba
  powrotu do WS; tryb pracy jawnie raportowany w heartbeat,
- watchdog: osobny wątek wykrywa zastój strumienia i wymusza reconnect,
- monitoring opóźnień (czas podróży wiadomości / zapytania REST),
- plik heartbeat logs/stream_heartbeat.json (stan usługi dla health checka),
- osobne interwały: ochrona kapitału (domyślnie 10 s) vs analiza strategii
  (domyślnie 300 s) — callbacki podpinane przez run_stream.py,
- tryb daemon: obsługa SIGTERM/SIGINT, plik PID.

UWAGA ŚRODOWISKOWA (uczciwie): proxy tej VM blokuje wss (timeout połączenia) —
usługa wykrywa to po serii prób i działa w trybie REST-fallback, co widać
w heartbeat (mode='rest'). Gdy WS stanie się osiągalny, wraca do niego sama.
"""
import json
import logging
import math
import os
import signal
import threading
import time

import requests

import config
import data_quality

log = logging.getLogger("quant.stream")

WS_BASE = "wss://stream.binance.com:9443/stream"
HEARTBEAT_PATH = os.path.join(config.LOGS_DIR, "stream_heartbeat.json")
PID_PATH = os.path.join(config.LOGS_DIR, "stream.pid")

# Audyt v4 (P0-3): świeżość cen ze strumienia. miniTicker Binance nadchodzi
# co ~1 s, więc domyślny TTL 30 s jest zapasem na jitter, a nie zgodą na
# handel na starych danych. TTL można nadpisać per instrument (price_ttls).
DEFAULT_PRICE_TTL_SEC = 30.0
FUTURE_TOLERANCE_SEC = data_quality.FUTURE_TOLERANCE_SEC


def _event_ts_sec(data):
    """Timestamp zdarzenia miniTicker: pole E (event time, ms), w drugiej
    kolejności T (ms). Zwraca sekundy (float) albo None, gdy brak/śmieci."""
    for key in ("E", "T"):
        if key in data and data[key] is not None:
            try:
                v = float(data[key])
            except (TypeError, ValueError):
                return None
            if not math.isfinite(v):
                return None
            # Binance wysyła milisekundy (~1,7e12); wartości sekundowe
            # (~1,7e9) przechodzą bez skalowania.
            return v / 1000.0 if abs(v) > 1e11 else v
    return None


class BookSync:
    """Synchronizacja książki: snapshot + delty z kontrolą sekwencji."""

    def __init__(self):
        self.bids = {}
        self.asks = {}
        self.last_update_id = None
        self.gaps = 0
        self.last_update_ts = 0  # audyt v3 (P0-1): czas ostatniej aktualizacji

    def reset(self, snapshot):
        self.bids = {float(p): float(q) for p, q in snapshot["bids"]}
        self.asks = {float(p): float(q) for p, q in snapshot["asks"]}
        self.last_update_id = snapshot["lastUpdateId"]
        self.last_update_ts = int(time.time())
        return True

    def apply_diff(self, U, u, bids, asks):
        """Zwraca False, gdy wykryto lukę sekwencji (wymagany resync)."""
        if self.last_update_id is None:
            return False
        if u <= self.last_update_id:
            return True  # stara delta — ignoruj
        if U > self.last_update_id + 1:
            self.gaps += 1
            return False
        for p, q in bids:
            p, q = float(p), float(q)
            if q == 0:
                self.bids.pop(p, None)
            else:
                self.bids[p] = q
        for p, q in asks:
            p, q = float(p), float(q)
            if q == 0:
                self.asks.pop(p, None)
            else:
                self.asks[p] = q
        self.last_update_id = u
        self.last_update_ts = int(time.time())
        return True

    def top(self, n=20):
        bids = sorted(self.bids.items(), reverse=True)[:n]
        asks = sorted(self.asks.items())[:n]
        # audyt v3 (P0-1): ts ostatniej aktualizacji — książka z top()
        # przechodzi walidację świeżości w execution_engine.plan_fills
        return {"bids": bids, "asks": asks, "ts": self.last_update_ts}


class StreamService:
    def __init__(self, symbols=None, book_symbol="BTCUSDT",
                 protection_interval=10, analysis_interval=300,
                 rest_interval=15, ws_fail_threshold=5, stale_after=45,
                 on_protection=None, on_analysis=None,
                 ws_factory=None, rest_fetch=None, snapshot_fetch=None,
                 price_ttl_sec=DEFAULT_PRICE_TTL_SEC, price_ttls=None):
        self.symbols = [s.lower() for s in (symbols or config.CRYPTO_SYMBOLS)]
        # audyt v4 (P0-3): TTL świeżości cen per instrument
        self.price_ttl_sec = float(price_ttl_sec)
        self.price_ttls = {str(k).upper(): float(v)
                           for k, v in (price_ttls or {}).items()}
        self.price_ts = {}  # symbol -> event ts (s) ostatniej PRZYJĘTEJ ceny
        self.book_symbol = book_symbol
        self.protection_interval = protection_interval
        self.analysis_interval = analysis_interval
        self.rest_interval = rest_interval
        self.ws_fail_threshold = ws_fail_threshold
        self.stale_after = stale_after
        self.on_protection = on_protection
        self.on_analysis = on_analysis
        self.ws_factory = ws_factory  # testowalne wstrzykiwanie
        self.rest_fetch = rest_fetch or self._rest_prices
        self.snapshot_fetch = snapshot_fetch or self._rest_snapshot
        # stan
        self.prices = {}
        self.book = BookSync()
        self.mode = "init"  # ws | rest
        self.messages = 0
        self.reconnects = 0
        self.ws_failures = 0
        self.validation_errors = 0
        self.latencies = []
        self.last_msg_ts = 0.0
        self.started_at = time.time()
        self._stop = threading.Event()
        self._ws = None
        self._last_protection = self.started_at
        self._last_analysis = self.started_at
        self._last_ws_retry = 0.0

    # ------------------------------------------------------------ źródła
    def _rest_prices(self):
        import market_data
        out = {}
        t0 = time.time()
        for sym in self.symbols:
            try:
                out[sym.upper()] = market_data.fetch_ticker_price(sym.upper())
            except Exception as e:
                log.warning("REST price %s: %s", sym, e)
        self._note_latency((time.time() - t0) * 1000 / max(1, len(out)))
        return out

    def _rest_snapshot(self):
        r = requests.get(f"{config.BINANCE_BASE}/api/v3/depth",
                         params={"symbol": self.book_symbol, "limit": 1000},
                         headers=config.HTTP_HEADERS, timeout=config.REQUEST_TIMEOUT)
        r.raise_for_status()
        return r.json()

    def _note_latency(self, ms):
        self.latencies.append(ms)
        self.latencies = self.latencies[-100:]

    # ------------------------------------------------ świeżość cen (v4 P0-3)
    def _ttl_for(self, symbol):
        return self.price_ttls.get(str(symbol).upper(), self.price_ttl_sec)

    def _accept_price(self, symbol, price, event_ts, source="ws", now=None):
        """Jedyna droga zapisu ceny do self.prices. Odrzuca (validation_errors
        + False) cenę: NaN/inf, <= 0, bez timestampu, z przyszłości
        (> now + tolerancja), nieświeżą (wiek > TTL per instrument) albo
        spoza kolejności (ts starszy niż ostatni przyjęty dla TEGO
        instrumentu). Odrzucona cena nigdy nie nadpisuje ostatniej dobrej."""
        now = time.time() if now is None else now
        symbol = str(symbol).upper()
        try:
            price = float(price)
        except (TypeError, ValueError):
            price = float("nan")
        st = data_quality.validate_price(
            symbol, price, event_ts, source=source, now=now,
            ttl_sec=self._ttl_for(symbol))
        if not st.ok:
            self.validation_errors += 1
            log.warning("cena odrzucona %s %s: %s (ts=%s)", source, symbol,
                        st.reason, event_ts)
            return False
        last_ts = self.price_ts.get(symbol)
        if last_ts is not None and float(event_ts) < last_ts:
            self.validation_errors += 1
            log.warning("cena spoza kolejności %s: ts %s < ostatni %s",
                        symbol, event_ts, last_ts)
            return False
        self.prices[symbol] = price
        self.price_ts[symbol] = float(event_ts)
        return True

    def is_fresh(self, symbol, now=None):
        now = time.time() if now is None else now
        symbol = str(symbol).upper()
        ts = self.price_ts.get(symbol)
        if ts is None or symbol not in self.prices:
            return False
        price = self.prices[symbol]
        if not isinstance(price, (int, float)) or not math.isfinite(price) \
                or price <= 0:
            return False
        age = now - ts
        return -FUTURE_TOLERANCE_SEC <= age <= self._ttl_for(symbol)

    def fresh_prices(self, now=None):
        """Tylko ceny świeże w chwili `now` — jedyny zestaw, jaki wolno
        przekazać do ochrony kapitału / decyzji. Cena, która zestarzała się
        po przyjęciu, znika stąd (fail-safe: brak ceny = brak akcji)."""
        now = time.time() if now is None else now
        return {sym: p for sym, p in self.prices.items()
                if self.is_fresh(sym, now=now)}

    # ------------------------------------------------------------ WS
    def _ws_url(self):
        streams = [f"{s}@miniTicker" for s in self.symbols]
        streams.append(f"{self.book_symbol.lower()}@depth@100ms")
        return f"{WS_BASE}?streams={'/'.join(streams)}"

    def _connect_ws(self):
        if self.ws_factory:
            return self.ws_factory(self._ws_url())
        import websocket
        ws = websocket.create_connection(self._ws_url(), timeout=15)
        ws.settimeout(30)
        return ws

    def _handle_ws_message(self, raw):
        try:
            msg = json.loads(raw)
            data = msg.get("data", msg)
            stream = msg.get("stream", "")
            if stream.endswith("@depth@100ms") or data.get("e") == "depthUpdate":
                ok = self.book.apply_diff(data["U"], data["u"],
                                          data.get("b", []), data.get("a", []))
                if not ok:
                    log.warning("luka sekwencji depth — resync książki")
                    self.book.reset(self.snapshot_fetch())
            elif "c" in data and "s" in data:  # miniTicker
                # audyt v4 (P0-3): timestamp E/T jest OBOWIĄZKOWY, a cena
                # przechodzi pełną walidację świeżości w _accept_price.
                # Wcześniej pole E służyło tylko do statystyki latency,
                # a opóźniona o godzinę cena 80 USD nadpisywała bieżącą
                # i aktywowała trailing stop (sprzedaż po bidzie książki).
                event_ts = _event_ts_sec(data)
                if not self._accept_price(data["s"], data["c"], event_ts,
                                          source="ws_miniTicker"):
                    return False
                if event_ts is not None:
                    self._note_latency(max(0.0, (time.time() - event_ts) * 1000))
            self.messages += 1
            self.last_msg_ts = time.time()
            return True
        except Exception as e:
            self.validation_errors += 1
            log.warning("nieprawidłowa wiadomość WS: %s", e)
            return False

    def _run_ws_once(self):
        self._ws = self._connect_ws()
        try:
            self.book.reset(self.snapshot_fetch())
        except Exception as e:
            log.warning("snapshot książki niedostępny: %s", e)
        self.mode = "ws"
        self.ws_failures = 0
        while not self._stop.is_set():
            raw = self._ws.recv()
            if raw:
                self._handle_ws_message(raw)
            self._tick_callbacks()

    # ------------------------------------------------------------ pętla
    def _tick_callbacks(self):
        now = time.time()
        # audyt v4 (P0-3): callbacki dostają WYŁĄCZNIE świeże ceny —
        # cena przyjęta dawniej, która zdążyła się zestarzeć, nie może
        # aktywować ochrony ani analizy.
        fresh = self.fresh_prices(now=now)
        if self.on_protection and now - self._last_protection >= self.protection_interval:
            self._last_protection = now
            try:
                self.on_protection(dict(fresh))
            except Exception as e:
                log.warning("callback ochrony: %s", e)
        if self.on_analysis and now - self._last_analysis >= self.analysis_interval:
            self._last_analysis = now
            try:
                self.on_analysis(dict(fresh))
            except Exception as e:
                log.warning("callback analizy: %s", e)

    def _run_rest_poll(self):
        self.mode = "rest"
        prices = self.rest_fetch()
        received_at = time.time()  # REST: timestamp = czas pobrania (świeży)
        for sym, p in prices.items():
            if self._accept_price(sym, p, received_at, source="rest",
                                  now=received_at):
                self.messages += 1
        self.last_msg_ts = time.time()
        self._tick_callbacks()

    def _watchdog(self):
        while not self._stop.is_set():
            if (self.mode == "ws" and self.last_msg_ts
                    and time.time() - self.last_msg_ts > self.stale_after):
                log.warning("watchdog: zastój strumienia WS — wymuszam reconnect")
                try:
                    if self._ws:
                        self._ws.close()
                except Exception:
                    pass
            self._write_heartbeat()
            self._stop.wait(5)

    def _write_heartbeat(self):
        os.makedirs(config.LOGS_DIR, exist_ok=True)
        hb = {"ts": int(time.time()), "mode": self.mode,
              "uptime_sec": int(time.time() - self.started_at),
              "messages": self.messages, "reconnects": self.reconnects,
              "ws_failures": self.ws_failures,
              "validation_errors": self.validation_errors,
              "book_gaps": self.book.gaps,
              "avg_latency_ms": round(sum(self.latencies) / len(self.latencies), 1)
              if self.latencies else None,
              "last_msg_age_sec": round(time.time() - self.last_msg_ts, 1)
              if self.last_msg_ts else None,
              "prices": self.fresh_prices(),
              "price_ts": dict(self.price_ts),
              "price_ttl_sec": self.price_ttl_sec}
        tmp = f"{HEARTBEAT_PATH}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w") as fh:
                json.dump(hb, fh)
            os.replace(tmp, HEARTBEAT_PATH)
        except OSError:
            pass  # równoległy zapis heartbeat nie jest krytyczny

    def run(self, max_seconds=None):
        """Główna pętla usługi. max_seconds tylko dla testów."""
        os.makedirs(config.LOGS_DIR, exist_ok=True)
        with open(PID_PATH, "w") as fh:
            fh.write(str(os.getpid()))
        wd = threading.Thread(target=self._watchdog, daemon=True)
        wd.start()
        deadline = time.time() + max_seconds if max_seconds else None
        backoff = 1.0
        try:
            while not self._stop.is_set():
                if deadline and time.time() > deadline:
                    break
                if self.ws_failures < self.ws_fail_threshold:
                    try:
                        self._run_ws_once()
                        backoff = 1.0
                    except Exception as e:
                        self.ws_failures += 1
                        self.reconnects += 1
                        log.warning("WS niedostępny (%s) — próba %d/%d, backoff %.0fs",
                                    e, self.ws_failures, self.ws_fail_threshold, backoff)
                        self._stop.wait(backoff)
                        backoff = min(60.0, backoff * 2)
                else:
                    # tryb REST-fallback; co 5 min próba powrotu do WS
                    if self._last_ws_retry == 0.0:
                        self._last_ws_retry = time.time()
                    if time.time() - self._last_ws_retry > 300:
                        self._last_ws_retry = time.time()
                        self.ws_failures = 0  # jedna próba WS w kolejnej iteracji
                        continue
                    try:
                        self._run_rest_poll()
                    except Exception as e:
                        log.warning("REST fallback: %s", e)
                    self._stop.wait(self.rest_interval)
        finally:
            self._write_heartbeat()
            try:
                os.remove(PID_PATH)
            except OSError:
                pass

    def stop(self):
        self._stop.set()
        try:
            if self._ws:
                self._ws.close()
        except Exception:
            pass


def probe(symbols=("btcusdt@miniTicker",), max_messages=3, timeout=20):
    """Zachowane dla zgodności: jednorazowy test strumienia WS."""
    import websocket
    stream = "/".join(s.lower() for s in symbols)
    ws = websocket.create_connection(
        f"wss://stream.binance.com:9443/ws/{stream}", timeout=timeout)
    msgs = []
    try:
        for _ in range(max_messages):
            msgs.append(json.loads(ws.recv()))
    finally:
        ws.close()
    return msgs


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    svc = StreamService()
    signal.signal(signal.SIGTERM, lambda *_: svc.stop())
    signal.signal(signal.SIGINT, lambda *_: svc.stop())
    svc.run()


if __name__ == "__main__":
    main()
