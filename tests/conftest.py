"""Wspólne fixture testów: ZAWSZE odizolowana baza testowa (tmp), nigdy
produkcyjna data/quant.db."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import db
from broker import PaperBroker


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    # Audyt v2 (P1-11): testy jednostkowe brokera świadomie używają jawnie
    # wybranego trybu symulacji 'legacy'; testy trybu orderbook ustawiają
    # tryb samodzielnie (tests/test_auditv2_p1_execution_mode.py).
    import config
    monkeypatch.setattr(config, "EXECUTION_MODE", "legacy")
    c = db.connect(str(tmp_path / "test_quant.db"))
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture()
def broker(conn):
    return PaperBroker(conn)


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
