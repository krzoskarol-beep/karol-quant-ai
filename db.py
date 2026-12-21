"""Warstwa SQLite — schemat i pomocnicze funkcje zapisu (rozdz. 36: pamięć historyczna).

Zasada: historia NIGDY nie jest nadpisywana ani kasowana. Korekty = nowe rekordy.
Każda decyzja ma unikalny Decision ID.
"""
import json
import os
import sqlite3
import time
import uuid

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS portfolios (
    id TEXT PRIMARY KEY,            -- np. 'main_core' albo 'lab_001'
    kind TEXT NOT NULL,             -- 'main' | 'lab'
    name TEXT NOT NULL,
    family TEXT,                    -- rodzina strategii (lab)
    version TEXT NOT NULL,          -- identyfikator wersji
    params TEXT NOT NULL,           -- JSON parametrów
    risk_rules TEXT NOT NULL,       -- JSON zasad ryzyka
    initial_capital REAL NOT NULL,
    cash REAL NOT NULL,
    created_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',   -- active | halted (audytor)
    readiness_level INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    qty REAL NOT NULL,
    avg_price REAL NOT NULL,
    opened_at INTEGER NOT NULL,
    trailing_stop REAL,             -- aktualny poziom trailing stop (cena)
    trailing_peak REAL,             -- szczyt od otwarcia (dla trailing)
    decision_id TEXT,
    UNIQUE(portfolio_id, symbol)
);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,             -- BUY | SELL
    qty REAL NOT NULL,
    price REAL NOT NULL,            -- cena wykonania po poślizgu
    gross REAL NOT NULL,
    fee REAL NOT NULL,
    slippage REAL NOT NULL,         -- koszt poślizgu w USD
    partial INTEGER NOT NULL DEFAULT 0,  -- 1 = realizacja częściowa (chunk)
    decision_id TEXT,
    reason TEXT,
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    portfolio_id TEXT,
    symbol TEXT,
    action TEXT NOT NULL,           -- BUY | SELL | HOLD | ABSTAIN
    confidence REAL,
    evidence TEXT,                  -- JSON
    source TEXT,                    -- strategia / agent / system
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS candles (
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    open_time INTEGER NOT NULL,
    open REAL, high REAL, low REAL, close REAL, volume REAL,
    PRIMARY KEY(symbol, interval, open_time)
);
CREATE TABLE IF NOT EXISTS equity_snapshots (
    portfolio_id TEXT NOT NULL,
    ts INTEGER NOT NULL,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    exposure REAL NOT NULL,
    PRIMARY KEY(portfolio_id, ts)
);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,           -- np. 'opportunity', 'manipulation', 'crash', 'news', 'agent:X'
    symbol TEXT,
    score REAL,
    payload TEXT,                   -- JSON: składniki, źródła, horyzont, niepewność
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS experiments (   -- counterfactual (rozdz. 26) + news impact (rozdz. 30)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,             -- 'counterfactual' | 'news_impact'
    ref_id TEXT,                    -- decision_id / news id
    portfolio_id TEXT,
    symbol TEXT,
    scenario TEXT NOT NULL,         -- np. 'buy_+15m', 'sell_hold', 'news_react_1h'
    base_price REAL,
    base_ts INTEGER NOT NULL,
    eval_after_sec INTEGER NOT NULL,
    evaluated INTEGER NOT NULL DEFAULT 0,
    result_pct REAL,                -- wynik scenariusza vs bazowa decyzja (%)
    eval_ts INTEGER
);
CREATE TABLE IF NOT EXISTS param_changes (  -- ewolucja (rozdz. 24): log każdej zmiany
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id TEXT NOT NULL,
    old_version TEXT, new_version TEXT,
    old_params TEXT, new_params TEXT,
    reason TEXT,
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,             -- 'audit' | 'incident' | 'diagnostic' | 'protection' | 'evolution'
    ok INTEGER,
    detail TEXT,                    -- JSON / tekst
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS news (
    id TEXT PRIMARY KEY,            -- hash tytułu+źródła
    source TEXT, title TEXT, url TEXT,
    published_ts INTEGER, detected_ts INTEGER,
    sentiment REAL,                 -- -1..1 (leksykon)
    assets TEXT,                    -- JSON listy symboli
    market_reacted INTEGER,         -- 0/1/NULL
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS strategy_stats (
    portfolio_id TEXT PRIMARY KEY,
    trades INTEGER DEFAULT 0, wins INTEGER DEFAULT 0,
    gross_profit REAL DEFAULT 0, gross_loss REAL DEFAULT 0,
    net_pnl REAL DEFAULT 0, max_drawdown REAL DEFAULT 0,
    sortino REAL DEFAULT 0, sharpe REAL DEFAULT 0,
    profit_factor REAL DEFAULT 0, expectancy REAL DEFAULT 0,
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS agent_votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL, symbol TEXT, vote TEXT NOT NULL,
    confidence REAL, correct INTEGER,  -- correct uzupełniane po horyzoncie (OOS)
    ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_pf ON trades(portfolio_id, ts);
CREATE INDEX IF NOT EXISTS idx_candles ON candles(symbol, interval, open_time);
CREATE INDEX IF NOT EXISTS idx_exp_eval ON experiments(evaluated, base_ts);
"""


def connect():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def now():
    return int(time.time())


def new_decision_id():
    return "DEC-" + uuid.uuid4().hex[:16].upper()


def log_decision(conn, decision_id, portfolio_id, symbol, action, confidence,
                 evidence, source):
    conn.execute(
        "INSERT OR REPLACE INTO decisions VALUES (?,?,?,?,?,?,?,?)",
        (decision_id, portfolio_id, symbol, action, confidence,
         json.dumps(evidence or {}, ensure_ascii=False), source, now()))


def log_audit(conn, kind, ok, detail):
    conn.execute("INSERT INTO audit_log(kind, ok, detail, ts) VALUES (?,?,?,?)",
                 (kind, 1 if ok else 0,
                  detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False),
                  now()))


def log_signal(conn, source, symbol, score, payload):
    conn.execute("INSERT INTO signals(source, symbol, score, payload, ts) VALUES (?,?,?,?,?)",
                 (source, symbol, score, json.dumps(payload, ensure_ascii=False), now()))
