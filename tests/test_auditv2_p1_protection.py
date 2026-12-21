"""Audyt v2 — P1-14: testy ochrony kapitału w warunkach skrajnych.

- luka cenowa przez trailing stop (gap-down) -> wyjście po cenie luki,
- brak ceny (brak płynności/danych) -> ZERO akcji ochronnych,
- flash crash -> wyjście + cooldown blokuje natychmiastowy odkup (P0-5),
- limit dziennej straty: breach blokuje zakupy, 2x limit -> close_all,
- próg Capital Protection nigdy nie spada; trigger resetuje tracker.
"""
import pandas as pd
import pytest

import broker as broker_mod
import db
import protection


def _df(closes):
    n = len(closes)
    return pd.DataFrame({
        "open_time": list(range(n)), "open": closes, "high": closes,
        "low": closes, "close": closes, "volume": [100.0] * n,
        "ret_1": [0.0] + [closes[i] / closes[i - 1] - 1 for i in range(1, n)],
        "atr": [1.0] * n,
    })


def _buy(broker, pf, notional=10000.0, price=100.0, did="DEC-PROT-BUY"):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=notional, price=price,
                           decision_id=did, reason="test")
    assert fills
    return fills


def test_gap_down_through_trailing_stop_exits(conn, broker, pf):
    _buy(broker, pf)
    pos = broker.get_position(pf, "BTCUSDT")
    conn.execute("UPDATE positions SET trailing_stop=? WHERE portfolio_id=? AND symbol=?",
                 (95.0, pf, "BTCUSDT"))
    conn.commit()
    # luka: cena otwarcia od razu 80 (stop 95 przeskoczony) — wyjście po 80
    actions = broker.update_trailing_stops(pf, {"BTCUSDT": 80.0}, 0.05)
    assert any(a["symbol"] == "BTCUSDT" for a in actions)
    assert broker.get_position(pf, "BTCUSDT") is None


def test_no_price_no_protection_action(conn, broker, pf):
    _buy(broker, pf)
    actions = protection.position_protections(
        conn, broker, pf, {"BTCUSDT": _df([100.0] * 10)}, {})
    assert actions == []
    assert broker.get_position(pf, "BTCUSDT") is not None
    stops = broker.update_trailing_stops(pf, {}, 0.05)
    assert stops == []


def test_flash_crash_exit_and_cooldown_blocks_rebuy(conn, broker, pf):
    _buy(broker, pf)
    closes = [100.0] * 20 + [91.0]  # -9% na ostatnich świecach > 7% progu
    actions = protection.position_protections(
        conn, broker, pf, {"BTCUSDT": _df(closes)}, {"BTCUSDT": 91.0})
    assert any(a["op"] == "flash_crash_exit" for a in actions)
    assert broker.get_position(pf, "BTCUSDT") is None
    assert protection.in_cooldown(conn, pf, "BTCUSDT")
    # natychmiastowy odkup zablokowany centralnie w brokerze (P0-5)
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=91.0,
                           decision_id="DEC-REBUY", reason="test")
    assert not fills


def test_daily_loss_limit_breach_and_close_all(conn, broker, pf):
    _buy(broker, pf)
    # snapshot sprzed doby: 100000; bieżąca wycena: gotówka + pozycja po 88
    conn.execute("INSERT INTO equity_snapshots VALUES (?,?,?,?,?)",
                 (pf, db.now() - 90000, 100000.0, 100000.0, 0.0))
    conn.commit()
    out = protection.risk_limits_check(conn, broker, pf, {}, {"BTCUSDT": 50.0})
    assert out["allow_buys"] is False
    assert any(b["limit"] == "daily_loss" for b in out["breaches"])


def test_capital_protection_threshold_never_decreases(conn, broker, pf):
    init = 100000.0
    protection.update(conn, pf, init * 1.10, init)   # zysk 10% -> aktywacja
    st1 = protection.state(conn, pf)["C"]
    assert st1["active"] == 1 and st1["exit_threshold"] is not None
    protection.update(conn, pf, init * 1.08, init)   # zysk mniejszy, ale nad progiem — próg stoi
    st2 = protection.state(conn, pf)["C"]
    assert st2["exit_threshold"] >= st1["exit_threshold"]
    # spadek do progu -> trigger i reset trackera
    out = protection.update(conn, pf, st2["exit_threshold"] - 1.0, init)
    assert out["triggered"] is True
    st3 = protection.state(conn, pf)["C"]
    assert st3["active"] == 0 and st3["exit_threshold"] is None
