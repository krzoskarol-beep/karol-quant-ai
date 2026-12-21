"""ETAP 5 audytu — rzeczywisty copy trading: ranking Hyperliquid, parsowanie
EDGAR Form 4 / 13F, kopiowanie pozycji z opóźnieniem i skalowaniem.
Sieć mockowana; test live oznaczony markiem network."""
import pytest

import copy_trading as ct
import db

HL_ROW = {"ethAddress": "0xABC", "accountValue": "2000000",
          "windowPerformances": [["day", {"pnl": "100", "roi": "0.001", "vlm": "1"}],
                                 ["week", {"pnl": "5000", "roi": "0.03", "vlm": "1"}],
                                 ["month", {"pnl": "20000", "roi": "0.12", "vlm": "1"}],
                                 ["allTime", {"pnl": "300000", "roi": "0.9", "vlm": "1"}]]}
HL_ROW_BAD = {"ethAddress": "0xBAD", "accountValue": "50000",
              "windowPerformances": [["day", {"pnl": "-1", "roi": "-0.1", "vlm": "1"}],
                                     ["week", {"pnl": "-1", "roi": "-0.2", "vlm": "1"}],
                                     ["month", {"pnl": "-1", "roi": "-0.3", "vlm": "1"}],
                                     ["allTime", {"pnl": "-100", "roi": "-0.5", "vlm": "1"}]]}

FORM4_XML = b"""<?xml version="1.0"?>
<ownershipDocument><reportingOwner><rptOwnerName>COOK TIMOTHY D</rptOwnerName></reportingOwner>
<nonDerivativeTable>
<nonDerivativeTransaction><transactionDate><value>2026-12-15</value></transactionDate>
<transactionCoding><transactionCode>P</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>1000</value></transactionShares>
<transactionPricePerShare><value>250.5</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
</transactionAmounts></nonDerivativeTransaction>
<nonDerivativeTransaction><transactionDate><value>2026-12-15</value></transactionDate>
<transactionCoding><transactionCode>S</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>500</value></transactionShares>
<transactionPricePerShare><value>251</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
</transactionAmounts></nonDerivativeTransaction>
<nonDerivativeTransaction><transactionDate><value>2026-12-15</value></transactionDate>
<transactionCoding><transactionCode>A</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>999</value></transactionShares>
<transactionPricePerShare><value>0</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
</transactionAmounts></nonDerivativeTransaction>
</nonDerivativeTable></ownershipDocument>"""

F13_XML = b"""<?xml version="1.0"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
<infoTable><nameOfIssuer>APPLE INC</nameOfIssuer><cusip>037833100</cusip><value>5000000</value>
<shrsOrPrnAmt><sshPrnamt>100000</sshPrnamt></shrsOrPrnAmt></infoTable>
<infoTable><nameOfIssuer>MICROSOFT CORP</nameOfIssuer><cusip>594918104</cusip><value>9000000</value>
<shrsOrPrnAmt><sshPrnamt>200000</sshPrnamt></shrsOrPrnAmt></infoTable>
</informationTable>"""


def test_hl_ranking_filters_and_scores():
    ranked = ct.rank_hyperliquid([HL_ROW, HL_ROW_BAD])
    assert len(ranked) == 1  # zły: kapitał < 100k i ujemny PnL — odfiltrowany
    assert ranked[0]["address"] == "0xABC"
    assert ranked[0]["consistency"] == pytest.approx(0.001)  # najsłabsze okno (day)


def test_form4_parse_only_open_market():
    trades = ct.parse_form4(FORM4_XML)
    assert len(trades) == 2  # kod A (grant) pominięty
    assert trades[0]["side"] == "BUY" and trades[0]["shares"] == 1000
    assert trades[1]["side"] == "SELL"


def test_13f_parse_sorted_by_value():
    h = ct.parse_13f(F13_XML)
    assert h[0]["issuer"] == "MICROSOFT CORP" and h[0]["value_usd"] == 9000000


def test_copy_cycle_opens_and_closes(conn, broker, monkeypatch):
    from conftest import make_portfolio
    make_portfolio(conn, "main_copy", 15000.0)
    ct.store_hyperliquid_ranking(conn, ct.rank_hyperliquid([HL_ROW]))
    state = {"positions": [{"coin": "BTC", "side": "LONG", "qty": 2.0,
                            "entry_px": 49000.0, "position_value": 100000.0,
                            "unrealized_pnl": 1000.0}]}
    monkeypatch.setattr(ct, "fetch_hyperliquid_positions",
                        lambda addr: state["positions"])
    ops = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert any(o["op"] == "COPY_BUY" for o in ops)
    pos = broker.get_position("main_copy", "BTCUSDT")
    assert pos and pos["qty"] > 0
    ev = conn.execute("SELECT * FROM copy_events WHERE portfolio_id='main_copy'").fetchall()
    assert len(ev) == 1 and ev[0]["investor_id"] == "0xABC"
    # inwestor zamyka pozycję -> kopiujący sprzedaje
    state["positions"] = []
    ops2 = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 51000.0})
    assert any(o["op"] == "COPY_SELL" for o in ops2)
    assert broker.get_position("main_copy", "BTCUSDT") is None


def test_copy_signal_from_public_positions(conn):
    conn.execute("INSERT INTO investor_trades(investor_id, source, external_id, symbol,"
                 " side, qty, price, ts_event, detected_ts) VALUES (?,?,?,?,?,?,?,?,?)",
                 ("0xABC", "hyperliquid", "pos:x", "ETH", "LONG", 10.0, 3000.0,
                  None, db.now()))
    conn.commit()
    sig = ct.copy_signal_for_symbol(conn, "ETHUSDT")
    assert sig["direction"] == "BUY" and sig["source"] == "hyperliquid_public_positions"
    assert ct.copy_signal_for_symbol(conn, "SOLUSDT") is None


def test_house_watcher_unavailable_is_honest(conn, monkeypatch):
    def boom(*a, **k):
        raise ConnectionError("brak")
    monkeypatch.setattr(ct.requests, "get", boom)
    status, added = ct.fetch_house_watcher(conn)
    assert status == "unavailable" and added == 0
    n = conn.execute("SELECT COUNT(*) c FROM investor_trades WHERE source='house_watcher'"
                     ).fetchone()["c"]
    assert n == 0  # żadnych generowanych danych


@pytest.mark.network
def test_live_hyperliquid_leaderboard_and_positions(conn):
    try:
        rows = ct.fetch_hyperliquid_leaderboard(timeout=120)
    except Exception as e:
        pytest.skip(f"hyperliquid niedostępny: {e}")
    assert len(rows) > 1000
    ranked = ct.rank_hyperliquid(rows, top=5)
    assert ranked and ranked[0]["account_value"] >= ct.MIN_ACCOUNT_VALUE
    pos = ct.fetch_hyperliquid_positions(ranked[0]["address"])
    assert isinstance(pos, list)
