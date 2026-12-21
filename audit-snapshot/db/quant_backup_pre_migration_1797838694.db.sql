PRAGMA foreign_keys=OFF;
BEGIN TRANSACTION;
CREATE TABLE portfolios (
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
INSERT INTO portfolios VALUES('p1','main','P1','MOM','v1','{}','{}',1000.0,1000.0,1,'active',0);
CREATE TABLE positions (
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
CREATE TABLE trades (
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
CREATE TABLE decisions (
    decision_id TEXT PRIMARY KEY,
    portfolio_id TEXT,
    symbol TEXT,
    action TEXT NOT NULL,           -- BUY | SELL | HOLD | ABSTAIN
    confidence REAL,
    evidence TEXT,                  -- JSON
    source TEXT,                    -- strategia / agent / system
    ts INTEGER NOT NULL
);
CREATE TABLE candles (
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    open_time INTEGER NOT NULL,
    open REAL, high REAL, low REAL, close REAL, volume REAL,
    PRIMARY KEY(symbol, interval, open_time)
);
CREATE TABLE equity_snapshots (
    portfolio_id TEXT NOT NULL,
    ts INTEGER NOT NULL,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    exposure REAL NOT NULL,
    PRIMARY KEY(portfolio_id, ts)
);
CREATE TABLE signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,           -- np. 'opportunity', 'manipulation', 'crash', 'news', 'agent:X'
    symbol TEXT,
    score REAL,
    payload TEXT,                   -- JSON: składniki, źródła, horyzont, niepewność
    ts INTEGER NOT NULL
);
CREATE TABLE experiments (   -- counterfactual (rozdz. 26) + news impact (rozdz. 30)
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
CREATE TABLE param_changes (  -- ewolucja (rozdz. 24): log każdej zmiany
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id TEXT NOT NULL,
    old_version TEXT, new_version TEXT,
    old_params TEXT, new_params TEXT,
    reason TEXT,
    ts INTEGER NOT NULL
);
CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,             -- 'audit' | 'incident' | 'diagnostic' | 'protection' | 'evolution'
    ok INTEGER,
    detail TEXT,                    -- JSON / tekst
    ts INTEGER NOT NULL
);
CREATE TABLE news (
    id TEXT PRIMARY KEY,            -- hash tytułu+źródła
    source TEXT, title TEXT, url TEXT,
    published_ts INTEGER, detected_ts INTEGER,
    sentiment REAL,                 -- -1..1 (leksykon)
    assets TEXT,                    -- JSON listy symboli
    market_reacted INTEGER,         -- 0/1/NULL
    ts INTEGER NOT NULL
);
CREATE TABLE strategy_stats (
    portfolio_id TEXT PRIMARY KEY,
    trades INTEGER DEFAULT 0, wins INTEGER DEFAULT 0,
    gross_profit REAL DEFAULT 0, gross_loss REAL DEFAULT 0,
    net_pnl REAL DEFAULT 0, max_drawdown REAL DEFAULT 0,
    sortino REAL DEFAULT 0, sharpe REAL DEFAULT 0,
    profit_factor REAL DEFAULT 0, expectancy REAL DEFAULT 0,
    updated_at INTEGER
);
CREATE TABLE agent_votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL, symbol TEXT, vote TEXT NOT NULL,
    confidence REAL, correct INTEGER,  -- correct uzupełniane po horyzoncie (OOS)
    ts INTEGER NOT NULL
);
DELETE FROM sqlite_sequence;
CREATE INDEX idx_trades_pf ON trades(portfolio_id, ts);
CREATE INDEX idx_candles ON candles(symbol, interval, open_time);
CREATE INDEX idx_exp_eval ON experiments(evaluated, base_ts);
COMMIT;
