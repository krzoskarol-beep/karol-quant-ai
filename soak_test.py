"""SOAK TEST 72 h (Etap 12 audytu).

Długotrwały test stabilności na W PEŁNI ODIZOLOWANEJ bazie
(data/soak_test.db — NIGDY produkcyjna data/quant.db). Co iterację:
syntetyczne świece dla 8 symboli (deterministyczny generator z
flash-crashami co ~50 iteracji), pełny przebieg decyzji portfeli głównych
i labu, audyt księgowy (auditor) oraz kontrole niezmienników:
- audyt księgowy każdego portfela OK,
- brak ujemnej gotówki,
- brak sierot w fills/orders,
- integralność SQLite.
Wyniki dopisywane do logs/soak_test.log (JSON per iteracja) i podsumowanie
do data/soak_status.json. Błąd niezmiennika = wpis FATAL i kontynuacja
(soak ma wykrywać, nie ukrywać).

Uruchomienie:  nohup .venv/bin/python soak_test.py --hours 72 &
"""
import argparse
import json
import os
import sys
import time

import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import config  # noqa: E402

SOAK_DB = os.path.join(config.DATA_DIR, "soak_test.db")
STATUS_PATH = os.path.join(config.DATA_DIR, "soak_status.json")
LOG_PATH = os.path.join(config.LOGS_DIR, "soak_test.log")


def synth_candles(rng, symbol, n=120, crash=False):
    base = {"BTCUSDT": 67000, "ETHUSDT": 3500, "BNBUSDT": 600,
            "SOLUSDT": 160, "XRPUSDT": 0.6, "ADAUSDT": 0.45,
            "DOGEUSDT": 0.15, "LINKUSDT": 17}.get(symbol, 100.0)
    steps = rng.normal(0, 0.004, n).cumsum()
    closes = base * np.exp(steps)
    if crash:
        closes[-3:] *= np.array([0.92, 0.80, 0.70])  # flash crash -30%
    opens = np.roll(closes, 1)
    opens[0] = closes[0]
    now = int(time.time())
    return pd.DataFrame({
        "open_time": [now - (n - i) * 3600 for i in range(n)],
        "open": opens, "high": np.maximum(opens, closes) * 1.001,
        "low": np.minimum(opens, closes) * 0.999, "close": closes,
        "volume": rng.uniform(50, 150, n)})


def run_iteration(conn, iteration, rng):
    import auditor
    import db
    import indicators
    import market_data
    import portfolios
    import protection
    import strategies
    from broker import PaperBroker

    crash = (iteration % 50 == 49)
    market, prices = {}, {}
    for sym in config.CRYPTO_SYMBOLS:
        df = synth_candles(rng, sym, crash=(crash and sym == "BTCUSDT"))
        market_data.store_candles(conn, sym, "1h", df)
        market[sym] = indicators.add_indicators(df)
        prices[sym] = float(df["close"].iloc[-1])
    broker = PaperBroker(conn)
    portfolios.ensure_main_portfolios(conn)
    strategies.ensure_lab(conn)
    context = {sym: {"price": prices[sym]} for sym in prices}
    ops = 0
    for prow in conn.execute("SELECT id FROM portfolios").fetchall():
        pid = prow["id"]
        out = portfolios.run_portfolio_decisions(conn, broker, pid, market,
                                                 context)
        ops += len(out)
        protection.position_protections(conn, broker, pid, market, prices)
    audit = auditor.run_audit(conn, prices)
    invariants = {
        "audit_ok": bool(audit["all_ok"]),
        "audit_failed": [r["portfolio_id"] for r in audit["failed"]][:10],
        "audit_incidents": len(audit["incidents"]),
        "negative_cash": conn.execute(
            "SELECT COUNT(*) c FROM portfolios WHERE cash < -0.01").fetchone()["c"],
        "orphan_fills": conn.execute(
            "SELECT COUNT(*) c FROM fills f LEFT JOIN orders o "
            "ON f.order_id = o.order_id WHERE o.order_id IS NULL").fetchone()["c"],
        "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
    }
    ok = (invariants["audit_ok"] and invariants["negative_cash"] == 0
          and invariants["orphan_fills"] == 0 and invariants["integrity"] == "ok")
    return {"iteration": iteration, "ts": int(time.time()), "ok": ok,
            "ops": ops, "crash_injected": crash, "invariants": invariants}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=72.0)
    ap.add_argument("--interval", type=int, default=300,
                    help="sekundy między iteracjami")
    ap.add_argument("--max-iterations", type=int, default=0)
    args = ap.parse_args()

    os.makedirs(config.LOGS_DIR, exist_ok=True)
    import db
    conn = db.connect(SOAK_DB)
    db.init_db(conn)
    rng = np.random.default_rng(20261221)
    started = int(time.time())
    deadline = started + int(args.hours * 3600)
    iteration = 0
    failures = 0
    while time.time() < deadline:
        iteration += 1
        try:
            rec = run_iteration(conn, iteration, rng)
        except Exception as e:
            rec = {"iteration": iteration, "ts": int(time.time()), "ok": False,
                   "fatal": f"{type(e).__name__}: {str(e)[:200]}"}
        if not rec["ok"]:
            failures += 1
        with open(LOG_PATH, "a") as fh:
            fh.write(json.dumps(rec) + "\n")
        with open(STATUS_PATH, "w") as fh:
            json.dump({"started_at": started, "iterations": iteration,
                       "failures": failures, "last": rec,
                       "db": SOAK_DB}, fh, indent=1)
        print(json.dumps(rec), flush=True)
        if args.max_iterations and iteration >= args.max_iterations:
            break
        time.sleep(args.interval)
    conn.close()


if __name__ == "__main__":
    main()
