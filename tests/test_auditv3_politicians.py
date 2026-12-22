"""Audyt v3 (P10, luka P2-GAP-1): moduł aktywności polityków.

Zasada nadrzędna — POINT-IN-TIME: sygnał może używać WYŁĄCZNIE transakcji
z disclosed_at <= as_of. Transakcja wykonana przed as_of, ale UJAWNIONA
po as_of, jest dla sygnału niewidoczna (look-ahead bias).

Testy na mockach HTTP (monkeypatch politicians._session.get) z małym
fixture w schemacie House Stock Watcher (pola: representative,
transaction_date ISO, disclosure_date MM/DD/YYYY, ticker, type, amount).
"""
import time

import pytest

import db
import politicians


# 2026-01-15 00:00 UTC jako as_of w testach point-in-time
AS_OF = 1768435200


def _ts(y, m, d):
    import calendar
    return calendar.timegm((y, m, d, 0, 0, 0, 0, 0, 0))


FIXTURE_HSW = [
    # ujawniona PRZED as_of -> widoczna
    {"representative": "Hon. Alice Example", "transaction_date": "2025-12-20",
     "disclosure_date": "01/10/2026", "ticker": "AAPL", "type": "purchase",
     "amount": "$1,001 - $15,000", "district": "CA01"},
    # transakcja PRZED as_of, ale ujawniona PO as_of -> NIEWIDOCZNA
    {"representative": "Hon. Bob Example", "transaction_date": "2025-12-01",
     "disclosure_date": "02/01/2026", "ticker": "AAPL", "type": "purchase",
     "amount": "$15,001 - $50,000", "district": "TX02"},
    # ujawniona przed as_of, sprzedaż -> widoczna
    {"representative": "Hon. Carol Example", "transaction_date": "2026-01-05",
     "disclosure_date": "01/14/2026", "ticker": "MSFT", "type": "sale_full",
     "amount": "$1,001 - $15,000", "district": "NY03"},
    # bez tickera ('--') -> pomijana przy zapisie
    {"representative": "Hon. Dan Example", "transaction_date": "2026-01-02",
     "disclosure_date": "01/12/2026", "ticker": "--", "type": "purchase",
     "amount": "$1,001 - $15,000", "district": "FL04"},
]


class FakeResp:
    def __init__(self, data, status=200):
        self._data = data
        self.status_code = status

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code}")


def _mock_house(monkeypatch, data=FIXTURE_HSW):
    def fake_get(url, timeout=None):
        if "house-stock-watcher" in url:
            return FakeResp(data)
        raise ConnectionError(f"brak mocka dla {url}")
    monkeypatch.setattr(politicians._session, "get", fake_get)


def test_fetch_and_store_idempotent(conn, monkeypatch):
    _mock_house(monkeypatch)
    r1 = politicians.fetch_and_store(conn)
    assert r1["ok"] is True
    n1 = conn.execute("SELECT COUNT(*) c FROM politician_trades").fetchone()["c"]
    assert n1 == 3  # rekord bez tickera pominięty
    r2 = politicians.fetch_and_store(conn)
    n2 = conn.execute("SELECT COUNT(*) c FROM politician_trades").fetchone()["c"]
    assert n2 == n1 == 3
    assert r2["stored_new"] == 0


def test_point_in_time_signal(conn, monkeypatch):
    _mock_house(monkeypatch)
    politicians.fetch_and_store(conn)
    agg = politicians.aggregate_activity(conn, as_of=AS_OF, days=365)
    # AAPL: tylko zakup Alice (ujawniony 2026-01-10) jest widoczny na AS_OF;
    # zakup Boba (transaction_date 2025-12-01 < AS_OF, disclosure 2026-02-01
    # > AS_OF) NIE może wejść do sygnału.
    assert agg["AAPL"]["buys"] == 1
    assert agg["AAPL"]["sells"] == 0
    assert agg["AAPL"]["net"] == 1
    assert agg["MSFT"]["sells"] == 1
    assert agg["MSFT"]["net"] == -1
    sig = politicians.signal_for_ticker(conn, "AAPL", as_of=AS_OF, days=365)
    assert sig is not None and sig["buys"] == 1 and sig["as_of"] == AS_OF
    # po dacie ujawnienia Boba obie transakcje AAPL są widoczne
    later = _ts(2026, 2, 2)
    agg2 = politicians.aggregate_activity(conn, as_of=later, days=365)
    assert agg2["AAPL"]["buys"] == 2


