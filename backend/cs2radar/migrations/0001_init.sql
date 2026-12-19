-- 0001_init.sql — CS2Radar initial schema (idempotent: CREATE IF NOT EXISTS)
-- 所有金额列为整数「分」; 时间列为 UTC ISO-8601 文本。

CREATE TABLE IF NOT EXISTS holdings (
    item_id TEXT PRIMARY KEY,
    asset_id TEXT,
    market_hash_name TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    tradable INTEGER,
    locked_until TEXT,
    acquired_date TEXT,
    acquired_price_cents INTEGER,
    tracking_base_price_cents INTEGER,
    tracking_base_at TEXT,
    local_only INTEGER NOT NULL DEFAULT 0,
    needs_manual_match INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inventory_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    event_type TEXT NOT NULL,
    item_id TEXT,
    asset_id TEXT,
    market_hash_name TEXT,
    quantity INTEGER,
    price_cents INTEGER,
    details_json TEXT
);

CREATE TABLE IF NOT EXISTS imports (
    request_id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    mode TEXT NOT NULL,
    result_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_hash_name TEXT NOT NULL,
    platform TEXT NOT NULL,
    raw_platform TEXT,
    platform_item_id TEXT,
    sell_price_cents INTEGER,
    sell_count INTEGER,
    bid_price_cents INTEGER,
    bid_count INTEGER,
    currency TEXT,
    currency_assumed INTEGER NOT NULL DEFAULT 0,
    update_time TEXT,
    fetched_at TEXT NOT NULL,
    source TEXT,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_quotes_name_time ON quotes(market_hash_name, fetched_at);

CREATE TABLE IF NOT EXISTS holdings_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_hsnap_at ON holdings_snapshots(at);

CREATE TABLE IF NOT EXISTS valuation_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    market_value_cents INTEGER,
    median_value_cents INTEGER,
    quick_sale_cents INTEGER,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_vsnap_at ON valuation_snapshots(at);

CREATE TABLE IF NOT EXISTS watchlist (
    id TEXT PRIMARY KEY,
    market_hash_name TEXT NOT NULL UNIQUE,
    target_price_cents INTEGER,
    created_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS market_index_history (
    at TEXT PRIMARY KEY,
    value REAL NOT NULL,
    source TEXT
);

CREATE TABLE IF NOT EXISTS kline_bars (
    market_hash_name TEXT NOT NULL,
    period_type INTEGER NOT NULL,
    platform TEXT NOT NULL DEFAULT 'ALL',
    time TEXT NOT NULL,
    open TEXT,
    high TEXT,
    low TEXT,
    close TEXT NOT NULL,
    fetched_at TEXT,
    PRIMARY KEY (market_hash_name, period_type, platform, time)
);

CREATE TABLE IF NOT EXISTS broad_kline_bars (
    period_type INTEGER NOT NULL,
    time TEXT NOT NULL,
    value REAL,
    open REAL,
    high REAL,
    low REAL,
    fetched_at TEXT,
    PRIMARY KEY (period_type, time)
);

CREATE TABLE IF NOT EXISTS base_catalog (
    market_hash_name TEXT PRIMARY KEY,
    name TEXT,
    platform_list_json TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signals (
    id TEXT PRIMARY KEY,
    signal_type TEXT NOT NULL,
    direction TEXT NOT NULL,
    subject TEXT NOT NULL,
    holdings_relation TEXT,
    rule_version TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    as_of TEXT,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_signals_subject ON signals(subject, signal_type);
CREATE INDEX IF NOT EXISTS ix_signals_seen ON signals(last_seen_at);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT,
    direction TEXT,
    title TEXT NOT NULL,
    body TEXT,
    evidence_json TEXT,
    dedupe_key TEXT,
    read_at TEXT,
    notified_browser INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_notif_dedupe ON notifications(dedupe_key);
CREATE INDEX IF NOT EXISTS ix_notif_created ON notifications(created_at DESC);

CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    business_date TEXT NOT NULL,
    kind TEXT NOT NULL,
    mode TEXT NOT NULL,
    content TEXT NOT NULL,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (business_date, kind)
);

CREATE TABLE IF NOT EXISTS ai_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    business_date TEXT NOT NULL,
    kind TEXT NOT NULL,
    model TEXT,
    status TEXT NOT NULL,
    prompt_chars INTEGER,
    output_chars INTEGER,
    note TEXT,
    dedupe_key TEXT,
    request_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_ai_usage_day ON ai_usage(business_date, kind, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ai_usage_req ON ai_usage(request_id);

CREATE TABLE IF NOT EXISTS task_queue (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    key TEXT,
    priority INTEGER NOT NULL DEFAULT 2,
    payload_json TEXT,
    requested_at TEXT NOT NULL,
    merge_key TEXT
);

CREATE TABLE IF NOT EXISTS quota_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
