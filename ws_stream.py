"""Odbiór danych WebSocket z Binance (rozdz. 39: dowód działania strumienia WS).

Główny silnik danych działa na REST pollingu (współdzielony cache); ten moduł
dostarcza kanał WS do szybkich aktualizacji cen i służy jako test strumienia.
"""
import json

import websocket

WS_BASE = "wss://stream.binance.com:9443/ws"


def probe(symbols=("btcusdt@miniTicker",), max_messages=3, timeout=20):
    """Łączy się ze strumieniem Binance i odbiera max_messages komunikatów.
    Zwraca listę odebranych komunikatów (dowód działania WS)."""
    stream = "/".join(s.lower() for s in symbols)
    ws = websocket.create_connection(f"{WS_BASE}/{stream}", timeout=timeout)
    msgs = []
    try:
        for _ in range(max_messages):
            raw = ws.recv()
            msgs.append(json.loads(raw))
    finally:
        ws.close()
    return msgs


if __name__ == "__main__":
    got = probe()
    for m in got:
        print(f"WS {m.get('s')}: close={m.get('c')} vol={m.get('v')}")
    print(f"Odebrano {len(got)} komunikatów WebSocket z Binance.")