def test_http_error_keeps_old_data(conn, monkeypatch):
    _mock_house(monkeypatch)
    politicians.fetch_and_store(conn)
    n1 = conn.execute("SELECT COUNT(*) c FROM politician_trades").fetchone()["c"]
    assert n1 == 3

    def boom(url, timeout=None):
        raise ConnectionError("source down")
    monkeypatch.setattr(politicians._session, "get", boom)
    # indeks PTR też niedostępny w tym teście
    monkeypatch.setattr(politicians, "fetch_house_clerk_ptr_index",
                        lambda year=None: (_ for _ in ()).throw(ConnectionError("down")))
    r = politicians.fetch_and_store(conn)
    assert r["ok"] is False
    assert r["stored_new"] == 0
    n2 = conn.execute("SELECT COUNT(*) c FROM politician_trades").fetchone()["c"]
    assert n2 == n1  # stare dane zachowane, nic nie skasowano


def test_signal_aggregates_only_disclosed(conn, monkeypatch):
    _mock_house(monkeypatch)
    politicians.fetch_and_store(conn)
    # okno 30 dni wstecz od AS_OF wg disclosed_at: zakup Alice (01-10)
    # w oknie; sprzedaż Carol (01-14) w oknie; Bob poza oknem czasowym
    # ujawnienia (i w ogóle nieujawniony na AS_OF).
    agg = politicians.aggregate_activity(conn, as_of=AS_OF, days=30)
    assert agg["AAPL"]["buys"] == 1
    assert agg["MSFT"]["sells"] == 1
    # okno 3 dni: tylko sprzedaż Carol (ujawniona 01-14)
    agg3 = politicians.aggregate_activity(conn, as_of=AS_OF, days=3)
    assert "AAPL" not in agg3
    assert agg3["MSFT"]["sells"] == 1
    # brak danych dla tickera -> None, nie wymyślony sygnał
    assert politicians.signal_for_ticker(conn, "NVDA", as_of=AS_OF) is None


def test_normalize_mirror_schema():
    rec = {"filer_name": "Jane Doe", "chamber": "house", "ticker": "syk",
           "transaction_type": "Sale (Partial)",
           "amount_range_label": "$1,001 - $15,000",
           "transaction_date": "2026-11-30", "filing_date": "2026-12-17"}
    out = politicians.normalize_record(rec, source="congress_trading_monitor")
    assert out["politician"] == "Jane Doe"
    assert out["ticker"] == "SYK"
    assert out["type"] == "sell"
    # Audyt v4 (zad. 7): filing_date to sama data bez godziny -> konserwatywna
    # dostępność dopiero od następnego dnia 00:00 UTC (2026-12-18).
    assert out["disclosed_at"] == _ts(2026, 12, 18)
    assert out["transaction_date"] == _ts(2026, 11, 30)


# ------------------------------------------------- audyt v4, zadanie 7
def test_v4_date_only_disclosure_available_next_day():
    rec = {"representative": "Hon. Eve Example",
           "transaction_date": "2026-01-02",
           "disclosure_date": "01/10/2026", "ticker": "AAPL",
           "type": "purchase", "amount": "$1,001 - $15,000"}
    out = politicians.normalize_record(rec, source="house_stock_watcher")
    # koniec dnia publikacji to 2026-01-10 23:59:59 UTC; następny dzień
    # 00:00 UTC jest o sekundę PÓŹNIEJ, więc jest wariantem bardziej
    # konserwatywnym — i to on obowiązuje.
    assert out["disclosed_at"] == _ts(2026, 1, 11)
    # transaction_date NIE jest czasem dostępności — zostaje północą dnia
    assert out["transaction_date"] == _ts(2026, 1, 2)


def test_v4_full_timestamp_disclosure_keeps_exact_time():
    rec = {"filer_name": "Frank Example", "chamber": "house", "ticker": "MSFT",
           "transaction_type": "Purchase",
           "amount_range_label": "$1,001 - $15,000",
           "transaction_date": "2026-01-02",
           "filing_date": "2026-01-10T14:30:00"}
    out = politicians.normalize_record(rec, source="congress_trading_monitor")
    assert out["disclosed_at"] == _ts(2026, 1, 10) + 14 * 3600 + 30 * 60


def test_v4_signal_on_publication_day_does_not_see_date_only_record(conn, monkeypatch):
    _mock_house(monkeypatch)
    politicians.fetch_and_store(conn)
    # Alice: disclosure_date 01/10/2026 (sama data). Sygnał liczony W DNIU
    # publikacji — także o 23:59:59 — NIE może jej widzieć.
    for as_of in (_ts(2026, 1, 10), _ts(2026, 1, 10) + 12 * 3600,
                  _ts(2026, 1, 10) + 86399):
        agg = politicians.aggregate_activity(conn, as_of=as_of, days=365)
        assert "AAPL" not in agg, as_of
    # Od następnego dnia 00:00 UTC transakcja jest już dostępna.
    agg = politicians.aggregate_activity(conn, as_of=_ts(2026, 1, 11), days=365)
    assert agg["AAPL"]["buys"] == 1


def test_table_exists_after_migration(conn):
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(politician_trades)")}
    assert {"politician", "chamber", "ticker", "type", "amount_range",
            "transaction_date", "disclosed_at", "source", "fetched_at"} <= cols
