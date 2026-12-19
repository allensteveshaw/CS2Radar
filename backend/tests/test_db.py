"""Worker G: DB 迁移/事务/切库、KV、唯一约束与业务日界。使用 tmp_path，不触碰 data/ 正式库。"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from cs2radar import db
from cs2radar.clock import FixedClock, cn_day_start_utc, cn_timestamp_to_utc, parse_iso, to_iso

REQUIRED_TABLES = [
    "holdings",
    "inventory_events",
    "imports",
    "kv",
    "quotes",
    "holdings_snapshots",
    "valuation_snapshots",
    "watchlist",
    "market_index_history",
    "kline_bars",
    "broad_kline_bars",
    "base_catalog",
    "signals",
    "notifications",
    "reports",
    "ai_usage",
    "task_queue",
    "quota_state",
    "sync_state",
]


def _tables(conn) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r["name"] for r in rows}


def test_init_db_idempotent_schema(tmp_path):
    path = tmp_path / "schema.db"
    conn1 = db.init_db(path)
    conn1.close()
    conn = db.init_db(path)
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        assert version == 1
        n = int(conn.execute("SELECT COUNT(*) AS n FROM schema_migrations").fetchone()["n"])
        assert n == 1
        names = _tables(conn)
        for table in REQUIRED_TABLES:
            assert table in names, f"missing table {table}"
        applied = db.migrate(conn)
        assert applied == []
        n2 = int(conn.execute("SELECT COUNT(*) AS n FROM schema_migrations").fetchone()["n"])
        assert n2 == 1
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 1
    finally:
        conn.close()


def test_tx_commit_and_rollback(tmp_path):
    path = tmp_path / "tx.db"
    conn = db.init_db(path)
    try:
        with db.tx(conn):
            conn.execute(
                "INSERT INTO holdings(item_id, market_hash_name, quantity, updated_at) VALUES (?,?,?,?)",
                ("item_ok", "AK-47 | Redline (Field-Tested)", 1, "2026-12-19T12:00:00Z"),
            )
        row = conn.execute("SELECT item_id FROM holdings WHERE item_id='item_ok'").fetchone()
        assert row is not None

        with pytest.raises(RuntimeError, match="boom"):
            with db.tx(conn):
                conn.execute(
                    "INSERT INTO holdings(item_id, market_hash_name, quantity, updated_at) VALUES (?,?,?,?)",
                    ("item_rollback", "AWP | Asiimov (Field-Tested)", 1, "2026-12-19T12:00:00Z"),
                )
                raise RuntimeError("boom")
        missing = conn.execute("SELECT item_id FROM holdings WHERE item_id='item_rollback'").fetchone()
        assert missing is None
        still = conn.execute("SELECT item_id FROM holdings WHERE item_id='item_ok'").fetchone()
        assert still is not None
    finally:
        conn.close()


def test_database_switch_isolates_files(tmp_path):
    path_a = tmp_path / "a.db"
    path_b = tmp_path / "b.db"
    database = db.Database(path_a)
    try:
        database.conn.execute(
            "INSERT INTO kv(key, value_json) VALUES (?,?)",
            ("which", '"A"'),
        )
        database.switch(path_b)
        assert Path(database.path) == path_b
        database.conn.execute(
            "INSERT INTO kv(key, value_json) VALUES (?,?)",
            ("which", '"B"'),
        )
        b_val = database.conn.execute("SELECT value_json FROM kv WHERE key='which'").fetchone()["value_json"]
        assert b_val == '"B"'
    finally:
        database.close()

    conn_a = db.connect(path_a)
    try:
        a_val = conn_a.execute("SELECT value_json FROM kv WHERE key='which'").fetchone()["value_json"]
        assert a_val == '"A"'
        b_on_a = conn_a.execute("SELECT value_json FROM kv WHERE key='which' AND value_json='\"B\"'").fetchone()
        assert b_on_a is None
    finally:
        conn_a.close()

    conn_b = db.connect(path_b)
    try:
        b_val = conn_b.execute("SELECT value_json FROM kv WHERE key='which'").fetchone()["value_json"]
        assert b_val == '"B"'
    finally:
        conn_b.close()


def test_connect_enables_wal_and_migration_file_readable(tmp_path):
    path = tmp_path / "wal.db"
    conn = db.connect(path)
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        conn.close()
    sql_path = Path(db.MIGRATIONS_DIR) / "0001_init.sql"
    assert sql_path.is_file()
    text = sql_path.read_text(encoding="utf-8")
    assert text.strip()
    assert "CREATE TABLE IF NOT EXISTS holdings" in text


def test_kv_and_sync_roundtrip(tmp_path):
    conn = db.init_db(tmp_path / "kv.db")
    try:
        db.set_kv(conn, "ai_settings", {"enabled": False, "paused": True})
        assert db.get_kv(conn, "ai_settings") == {"enabled": False, "paused": True}
        assert db.get_kv(conn, "missing", default={"x": 1}) == {"x": 1}
        db.set_sync(conn, "last_tick", {"at": "2026-12-19T12:00:00Z", "ok": True})
        assert db.get_sync(conn, "last_tick") == {"at": "2026-12-19T12:00:00Z", "ok": True}
        db.set_sync(conn, "last_tick", {"at": "2026-12-19T12:01:00Z", "ok": False})
        assert db.get_sync(conn, "last_tick")["at"] == "2026-12-19T12:01:00Z"
        assert db.get_sync(conn, "nope", default=None) is None
    finally:
        conn.close()


def test_integrity_after_inventory_writes(tmp_path):
    conn = db.init_db(tmp_path / "integrity.db")
    try:
        conn.execute(
            "INSERT INTO holdings(item_id, asset_id, market_hash_name, quantity, tradable, acquired_date, acquired_price_cents, local_only, needs_manual_match, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("000123", "000123", "AK-47 | Case Hardened (Field-Tested)", 1, 1, "2026-12-01", 123456, 0, 0, "2026-12-19T12:00:00Z"),
        )
        conn.execute(
            "INSERT INTO inventory_events(at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("2026-12-19T12:00:00Z", "added", "000123", "000123", "AK-47 | Case Hardened (Field-Tested)", 1, 123456, "{}"),
        )
        conn.execute(
            "INSERT INTO imports(request_id, at, mode, result_json) VALUES (?,?,?,?)",
            ("imp_1", "2026-12-19T12:00:00Z", "snapshot", '{"applied": true}'),
        )
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert result == "ok"
    finally:
        conn.close()


def test_notification_dedupe_and_ai_usage_request_id_unique(tmp_path):
    conn = db.init_db(tmp_path / "unique.db")
    try:
        conn.execute(
            "INSERT INTO notifications(id, created_at, kind, subject, direction, title, body, evidence_json, dedupe_key) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("ntf_1", "2026-12-19T12:00:00Z", "signal", "subj", "hold", "t", "b", "{}", "same-key"),
        )
        conn.execute(
            "INSERT OR IGNORE INTO notifications(id, created_at, kind, subject, direction, title, body, evidence_json, dedupe_key) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("ntf_2", "2026-12-19T12:00:01Z", "signal", "subj", "hold", "t2", "b2", "{}", "same-key"),
        )
        n = int(conn.execute("SELECT COUNT(*) AS n FROM notifications WHERE dedupe_key='same-key'").fetchone()["n"])
        assert n == 1
        ids = [r["id"] for r in conn.execute("SELECT id FROM notifications").fetchall()]
        assert ids == ["ntf_1"]

        conn.execute(
            "INSERT INTO ai_usage(at, business_date, kind, model, status, prompt_chars, output_chars, note, dedupe_key, request_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("2026-12-19T12:00:00Z", "2026-12-19", "analyze", "m", "ok", 10, 20, None, None, "req_unique"),
        )
        with pytest.raises(Exception):
            conn.execute(
                "INSERT INTO ai_usage(at, business_date, kind, model, status, prompt_chars, output_chars, note, dedupe_key, request_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("2026-12-19T12:00:01Z", "2026-12-19", "analyze", "m", "ok", 10, 20, None, None, "req_unique"),
            )
        n_ai = int(conn.execute("SELECT COUNT(*) AS n FROM ai_usage WHERE request_id='req_unique'").fetchone()["n"])
        assert n_ai == 1
    finally:
        conn.close()


def test_clock_business_date_boundaries():
    assert FixedClock("2026-12-19T15:59:59Z").today_cn() == "2026-12-19"
    assert FixedClock("2026-12-19T16:00:00Z").today_cn() == "2026-12-20"
    start = cn_day_start_utc("2026-12-20")
    assert to_iso(start) == "2026-12-19T16:00:00Z"
    digest_due = cn_timestamp_to_utc("2026-12-19")
    assert to_iso(digest_due) == "2026-12-19T12:00:00Z"
    assert parse_iso("2026-12-19T12:00:00Z") == datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)


def test_auth_key_fingerprint_is_short_and_stable():
    try:
        from cs2radar.adapters.scheduler import auth_key_fingerprint
    except Exception:
        pytest.skip("auth_key_fingerprint adapter not importable")
    fake = "sk-FAKE-TEST-0000"
    fp1 = auth_key_fingerprint(fake)
    fp2 = auth_key_fingerprint(fake)
    assert isinstance(fp1, str)
    assert len(fp1) == 8
    assert fp1 == fp2
    assert fp1 != fake
    assert fake not in fp1
    assert auth_key_fingerprint(None) != fake
    assert len(auth_key_fingerprint(None)) == 8
