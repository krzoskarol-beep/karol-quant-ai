"""Etap 6 audytu: prawdziwy whale tracking — klasyfikacja przepływów,
zapis zdarzeń z deduplikacją, sygnał netto, uczciwe statusy źródeł.
Testy jednostkowe na mockach HTTP; test live oznaczony osobno."""
import whale


class FakeResp:
    def __init__(self, data, text=None):
        self._data = data
        self.text = text if text is not None else ""

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


def test_classify_flow():
    assert whale.classify_flow(None, "Binance 14") == "exchange_inflow"
    assert whale.classify_flow("Binance 14", None) == "exchange_outflow"
    assert whale.classify_flow(None, None) == "large_transfer"
    assert whale.classify_flow("Binance 14", "Coinbase 1") == "large_transfer"


def test_btc_whales_mock(monkeypatch):
    recent = [{"txid": "a" * 64, "value": int(150 * 1e8)},
              {"txid": "b" * 64, "value": int(5 * 1e8)}]  # drugi poniżej progu

    def fake_get(url, timeout=20):
        if "mempool/recent" in url:
            return FakeResp(recent)
        if "tip/height" in url:
            return FakeResp(None, text="1000")
        if "/api/blocks/" in url:
            return FakeResp([{"id": "h", "timestamp": 1700000000}])
        if "/txs/0" in url:
            return FakeResp([{"txid": "c" * 64,
                              "vout": [{"value": int(200 * 1e8)}]}])
        raise AssertionError(url)

    monkeypatch.setattr(whale._session, "get", fake_get)
    events, status = whale.fetch_btc_whales()
    assert status["status"] == "ok"
    assert len(events) == 2
    assert all(e["symbol"] == "BTC" and e["amount"] >= 100 for e in events)


def test_btc_whales_source_down(monkeypatch):
    def boom(url, timeout=20):
        raise ConnectionError("down")
    monkeypatch.setattr(whale._session, "get", boom)
    events, status = whale.fetch_btc_whales()
    assert events == [] and status["status"] == "error"  # uczciwy status, zero danych


def test_eth_whales_mock(monkeypatch):
    binance = "0x28c6c06298d514db089934071355e5743bf21d60"
    block = {"timestamp": hex(1700000000), "transactions": [
        {"hash": "0x1", "from": "0xabc", "to": binance,
         "value": hex(int(900 * 1e18))},                       # inflow na Binance
        {"hash": "0x2", "from": binance, "to": "0xdef",
         "value": hex(int(500 * 1e18))},                       # outflow z Binance
        {"hash": "0x3", "from": "0x1", "to": "0x2",
         "value": hex(int(10 * 1e18))},                        # poniżej progu
    ]}

    def fake_rpc(method, params):
        if method == "eth_blockNumber":
            return hex(100), "mock"
        if method == "eth_getBlockByNumber":
            return block, "mock"
        raise AssertionError(method)

    monkeypatch.setattr(whale, "_eth_rpc", fake_rpc)
    events, status = whale.fetch_eth_whales(blocks_back=1)
    assert status["status"] == "ok"
    kinds = sorted(e["kind"] for e in events)
    assert kinds == ["exchange_inflow", "exchange_outflow"]


def test_stablecoin_flow_mock(monkeypatch):
    binance = "0x28c6c06298d514db089934071355e5743bf21d60"
    topic_from = "0x" + "0" * 24 + "1111111111111111111111111111111111111111"
    topic_to = "0x" + "0" * 24 + binance[2:]
    logs = [{"transactionHash": "0xdead", "topics": [whale.TRANSFER_TOPIC,
             topic_from, topic_to], "data": hex(2_000_000 * 10 ** 6)}]

    def fake_rpc(method, params):
        if method == "eth_blockNumber":
            return hex(1000), "mock"
        if method == "eth_getLogs":
            return logs, "mock"
        raise AssertionError(method)

    monkeypatch.setattr(whale, "_eth_rpc", fake_rpc)
    events, status = whale.fetch_stablecoin_flows()
    assert status["status"] == "ok"
    assert len(events) == 2  # USDT + USDC na tych samych mockowanych logach
    assert all(e["kind"] == "stablecoin_flow" for e in events)
    assert all(e["amount_usd"] == 2_000_000 for e in events)


def test_store_events_dedup(conn):
    ev = {"source": "mempool.space", "tx_id": "x" * 64, "chain": "bitcoin",
          "kind": "large_transfer", "symbol": "BTC", "amount": 150.0,
          "amount_usd": None, "from_label": None, "to_label": None,
          "event_ts": 1700000000}
    assert whale.store_events(conn, [ev]) == 1
    assert whale.store_events(conn, [ev]) == 0  # duplikat odrzucony przez UNIQUE


def test_whale_signal_direction(conn):
    def add(kind, amount, sym="ETH"):
        conn.execute(
            "INSERT INTO whale_events(source, tx_id, chain, kind, symbol, amount,"
            " event_ts, detected_ts) VALUES ('eth_rpc', ?, 'ethereum', ?, ?, ?,"
            " strftime('%s','now'), strftime('%s','now'))",
            (f"tx{kind}{amount}", kind, sym, amount))
    add("exchange_outflow", 1000.0)
    add("exchange_inflow", 200.0)
    conn.commit()
    sig = whale.whale_signal_for_symbol(conn, "ETHUSDT")
    assert sig["direction"] == "BUY" and sig["strength"] > 0.25
    assert whale.whale_signal_for_symbol(conn, "XRPUSDT") is None  # brak danych = None


def test_whale_signal_only_transfers(conn):
    conn.execute(
        "INSERT INTO whale_events(source, tx_id, chain, kind, symbol, amount,"
        " event_ts, detected_ts) VALUES ('mempool.space', 't1', 'bitcoin',"
        " 'large_transfer', 'BTC', 500.0, strftime('%s','now'), strftime('%s','now'))")
    conn.commit()
    sig = whale.whale_signal_for_symbol(conn, "BTCUSDT")
    assert sig["direction"] == "HOLD" and sig["strength"] == 0.0


def test_live_sources_smoke():
    """Live: przynajmniej mempool.space ma odpowiedzieć; pozostałe źródła
    raportują uczciwy status (ok/unavailable/error) bez wyjątków."""
    import db
    c = db.connect(":memory:")
    db.init_db(c)
    out = whale.refresh_whale_events(c)
    assert out["btc"]["status"] in ("ok", "partial")
    for k in ("eth", "stablecoins", "sol"):
        assert out[k]["status"] in ("ok", "unavailable", "error", "partial")
    c.close()
