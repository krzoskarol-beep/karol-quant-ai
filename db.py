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


def connect(path=None):
    os.makedirs(config.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(path or config.DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None  # autocommit; transakcje jawne (BEGIN IMMEDIATE) w brokerze
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


# ------------------------------------------------------------ migracje (Etap 1/10 audytu)
MIGRATIONS = [
    (1, "orders_fills_valuations", """
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE NOT NULL,
    portfolio_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    requested_notional REAL,
    requested_qty REAL,
    status TEXT NOT NULL,          -- FILLED | PARTIAL | REJECTED | FAILED
    decision_id TEXT,
    reason TEXT,
    exchange TEXT,
    execution_model TEXT,          -- 'orderbook' | 'legacy'
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    portfolio_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    price REAL NOT NULL,
    gross REAL NOT NULL,
    fee REAL NOT NULL,
    slippage REAL NOT NULL,
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS valuations (
    portfolio_id TEXT NOT NULL,
    ts INTEGER NOT NULL,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    complete INTEGER NOT NULL,     -- 0 = wycena niekompletna (brak cen)
    missing TEXT,                  -- JSON listy symboli bez ceny
    PRIMARY KEY(portfolio_id, ts)
);
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT,
    applied_at INTEGER NOT NULL
);
"""),
    (2, "trades_order_fill_cols", None),  # ALTER TABLE — w kodzie (warunkowo)
    (3, "protection_copy_whale_ml_lessons", """
CREATE TABLE IF NOT EXISTS protection_state (
    portfolio_id TEXT NOT NULL,
    variant TEXT NOT NULL,          -- A..H
    peak_profit REAL NOT NULL DEFAULT 0,
    exit_threshold REAL,
    active INTEGER NOT NULL DEFAULT 0,
    triggered_count INTEGER NOT NULL DEFAULT 0,
    last_trigger_ts INTEGER,
    updated_at INTEGER,
    PRIMARY KEY(portfolio_id, variant)
);
CREATE TABLE IF NOT EXISTS cooldowns (
    portfolio_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    until_ts INTEGER NOT NULL,
    reason TEXT,
    PRIMARY KEY(portfolio_id, symbol)
);
CREATE TABLE IF NOT EXISTS risk_state (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS investors (
    investor_id TEXT PRIMARY KEY,   -- adres / CIK / id źródła
    source TEXT NOT NULL,           -- hyperliquid | edgar13f | edgar_form4 | house_watcher
    name TEXT,
    stats TEXT,                     -- JSON rankingu
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS investor_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    investor_id TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT,               -- tx hash / accession number
    symbol TEXT,
    side TEXT,
    qty REAL,
    price REAL,
    ts_event INTEGER,
    detected_ts INTEGER,
    UNIQUE(source, external_id, investor_id, symbol, side, ts_event)
);
CREATE TABLE IF NOT EXISTS copy_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    investor_id TEXT NOT NULL,
    investor_trade_id INTEGER,
    portfolio_id TEXT,
    order_id TEXT,
    delay_sec INTEGER,
    scale REAL,
    ts INTEGER
);
CREATE TABLE IF NOT EXISTS whale_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,           -- mempool.space | eth_rpc | solana_rpc
    tx_id TEXT,
    chain TEXT,
    kind TEXT,                      -- exchange_inflow | exchange_outflow | large_transfer | stablecoin_flow
    symbol TEXT,
    amount REAL,
    amount_usd REAL,
    from_label TEXT,
    to_label TEXT,
    event_ts INTEGER,
    detected_ts INTEGER,
    UNIQUE(source, tx_id, kind)
);
CREATE TABLE IF NOT EXISTS ml_models (
    version TEXT PRIMARY KEY,
    model_type TEXT NOT NULL,
    status TEXT NOT NULL,           -- champion | challenger | retired
    metrics TEXT,                   -- JSON: walk-forward, kalibracja, overfit gap, drift
    params TEXT,
    trained_at INTEGER,
    train_rows INTEGER,
    artifact_path TEXT
);
CREATE TABLE IF NOT EXISTS ml_promotion_history (
    version TEXT NOT NULL,          -- audyt v5, P0-1: ślad faktycznych promocji na championa (dowód dla rollbacku)
    promoted_at INTEGER NOT NULL,
    source TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,             -- missed_opportunity | premature_sell | cost | protection | other
    ref_id TEXT,
    lesson TEXT NOT NULL,
    evidence TEXT,                  -- JSON
    ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS data_quality (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    interval TEXT,
    gaps INTEGER, duplicates INTEGER, spikes INTEGER,
    last_ts INTEGER,
    detail TEXT,
    ts INTEGER NOT NULL
);
"""),
    (4, "agent_votes_decision_link", None),  # ALTER TABLE — w kodzie (warunkowo)
    (5, "position_protection", """
CREATE TABLE IF NOT EXISTS position_protection (
    portfolio_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    peak_price REAL NOT NULL DEFAULT 0,
    atr_stop REAL,
    breakeven_armed INTEGER NOT NULL DEFAULT 0,
    tp_done INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER,
    PRIMARY KEY(portfolio_id, symbol)
);
"""),
    (6, "politician_trades", """
CREATE TABLE IF NOT EXISTS politician_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    politician TEXT NOT NULL,
    chamber TEXT NOT NULL,          -- house | senate
    ticker TEXT NOT NULL,           -- ticker AKCJI USA (nie symbol krypto)
    type TEXT NOT NULL,             -- buy | sell | exchange | other
    amount_range TEXT,              -- przedział z PTR, np. '$1,001 - $15,000'
    transaction_date INTEGER NOT NULL,  -- epoch: data transakcji
    disclosed_at INTEGER NOT NULL,      -- epoch: data PUBLIKACJI ujawnienia (point-in-time)
    source TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    UNIQUE(politician, chamber, ticker, type, amount_range,
           transaction_date, disclosed_at)
);
CREATE INDEX IF NOT EXISTS idx_politician_disclosed
    ON politician_trades(disclosed_at, ticker);
"""),
]


def _add_column_if_missing(conn, table, column, decl):
    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def init_db(conn):
    conn.executescript(SCHEMA)
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                 "(version INTEGER PRIMARY KEY, name TEXT, applied_at INTEGER NOT NULL)")
    applied = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
    for version, name, sql in MIGRATIONS:
        if version in applied:
            continue
        if sql:
            conn.executescript(sql)
        if version == 2:
            _add_column_if_missing(conn, "trades", "order_id", "TEXT")
            _add_column_if_missing(conn, "trades", "fill_id", "TEXT")
        if version == 4:
            _add_column_if_missing(conn, "agent_votes", "decision_id", "TEXT")
            _add_column_if_missing(conn, "agent_votes", "justification", "TEXT")
        conn.execute("INSERT INTO schema_migrations VALUES (?,?,?)",
                     (version, name, now()))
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
