"""Etap 11 audytu: dashboard FastAPI — endpointy na odizolowanej bazie,
autoryzacja tokenem, eksport, emergency stop, serwowanie frontendu."""
import pytest
from fastapi.testclient import TestClient

import api
import config
import db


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
    conn.execute("INSERT INTO positions(portfolio_id, symbol, qty, avg_price,"
                 " opened_at) VALUES ('main_core','BTCUSDT',0.1,50000,2000)")
    conn.execute("INSERT INTO trades(portfolio_id, symbol, side, qty, price, gross,"
                 " fee, slippage, ts, reason) VALUES ('main_core','BTCUSDT','BUY',"
                 "0.1,50000,5000,5,1,2000,'test')")
    conn.commit()
    conn.close()
    return TestClient(api.app)


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_summary_and_portfolios(client):
    s = client.get("/api/summary").json()
    assert s["portfolios"] == 1 and s["trades"] == 1 and s["open_positions"] == 1
    assert s["total_equity"] == 10100
    p = client.get("/api/portfolios").json()
    assert p[0]["id"] == "main_core" and p[0]["return_pct"] == 1.0


def test_ranking_positions_trades(client):
    r = client.get("/api/ranking").json()
    assert r[0]["rank"] == 1 and r[0]["id"] == "main_core"
    assert client.get("/api/positions").json()[0]["symbol"] == "BTCUSDT"
    assert client.get("/api/trades").json()[0]["symbol"] == "BTCUSDT"


def test_equity_curve(client):
    curve = client.get("/api/equity-curve?portfolio_id=main_core").json()
    assert [c["equity"] for c in curve] == [10000, 10100]


def test_export_csv_json(client):
    csv_text = client.get("/api/export/trades?fmt=csv").text
    assert "portfolio_id" in csv_text and "BTCUSDT" in csv_text
    js = client.get("/api/export/trades?fmt=json").json()
    assert js[0]["symbol"] == "BTCUSDT"
    assert client.get("/api/export/nope").status_code == 400


def test_emergency_stop_cycle(client):
    assert client.post("/api/emergency-stop").json()["global_stop"] is True
    assert client.get("/api/summary").json()["global_stop"] is True
    assert client.post("/api/emergency-resume").json()["global_stop"] is False
    assert client.get("/api/summary").json()["global_stop"] is False


def test_auth_required_when_token_set(client, monkeypatch):
    monkeypatch.setattr(config, "API_TOKEN", "sekret123")
    assert client.get("/api/summary").status_code == 401
    r = client.get("/api/summary", headers={"X-API-Token": "sekret123"})
    assert r.status_code == 200
    assert client.get("/health").status_code == 200  # health bez tokenu


def test_frontend_index_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "root" in r.text  # zbudowany dist (React) albo fallback


def test_ml_and_services_endpoints(client):
    assert client.get("/api/ml").json() == {"models": []}
    sv = client.get("/api/services").json()
    assert "diagnostics" in sv and sv["diagnostics"]["backup_ok"] is True
