"""DASHBOARD API (Etap 11 audytu) — FastAPI na danych z bazy.

Endpointy: portfele (112), pozycje, transakcje, ranking, inwestorzy copy,
sygnały, ryzyko, decyzje, treningi ML, stan usług, krzywa kapitału,
eksport CSV/JSON, EMERGENCY STOP. Autoryzacja: nagłówek X-API-Token,
gdy ustawiony QUANT_API_TOKEN (config.API_TOKEN). Tylko odczyt poza
emergency stop/resume. PAPER TRADING — brak prawdziwych zleceń.
"""
import csv
import io
import json
import os

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

import auditor
import config
import db

app = FastAPI(title="Karol Quant AI — Dashboard", version="1.1.0")


def _conn():
    conn = db.connect()
    db.init_db(conn)
    return conn


def _auth(x_api_token: str | None):
    if config.API_TOKEN and x_api_token != config.API_TOKEN:
        raise HTTPException(status_code=401, detail="brak lub błędny token API")


def _rows(cur):
    return [dict(r) for r in cur.fetchall()]


@app.get("/health")
def health():
    import healthcheck
    return healthcheck.check()


@app.get("/api/summary")
def summary(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        out = {}
        out["portfolios"] = conn.execute("SELECT COUNT(*) c FROM portfolios").fetchone()["c"]
        out["open_positions"] = conn.execute(
            "SELECT COUNT(*) c FROM positions WHERE qty>0").fetchone()["c"]
        out["trades"] = conn.execute("SELECT COUNT(*) c FROM trades").fetchone()["c"]
        out["decisions"] = conn.execute("SELECT COUNT(*) c FROM decisions").fetchone()["c"]
        # Audyt v2 (P1-15): total_equity TYLKO z kompletnych wycen — ta sama
        # zasada co broker.equity(); niekompletna wycena nie udaje bieżącej.
        out["total_equity"] = conn.execute(
            "SELECT COALESCE(SUM(equity),0) s FROM (SELECT equity FROM valuations v "
            "WHERE v.complete=1 AND (portfolio_id, ts) IN (SELECT portfolio_id, MAX(ts) "
            "FROM valuations WHERE complete=1 GROUP BY portfolio_id))").fetchone()["s"]
        out["valuations_complete_only"] = True
        # Audyt v4 (V4-INFRA-2): global_stop czytany TA SAMA logika co broker
        # (fail-closed v3 P0-6) — uszkodzony JSON / brak klucza 'active' /
        # blad odczytu = STOP aktywny, nigdy False i nigdy HTTP 500.
        import broker as _broker
        out["global_stop"] = _broker.global_stop_active(conn)
        # status danych: świeżość cen per symbol + tryb wykonania (P0-2/P1-15)
        import config as _cfg
        import market_data as _md
        _, quality = _md.latest_prices_with_quality(conn)
        out["data_quality"] = {
            s: {"ok": q.ok, "reason": q.reason,
                "age_sec": (round(q.age_sec, 1) if q.age_sec is not None else None),
                "source": q.source}
            for s, q in quality.items()}
        out["data_fresh"] = all(q.ok for q in quality.values())
        out["execution_mode"] = _cfg.EXECUTION_MODE
        out["ts"] = db.now()
        return out
    finally:
        conn.close()


@app.get("/api/portfolios")
def portfolios(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT p.*, (SELECT equity FROM valuations v WHERE v.portfolio_id=p.id "
            "AND v.complete=1 ORDER BY ts DESC LIMIT 1) AS equity, "
            "(SELECT COUNT(*) FROM positions po "
            "WHERE po.portfolio_id=p.id AND po.qty>0) AS open_pos FROM portfolios p "
            "ORDER BY p.kind, p.family, p.id")
        out = _rows(cur)
        for r in out:
            r["return_pct"] = (round((r["equity"] / r["initial_capital"] - 1) * 100, 3)
                               if r["equity"] and r["initial_capital"] else None)
            r["params"] = json.loads(r["params"] or "{}")
            r.pop("risk_rules", None)
        return out
    finally:
        conn.close()


@app.get("/api/portfolios/{pid}")
def portfolio_detail(pid: str, x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM portfolios WHERE id=?", (pid,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="brak portfela")
        out = dict(row)
        out["positions"] = _rows(conn.execute(
            "SELECT * FROM positions WHERE portfolio_id=? AND qty>0", (pid,)))
        out["trades"] = _rows(conn.execute(
            "SELECT * FROM trades WHERE portfolio_id=? ORDER BY ts DESC LIMIT 100", (pid,)))
        return out
    finally:
        conn.close()


@app.get("/api/positions")
def positions(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        return _rows(conn.execute(
            "SELECT * FROM positions WHERE qty>0 ORDER BY portfolio_id, symbol"))
    finally:
        conn.close()


@app.get("/api/trades")
def trades(limit: int = Query(100, le=1000),
           x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        return _rows(conn.execute(
            "SELECT * FROM trades ORDER BY ts DESC LIMIT ?", (limit,)))
    finally:
        conn.close()


@app.get("/api/ranking")
def ranking(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        cur = conn.execute(
            "SELECT p.id, p.kind, p.family, p.name, p.initial_capital, "
            "(SELECT equity FROM valuations v WHERE v.portfolio_id=p.id "
            "AND v.complete=1 ORDER BY ts DESC LIMIT 1) AS equity, "
            "(SELECT COUNT(*) FROM trades t WHERE t.portfolio_id=p.id) AS trades "
            "FROM portfolios p")
        out = []
        for r in _rows(cur):
            if r["equity"] and r["initial_capital"]:
                r["return_pct"] = round((r["equity"] / r["initial_capital"] - 1) * 100, 3)
                out.append(r)
        out.sort(key=lambda x: -x["return_pct"])
        for i, r in enumerate(out, 1):
            r["rank"] = i
        return out
    finally:
        conn.close()


@app.get("/api/investors")
def investors(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        inv = _rows(conn.execute("SELECT * FROM investors ORDER BY kind, name"))
        trades = _rows(conn.execute(
            "SELECT * FROM investor_trades ORDER BY ts DESC LIMIT 200"))
        return {"investors": inv, "trades": trades}
    finally:
        conn.close()


@app.get("/api/signals")
def signals(limit: int = Query(100, le=1000),
            x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        return _rows(conn.execute(
            "SELECT * FROM signals ORDER BY ts DESC LIMIT ?", (limit,)))
    finally:
        conn.close()


@app.get("/api/risk")
def risk(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        prot = _rows(conn.execute("SELECT * FROM protection_state"))
        state = {}
        for r in conn.execute("SELECT key, value FROM risk_state"):
            try:
                state[r["key"]] = json.loads(r["value"])
            except Exception:
                state[r["key"]] = r["value"]
        cooldowns = _rows(conn.execute(
            "SELECT * FROM cooldowns WHERE until_ts > ?", (db.now(),)))
        return {"protection": prot, "risk_state": state, "cooldowns": cooldowns}
    finally:
        conn.close()


@app.get("/api/decisions")
def decisions(limit: int = Query(100, le=1000),
              x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        return _rows(conn.execute(
            "SELECT * FROM decisions ORDER BY ts DESC LIMIT ?", (limit,)))
    finally:
        conn.close()


@app.get("/api/ml")
def ml(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        models = _rows(conn.execute("SELECT * FROM ml_models ORDER BY trained_at DESC"))
        for m in models:
            m["metrics"] = json.loads(m["metrics"] or "{}")
        return {"models": models}
    finally:
        conn.close()


@app.get("/api/services")
def services(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        last = {}
        for kind in ("cycle", "diagnostic", "protection", "stream",
                     "universe_refresh", "whale_refresh", "ml_train"):
            row = conn.execute(
                "SELECT MAX(ts) m FROM audit_log WHERE kind=?", (kind,)).fetchone()
            last[kind] = row["m"]
        now = db.now()
        return {"services": {k: {"last_ts": v,
                                 "age_min": (round((now - v) / 60, 1) if v else None)}
                             for k, v in last.items()},
                "diagnostics": auditor.diagnostics(conn)}
    finally:
        conn.close()


@app.get("/api/equity-curve")
def equity_curve(portfolio_id: str = "main_core",
                 x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        # Audyt v4 (V4-INFRA-1): krzywa tylko z KOMPLETNYCH wycen — jak
        # /api/summary i /api/portfolios (zasada P1-15); wycena czesciowa
        # (complete=0) nie udaje punktu serii kapitalu.
        return _rows(conn.execute(
            "SELECT ts, equity, cash FROM valuations WHERE portfolio_id=? "
            "AND complete=1 ORDER BY ts", (portfolio_id,)))
    finally:
        conn.close()


def _export_csv(table, limit=5000):
    conn = _conn()
    try:
        cur = conn.execute(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT ?",
                           (limit,))
        cols = [d[0] for d in cur.description]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols)
        for r in cur.fetchall():
            w.writerow([r[c] for c in cols])
        return buf.getvalue()
    finally:
        conn.close()


@app.get("/api/export/{what}")
def export(what: str, fmt: str = "csv",
           x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    if what not in ("trades", "portfolios", "decisions", "signals"):
        raise HTTPException(status_code=400, detail="nieobsługiwany eksport")
    if fmt == "csv":
        return PlainTextResponse(_export_csv(what), media_type="text/csv")
    conn = _conn()
    try:
        return _rows(conn.execute(f"SELECT * FROM {what} ORDER BY rowid DESC LIMIT 5000"))
    finally:
        conn.close()


@app.post("/api/emergency-stop")
def emergency_stop(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        conn.execute("INSERT OR REPLACE INTO risk_state VALUES ('global_stop',?,?)",
                     (json.dumps({"active": True, "ts": db.now(),
                                  "source": "dashboard"}), db.now()))
        conn.commit()
        db.log_audit(conn, "emergency_stop", True, {"source": "dashboard"})
        return {"global_stop": True}
    finally:
        conn.close()


@app.post("/api/emergency-resume")
def emergency_resume(x_api_token: str | None = Header(default=None)):
    _auth(x_api_token)
    conn = _conn()
    try:
        conn.execute("INSERT OR REPLACE INTO risk_state VALUES ('global_stop',?,?)",
                     (json.dumps({"active": False, "ts": db.now(),
                                  "source": "dashboard"}), db.now()))
        conn.commit()
        db.log_audit(conn, "emergency_resume", True, {"source": "dashboard"})
        return {"global_stop": False}
    finally:
        conn.close()


FRONTEND_DIST = os.path.join(config.BASE_DIR, "frontend", "dist")
FRONTEND_FALLBACK = os.path.join(config.BASE_DIR, "frontend")


@app.get("/")
def index():
    dist_index = os.path.join(FRONTEND_DIST, "index.html")
    if os.path.exists(dist_index):
        return FileResponse(dist_index)
    return FileResponse(os.path.join(FRONTEND_FALLBACK, "index.html"))


if os.path.isdir(FRONTEND_DIST):
    app.mount("/assets", StaticFiles(directory=os.path.join(FRONTEND_DIST, "assets")),
              name="assets")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.API_HOST, port=config.API_PORT)
