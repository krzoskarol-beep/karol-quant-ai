"""Etap 8 audytu: agenci zintegrowani z decyzjami — głosy per instrument
z decision_id i uzasadnieniem, agent krytyczny, konflikty, weto w brokerze,
ewaluacja OOS i dynamiczne wagi, bramka HYB."""
import json

import numpy as np
import pandas as pd
import pytest

import agents
import broker as broker_mod
import db
import indicators
import portfolios
import strategies


def synth_df(n=260, drift=0.001, seed=3):
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, 0.008, n)
    close = 100 * np.exp(np.cumsum(rets))
    df = pd.DataFrame({
        "open_time": np.arange(1_700_000_000, 1_700_000_000 + n * 3600, 3600),
        "open": np.roll(close, 1), "high": close * 1.002, "low": close * 0.998,
        "close": close, "volume": rng.uniform(80, 120, n)})
    df.loc[0, "open"] = close[0]
    return indicators.add_indicators(df)


CTX = {"depth": {"spread_pct": 0.02}, "sentiment": 0.1, "regime": "risk-on",
       "crash_band": "niskie", "manipulation_score": 10, "ml_p": 0.55,
       "funding_rate": 0.0001, "exposure": 0.2}


def test_votes_stored_with_decision_and_justification(conn):
    did = db.new_decision_id()
    votes = agents.agent_votes(conn, "BTCUSDT", synth_df(), CTX, decision_id=did)
    assert len(votes) == 13  # 12 agentów + krytyk
    rows = conn.execute("SELECT * FROM agent_votes WHERE decision_id=?",
                        (did,)).fetchall()
    assert len(rows) == 13
    just = json.loads(rows[0]["justification"])
    assert "evidence" in just and "invalidation" in just and just["ref_price"] > 0


def test_votes_for_every_symbol(conn):
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        agents.agent_votes(conn, sym, synth_df(seed=hash(sym) % 50), CTX)
    syms = {r["symbol"] for r in conn.execute("SELECT DISTINCT symbol FROM agent_votes")}
    assert syms == {"BTCUSDT", "ETHUSDT", "SOLUSDT"}


def test_critic_abstains_without_counterarguments():
    votes = [{"agent": "Technical Analyst", "vote": "BUY", "confidence": 0.7}]
    row = pd.Series({"rsi": 50.0})
    v = agents._critic_vote(votes, row, {"manipulation_score": 0,
                                         "funding_rate": 0.0, "whale_signal": None})
    assert v["agent"] == agents.CRITIC and v["vote"] == "ABSTAIN"


def test_critic_votes_against_overbought_majority():
    votes = [{"agent": "A", "vote": "BUY", "confidence": 0.7},
             {"agent": "B", "vote": "BUY", "confidence": 0.6},
             {"agent": "C", "vote": "HOLD", "confidence": 0.5}]
    row = pd.Series({"rsi": 82.0})
    v = agents._critic_vote(votes, row, {"manipulation_score": 60,
                                         "funding_rate": 0.001, "whale_signal": None})
    assert v["vote"] == "SELL" and v["confidence"] > 0.5
    assert len(v["evidence"]["counterarguments"]) >= 2


def test_consensus_conflict_meta(conn):
    action, conf, votes, meta = agents.consensus(conn, "ETHUSDT", synth_df(), CTX)
    assert action in ("BUY", "SELL", "HOLD")
    assert "conflict" in meta and meta["conflict"]["level"] in ("low", "medium", "high")
    assert meta["veto"] is False


