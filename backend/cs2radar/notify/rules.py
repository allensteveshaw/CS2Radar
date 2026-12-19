"""Notification rules: first important event, direction reversal, risk escalation.

- Same subject + same direction default cooldown 60 minutes; risk escalation bypasses cooldown.
- Persisted dense keys survive restart (no duplicate re-notify).
- Stale data / degraded signals never trigger notifications (stop repeated reminders when expired).
"""
from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

from ..clock import Clock, parse_iso, to_iso

COOLDOWN_MINUTES = 60
RISK_DIRECTIONS = {"trim", "sell", "avoid_default"}
OPPOSITE = {"hold": "trim", "trim": "hold", "accumulate": "trim", "avoid_default": "hold", "buy": "trim"}
_RISK_ORDER = {"trim": 1, "sell": 2, "avoid_default": 2}


def _first_event(prev: dict[str, Any] | None, cur: dict[str, Any]) -> tuple[str, bool] | None:
    """Return (title, is_escalation) if cur is notifiable relative to prev state."""
    if prev is None:
        d = cur.get("direction")
        if d in ("trim", "sell", "avoid_default"):
            return ("风险提示：首次出现不利信号", True)
        if d in ("accumulate", "buy", "hold"):
            return ("机会提示：首次出现关注信号", False)
        return None
    pd = prev.get("direction")
    cd = cur.get("direction")
    if pd == cd:
        return None
    # direction reversal
    if pd in ("hold", "accumulate", "buy") and cd in RISK_DIRECTIONS:
        return ("方向反转：由关注转为风险，风险升级", True)
    if pd in RISK_DIRECTIONS and cd in ("hold", "accumulate", "buy"):
        return ("方向反转：由风险转为关注", False)
    if cd in RISK_DIRECTIONS and cd != pd:
        # risk escalation within risk directions (trim→sell→avoid)
        order = {"trim": 1, "sell": 2, "avoid_default": 2}
        if order.get(cd, 0) > order.get(pd, 0):
            return ("风险升级：不利程度加深", True)
    if cd in ("observe",) and pd in RISK_DIRECTIONS:
        return None
    if cd in ("accumulate", "buy", "hold"):
        return ("方向反转：转为关注", False)
    return None


