"""Wspólne fixture testów: ZAWSZE odizolowana baza testowa (tmp), nigdy
produkcyjna data/quant.db.

Audyt v3 (P9): domyślny tryb testów to 'orderbook' (jak domyślny tryb
programu w config.py) z deterministycznym syntetycznym providerem
książki (broker.set_book_provider). Testy z natury dotyczące modelu
legacy używają fixture conn_legacy albo ustawiają tryb jawnie.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import broker as broker_mod
import config
import db
from broker import PaperBroker


def synthetic_book_provider(exchange, symbol, ref_price):
    """Deterministyczna głęboka książka wokół ceny referencyjnej:
    spread ~0,1% (best bid/ask ±0,05%), 5 poziomów po ~10 000 000 USD,
    świeży timestamp."""
    ref = float(ref_price) if ref_price else 100.0
    bids, asks = [], []
    for i in range(5):
        bp = ref * (1 - 0.0005 - 0.0002 * i)
        ap = ref * (1 + 0.0005 + 0.0002 * i)
        bids.append((bp, 10_000_000.0 / bp))
        asks.append((ap, 10_000_000.0 / ap))
    return {"bids": bids, "asks": asks, "ts": int(time.time()),
            "exchange": exchange or "binance", "symbol": symbol}


def _make_conn(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(config, "EXECUTION_MODE", mode)
    broker_mod.set_book_provider(synthetic_book_provider)
    c = db.connect(str(tmp_path / "test_quant.db"))
    db.init_db(c)
    return c


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    c = _make_conn(tmp_path, monkeypatch, "orderbook")
    yield c
    c.close()
    broker_mod.set_book_provider(None)


@pytest.fixture()
def conn_legacy(tmp_path, monkeypatch):
    """Fixture dla testów z natury legacy (formułowy poślizg/chunki):
    jawnie wybrany tryb 'legacy' — audyt v3 (P9)."""
    c = _make_conn(tmp_path, monkeypatch, "legacy")
    yield c
    c.close()
    broker_mod.set_book_provider(None)


@pytest.fixture()
def broker(conn):
    return PaperBroker(conn)


@pytest.fixture()
def broker_legacy(conn_legacy):
    return PaperBroker(conn_legacy)


def make_portfolio(conn, pid="test_pf", capital=100000.0, kind="main"):
    conn.execute(
        "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
        " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (pid, kind, pid, "MOM", "TEST v1", "{}",
         json.dumps({"max_position_pct": 0.25, "stop_loss_pct": 0.10,
                     "trail_pct": 0.06, "max_positions": 4}),
         capital, capital, db.now()))
    conn.commit()
    return pid


@pytest.fixture()
def pf(conn):
    return make_portfolio(conn)


@pytest.fixture()
def pf_legacy(conn_legacy):
    return make_portfolio(conn_legacy)
