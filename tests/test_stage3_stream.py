"""ETAP 3 audytu — usługa strumienia 24/7: synchronizacja książki, fallback
REST, walidacja, heartbeat, watchdog. Wszystko na wstrzykiwanych fake'ach —
bez sieci i bez dotykania produkcyjnej bazy."""
import json
import time

import pytest

import ws_stream
from ws_stream import BookSync, StreamService

SNAP = {"lastUpdateId": 100,
        "bids": [["99.0", "1.0"], ["98.0", "2.0"]],
        "asks": [["100.0", "1.0"], ["101.0", "2.0"]]}


@pytest.fixture(autouse=True)
def tmp_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(ws_stream, "HEARTBEAT_PATH", str(tmp_path / "hb.json"))
    monkeypatch.setattr(ws_stream, "PID_PATH", str(tmp_path / "pid"))


def test_book_sync_applies_diffs():
    b = BookSync()
    b.reset(SNAP)
    assert b.apply_diff(101, 101, [["99.5", "0.5"]], [["100.0", "0"]])
    top = b.top()
    assert top["bids"][0] == (99.5, 0.5)
    assert 100.0 not in dict(top["asks"])  # qty 0 usuwa poziom


def test_book_sync_gap_detected():
    b = BookSync()
    b.reset(SNAP)
    assert b.apply_diff(105, 106, [], []) is False
    assert b.gaps == 1


def test_book_sync_stale_diff_ignored():
    b = BookSync()
    b.reset(SNAP)
    assert b.apply_diff(90, 95, [], []) is True
    assert b.last_update_id == 100


class FakeWS:
    def __init__(self, svc, messages):
        self.svc, self.messages = svc, list(messages)

    def recv(self):
        if self.messages:
            return self.messages.pop(0)
        self.svc.stop()
        raise RuntimeError("zamknięto")

    def close(self):
        pass


def test_ws_messages_processed_and_book_synced():
    holder = {}
    msgs = [
        json.dumps({"stream": "btcusdt@miniTicker",
                    "data": {"s": "BTCUSDT", "c": "50000.0", "E": int(time.time() * 1000)}}),
        json.dumps({"stream": "btcusdt@depth@100ms",
                    "data": {"e": "depthUpdate", "U": 101, "u": 101,
                             "b": [["99.5", "0.5"]], "a": []}}),
    ]

    def factory(url):
        return FakeWS(holder["svc"], msgs)

    svc = StreamService(symbols=["BTCUSDT"], ws_factory=factory,
                        snapshot_fetch=lambda: SNAP, rest_fetch=lambda: {})
    holder["svc"] = svc
    svc.run(max_seconds=10)
    assert svc.prices["BTCUSDT"] == 50000.0
    assert svc.messages >= 2
    assert svc.book.top()["bids"][0] == (99.5, 0.5)


def test_validation_errors_counted():
    svc = StreamService(symbols=["BTCUSDT"], rest_fetch=lambda: {})
    assert svc._handle_ws_message("to nie jest json") is False
    assert svc._handle_ws_message(json.dumps(
        {"data": {"s": "BTCUSDT", "c": "-5"}})) is False
    assert svc.validation_errors == 2


def test_rest_fallback_after_ws_failures():
    def bad_factory(url):
        raise ConnectionError("wss zablokowane przez proxy")

    svc = StreamService(symbols=["BTCUSDT", "ETHUSDT"], ws_factory=bad_factory,
                        ws_fail_threshold=2, rest_interval=0.2,
                        rest_fetch=lambda: {"BTCUSDT": 50000.0, "ETHUSDT": 3000.0},
                        snapshot_fetch=lambda: SNAP)
    svc.run(max_seconds=8)
    assert svc.mode == "rest"
    assert svc.prices["BTCUSDT"] == 50000.0
    assert svc.reconnects >= 2


def test_heartbeat_written(tmp_path):
    svc = StreamService(symbols=["BTCUSDT"],
                        ws_factory=lambda u: (_ for _ in ()).throw(ConnectionError()),
                        ws_fail_threshold=1, rest_interval=0.2,
                        rest_fetch=lambda: {"BTCUSDT": 1.0},
                        snapshot_fetch=lambda: SNAP)
    svc.run(max_seconds=5)
    hb = json.loads(open(ws_stream.HEARTBEAT_PATH).read())
    assert hb["mode"] in ("rest", "ws")
    assert "messages" in hb and "avg_latency_ms" in hb


def test_protection_callback_fires_more_often_than_analysis():
    calls = {"p": 0, "a": 0}
    svc = StreamService(symbols=["BTCUSDT"],
                        ws_factory=lambda u: (_ for _ in ()).throw(ConnectionError()),
                        ws_fail_threshold=1, rest_interval=0.1,
                        protection_interval=0.1, analysis_interval=3600,
                        on_protection=lambda p: calls.__setitem__("p", calls["p"] + 1),
                        on_analysis=lambda p: calls.__setitem__("a", calls["a"] + 1),
                        rest_fetch=lambda: {"BTCUSDT": 1.0},
                        snapshot_fetch=lambda: SNAP)
    svc.run(max_seconds=4)
    assert calls["p"] >= 2
    assert calls["a"] == 0  # interwał analizy znacznie dłuższy
