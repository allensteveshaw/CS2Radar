"""Site runtime AI daily budget: atomic reservation, digest reserve, pause, usage log.

Rules (PROJECT_BRIEF §6):
- default OFF (paid AI requires manual enable + DASHSCOPE_API_KEY on this machine);
- total calls per Asia/Shanghai day <= 20, with 1 reserved for the daily digest => 19 general;
- budget is occupied BEFORE the call, atomically, persisted in SQLite; 21st call is rejected;
- concurrent triggers dedupe by dedupe_key/request_id.
- Call limit is a count, not a fixed money cap.
"""
from __future__ import annotations

import sqlite3
import threading
import uuid
from typing import Any

from ..clock import Clock

DAILY_LIMIT = 20
DIGEST_RESERVE = 1
MAX_INPUT_CHARS = 6000
MAX_OUTPUT_TOKENS = 700
# statuses that count against the daily budget (reserved/billed attempts)
COUNTED_STATUSES = ("reserved", "ok", "error", "timeout", "rejected_noncompliant")
IN_FLIGHT_STATUSES = ("reserved",)


class BudgetExceeded(Exception):
    pass


class BudgetPaused(Exception):
    pass


class DuplicateTrigger(Exception):
    pass


class AIBudget:
    def __init__(self, conn: sqlite3.Connection, clock: Clock, *, lock: threading.RLock | None = None,
                 daily_limit: int = DAILY_LIMIT, digest_reserve: int = DIGEST_RESERVE):
        self.conn = conn
        self.clock = clock
        self.lock = lock or threading.RLock()
        self.daily_limit = daily_limit
        self.digest_reserve = digest_reserve

    # ---------- settings ----------
    def _settings(self) -> dict[str, Any]:
        row = self.conn.execute("SELECT value_json FROM kv WHERE key='ai_settings'").fetchone()
        if not row:
            return {"enabled": False, "paused": False}
        import json
        try:
            d = json.loads(row["value_json"])
        except Exception:
            d = {}
        return {"enabled": bool(d.get("enabled", False)), "paused": bool(d.get("paused", False))}

    def set_paused(self, paused: bool) -> None:
        import json
        s = self._settings()
        s["paused"] = bool(paused)
        with self.lock:
            self.conn.execute(
                "INSERT INTO kv(key, value_json) VALUES ('ai_settings', ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (json.dumps(s),),
            )

    def set_enabled(self, enabled: bool) -> None:
        import json
        s = self._settings()
        s["enabled"] = bool(enabled)
        with self.lock:
            self.conn.execute(
                "INSERT INTO kv(key, value_json) VALUES ('ai_settings', ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (json.dumps(s),),
            )

    # ---------- usage ----------
    def _used(self, day: str, *, for_digest: bool) -> int:
        placeholders = ",".join("?" for _ in COUNTED_STATUSES)
        row = self.conn.execute(
            f"SELECT COALESCE(MAX(seq),0) AS n FROM ai_usage WHERE business_date=? AND status IN ({placeholders})"
            if False
            else f"SELECT COUNT(*) AS n FROM ai_usage WHERE business_date=? AND status IN ({placeholders})",
            (day, *COUNTED_STATUSES),
        ).fetchone()
        return int(row["n"])

    def usage_today(self, day: str | None = None) -> dict[str, int]:
        day = day or self.clock.today_cn()
        with self.lock:
            total = self._used(day, for_digest=False)
            digest = int(self.conn.execute(
                "SELECT COUNT(*) AS n FROM ai_usage WHERE business_date=? AND kind='digest' AND status IN ('reserved','ok','error','timeout','rejected_noncompliant')",
                (day,),
            ).fetchone()["n"])
        return {"used": total, "digest_used": digest, "limit": self.daily_limit, "digest_reserve": self.digest_reserve,
                "general_remaining": max(0, self.daily_limit - self.digest_reserve - (total - digest)),
                "digest_remaining": max(0, 1 - digest)}

    def status(self) -> dict[str, Any]:
        s = self._settings()
        u = self.usage_today()
        return {"enabled": s["enabled"], "paused": s["paused"], **u}

    # ---------- reservation ----------
    def reserve(self, *, kind: str, request_id: str | None = None, dedupe_key: str | None = None,
                model: str | None = None, prompt_chars: int = 0) -> str:
        """Atomically occupy one call slot. Returns request_id. Raises BudgetExceeded/Paused/DuplicateTrigger."""
        now = self.clock.now_iso()
        day = self.clock.today_cn()
        req_id = request_id or ("ai_" + uuid.uuid4().hex[:16])
        # 跨线程/跨连接：SQLite 写锁（BEGIN IMMEDIATE）串行化，忙时短重试；实例锁只保护同一连接不被同线程复用事务。
        with self.lock:
            import time as _time

            for attempt in range(6):
                s = self._settings()
                if s.get("paused"):
                    raise BudgetPaused("AI 已暂停")
                try:
                    self.conn.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as e:
                    if "locked" in str(e).lower() or "busy" in str(e).lower():
                        _time.sleep(0.02 * (attempt + 1))
                        continue
                    raise
                try:
                    # concurrent dedupe on request_id or dedupe_key
                    if dedupe_key:
                        dup = self.conn.execute(
                            "SELECT request_id, status FROM ai_usage WHERE dedupe_key=? AND status IN ('reserved','ok') AND business_date=?",
                            (dedupe_key, day),
                        ).fetchone()
                        if dup is not None:
                            raise DuplicateTrigger(f"duplicate:{dup['request_id']}")
                    if self.conn.execute("SELECT 1 FROM ai_usage WHERE request_id=?", (req_id,)).fetchone():
                        raise DuplicateTrigger(f"duplicate:{req_id}")
                    counted = self._used(day, for_digest=False)
                    if kind == "digest":
                        digest_used = int(self.conn.execute(
                            "SELECT COUNT(*) AS n FROM ai_usage WHERE business_date=? AND kind='digest' AND status IN ('reserved','ok','error','timeout','rejected_noncompliant')",
                            (day,),
                        ).fetchone()["n"])
                        if digest_used >= 1:
                            raise DuplicateTrigger("digest_already_used_today")
                        if counted >= self.daily_limit:
                            raise BudgetExceeded(f"daily_limit_reached:{self.daily_limit}")
                    else:
                        if counted >= self.daily_limit - self.digest_reserve:
                            raise BudgetExceeded(f"daily_limit_reached:reserve_for_digest")
                    self.conn.execute(
                        "INSERT INTO ai_usage(at, business_date, kind, model, status, prompt_chars, output_chars, note, dedupe_key, request_id) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (now, day, kind, model, "reserved", min(int(prompt_chars or 0), MAX_INPUT_CHARS), 0, None, dedupe_key, req_id),
                    )
                    self.conn.execute("COMMIT")
                    return req_id
                except BaseException:
                    try:
                        self.conn.execute("ROLLBACK")
                    except Exception:
                        pass
                    raise
            raise BudgetExceeded("database_busy:使用规则结论")

    def finalize(self, request_id: str, status: str, *, output_chars: int = 0, note: str | None = None) -> None:
        if status not in ("ok", "error", "timeout", "rejected_noncompliant"):
            raise ValueError("invalid finalize status")
        with self.lock:
            self.conn.execute(
                "UPDATE ai_usage SET status=?, output_chars=?, note=? WHERE request_id=? AND status='reserved'",
                (status, int(output_chars), (note or "")[:300] or None, request_id),
            )

    def recent_usage(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT at, business_date, kind, model, status, prompt_chars, output_chars, note, request_id FROM ai_usage ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
