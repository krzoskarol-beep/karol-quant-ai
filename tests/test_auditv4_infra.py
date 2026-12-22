"""Audyt v4 INFRA/RED-TEAM — regresje potwierdzonych błędów tej samej klasy
co P0 v3 (fail-open flag bezpieczeństwa, wyceny niekompletne/nieświeże,
brak weryfikacji symbolu, decyzje na nieświeżych danych):

V4-INFRA-1 api: /api/ranking i /api/equity-curve używały NAJNOWSZEJ wyceny
  bez filtra complete=1 — niekompletna (częściowa/stale) wycena udawała
  bieżącą, wbrew zasadzie P1-15 zastosowanej w /api/summary i /api/portfolios.
V4-INFRA-2 api: /api/summary liczył global_stop własną logiką fail-open
  (brak klucza 'active' -> False; uszkodzony JSON -> HTTP 500), podczas gdy
  broker (v3 P0-6) traktuje ten sam stan jako AKTYWNY stop.
V4-INFRA-3 protection: risk_limits_check zwracał allow_buys=True przy
  brakującym portfelu i przy niekompletnej wycenie (fail-open).
V4-INFRA-4 protection: in_cooldown nie był fail-closed — błąd odczytu
  (wyjątek DB) propagował zamiast blokować, inaczej niż broker._cooldown_active.
V4-INFRA-5 copy: run_copy_cycle kupował coin+"USDT" bez weryfikacji, czy
  symbol należy do handlowego uniwersum systemu (config.CRYPTO_SYMBOLS) —
  cena podana przez wywołującego wystarczała do zakupu nieznanego instrumentu.
V4-INFRA-6 copy: inwestor odwracający pozycję LONG->SHORT nadal blokował
  zamknięcie skopiowanego longa (desired_symbols liczono też z SHORT-ów),
  choć broker jest long-only i SHORT = brak pozycji długiej u inwestora.
V4-INFRA-7 run_cycle/portfolios: decyzje portfeli (głównych i labu) szły na
  `market` zbudowanym z cache świec bez kontroli świeżości, mimo że ten sam
  cykl miał już zwalidowane świeże ceny (latest_prices). Symbol bez świeżej
  ceny musi wypaść z rynku decyzyjnego.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

import api
import config
import copy_trading as ct
import db
import protection
import run_cycle


# ------------------------------------------------------------ API (1, 2)
@pytest.fixture()
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "api.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "API_TOKEN", "")
    conn = db.connect(path)
    db.init_db(conn)
    conn.execute("INSERT INTO portfolios(id, kind, name, family, version, params,"
                 " risk_rules, initial_capital, cash, created_at) VALUES "
                 "('main_core','main','CORE','CORE','v1','{}','{}',10000,9000,1)")
    conn.execute("INSERT INTO valuations(portfolio_id, ts, equity, cash, complete) "
                 "VALUES ('main_core', 1000, 10000, 10000, 1)")
    conn.execute("INSERT INTO valuations(portfolio_id, ts, equity, cash, complete) "
                 "VALUES ('main_core', 2000, 10100, 9500, 1)")
    # NAJNOWSZA wycena jest NIEKOMPLETNA (częściowa) — nie wolno jej pokazywać
    conn.execute("INSERT INTO valuations(portfolio_id, ts, equity, cash, complete) "
                 "VALUES ('main_core', 3000, 99999, 9500, 0)")
    conn.commit()
    conn.close()
    return TestClient(api.app, raise_server_exceptions=False)


def test_v4_ranking_ignores_incomplete_valuation(client):
    r = client.get("/api/ranking").json()
    row = [x for x in r if x["id"] == "main_core"][0]
    assert row["equity"] == 10100  # ostatnia KOMPLETNA, nie częściowe 99999


def test_v4_equity_curve_only_complete(client):
    curve = client.get("/api/equity-curve?portfolio_id=main_core").json()
    assert [c["equity"] for c in curve] == [10000, 10100]


def _set_global_stop(client, value):
    conn = db.connect(config.DB_PATH)
    conn.execute("INSERT OR REPLACE INTO risk_state VALUES ('global_stop',?,?)",
                 (value, db.now()))
    conn.commit()
    conn.close()


def test_v4_summary_global_stop_missing_active_key_is_active(client):
    _set_global_stop(client, '{"reason": "x"}')  # dict bez klucza active
    r = client.get("/api/summary")
    assert r.status_code == 200
    assert r.json()["global_stop"] is True  # jak broker: niepewny stan = STOP


def test_v4_summary_global_stop_corrupt_json_is_active_not_500(client):
    _set_global_stop(client, "not-json{{{")
    r = client.get("/api/summary")
    assert r.status_code == 200
    assert r.json()["global_stop"] is True


# ------------------------------------------------------------ protection (3, 4)
def test_v4_risk_limits_missing_portfolio_blocks_buys(conn, broker):
    out = protection.risk_limits_check(conn, broker, "nie_ma_takiego", {}, {})
    assert out["allow_buys"] is False


def test_v4_risk_limits_incomplete_valuation_blocks_buys(conn, broker, pf):
    broker.execute(pf, "BTCUSDT", "BUY", notional=5000.0, price=50000.0,
                   decision_id=db.new_decision_id())
    # brak ceny trzymanej pozycji -> wycena niekompletna -> fail-closed
    out = protection.risk_limits_check(conn, broker, pf, {}, {})
    assert out["allow_buys"] is False
    assert out["close_all"] is False  # blokada zakupów, nie wymuszone zamknięcie


def test_v4_in_cooldown_db_error_is_fail_closed():
    class BadConn:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("database is locked")
    assert protection.in_cooldown(BadConn(), "p", "BTCUSDT") is True


# ------------------------------------------------------------ copy (5, 6)
HL_ROW = {"ethAddress": "0xABC", "accountValue": "2000000",
          "windowPerformances": [["day", {"pnl": "100", "roi": "0.001", "vlm": "1"}],
                                 ["week", {"pnl": "5000", "roi": "0.03", "vlm": "1"}],
                                 ["month", {"pnl": "20000", "roi": "0.12", "vlm": "1"}],
                                 ["allTime", {"pnl": "300000", "roi": "0.9", "vlm": "1"}]]}


def _setup_copy(conn, monkeypatch, positions):
    from conftest import make_portfolio
    make_portfolio(conn, "main_copy", 15000.0)
    ct.store_hyperliquid_ranking(conn, ct.rank_hyperliquid([HL_ROW]))
    state = {"positions": positions}
    monkeypatch.setattr(ct, "fetch_hyperliquid_positions",
                        lambda addr: state["positions"])
    return state


def _pos(coin, side="LONG", value=100000.0):
    return {"coin": coin, "side": side, "qty": 2.0, "entry_px": 10.0,
            "position_value": value, "unrealized_pnl": 0.0}


def test_v4_copy_does_not_buy_unverified_symbol(conn, broker, monkeypatch):
    _setup_copy(conn, monkeypatch, [_pos("FAKE")])
    ops = ct.run_copy_cycle(conn, broker, {"FAKEUSDT": 10.0})
    assert not any(o["op"] == "COPY_BUY" for o in ops)
    assert broker.get_position("main_copy", "FAKEUSDT") is None


def test_v4_copy_short_flip_closes_copied_long(conn, broker, monkeypatch):
    state = _setup_copy(conn, monkeypatch, [_pos("BTC", value=100000.0)])
    ops = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 50000.0})
    assert any(o["op"] == "COPY_BUY" for o in ops)
    assert broker.get_position("main_copy", "BTCUSDT") is not None
    # inwestor odwraca się na SHORT — skopiowany long ma zostać zamknięty
    state["positions"] = [_pos("BTC", side="SHORT")]
    ops2 = ct.run_copy_cycle(conn, broker, {"BTCUSDT": 51000.0})
    assert any(o["op"] == "COPY_SELL" for o in ops2)
    assert broker.get_position("main_copy", "BTCUSDT") is None


# ------------------------------------------------------------ run_cycle (7)
def test_v4_decision_market_drops_symbols_without_fresh_price():
    market = {"BTCUSDT": object(), "ETHUSDT": object(), "SOLUSDT": object()}
    fresh = {"BTCUSDT": 100.0, "SOLUSDT": 20.0}  # ETH bez świeżej ceny (stale cache)
    out = run_cycle.decision_market(market, fresh)
    assert set(out) == {"BTCUSDT", "SOLUSDT"}
