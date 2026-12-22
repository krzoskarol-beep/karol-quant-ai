"""Audyt v5 CORE — dwa błędy P0:

1. execution_engine.fetch_book (Kraken): brano PIERWSZY element `result`
   z odpowiedzi API bez sprawdzenia pary. Odpowiedź z parą XETHZUSD
   (ETH/USD) na zapytanie o XBTUSD (BTC/USD) była używana do zakupu BTC
   po cenie ETH. Zwrócona para MUSI odpowiadać zapytanemu symbolowi
   (mapowanie Krakena: zapytana para XBTUSD oraz kanoniczna nazwa
   Krakena XXBTZUSD itd.); inna para = odrzucenie pobrania książki,
   NIGDY użycie cudzej książki.

2. broker: weryfikacja v4 (P0-4) odrzucała tylko NIEZGODNĄ książkę —
   książka BEZ symbolu albo BEZ giełdy (pole brakujące / None / puste)
   przechodziła, bo warunek był `is not None and !=`. Brak symbolu lub
   brak giełdy = REJECTED, zarówno dla książki przekazanej jawnie do
   execute(), jak i pochodzącej od book providera.
"""
import time

import pytest

import broker as broker_mod
import db
import execution_engine as ee


# ============================================================ BŁĄD 1: Kraken
def _kraken_payload(pair_key, bid="99999.0", ask="100001.0"):
    return {"error": [], "result": {pair_key: {
        "bids": [[bid, "1.5", 1700000000]],
        "asks": [[ask, "2.5", 1700000000]]}}}


def test_v5_kraken_wrong_pair_eth_for_btc_rejected(monkeypatch):
    # audyt niezależny: zapytanie XBTUSD, odpowiedź z parą XETHZUSD
    # (książka ETH po ~3000) — nie wolno jej użyć jako książki BTC
    monkeypatch.setattr(ee, "_get", lambda *a, **k: _kraken_payload(
        "XETHZUSD", bid="2999.0", ask="3001.0"))
    with pytest.raises(Exception):
        ee.fetch_book("kraken", "BTCUSDT")


def test_v5_kraken_wrong_pair_btc_for_eth_rejected(monkeypatch):
    monkeypatch.setattr(ee, "_get", lambda *a, **k: _kraken_payload("XXBTZUSD"))
    with pytest.raises(Exception):
        ee.fetch_book("kraken", "ETHUSDT")


def test_v5_kraken_requested_pair_name_ok(monkeypatch):
    monkeypatch.setattr(ee, "_get", lambda *a, **k: _kraken_payload("XBTUSD"))
    book = ee.fetch_book("kraken", "BTCUSDT")
    assert book["symbol"] == "BTCUSDT" and book["exchange"] == "kraken"
    assert book["bids"] == [(99999.0, 1.5)] and book["asks"] == [(100001.0, 2.5)]


def test_v5_kraken_canonical_pair_name_ok(monkeypatch):
    # prawdziwy Kraken zwraca kanoniczną nazwę pary, np. XXBTZUSD / XETHZUSD
    monkeypatch.setattr(ee, "_get", lambda *a, **k: _kraken_payload("XXBTZUSD"))
    book = ee.fetch_book("kraken", "BTCUSDT")
    assert book["bids"] == [(99999.0, 1.5)]
    monkeypatch.setattr(ee, "_get", lambda *a, **k: _kraken_payload(
        "XETHZUSD", bid="2999.0", ask="3001.0"))
    book = ee.fetch_book("kraken", "ETHUSDT")
    assert book["symbol"] == "ETHUSDT" and book["asks"] == [(3001.0, 2.5)]


