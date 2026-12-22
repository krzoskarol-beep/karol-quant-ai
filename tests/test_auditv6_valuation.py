"""AUDYT V6, pkt 4 — krytyczny błąd wyceny (część brokerska).

Regresja: przy braku ceny otwartej pozycji broker.equity() zwracał
liczbę = sama gotówka (pozycja wyceniona na 0), która wyglądała jak
prawdziwa wycena — raport pokazał fikcyjną stratę 17 343,75 USD.
Po poprawce: equity=None przy niekompletnej wycenie (jawny sygnał,
complete=False + missing=[...]); ostatnia kompletna wycena dostępna
osobno jako last_complete_equity, nigdy jako bieżące equity.
Snapshot z niekompletnej wyceny NIE jest zapisywany (ani do
equity_snapshots, ani do valuations).

Testy napisane PRZED poprawką (na kodzie po V5 padają — patrz raport V6).
"""
import pytest

import db


def _buy_btc(broker, pf, notional=10000.0):
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=notional, price=100.0,
                           decision_id=db.new_decision_id())
    assert fills
    return fills


def test_missing_price_equity_is_none_not_cash(conn, broker, pf):
    """Portfel z otwartą pozycją, prices bez BTC: equity ma być None,
    NIE gotówka (stary kod: equity == cash -> fikcyjna strata równa
    wartości pozycji)."""
    _buy_btc(broker, pf)
    cash = broker.get_portfolio(pf)["cash"]
    assert cash < 100000.0  # część kapitału jest w pozycji BTC
    val = broker.equity(pf, {})  # brak ceny BTCUSDT
    assert val["complete"] is False
    assert val["missing"] == ["BTCUSDT"]
    assert val["equity"] is None, \
        f"fikcyjna wycena: equity={val['equity']} (sama gotówka {cash})"
    assert broker.equity_value(pf, {}) is None


def test_fictitious_loss_scenario_17343(conn, broker, pf):
    """Scenariusz raportu: pozycja za 17 343,75 USD, brak jej ceny ->
    stara wycena pokazywała stratę -17 343,75 USD; nowa nie pokazuje
    żadnej liczby jako equity."""
    _buy_btc(broker, pf, notional=17343.75)
    val = broker.equity(pf, {"ETHUSDT": 3000.0})  # BTC bez ceny
    assert val["complete"] is False
    assert "BTCUSDT" in val["missing"]
    assert val["equity"] is None
    # żadna pochodna liczba (PnL) nie może powstać z tej wyceny
    with pytest.raises(TypeError):
        _ = val["equity"] - 100000.0


def test_missing_price_with_last_complete_still_none(conn, broker, pf):
    """Nawet gdy istnieje ostatnia kompletna wycena, bieżące equity przy
    braku ceny = None; stara wycena tylko jako last_complete_equity
    z as_of, jawnie oznaczona jako nieświeża (stale=True)."""
    _buy_btc(broker, pf)
    snap = broker.snapshot_equity(pf, {"BTCUSDT": 120.0})
    assert snap["complete"] is True and snap["equity"] is not None
    val = broker.equity(pf, {})
    assert val["complete"] is False and val["stale"] is True
    assert val["equity"] is None
    assert val["last_complete_equity"] == pytest.approx(snap["equity"], abs=0.01)
    assert val["as_of"] is not None


def test_snapshot_incomplete_writes_nothing(conn, broker, pf):
    """snapshot_equity przy niekompletnej wycenie: brak zapisu do
    equity_snapshots ORAZ brak zapisu fikcyjnej liczby do valuations."""
    _buy_btc(broker, pf)
    val = broker.snapshot_equity(pf, {})
    assert val["complete"] is False and val["equity"] is None
    snaps = conn.execute("SELECT * FROM equity_snapshots WHERE portfolio_id=?",
                         (pf,)).fetchall()
    assert snaps == []
    vals = conn.execute("SELECT * FROM valuations WHERE portfolio_id=?",
                        (pf,)).fetchall()
    assert vals == [], "niekompletna wycena nie może trafić do valuations jako liczba"


def test_complete_valuation_unchanged(conn, broker, pf):
    """Kompletna wycena działa jak dotąd: liczba, complete=True."""
    _buy_btc(broker, pf)
    pos = broker.get_position(pf, "BTCUSDT")
    cash = broker.get_portfolio(pf)["cash"]
    val = broker.equity(pf, {"BTCUSDT": 110.0})
    assert val["complete"] is True
    assert val["equity"] == pytest.approx(cash + pos["qty"] * 110.0, abs=0.01)
    snap = broker.snapshot_equity(pf, {"BTCUSDT": 110.0})
    assert snap["complete"] is True
    rows = conn.execute("SELECT equity FROM equity_snapshots WHERE portfolio_id=?",
                        (pf,)).fetchall()
    assert len(rows) == 1


def test_exposure_none_when_incomplete(conn, broker, pf):
    _buy_btc(broker, pf)
    assert broker.exposure(pf, {}) is None
