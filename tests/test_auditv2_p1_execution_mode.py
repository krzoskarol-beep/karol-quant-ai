"""Audyt v2 — P1-11: brak cichego fallbacku order book -> legacy."""
import config
import execution_engine
from conftest import make_portfolio  # noqa: F401


def test_engine_error_rejects_not_fallback(conn, broker, pf, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("silnik padł")
    monkeypatch.setattr(execution_engine, "plan_fills", boom)
    book = {"bids": [(100.0, 5.0)], "asks": [(101.0, 5.0)], "ts": 0,
            "exchange": "binance", "symbol": "BTCUSDT"}
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-ENG-ERR", reason="test", book=book)
    assert not fills
    row = conn.execute("SELECT status, execution_model FROM orders WHERE "
                       "decision_id='DEC-ENG-ERR'").fetchone()
    assert row["status"] == "REJECTED"


def test_no_book_rejected_in_orderbook_mode(conn, broker, pf, monkeypatch):
    monkeypatch.setattr(config, "EXECUTION_MODE", "orderbook")
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-NOBOOK", reason="test")
    assert not fills
    assert broker.get_portfolio(pf)["cash"] == 100000.0


def test_legacy_mode_explicit_only(conn, broker, pf, monkeypatch):
    monkeypatch.setattr(config, "EXECUTION_MODE", "legacy")
    fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                           decision_id="DEC-LEGACY-OK", reason="test")
    assert fills
    row = conn.execute("SELECT execution_model FROM orders WHERE "
                       "decision_id='DEC-LEGACY-OK'").fetchone()
    assert row["execution_model"] == "legacy"  # jawne oznaczenie trybu
