"""Backup / restore / migrate / demo DB CLI. Never prints secret values."""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .config import BACKUP_DIR, DATA_DIR, DB_DEMO_NAME, DB_PROD_NAME, PROJECT_DIR
from .db import connect, init_db, migrate

KEY_TABLES = (
    "holdings",
    "quotes",
    "watchlist",
    "schema_migrations",
    "kv",
    "signals",
    "notifications",
)

DEMO_SEED_CLOCK_ISO = "2026-12-19T10:00:00Z"
STOP_HINT = "please run scripts\\stop.bat first"


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _eprint(*args: object) -> None:
    print(*args, file=sys.stderr)


def resolve_backup_dir(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get("CS2RADAR_BACKUP_DIR", "").strip()
    if env:
        return Path(env)
    return Path(BACKUP_DIR)


def default_prod_db() -> Path:
    env_db = os.environ.get("CS2RADAR_DB", "").strip()
    if env_db:
        return Path(env_db)
    return Path(DATA_DIR) / DB_PROD_NAME


def default_demo_db() -> Path:
    return Path(DATA_DIR) / DB_DEMO_NAME


def _resolve_db(path: str | None, *, demo: bool = False) -> Path:
    if path:
        return Path(path)
    return default_demo_db() if demo else default_prod_db()


def _resolve_existing_file(path: Path) -> Path:
    if path.is_file():
        return path
    alt = Path(PROJECT_DIR) / path
    if alt.is_file():
        return alt
    return path


def demo_seed_allowed(path: Path, force: bool) -> bool:
    """Allow demo seed only when the filename is demo.db, or --force is set."""
    if path.name.lower() == DB_DEMO_NAME.lower():
        return True
    return bool(force)


def sqlite_backup(src_path: Path, dst_path: Path) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(src_path))
    dst = sqlite3.connect(str(dst_path))
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()


def integrity_ok(path: Path) -> tuple[bool, str]:
    if not path.is_file():
        return False, "file_not_found"
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        return False, f"open_failed:{exc.__class__.__name__}"
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        result = str(row[0]) if row else "empty"
        return result.lower() == "ok", result
    except sqlite3.Error as exc:
        return False, f"not_sqlite:{exc.__class__.__name__}"
    finally:
        conn.close()


def table_counts(conn: sqlite3.Connection, tables: Iterable[str] = KEY_TABLES) -> dict[str, int | None]:
    existing = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    out: dict[str, int | None] = {}
    for name in tables:
        if name not in existing:
            out[name] = None
            continue
        out[name] = int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
    return out