def test_veto_enforced_in_broker(conn, broker, pf):
    broker_mod.set_veto_fn(agents.broker_veto_fn)
    try:
        agents.refresh_veto_state(conn, "BTCUSDT",
                                  {"crash_band": "krytyczne", "manipulation_score": 0})
        fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                               decision_id=db.new_decision_id(), reason="test")
        assert fills is None  # weto zablokowało zakup w brokerze
        order = conn.execute("SELECT * FROM orders WHERE portfolio_id=?",
                             (pf,)).fetchone()
        assert order["status"] == "REJECTED" and "weto" in order["reason"]
        # po wygaśnięciu stanu weta (stary ts) zakup przechodzi
        conn.execute("UPDATE risk_state SET value=? WHERE key='veto:BTCUSDT'",
                     (json.dumps({"veto": True, "ts": 1, "reason": "stary"}),))
        conn.commit()
        fills = broker.execute(pf, "BTCUSDT", "BUY", notional=1000.0, price=100.0,
                               decision_id=db.new_decision_id(), reason="test2")
        assert fills is not None
    finally:
        broker_mod.set_veto_fn(None)


def test_evaluate_votes_and_dynamic_weights(conn):
    # 12 poprawnych głosów BUY dla Technical Analyst (stare, z ref_price)
    old = db.now() - agents.VOTE_HORIZON_SEC - 60
    for i in range(12):
        conn.execute(
            "INSERT INTO agent_votes(agent, symbol, vote, confidence, ts, justification)"
            " VALUES ('Technical Analyst', 'BTCUSDT', 'BUY', 0.7, ?, ?)",
            (old, json.dumps({"ref_price": 100.0})))
    conn.commit()
    n = agents.evaluate_votes(conn, {"BTCUSDT": 110.0})  # +10% => BUY trafne
    assert n == 12
    w = agents.agent_weights(conn)
    assert w["Technical Analyst"] > 1.0  # trafność 100% => waga 1.5
    assert w["News Analyst"] == 1.0      # brak historii => waga neutralna


def test_hyb_gate_blocks_buy_on_consensus_sell(conn, broker, monkeypatch):
    pid = "test_hyb"
    conn.execute(
        "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
        " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (pid, "main", pid, "HYB", "HYB-TEST v1",
         json.dumps(strategies._variant_params("HYB", 4)),
         json.dumps({"max_position_pct": 0.25, "stop_loss_pct": 0.10,
                     "trail_pct": 0.06, "max_positions": 4}),
         20000.0, 20000.0, db.now()))
    conn.commit()
    monkeypatch.setattr(portfolios.strategies, "signal_for",
                        lambda code, params, df, ctx: ("BUY", 0.9, {}))
    df = synth_df()
    market = {"BTCUSDT": df}
    ctx = {"BTCUSDT": {"agent_consensus": {"action": "SELL", "confidence": 0.8,
                                           "vote_rows": []}}}
    ops = portfolios.run_portfolio_decisions(conn, broker, pid, market, ctx)
    assert any(o["op"] == "agent_consensus_block" for o in ops)
    assert broker.get_position(pid, "BTCUSDT") is None  # zakup nie doszedł do skutku


def test_benchmark_strategy_ignores_consensus(conn, broker, monkeypatch):
    pid = "test_mom"
    conn.execute(
        "INSERT INTO portfolios(id, kind, name, family, version, params, risk_rules,"
        " initial_capital, cash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (pid, "main", pid, "MOM", "MOM-TEST v1",
         json.dumps(strategies._variant_params("MOM", 4)),
         json.dumps({"max_position_pct": 0.25, "stop_loss_pct": 0.10,
                     "trail_pct": 0.06, "max_positions": 4}),
         20000.0, 20000.0, db.now()))
    conn.commit()
    monkeypatch.setattr(portfolios.strategies, "signal_for",
                        lambda code, params, df, ctx: ("BUY", 0.9, {}))
    df = synth_df()
    ctx = {"BTCUSDT": {"agent_consensus": {"action": "SELL", "confidence": 0.8,
                                           "vote_rows": []}}}
    ops = portfolios.run_portfolio_decisions(conn, broker, pid,
                                             {"BTCUSDT": df}, ctx)
    assert any(o["op"] == "BUY" for o in ops)  # benchmark niezależny od agentów