class NotificationService:
    def __init__(self, conn_factory, clock: Clock, *, cooldown_minutes: int = COOLDOWN_MINUTES):
        self.conn_factory = conn_factory  # callable returning sqlite3.Connection (or Database)
        self.clock = clock
        self.cooldown_minutes = cooldown_minutes

    def _conn(self):
        c = self.conn_factory
        return c.conn if hasattr(c, "conn") else c

    def _get_state(self, conn, key: str) -> Any:
        row = conn.execute("SELECT value_json FROM sync_state WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["value_json"])
        except Exception:
            return None

    def _set_state(self, conn, key: str, value: Any) -> None:
        conn.execute(
            "INSERT INTO sync_state(key, value_json) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def process_signals(self, signals: list[dict[str, Any]], *, fresh: bool = True) -> list[dict[str, Any]]:
        """Create notifications for newly triggered/reversed/escalated signals. Returns created rows."""
        if not fresh:
            return []  # 数据陈旧：停止强建议与重复提醒
        conn = self._conn()
        now = self.clock.now_utc()
        now_iso = to_iso(now)
        created: list[dict[str, Any]] = []
        conn.execute("BEGIN IMMEDIATE")
        try:
            for s in signals:
                if s.get("degraded"):
                    continue
                subject = s.get("subject")
                stype = s.get("signal_type")
                direction = s.get("direction")
                if not subject or direction == "observe":
                    continue
                state_key = f"notify_state:{subject}:{stype}"
                prev = self._get_state(conn, state_key)
                prev_dir = prev.get("direction") if isinstance(prev, dict) else None
                seen_risk = set((prev.get("risk_dirs_seen") or []) if isinstance(prev, dict) else [])
                pending_dir = prev.get("pending") if isinstance(prev, dict) else None
                # 冷却期内被抑制的方向（pending）在冷却满后再次出现，视为方向反转事件处理。
                pend_prev = {**prev, "direction": pending_dir, "pending": None} if (isinstance(prev, dict) and pending_dir) else None
                ev = _first_event(prev, s)
                if ev is None and pend_prev is not None:
                    ev = _first_event(pend_prev, s)
                if ev is None:
                    if prev_dir != direction:
                        self._set_state(conn, state_key, {"direction": direction, "at": now_iso, "risk_dirs_seen": sorted(seen_risk)})
                    continue
                if prev is not None and isinstance(prev, dict) and prev.get("pending") == direction and ev is not None and isinstance(pend_prev, dict):
                    prev = pend_prev
                    prev_dir = prev.get("direction")
                title, escalation = ev
                # 冷却：同 subject + 同 direction 60 分钟（持久化在 notifications 表）。
                # 升级绕过冷却仅限「该 direction 在本信号类型中首次出现的风险方向」（首次风险或更严重的新风险档位），
                # 方向抖动回到已出现过的风险方向仍受冷却约束。
                prev_dir_for_order = prev_dir if prev_dir != direction else pending_dir
                is_new_risk_tier = direction in RISK_DIRECTIONS and direction not in seen_risk and (
                    prev_dir_for_order is None or prev_dir_for_order not in RISK_DIRECTIONS or _RISK_ORDER.get(direction, 0) > _RISK_ORDER.get(prev_dir_for_order, 0)
                )
                last = conn.execute(
                    "SELECT created_at FROM notifications WHERE subject=? AND direction=? ORDER BY created_at DESC LIMIT 1",
                    (subject, direction),
                ).fetchone()
                if last is not None and not is_new_risk_tier:
                    try:
                        last_at = parse_iso(last["created_at"])
                        if now - last_at < timedelta(minutes=self.cooldown_minutes):
                            # 冷却期内不通知：保留上一次方向状态，避免抖动改写基线；
                            # 但在状态中记下“待释放方向”，同方向信号持续观测超过冷却窗口后仍可再次提醒。
                            self._set_state(conn, state_key, {"direction": prev_dir or direction, "at": prev.get("at") if isinstance(prev, dict) else now_iso,
                                                              "risk_dirs_seen": sorted(seen_risk), "pending": direction})
                            continue
                    except Exception:
                        pass
                if direction in RISK_DIRECTIONS:
                    seen_risk.add(direction)
                self._set_state(conn, state_key, {"direction": direction, "at": now_iso, "risk_dirs_seen": sorted(seen_risk)})
                nid = "ntf_" + uuid.uuid4().hex[:14]
                dedupe = f"{subject}|{stype}|{direction}|{now_iso[:16]}|{nid}"
                body = s.get("trigger_text", "")
                evidence = {
                    "signal_id": s.get("id"),
                    "signal_type": stype,
                    "rule_version": s.get("rule_version"),
                    "metrics": s.get("metrics"),
                    "counter_evidence": s.get("counter_evidence"),
                    "risks": s.get("risks"),
                    "relation": s.get("holdings_relation"),
                }
                cur = conn.execute(
                    "INSERT OR IGNORE INTO notifications(id, created_at, kind, subject, direction, title, body, evidence_json, dedupe_key) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (nid, now_iso, "escalation" if escalation else "signal", subject, direction, title, body,
                     json.dumps(evidence, ensure_ascii=False), dedupe),
                )
                if cur.rowcount:
                    created.append({"id": nid, "created_at": now_iso, "kind": "escalation" if escalation else "signal",
                                    "subject": subject, "direction": direction, "title": title, "body": body,
                                    "evidence": evidence, "read_at": None})
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        return created

    def list(self, *, unread_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        conn = self._conn()
        sql = "SELECT id, created_at, kind, subject, direction, title, body, evidence_json, read_at, notified_browser FROM notifications"
        if unread_only:
            sql += " WHERE read_at IS NULL"
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        rows = conn.execute(sql, (max(1, min(500, limit)),)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["evidence"] = json.loads(d.pop("evidence_json") or "null")
            except Exception:
                d["evidence"] = None
            d["notified_browser"] = bool(d["notified_browser"])
            out.append(d)
        return out

    def mark_read(self, nid: str) -> bool:
        conn = self._conn()
        cur = conn.execute("UPDATE notifications SET read_at=? WHERE id=? AND read_at IS NULL", (self.clock.now_iso(), nid))
        return cur.rowcount > 0

    def mark_all_read(self) -> int:
        conn = self._conn()
        cur = conn.execute("UPDATE notifications SET read_at=? WHERE read_at IS NULL", (self.clock.now_iso(),))
        return cur.rowcount

    def mark_browser_notified(self, ids: list[str]) -> int:
        conn = self._conn()
        n = 0
        for i in ids:
            cur = conn.execute("UPDATE notifications SET notified_browser=1 WHERE id=?", (i,))
            n += cur.rowcount
        return n

    def unread_count(self) -> int:
        conn = self._conn()
        return int(conn.execute("SELECT COUNT(*) AS n FROM notifications WHERE read_at IS NULL").fetchone()["n"])