def db_begin_immediate_available(path: Path) -> bool:
    """True if sqlite3.connect(target) + BEGIN IMMEDIATE succeeds (DB not busy)."""
    if not path.exists():
        return True
    conn = None
    try:
        conn = sqlite3.connect(str(path), timeout=0.3, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=300")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def _print_counts(counts: dict[str, int | None]) -> None:
    for name, n in counts.items():
        if n is None:
            print(f"  {name}: MISSING")
        else:
            print(f"  {name}: {n}")


def cmd_migrate(db_path: Path) -> int:
    conn = connect(db_path)
    try:
        applied = migrate(conn)
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        print(f"migrate ok db={db_path} user_version={version} applied={applied}")
        return 0
    finally:
        conn.close()


def cmd_backup(db_path: Path, out_dir: Path) -> int:
    if not db_path.is_file():
        _eprint(f"backup failed: database not found: {db_path}")
        return 1
    ok, detail = integrity_ok(db_path)
    if not ok:
        _eprint(f"backup failed: source integrity_check={detail}")
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"cs2radar-{_utc_stamp()}.db"
    sqlite_backup(db_path, dest)
    ok, detail = integrity_ok(dest)
    if not ok:
        _eprint(f"backup failed: dest integrity_check={detail}")
        return 1
    print(f"backup ok path={dest}")
    return 0


def cmd_restore(backup_file: Path, db_path: Path, yes: bool) -> int:
    if not yes:
        _eprint("restore aborted: missing --yes (confirmation required)")
        return 2
    backup_file = _resolve_existing_file(backup_file)
    if not backup_file.is_file():
        _eprint(f"restore failed: backup not found: {backup_file}")
        return 1
    ok, detail = integrity_ok(backup_file)
    if not ok:
        _eprint(f"restore failed: backup integrity_check={detail}")
        return 1
    if not db_begin_immediate_available(db_path):
        _eprint(f"restore failed: database is in use. {STOP_HINT}")
        return 1

    backup_dir = resolve_backup_dir()
    backup_dir.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        safety = backup_dir / f"pre-restore-{_utc_stamp()}.db"
        sqlite_backup(db_path, safety)
        print(f"safety copy path={safety}")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    sqlite_backup(backup_file, db_path)

    ok, detail = integrity_ok(db_path)
    if not ok:
        _eprint(f"restore failed: target integrity_check={detail}")
        return 1

    conn = connect(db_path)
    try:
        applied = migrate(conn)
        applied_again = migrate(conn)
        counts = table_counts(conn)
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()

    print(
        f"restore ok db={db_path} integrity=ok user_version={version} "
        f"migrate_applied={applied} migrate_again={applied_again}"
    )
    _print_counts(counts)
    return 0


def cmd_verify_backup(path: Path) -> int:
    path = _resolve_existing_file(path)
    ok, detail = integrity_ok(path)
    if not ok:
        _eprint(f"verify-backup failed: integrity_check={detail}")
        return 1
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    try:
        counts = table_counts(conn)
    except sqlite3.Error as exc:
        _eprint(f"verify-backup failed: {exc.__class__.__name__}")
        return 1
    finally:
        conn.close()
    missing = [name for name, n in counts.items() if n is None]
    if missing:
        _eprint(f"verify-backup failed: missing tables: {', '.join(missing)}")
        return 1
    print(f"verify-backup ok path={path} integrity=ok")
    _print_counts(counts)
    return 0


def cmd_demo_seed(db_path: Path, force: bool) -> int:
    if not demo_seed_allowed(db_path, force):
        _eprint(
            "demo-seed refused: target filename must be demo.db, or pass --force. "
            "Production cs2radar.db is not modified without --force."
        )
        return 1
    from .clock import FixedClock
    from .demo_data import seed_demo

    conn = init_db(db_path)
    try:
        newly = seed_demo(conn, FixedClock(DEMO_SEED_CLOCK_ISO))
        holdings = int(conn.execute("SELECT COUNT(*) FROM holdings").fetchone()[0])
    finally:
        conn.close()
    print(f"demo-seed ok db={db_path} newly_seeded={newly} holdings={holdings}")
    return 0


def _sidecar_paths(db_path: Path) -> list[Path]:
    return [db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")]


def cmd_reset_demo(db_path: Path) -> int:
    if db_path.name.lower() != DB_DEMO_NAME.lower():
        _eprint("reset-demo refused: target filename must be demo.db.")
        return 1
    if db_path.exists() and not db_begin_immediate_available(db_path):
        _eprint(f"reset-demo failed: database is in use. {STOP_HINT}")
        return 1
    for p in _sidecar_paths(db_path):
        try:
            if p.exists():
                p.unlink()
        except OSError as exc:
            _eprint(f"reset-demo failed: cannot delete {p.name}: {exc.__class__.__name__}")
            return 1
    return cmd_demo_seed(db_path, force=False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m cs2radar.cli", description="CS2Radar local DB tools")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_mig = sub.add_parser("migrate", help="Apply idempotent schema migrations")
    p_mig.add_argument("--db", dest="db", default=None)

    p_bak = sub.add_parser("backup", help="Backup SQLite DB via backup API")
    p_bak.add_argument("--db", dest="db", default=None)
    p_bak.add_argument("--out", dest="out", default=None)

    p_res = sub.add_parser("restore", help="Restore DB from a backup file (service must be stopped)")
    p_res.add_argument("backup_file")
    p_res.add_argument("--db", dest="db", default=None)
    p_res.add_argument("--yes", action="store_true")

    p_ver = sub.add_parser("verify-backup", help="Verify backup integrity and key tables")
    p_ver.add_argument("file")

    p_seed = sub.add_parser("demo-seed", help="Seed isolated demo database")
    p_seed.add_argument("--db", dest="db", default=None)
    p_seed.add_argument("--force", action="store_true")

    p_reset = sub.add_parser("reset-demo", help="Delete demo DB files and reseed")
    p_reset.add_argument("--db", dest="db", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 1

    try:
        if args.cmd == "migrate":
            return cmd_migrate(_resolve_db(args.db))
        if args.cmd == "backup":
            out = resolve_backup_dir(args.out)
            return cmd_backup(_resolve_db(args.db), out)
        if args.cmd == "restore":
            return cmd_restore(Path(args.backup_file), _resolve_db(args.db), bool(args.yes))
        if args.cmd == "verify-backup":
            return cmd_verify_backup(Path(args.file))
        if args.cmd == "demo-seed":
            return cmd_demo_seed(_resolve_db(args.db, demo=True), bool(args.force))
        if args.cmd == "reset-demo":
            return cmd_reset_demo(_resolve_db(args.db, demo=True))
        _eprint(f"unknown command: {args.cmd}")
        return 1
    except sqlite3.Error as exc:
        _eprint(f"sqlite error: {exc.__class__.__name__}")
        return 1
    except OSError as exc:
        _eprint(f"io error: {exc.__class__.__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
