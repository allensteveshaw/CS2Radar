"""CLI migrate / backup / restore / demo-seed tests. Isolated tmp_path DBs only."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from cs2radar.cli import main
from cs2radar.db import init_db

SECRET = "SHOULD_NOT_APPEAR_1234567890"


def _user_version(db: Path) -> int:
    conn = sqlite3.connect(str(db))
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _tables(db: Path) -> set[str]:
    conn = sqlite3.connect(str(db))
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def _count(db: Path, table: str) -> int:
    conn = sqlite3.connect(str(db))
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        conn.close()


def _insert_holding(db: Path, item_id: str, name: str) -> None:
    conn = sqlite3.connect(str(db))
    try:
        conn.execute(
            "INSERT INTO holdings(item_id, asset_id, market_hash_name, quantity, local_only, needs_manual_match, updated_at) "
            "VALUES (?,?,?,?,0,0,?)",
            (item_id, item_id, name, 1, "2026-12-19T00:00:00Z"),
        )
        conn.commit()
    finally:
        conn.close()


def _holding_ids(db: Path) -> set[str]:
    conn = sqlite3.connect(str(db))
    try:
        return {r[0] for r in conn.execute("SELECT item_id FROM holdings")}
    finally:
        conn.close()


def test_migrate_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "cli.db"
    assert main(["migrate", "--db", str(db)]) == 0
    assert _user_version(db) == 1
    tables = _tables(db)
    for name in ("holdings", "quotes", "watchlist", "schema_migrations"):
        assert name in tables
    assert main(["migrate", "--db", str(db)]) == 0
    assert _user_version(db) == 1


def test_backup_creates_valid_copy_with_inserted_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "src.db"
    out = tmp_path / "backups"
    monkeypatch.setenv("CS2RADAR_BACKUP_DIR", str(out))
    assert main(["migrate", "--db", str(db)]) == 0
    _insert_holding(db, "item-backup-1", "AK-47 | Redline (Field-Tested)")
    assert main(["backup", "--db", str(db), "--out", str(out)]) == 0
    files = list(out.glob("cs2radar-*.db"))
    assert len(files) == 1
    backup = files[0]
    conn = sqlite3.connect(str(backup))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        row = conn.execute("SELECT market_hash_name FROM holdings WHERE item_id=?", ("item-backup-1",)).fetchone()
        assert row is not None
        assert row[0] == "AK-47 | Redline (Field-Tested)"
    finally:
        conn.close()


def test_restore_yes_replaces_target_and_writes_pre_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "target.db"
    out = tmp_path / "backups"
    monkeypatch.setenv("CS2RADAR_BACKUP_DIR", str(out))
    assert main(["migrate", "--db", str(db)]) == 0
    _insert_holding(db, "keep-me", "AWP | Asiimov (Field-Tested)")
    assert main(["backup", "--db", str(db), "--out", str(out)]) == 0
    backup = next(out.glob("cs2radar-*.db"))
    _insert_holding(db, "extra-after-backup", "Glock-18 | Fade (Factory New)")
    assert "extra-after-backup" in _holding_ids(db)
    assert main(["restore", str(backup), "--db", str(db), "--yes"]) == 0
    ids = _holding_ids(db)
    assert ids == {"keep-me"}
    safety = list(out.glob("pre-restore-*.db"))
    assert len(safety) == 1
    assert "extra-after-backup" in _holding_ids(safety[0])


def test_restore_requires_yes(tmp_path: Path) -> None:
    db = tmp_path / "target.db"
    backup = tmp_path / "b.db"
    assert main(["migrate", "--db", str(db)]) == 0
    _insert_holding(db, "orig", "AK-47 | Case Hardened (Field-Tested)")
    conn_src = init_db(backup)
    conn_src.close()
    before = db.read_bytes()
    rc = main(["restore", str(backup), "--db", str(db)])
    assert rc != 0
    assert db.read_bytes() == before
    assert "orig" in _holding_ids(db)


def test_verify_backup_ok(tmp_path: Path) -> None:
    db = tmp_path / "ok.db"
    assert main(["migrate", "--db", str(db)]) == 0
    assert main(["verify-backup", str(db)]) == 0


def test_verify_backup_rejects_non_sqlite(tmp_path: Path) -> None:
    junk = tmp_path / "not-a-db.db"
    junk.write_text("this is not sqlite", encoding="utf-8")
    assert main(["verify-backup", str(junk)]) != 0


def test_demo_seed_rejects_prod_filename(tmp_path: Path) -> None:
    db = tmp_path / "cs2radar.db"
    assert main(["migrate", "--db", str(db)]) == 0
    _insert_holding(db, "prod-row", "USP-S | Kill Confirmed (Field-Tested)")
    before = db.read_bytes()
    rc = main(["demo-seed", "--db", str(db)])
    assert rc != 0
    assert db.read_bytes() == before
    assert _holding_ids(db) == {"prod-row"}


def test_demo_seed_demo_db_success_and_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "demo.db"
    assert main(["demo-seed", "--db", str(db)]) == 0
    first = _count(db, "holdings")
    quotes_first = _count(db, "quotes")
    assert first > 0
    assert main(["demo-seed", "--db", str(db)]) == 0
    assert _count(db, "holdings") == first
    assert _count(db, "quotes") == quotes_first


def test_reset_demo_repeatable(tmp_path: Path) -> None:
    db = tmp_path / "demo.db"
    assert main(["demo-seed", "--db", str(db)]) == 0
    n = _count(db, "holdings")
    assert main(["reset-demo", "--db", str(db)]) == 0
    assert _count(db, "holdings") == n
    assert main(["reset-demo", "--db", str(db)]) == 0
    assert _count(db, "holdings") == n


def test_backup_restore_does_not_print_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STEAMDT_API_KEY", SECRET)
    monkeypatch.setenv("DASHSCOPE_API_KEY", SECRET)
    db = tmp_path / "sec.db"
    out = tmp_path / "backups"
    monkeypatch.setenv("CS2RADAR_BACKUP_DIR", str(out))
    assert main(["migrate", "--db", str(db)]) == 0
    _insert_holding(db, "s1", "AK-47 | Redline (Field-Tested)")
    assert main(["backup", "--db", str(db), "--out", str(out)]) == 0
    backup = next(out.glob("cs2radar-*.db"))
    assert main(["restore", str(backup), "--db", str(db), "--yes"]) == 0
    captured = capsys.readouterr()
    assert SECRET not in captured.out
    assert SECRET not in captured.err


def test_restore_refuses_when_db_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "locked.db"
    out = tmp_path / "backups"
    monkeypatch.setenv("CS2RADAR_BACKUP_DIR", str(out))
    assert main(["migrate", "--db", str(db)]) == 0
    _insert_holding(db, "locked-row", "AK-47 | Redline (Field-Tested)")
    assert main(["backup", "--db", str(db), "--out", str(out)]) == 0
    backup = next(out.glob("cs2radar-*.db"))
    holder = sqlite3.connect(str(db), timeout=0.1, isolation_level=None)
    try:
        holder.execute("BEGIN EXCLUSIVE")
        rc = main(["restore", str(backup), "--db", str(db), "--yes"])
        assert rc != 0
        holder.execute("ROLLBACK")
    finally:
        holder.close()
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "please run scripts\\stop.bat first" in combined
    assert "locked-row" in _holding_ids(db)


def test_unknown_command_nonzero() -> None:
    assert main(["not-a-command"]) != 0