def test_v5_kraken_does_not_take_first_result_entry(monkeypatch):
    # odpowiedź z kilkoma parami: cudza para PIERWSZA, właściwa druga —
    # wolno użyć wyłącznie właściwej, nigdy pierwszej z brzegu
    payload = {"error": [], "result": {
        "XETHZUSD": {"bids": [["2999.0", "9.0", 1700000000]],
                     "asks": [["3001.0", "9.0", 1700000000]]},
        "XXBTZUSD": {"bids": [["99999.0", "1.5", 1700000000]],
                     "asks": [["100001.0", "2.5", 1700000000]]}}}
    monkeypatch.setattr(ee, "_get", lambda *a, **k: payload)
    book = ee.fetch_book("kraken", "BTCUSDT")
    assert book["bids"] == [(99999.0, 1.5)] and book["asks"] == [(100001.0, 2.5)]


# ============================================================ BŁĄD 2: broker
def _book(**overrides):
    book = {"bids": [(99.0, 100.0)], "asks": [(101.0, 100.0)],
            "ts": int(time.time()), "exchange": "binance", "symbol": "BTCUSDT"}
    for key, value in overrides.items():
        if value is _MISSING:
            book.pop(key, None)
        else:
            book[key] = value
    return book


class _Missing:
    pass


_MISSING = _Missing()


def _order_status(conn, did):
    row = conn.execute("SELECT status, reason FROM orders WHERE decision_id=?",
                       (did,)).fetchone()
    return row["status"], row["reason"]


@pytest.mark.parametrize("overrides", [
    {"symbol": _MISSING},
    {"exchange": _MISSING},
    {"symbol": _MISSING, "exchange": _MISSING},
    {"symbol": None},
    {"exchange": None},
    {"symbol": ""},
    {"exchange": ""},
], ids=["no-symbol", "no-exchange", "no-both", "symbol-none",
        "exchange-none", "symbol-empty", "exchange-empty"])
def test_v5_explicit_book_missing_identity_rejected(conn, broker, pf, overrides):
    did = f"DEC-V5-EXPL-{overrides.keys()}-" + "-".join(
        str(v) for v in overrides.values())
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id=did, reason="test",
                           book=_book(**overrides))
    assert not fills
    status, reason = _order_status(conn, did)
    assert status == "REJECTED"
    assert "symbol" in reason or "giełd" in reason
    assert broker.get_portfolio(pf)["cash"] == 100000.0
    assert broker.get_position(pf, "BTCUSDT") is None


def test_v5_explicit_book_missing_symbol_sell_rejected(conn, broker, pf):
    conn.execute(
        "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at,"
        " decision_id) VALUES (?,?,?,?,?,?)",
        (pf, "BTCUSDT", 1.0, 100.0, db.now(), "DEC-V5-SEED"))
    conn.commit()
    fills = broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                           decision_id="DEC-V5-SELL-NOSYM", reason="test",
                           book=_book(symbol=_MISSING))
    assert not fills
    status, _ = _order_status(conn, "DEC-V5-SELL-NOSYM")
    assert status == "REJECTED"
    assert broker.get_position(pf, "BTCUSDT") is not None  # pozycja NIE zamknięta


@pytest.mark.parametrize("overrides", [
    {"symbol": _MISSING},
    {"exchange": _MISSING},
    {"symbol": _MISSING, "exchange": _MISSING},
    {"symbol": None},
    {"exchange": None},
], ids=["prov-no-symbol", "prov-no-exchange", "prov-no-both",
        "prov-symbol-none", "prov-exchange-none"])
def test_v5_provider_book_missing_identity_rejected(conn, broker, pf,
                                                    monkeypatch, overrides):
    monkeypatch.setattr(broker_mod, "_book_provider",
                        lambda exchange, symbol, ref_price: _book(**overrides))
    did = "DEC-V5-PROV-" + "-".join(str(v) for v in overrides.values())
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id=did, reason="test")
    assert not fills
    status, _ = _order_status(conn, did)
    assert status == "REJECTED"
    assert broker.get_portfolio(pf)["cash"] == 100000.0
    assert broker.get_position(pf, "BTCUSDT") is None


def test_v5_matching_book_still_passes(conn, broker, pf):
    # kontrola: kompletna, zgodna książka nadal wykonuje się normalnie
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-V5-OK", reason="test", book=_book())
    assert fills and fills[0]["price"] == 101.0
