"""AUDYT V4 — P0-3: WEBSOCKET STALE DATA.

Scenariusz audytu: zakup BTC po 100 USD, trailing stop 94 USD; przychodzi
miniTicker opóźniony o godzinę z ceną 80 USD; aktualna książka ma bid
99,99 USD. Nieaktualna cena NIE może aktywować trailing stopu (ani żadnego
innego zabezpieczenia w ścieżce streamu) i sprzedać po 99,99 USD.
Kontrola pozytywna: świeży ticker poniżej 94 USD sprzedaje.

Wszystko na wstrzykiwanych fake'ach / syntetycznej książce — bez sieci.
"""
import json
import math
import time

import pytest

import broker as broker_mod
import ws_stream
from broker import PaperBroker
from run_stream import make_on_protection
from ws_stream import StreamService

SYM = "BTCUSDT"


def _msg(symbol, price, ts_ms, stream_sym=None):
    return json.dumps({
        "stream": f"{(stream_sym or symbol).lower()}@miniTicker",
        "data": {"s": symbol, "c": str(price), "E": int(ts_ms)},
    })


def _now_ms():
    return int(time.time() * 1000)


def _book_9999(exchange, symbol, ref_price):
    """Aktualna książka z audytu: bid 99,99 USD (świeży timestamp)."""
    return {"bids": [(99.99, 1000.0)], "asks": [(100.01, 1000.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": symbol}


@pytest.fixture()
def book9999(monkeypatch):
    broker_mod.set_book_provider(_book_9999)
    yield
    broker_mod.set_book_provider(None)


def _buy_and_arm(broker, conn, pf):
    fills = broker.execute(pf, SYM, "BUY", notional=10000.0, price=100.0,
                           decision_id="V4-BUY", reason="test")
    assert fills
    conn.execute(
        "UPDATE positions SET trailing_stop=94.0, trailing_peak=100.0 "
        "WHERE portfolio_id=? AND symbol=?", (pf, SYM))
    conn.commit()
    assert broker.get_position(pf, SYM) is not None


def _handler(svc, broker, conn, pf):
    return make_on_protection(broker, conn,
                              get_fresh_prices=svc.fresh_prices,
                              portfolio_ids=[pf])


def _sell_trades(conn):
    return conn.execute(
        "SELECT * FROM trades WHERE side='SELL'").fetchall()


# ------------------------------------------------------------ scenariusz audytu
def test_stale_miniticker_1h_old_does_not_sell(conn, broker, pf, book9999):
    _buy_and_arm(broker, conn, pf)
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {})
    handler = _handler(svc, broker, conn, pf)
    now = _now_ms()
    assert svc._handle_ws_message(_msg(SYM, 100.0, now)) is True
    # opóźniony o godzinę ticker 80 USD — odrzucony, cena bez zmian
    assert svc._handle_ws_message(_msg(SYM, 80.0, now - 3600 * 1000)) is False
    assert svc.prices[SYM] == 100.0
    assert svc.fresh_prices() == {SYM: 100.0}
    handler()
    assert broker.get_position(pf, SYM) is not None
    assert _sell_trades(conn) == []


def test_fresh_ticker_below_trailing_stop_sells(conn, broker, pf, book9999):
    """Kontrola pozytywna: świeży ticker < 94 USD aktywuje trailing stop."""
    _buy_and_arm(broker, conn, pf)
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {})
    handler = _handler(svc, broker, conn, pf)
    now = _now_ms()
    assert svc._handle_ws_message(_msg(SYM, 100.0, now)) is True
    assert svc._handle_ws_message(_msg(SYM, 93.0, now + 1000)) is True
    handler()
    assert broker.get_position(pf, SYM) is None
    sells = _sell_trades(conn)
    assert len(sells) == 1
    assert sells[0]["price"] == pytest.approx(99.99)  # wykonanie po bidzie książki


def test_stale_price_expires_from_fresh_prices_no_action(conn, broker, pf, book9999):
    """Cena przyjęta jako świeża po upływie TTL przestaje być świeża:
    callback ochrony dostaje pusty zestaw i nie działa (fail-safe)."""
    _buy_and_arm(broker, conn, pf)
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {},
                        price_ttl_sec=30)
    handler = _handler(svc, broker, conn, pf)
    now = time.time()
    assert svc._handle_ws_message(_msg(SYM, 80.0, int(now * 1000))) is True
    # czas mija — bez nowej wiadomości cena jest nieświeża
    assert svc.fresh_prices(now=now + 31) == {}
    assert svc.is_fresh(SYM, now=now + 31) is False
    # symulacja upływu czasu w serwisie: handler oparty o fresh_prices po TTL
    svc.price_ts[SYM] = now - 3600  # wiadomość ma już godzinę
    handler()
    assert broker.get_position(pf, SYM) is not None
    assert _sell_trades(conn) == []


