"""Audyt v4 CORE — P0-2: EMERGENCY STOP wymaga dokładnie typu bool.

Wersja v3 robiła fail-closed dla uszkodzonego JSON / braku klucza, ale
wartość {"active": null} przechodziła jako falsy (bool(None) == False)
i zakup był wykonywany. Zasada v4: aktywny jest WYŁĄCZNIE
{"active": true} z wartością typu bool, odblokowuje wyłącznie
{"active": false} (bool); KAŻDA inna wartość = stop aktywny (fail-closed).
"""
import json

import pytest

import broker as broker_mod
import db


def _set_stop_raw(conn, value):
    conn.execute("INSERT OR REPLACE INTO risk_state VALUES ('global_stop',?,?)",
                 (value, db.now()))
    conn.commit()


def _seed_position(conn, pid, qty=1.0, avg=100.0):
    conn.execute(
        "INSERT INTO positions(portfolio_id, symbol, qty, avg_price, opened_at,"
        " decision_id) VALUES (?,?,?,?,?,?)",
        (pid, "BTCUSDT", qty, avg, db.now(), "DEC-V4-SEED"))
    conn.commit()


INVALID_ACTIVE_VALUES = [
    None,        # {"active": null} — błąd z audytu v4
    "",
    [],
    {},
    0,
    1,
    "true",
    "false",
    0.0,
    [True],
]


@pytest.mark.parametrize("bad", INVALID_ACTIVE_VALUES)
def test_p02_non_bool_active_blocks_buy_and_sell(conn, broker, pf, bad):
    _seed_position(conn, pf)
    _set_stop_raw(conn, json.dumps({"active": bad}))
    assert broker_mod.global_stop_active(conn) is True
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id=f"DEC-V4-P02-B-{bad!r}", reason="test")
    assert not broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                              decision_id=f"DEC-V4-P02-S-{bad!r}", reason="test")
    assert broker.get_portfolio(pf)["cash"] == 100000.0
    assert broker.get_position(pf, "BTCUSDT") is not None  # pozycja NIE zamknięta


def test_p02_corrupt_json_blocks(conn, broker, pf):
    _set_stop_raw(conn, "{uszkodzony json")
    assert broker_mod.global_stop_active(conn) is True
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id="DEC-V4-P02-JSON", reason="test")


def test_p02_db_read_failure_blocks(conn, broker, pf):
    conn.execute("DROP TABLE risk_state")
    conn.commit()
    assert broker_mod.global_stop_active(conn) is True
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id="DEC-V4-P02-DBERR", reason="test")
    assert broker.get_portfolio(pf)["cash"] == 100000.0


def test_p02_bool_false_allows_buy_and_sell(conn, broker, pf):
    _set_stop_raw(conn, json.dumps({"active": False}))
    assert broker_mod.global_stop_active(conn) is False
    assert broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                          decision_id="DEC-V4-P02-OK-B", reason="test")
    assert broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                          decision_id="DEC-V4-P02-OK-S", reason="test")
    assert broker.get_position(pf, "BTCUSDT") is None


def test_p02_bool_true_blocks_buy_and_sell(conn, broker, pf):
    _seed_position(conn, pf)
    _set_stop_raw(conn, json.dumps({"active": True}))
    assert broker_mod.global_stop_active(conn) is True
    assert not broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                              decision_id="DEC-V4-P02-T-B", reason="test")
    assert not broker.execute(pf, "BTCUSDT", "SELL", price=100.0,
                              decision_id="DEC-V4-P02-T-S", reason="test")
    assert broker.get_position(pf, "BTCUSDT") is not None
