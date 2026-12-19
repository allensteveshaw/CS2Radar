"""SQLite helpers, idempotent migrations, thread-safe connection factory."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .clock import to_iso

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

SCHEMA = """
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
"""


def connect(path: str | Path) -> sqlite3.Connection:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _now_iso() -> str:
    return to_iso(datetime.now(timezone.utc))


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Idempotent migration runner (PRAGMA user_version). Returns applied versions."""
    applied: list[int] = []
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute("PRAGMA user_version")
        current = int(cur.fetchone()[0])
        if current < 1:
            for stmt in SCHEMA.split(";"):
                s = stmt.strip()
                if s:
                    conn.execute(s)
            conn.execute("INSERT OR IGNORE INTO schema_migrations(version, name, applied_at) VALUES (1, '0001_init', ?)", (_now_iso(),))
            conn.execute("PRAGMA user_version = 1")
            current = 1
            applied.append(1)
        # Future migrations: if current < 2: ... (append-only)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return applied


def init_db(path: str | Path) -> sqlite3.Connection:
    conn = connect(path)
    migrate(conn)
    return conn


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit write transaction (BEGIN IMMEDIATE)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def get_kv(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value_json FROM kv WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value_json"])
    except Exception:
        return default


def set_kv(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO kv(key, value_json) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
        (key, json.dumps(value, ensure_ascii=False)),
    )


def get_sync(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value_json FROM sync_state WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value_json"])
    except Exception:
        return default


def set_sync(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO sync_state(key, value_json) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
        (key, json.dumps(value, ensure_ascii=False)),
    )


class Database:
    """Holds current DB path; supports hot-switching between prod and demo (separate files)."""

    def __init__(self, path: str | Path, clock=None):
        self._path = Path(path)
        self._lock = threading.RLock()
        self._conn = init_db(self._path)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def conn(self) -> sqlite3.Connection:
        with self._lock:
            return self._conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            c = self._conn
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    def switch(self, new_path: str | Path) -> None:
        with self._lock:
            new_conn = init_db(new_path)
            old = self._conn
            self._conn = new_conn
            self._path = Path(new_path)
            try:
                old.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
