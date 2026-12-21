PRAGMA foreign_keys=OFF;
BEGIN TRANSACTION;
CREATE TABLE coverage_schema (
    -- One row, to record the version of the schema in this db.
    version integer
);
INSERT INTO coverage_schema VALUES(7);
CREATE TABLE meta (
    -- Key-value pairs, to record metadata about the data
    key text,
    value text,
    unique (key)
    -- Possible keys:
    --  'has_arcs' boolean      -- Is this data recording branches?
    --  'sys_argv' text         -- The coverage command line that recorded the data.
    --  'version' text          -- The version of coverage.py that made the file.
    --  'when' text             -- Datetime when the file was created.
    --  'hash' text             -- Hash of the data.
);
INSERT INTO meta VALUES('version','7.18.0');
INSERT INTO meta VALUES('has_arcs','0');
CREATE TABLE file (
    -- A row per file measured.
    id integer primary key,
    path text,
    unique (path)
);
INSERT INTO file VALUES(1,'/home/hatch/workspace/karol-quant-ai/db.py');
INSERT INTO file VALUES(2,'/home/hatch/workspace/karol-quant-ai/config.py');
INSERT INTO file VALUES(3,'/home/hatch/workspace/karol-quant-ai/broker.py');
INSERT INTO file VALUES(4,'/home/hatch/workspace/karol-quant-ai/money.py');
INSERT INTO file VALUES(5,'/home/hatch/workspace/karol-quant-ai/analytics.py');
INSERT INTO file VALUES(6,'/home/hatch/workspace/karol-quant-ai/market_data.py');
INSERT INTO file VALUES(7,'/home/hatch/workspace/karol-quant-ai/auditor.py');
INSERT INTO file VALUES(8,'/home/hatch/workspace/karol-quant-ai/backtest.py');
INSERT INTO file VALUES(9,'/home/hatch/workspace/karol-quant-ai/indicators.py');
INSERT INTO file VALUES(10,'/home/hatch/workspace/karol-quant-ai/strategies.py');
INSERT INTO file VALUES(11,'/home/hatch/workspace/karol-quant-ai/dashboard.py');
INSERT INTO file VALUES(12,'/home/hatch/workspace/karol-quant-ai/evolution.py');
INSERT INTO file VALUES(13,'/home/hatch/workspace/karol-quant-ai/memory_hist.py');
INSERT INTO file VALUES(14,'/home/hatch/workspace/karol-quant-ai/portfolios.py');
INSERT INTO file VALUES(15,'/home/hatch/workspace/karol-quant-ai/protection.py');
INSERT INTO file VALUES(16,'/home/hatch/workspace/karol-quant-ai/report.py');
INSERT INTO file VALUES(17,'/home/hatch/workspace/karol-quant-ai/healthcheck.py');
INSERT INTO file VALUES(18,'/home/hatch/workspace/karol-quant-ai/migrate.py');
INSERT INTO file VALUES(19,'/home/hatch/workspace/karol-quant-ai/api.py');
INSERT INTO file VALUES(20,'/home/hatch/workspace/karol-quant-ai/agents.py');
INSERT INTO file VALUES(21,'/home/hatch/workspace/karol-quant-ai/universe.py');
INSERT INTO file VALUES(22,'/home/hatch/workspace/karol-quant-ai/ws_stream.py');
INSERT INTO file VALUES(23,'/home/hatch/workspace/karol-quant-ai/execution_engine.py');
INSERT INTO file VALUES(24,'/home/hatch/workspace/karol-quant-ai/copy_trading.py');
INSERT INTO file VALUES(25,'/home/hatch/workspace/karol-quant-ai/whale.py');
INSERT INTO file VALUES(26,'/home/hatch/workspace/karol-quant-ai/ml_engine.py');
INSERT INTO file VALUES(27,'/home/hatch/workspace/karol-quant-ai/logconfig.py');
INSERT INTO file VALUES(28,'/home/hatch/workspace/karol-quant-ai/protection_backtest.py');
INSERT INTO file VALUES(29,'/home/hatch/workspace/karol-quant-ai/counterfactual.py');
INSERT INTO file VALUES(30,'/home/hatch/workspace/karol-quant-ai/news_engine.py');
INSERT INTO file VALUES(31,'/home/hatch/workspace/karol-quant-ai/allocation.py');
INSERT INTO file VALUES(32,'/home/hatch/workspace/karol-quant-ai/run_cycle.py');
INSERT INTO file VALUES(33,'/home/hatch/workspace/karol-quant-ai/run_daily_report.py');
INSERT INTO file VALUES(34,'/home/hatch/workspace/karol-quant-ai/run_evolution.py');
INSERT INTO file VALUES(35,'/home/hatch/workspace/karol-quant-ai/run_stream.py');
INSERT INTO file VALUES(36,'/home/hatch/workspace/karol-quant-ai/soak_test.py');
CREATE TABLE context (
    -- A row per context measured.
    id integer primary key,
    context text,
    unique (context)
);
INSERT INTO context VALUES(1,'');
CREATE TABLE line_bits (
    -- If recording lines, a row per context per file executed.
    -- All of the line numbers for that file/context are in one numbits.
    file_id integer,            -- foreign key to `file`.
    context_id integer,         -- foreign key to `context`.
    numbits blob,               -- see the numbits functions in coverage.numbits
    foreign key (file_id) references file (id),
    foreign key (context_id) references context (id),
    unique (file_id, context_id)
);
INSERT INTO line_bits VALUES(1,1,X'c25700000000000000000000000000000000f08f0000000000000000000000000000000000000000cffdff99e9f91c');
INSERT INTO line_bits VALUES(2,1,X'f6e9f1f3cc99f31b');
INSERT INTO line_bits VALUES(3,1,X'0200c077a594c7b9ef04e6efffcb97ddffd3fb1df8ff5fdf3fffef3bfcfefbffff03cee5ffffe0ff7fffaddf3d27eff7ff');
INSERT INTO line_bits VALUES(4,1,X'02a0e9323305');
INSERT INTO line_bits VALUES(5,1,X'828e0000000004000080f81108000000000002');
INSERT INTO line_bits VALUES(6,1,X'02db4e7c1c1000ec7f6e2700002004800080c0ff1300040080');
INSERT INTO line_bits VALUES(7,1,X'02ee92fdfbc4fe9d000000000040000000a03f7ffcfee3d137d93bf98f0f');
INSERT INTO line_bits VALUES(8,1,X'824e000000000080');
INSERT INTO line_bits VALUES(9,1,X'cecccf793ed3ff7f02000b0240');
INSERT INTO line_bits VALUES(10,1,X'02ea02c0f4ffffff9f3efd7e4c7ffffffebfbf63f82106febffc1800fb04');
INSERT INTO line_bits VALUES(11,1,X'c29d00000000000002');
INSERT INTO line_bits VALUES(12,1,X'025877020000000080800000000040400000000002');
INSERT INTO line_bits VALUES(13,1,X'024d0080000084');
INSERT INTO line_bits VALUES(14,1,X'825e00c0fc7b82fdc9980560fd3efe3f01eb3f001c');
INSERT INTO line_bits VALUES(15,1,X'0200006acfe7fff19f73feffff27fe9fc6cfe39f4ffecefffffccf1fe7ff8f78b6fffffbffff01');
INSERT INTO line_bits VALUES(16,1,X'ee04000002000000000000000000000004');
INSERT INTO line_bits VALUES(17,1,X'fae5ff1f3701');
INSERT INTO line_bits VALUES(18,1,X'02b8f99fff3f01');
INSERT INTO line_bits VALUES(19,1,X'02de5d9e33cffff7e58fbf0c00f0977ff9c37f19000730008003f82b7ffff25ffe5ffe2fff97ffcb7c9c');
INSERT INTO line_bits VALUES(20,1,X'020054719e84fbf506c3defbdd1bbcdb4efcfbfbcfdf93a4fbc9dfe4e3ff3fb23ff939629fde810f');
INSERT INTO line_bits VALUES(21,1,X'0260bbadd091ffff0902d0fff77e020000fd79a4fff43d01');
INSERT INTO line_bits VALUES(22,1,X'0200805f75f67df5cf67cffffffeff0440e0bc83fffcff9e3f3f813f3b60ffffa3ffdf9f633a3e04000204');
INSERT INTO line_bits VALUES(23,1,X'0200aeb5f34cfeee3ff33f81fffe377b7fffadf7efff7f7f');
INSERT INTO line_bits VALUES(24,1,X'02005eeb7b17cfe79f7c7ffefc1d20fd7d0402e8ff4f0000000000fe3f09000000000000c803001cfdfff4df09f7e3fff7b5ffbdef7f02');
INSERT INTO line_bits VALUES(25,1,X'0200d4f6e2bf7b9e3e3efdffd37ff23ffd41ff09a6e7f4ffe9f1b9ff3ffaff670000c0e7a71fbf8127feff7f');
INSERT INTO line_bits VALUES(26,1,X'0200bcdd0ffdff25f7f79e2ef2dff0789cb9efe99fb9b49f00000000c8dcffef7ff8f173e789fddf99ff83dfffff1dfc4ff6fb8f7c1ff233e6');
INSERT INTO line_bits VALUES(27,1,X'c295faff7b');
INSERT INTO line_bits VALUES(28,1,X'02b85b020000f8ffffffffff090001000002');
CREATE TABLE arc (
    -- If recording branches, a row per context per from/to line transition executed.
    file_id integer,            -- foreign key to `file`.
    context_id integer,         -- foreign key to `context`.
    fromno integer,             -- line number jumped from.
    tono integer,               -- line number jumped to.
    foreign key (file_id) references file (id),
    foreign key (context_id) references context (id),
    unique (file_id, context_id, fromno, tono)
);
CREATE TABLE tracer (
    -- A row per file indicating the tracer used for that file.
    file_id integer primary key,
    tracer text,
    foreign key (file_id) references file (id)
);
COMMIT;