def test_tick_callbacks_pass_only_fresh_prices():
    received = {}
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {},
                        protection_interval=0, analysis_interval=10 ** 9,
                        on_protection=lambda p: received.update(p=p))
    now = _now_ms()
    assert svc._handle_ws_message(_msg(SYM, 80.0, now)) is True
    svc.price_ts[SYM] = time.time() - 3600  # cena starzeje się przed tickiem
    svc._tick_callbacks()
    assert received["p"] == {}


# ------------------------------------------------------------ walidacja wiadomości
def test_out_of_order_rejected():
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {})
    now = _now_ms()
    assert svc._handle_ws_message(_msg(SYM, 100.0, now)) is True
    # starszy niż ostatni przyjęty (ale w TTL) — spoza kolejności
    assert svc._handle_ws_message(_msg(SYM, 90.0, now - 1000)) is False
    assert svc.prices[SYM] == 100.0


def test_future_timestamp_rejected():
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {})
    now = _now_ms()
    assert svc._handle_ws_message(_msg(SYM, 100.0, now + 3600 * 1000)) is False
    assert SYM not in svc.prices


def test_missing_timestamp_rejected():
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {})
    raw = json.dumps({"stream": "btcusdt@miniTicker",
                      "data": {"s": SYM, "c": "100.0"}})
    assert svc._handle_ws_message(raw) is False
    assert SYM not in svc.prices


@pytest.mark.parametrize("bad", ["NaN", "nan", "inf", "-inf", "Infinity",
                                 "0", "0.0", "-5"])
def test_invalid_prices_rejected(bad):
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {})
    assert svc._handle_ws_message(_msg(SYM, bad, _now_ms())) is False
    assert SYM not in svc.prices
    assert svc.validation_errors == 1


def test_nan_inf_json_literals_rejected():
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {})
    for bad in (float("nan"), float("inf"), float("-inf")):
        raw = json.dumps({"stream": "btcusdt@miniTicker",
                          "data": {"s": SYM, "c": bad, "E": _now_ms()}})
        assert svc._handle_ws_message(raw) is False
    assert SYM not in svc.prices


def test_T_field_accepted_as_timestamp():
    svc = StreamService(symbols=[SYM], rest_fetch=lambda: {})
    raw = json.dumps({"stream": "btcusdt@miniTicker",
                      "data": {"s": SYM, "c": "100.0", "T": _now_ms()}})
    assert svc._handle_ws_message(raw) is True
    assert svc.prices[SYM] == 100.0


# ------------------------------------------------------------ TTL per instrument
def test_ttl_per_instrument_independent():
    svc = StreamService(symbols=[SYM, "ETHUSDT"], rest_fetch=lambda: {},
                        price_ttl_sec=30,
                        price_ttls={SYM: 5, "ETHUSDT": 3600})
    now = _now_ms()
    age10 = now - 10_000  # 10 s temu: za stare dla BTC (TTL 5), OK dla ETH
    assert svc._handle_ws_message(_msg(SYM, 100.0, age10)) is False
    assert svc._handle_ws_message(_msg("ETHUSDT", 3000.0, age10)) is True
    assert SYM not in svc.prices
    assert svc.prices["ETHUSDT"] == 3000.0


def test_out_of_order_is_per_instrument():
    svc = StreamService(symbols=[SYM, "ETHUSDT"], rest_fetch=lambda: {})
    now = _now_ms()
    assert svc._handle_ws_message(_msg(SYM, 100.0, now)) is True
    # ETH ma własny, niezależny zegar — jego starszy (lecz świeży) ts jest OK
    assert svc._handle_ws_message(_msg("ETHUSDT", 3000.0, now - 500)) is True
    assert svc._handle_ws_message(_msg(SYM, 99.0, now - 500)) is False


def test_rest_poll_prices_are_timestamped_fresh():
    svc = StreamService(symbols=[SYM],
                        rest_fetch=lambda: {SYM: 100.0})
    svc._run_rest_poll()
    assert svc.fresh_prices() == {SYM: 100.0}
    assert svc.price_ts[SYM] == pytest.approx(time.time(), abs=5)


def test_rest_poll_invalid_price_rejected():
    svc = StreamService(symbols=[SYM],
                        rest_fetch=lambda: {SYM: float("nan")})
    svc._run_rest_poll()
    assert SYM not in svc.prices
    assert svc.validation_errors >= 1
