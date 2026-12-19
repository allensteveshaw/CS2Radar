"""Worker G: 通知去重/冷却/重启与日报补发幂等。固定时钟，临时库，不联网。"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from cs2radar import db
from cs2radar.ai.budget import AIBudget
from cs2radar.ai.deepseek import call_with_budget
from cs2radar.clock import FixedClock, to_iso
from cs2radar.notify.digest import DigestService, build_rules_digest, redact_metrics
from cs2radar.notify.rules import NotificationService

FAKE_KEY = "sk-FAKE-TEST-0000"
SUBJECT = "AK-47 | Redline (Field-Tested)"
COMPLIANT_TEXT = (
    "今日持仓估值与大盘变化已按脱敏指标解释，建议复核风险信号，"
    "并在下一交易时段再次确认覆盖率。"
)


def _open(tmp_path: Path, name: str = "notify.db"):
    path = tmp_path / name
    conn = db.init_db(path)
    return path, conn


def _signal(**overrides):
    base = {
        "id": "sig_1",
        "signal_type": "relative_strength",
        "direction": "hold",
        "subject": SUBJECT,
        "holdings_relation": "holding",
        "trigger_text": "20 日相对大盘偏强",
        "metrics": {"excess": 0.06},
        "counter_evidence": ["样本有限"],
        "risks": ["深度未知"],
        "rule_version": "signals-v1",
        "confidence": "medium",
        "degraded": False,
        "as_of": "2026-12-19T04:00:00Z",
    }
    base.update(overrides)
    return base


def _svc(conn, clock) -> NotificationService:
    return NotificationService(conn, clock)


def _count_notes(conn) -> int:
    return int(conn.execute("SELECT COUNT(*) AS n FROM notifications").fetchone()["n"])


def _summary(**overrides):
    data = {
        "business_date": "2026-12-19",
        "as_of": "2026-12-19T12:00:00Z",
        "freshness": {"status": "live", "quote_latest_at": "2026-12-19T11:50:00Z", "last_sync_at": "2026-12-19T11:55:00Z"},
        "holdings": {
            "count": 2,
            "quantity": 3,
            "priced_quantity": 3,
            "cost_known_cents": 120000,
            "cost_coverage": 1.0,
            "tracking_pnl_cents": 1500,
            "tracking_base_coverage": 1.0,
        },
        "valuation": {"median": {"value_cents": 155000}},
        "quick_sale": {"total_cents": 140000, "known_quantity": 3, "restricted_quantity": 0},
        "today": {
            "market_change_cents": 5000,
            "market_return": 0.05,
            "inflow_cents": 0,
            "outflow_cents": 0,
            "excess_return": 0.01,
            "reasons": [],
        },
        "index": {"value": 1234.5, "change_pct": 0.01},
        "signals": [
            {
                "signal_type": "relative_strength",
                "direction": "hold",
                "subject": SUBJECT,
                "trigger_text": "相对偏强",
                "risks": ["深度未知"],
                "counter_evidence": [],
                "degraded": False,
                "confidence": "medium",
                "rule_version": "signals-v1",
                "item_id": "SHOULD_NOT_LEAK",
                "asset_id": "000123",
            }
        ],
        "account": "secret-account",
        "asset_id": "000123",
        "item_id": "loc_abc",
        "api_key": "sk-FAKE-TEST-0000",
        "token": "tok-secret",
        "steam_id": ("7656119" + "0" * 9 + "0"),
    }
    data.update(overrides)
    return data


def _ok_transport(url, headers, body, timeout):
    payload = {"choices": [{"message": {"content": COMPLIANT_TEXT}}]}
    return 200, json.dumps(payload, ensure_ascii=False)


def test_first_trim_creates_escalation(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    created = _svc(conn, clock).process_signals([_signal(direction="trim")])
    assert len(created) == 1
    assert created[0]["kind"] == "escalation"
    assert "首次" in created[0]["title"]
    assert created[0]["direction"] == "trim"


def test_first_sell_and_avoid_default_are_escalations(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    sell = svc.process_signals([_signal(direction="sell", signal_type="breakout_persistence")])
    avoid = svc.process_signals([_signal(direction="avoid_default", signal_type="low_percentile_reversal")])
    assert len(sell) == 1 and sell[0]["kind"] == "escalation" and "首次" in sell[0]["title"]
    assert len(avoid) == 1 and avoid[0]["kind"] == "escalation" and "首次" in avoid[0]["title"]


def test_first_hold_and_accumulate_create_signal(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    hold = svc.process_signals([_signal(direction="hold")])
    acc = svc.process_signals([_signal(direction="accumulate", signal_type="low_percentile_reversal")])
    assert len(hold) == 1
    assert hold[0]["kind"] == "signal"
    assert "首次" in hold[0]["title"]
    assert len(acc) == 1
    assert acc[0]["kind"] == "signal"
    assert "首次" in acc[0]["title"]


def test_first_observe_creates_nothing(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    created = _svc(conn, clock).process_signals([_signal(direction="observe")])
    assert created == []
    assert _count_notes(conn) == 0


def test_degraded_signal_creates_nothing(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    created = _svc(conn, clock).process_signals([_signal(direction="trim", degraded=True)])
    assert created == []
    assert _count_notes(conn) == 0


def test_stale_fresh_false_creates_nothing(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    created = _svc(conn, clock).process_signals([_signal(direction="trim")], fresh=False)
    assert created == []
    assert _count_notes(conn) == 0


def test_same_direction_repeat_does_not_renotify(tmp_path):
    """同一 signal_type 再次同 direction：_first_event 在 pd==cd 时返回 None，不重复通知。"""
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    first = svc.process_signals([_signal(direction="hold")])
    assert len(first) == 1
    clock.advance(minutes=10)
    second = svc.process_signals([_signal(direction="hold")])
    assert second == []
    assert _count_notes(conn) == 1


def test_direction_reversal_hold_to_trim_notifies(tmp_path):
    """hold → 30 分钟后 trim：方向反转，_first_event 标为 escalation，应创建通知。"""
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    first = svc.process_signals([_signal(direction="hold")])
    assert len(first) == 1
    clock.advance(minutes=30)
    reversed_ = svc.process_signals([_signal(direction="trim")])
    assert len(reversed_) == 1
    assert reversed_[0]["direction"] == "trim"
    assert reversed_[0]["kind"] == "escalation"
    assert _count_notes(conn) == 2


def test_cooldown_same_subject_same_direction_within_60_minutes(tmp_path):
    """冷却按 subject+direction，不按 signal_type。

    路径：t=0 首次 hold（非 escalation）通知；
    t=10 另一 signal_type 同 subject 同 direction=hold，属首次关注信号但冷却未满 60 分钟，应抑制。
    """
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    first = svc.process_signals([_signal(direction="hold", signal_type="relative_strength")])
    assert len(first) == 1
    clock.advance(minutes=10)
    other = svc.process_signals([_signal(direction="hold", signal_type="low_percentile_reversal")])
    assert other == []
    assert _count_notes(conn) == 1


def test_jitter_second_trim_within_60_minutes_is_suppressed(tmp_path):
    """契约：同品种同方向默认冷却 60 分钟；风险升级才可突破。

    抖动路径 hold→trim→hold→trim（均在 60 分钟内）：
    - 第一次 trim 是方向反转/风险升级，允许通知；
    - 第二次同 direction 的 trim 不是 trim→sell 这类不利加深，应被冷却抑制。
    若实现把每次 hold→trim 都标成 escalation 从而绕过冷却，本断言会失败并保留。
    """
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    assert len(svc.process_signals([_signal(direction="hold")])) == 1
    clock.advance(minutes=10)
    first_trim = svc.process_signals([_signal(direction="trim")])
    assert len(first_trim) == 1
    clock.advance(minutes=10)
    back_hold = svc.process_signals([_signal(direction="hold")])
    # hold 回到关注方向：距上次 hold 通知仅 20 分钟，非升级，应被冷却抑制。
    assert back_hold == []
    clock.advance(minutes=10)
    second_trim = svc.process_signals([_signal(direction="trim")])
    assert second_trim == []
    trim_notes = conn.execute(
        "SELECT COUNT(*) AS n FROM notifications WHERE subject=? AND direction='trim'",
        (SUBJECT,),
    ).fetchone()["n"]
    assert int(trim_notes) == 1


def test_same_direction_can_notify_again_after_60_minutes(tmp_path):
    """冷却满 60 分钟后，再次出现可通知事件应允许。

    路径：hold 通知 → trim 升级通知 → 立即回 hold（冷却抑制）
    → 61 分钟后再到 trim（方向变化）→ 再回 hold。
    此时距上一次 hold 通知已超过 60 分钟，应再次通知。
    """
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    assert len(svc.process_signals([_signal(direction="hold")])) == 1
    clock.advance(minutes=10)
    assert len(svc.process_signals([_signal(direction="trim")])) == 1
    clock.advance(minutes=5)
    assert svc.process_signals([_signal(direction="hold")]) == []
    clock.advance(minutes=61)
    assert len(svc.process_signals([_signal(direction="trim")])) == 1
    clock.advance(minutes=1)
    again = svc.process_signals([_signal(direction="hold")])
    assert len(again) == 1
    assert again[0]["direction"] == "hold"


def test_risk_escalation_bypasses_cooldown(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:05:00Z")
    five_min_ago = "2026-12-19T04:00:00Z"
    conn.execute(
        "INSERT INTO notifications(id, created_at, kind, subject, direction, title, body, evidence_json, dedupe_key) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (
            "ntf_old_sell",
            five_min_ago,
            "escalation",
            SUBJECT,
            "sell",
            "历史卖出关注",
            "old",
            "{}",
            "old-sell-dedupe",
        ),
    )
    conn.execute(
        "INSERT INTO sync_state(key, value_json) VALUES (?,?)",
        (
            f"notify_state:{SUBJECT}:relative_strength",
            json.dumps({"direction": "trim", "at": five_min_ago}, ensure_ascii=False),
        ),
    )
    created = _svc(conn, clock).process_signals([_signal(direction="sell")])
    assert len(created) == 1
    assert created[0]["kind"] == "escalation"
    assert created[0]["direction"] == "sell"
    assert _count_notes(conn) == 2


def test_restart_same_direction_does_not_renotify(tmp_path):
    path, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    first = _svc(conn, clock).process_signals([_signal(direction="trim")])
    assert len(first) == 1
    conn.close()

    conn2 = db.connect(path)
    try:
        clock.advance(minutes=5)
        again = NotificationService(conn2, clock).process_signals([_signal(direction="trim")])
        assert again == []
        assert _count_notes(conn2) == 1
        state = json.loads(
            conn2.execute(
                "SELECT value_json FROM sync_state WHERE key=?",
                (f"notify_state:{SUBJECT}:relative_strength",),
            ).fetchone()["value_json"]
        )
        assert state["direction"] == "trim"
    finally:
        conn2.close()


def test_list_mark_read_and_unread_count(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    created = svc.process_signals(
        [
            _signal(direction="hold", signal_type="relative_strength"),
            _signal(direction="accumulate", signal_type="low_percentile_reversal", subject="AWP | Asiimov (Field-Tested)"),
        ]
    )
    assert len(created) == 2
    unread = svc.list(unread_only=True)
    assert len(unread) == 2
    assert svc.unread_count() == 2
    nid = created[0]["id"]
    assert svc.mark_read(nid) is True
    assert svc.mark_read(nid) is False
    assert svc.unread_count() == 1
    assert len(svc.list(unread_only=True)) == 1
    assert svc.mark_read("ntf_does_not_exist") is False
    marked = svc.mark_all_read()
    assert marked == 1
    assert svc.unread_count() == 0
    assert svc.list(unread_only=True) == []
    assert len(svc.list(unread_only=False)) == 2


def test_duplicate_process_same_signal_does_not_create_two(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T04:00:00Z")
    svc = _svc(conn, clock)
    sig = _signal(direction="trim")
    first = svc.process_signals([sig])
    second = svc.process_signals([sig])
    assert len(first) == 1
    assert second == []
    assert _count_notes(conn) == 1


def test_concurrent_process_same_signal_does_not_duplicate(tmp_path):
    path, init_conn = _open(tmp_path, "notify_conc.db")
    init_conn.close()
    clock = FixedClock("2026-12-19T04:00:00Z")
    barrier = threading.Barrier(2)
    created_counts: list[int] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        conn = db.connect(path)
        try:
            svc = NotificationService(conn, clock)
            barrier.wait(timeout=30)
            created = svc.process_signals([_signal(direction="trim")])
            with lock:
                created_counts.append(len(created))
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert errors == [], f"concurrent notify errors: {errors!r}"
    conn = db.connect(path)
    try:
        assert _count_notes(conn) == 1
        assert sum(created_counts) == 1
    finally:
        conn.close()


def test_generate_rules_digest_redacts_and_is_idempotent(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T12:00:00Z")
    svc = DigestService(conn, clock)
    summary = _summary()
    row = svc.generate(summary, "2026-12-19", allow_ai=False)
    assert row["mode"] == "rules"
    assert row["replayed"] is False
    assert "规则日报" in row["content"]
    blob = json.dumps(row.get("summary"), ensure_ascii=False)
    for key in ("account", "asset_id", "item_id", "api_key", "token", "steam_id"):
        assert key not in (row.get("summary") or {})
        assert f'"{key}"' not in blob
    assert FAKE_KEY not in blob
    assert FAKE_KEY not in row["content"]
    signals = (row.get("summary") or {}).get("signals") or []
    assert len(signals) <= 8
    allowed = {
        "signal_type",
        "direction",
        "subject",
        "trigger_text",
        "risks",
        "counter_evidence",
        "degraded",
        "confidence",
        "rule_version",
    }
    for item in signals:
        assert set(item) <= allowed
        assert "item_id" not in item
        assert "asset_id" not in item
    assert "copyable_summary" in row
    copyable = row["copyable_summary"]
    assert isinstance(copyable, str) and copyable
    for leak in ("account", "asset_id", "item_id", "api_key", "token", FAKE_KEY, "secret-account"):
        assert leak not in copyable

    created_at = row["created_at"]
    content = row["content"]
    replay = svc.generate(summary, "2026-12-19", allow_ai=False)
    assert replay["replayed"] is True
    assert replay["content"] == content
    assert replay["created_at"] == created_at
    n = int(conn.execute("SELECT COUNT(*) AS n FROM reports").fetchone()["n"])
    assert n == 1


def test_redact_metrics_whitelist_and_signal_cap():
    signals = []
    for i in range(10):
        signals.append(
            {
                "signal_type": "relative_strength",
                "direction": "hold",
                "subject": f"item-{i}",
                "trigger_text": "t",
                "risks": [],
                "counter_evidence": [],
                "degraded": False,
                "confidence": "low",
                "rule_version": "signals-v1",
                "item_id": f"id-{i}",
                "metrics": {"x": 1},
            }
        )
    raw = _summary(signals=signals)
    safe = redact_metrics(raw)
    for key in ("business_date", "holdings", "valuation", "quick_sale", "today", "index", "signals"):
        assert key in safe
    for key in ("account", "steam_id", "asset_id", "item_id", "api_key", "token"):
        assert key not in safe
    assert len(safe["signals"]) == 8
    allowed = {
        "signal_type",
        "direction",
        "subject",
        "trigger_text",
        "risks",
        "counter_evidence",
        "degraded",
        "confidence",
        "rule_version",
    }
    for item in safe["signals"]:
        assert set(item) <= allowed


def test_build_rules_digest_none_is_unknown_not_zero():
    text = build_rules_digest(
        {
            "business_date": "2026-12-19",
            "holdings": {
                "count": 1,
                "quantity": 1,
                "priced_quantity": 0,
                "cost_known_cents": None,
                "cost_coverage": None,
                "tracking_pnl_cents": None,
                "tracking_base_coverage": None,
            },
            "valuation": {"median": {"value_cents": None}},
            "quick_sale": {"total_cents": None, "known_quantity": 0, "restricted_quantity": 1},
            "today": {
                "market_change_cents": None,
                "market_return": None,
                "inflow_cents": None,
                "outflow_cents": None,
                "excess_return": None,
                "reasons": ["no_baseline"],
            },
            "index": {"value": None, "change_pct": None},
            "signals": [],
            "freshness": {},
        }
    )
    assert "暂无数据" in text
    assert "不可算" in text
    assert "¥0.00" not in text
    assert "行情收益 0" not in text
    assert "+0.00%" not in text


def test_scheduled_digest_before_and_after_20(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T11:59:00Z")  # 北京 19:59
    svc = DigestService(conn, clock)
    provider = lambda: _summary()
    assert svc.maybe_generate_scheduled(provider) is None
    assert svc.get_report("2026-12-19") is None

    clock.set("2026-12-19T12:00:00Z")  # 北京 20:00
    first = svc.maybe_generate_scheduled(provider)
    assert first is not None
    assert first["business_date"] == "2026-12-19"
    assert first["replayed"] is False

    clock.set("2026-12-19T12:30:00Z")  # 北京 20:30
    again = svc.maybe_generate_scheduled(provider)
    assert again is None
    n = int(conn.execute("SELECT COUNT(*) AS n FROM reports WHERE business_date='2026-12-19'").fetchone()["n"])
    assert n == 1

    clock.set("2026-12-20T12:00:00Z")  # 次日北京 20:00
    nxt = svc.maybe_generate_scheduled(lambda: _summary(business_date="2026-12-20"))
    assert nxt is not None
    assert nxt["business_date"] == "2026-12-20"
    assert svc.get_report("2026-12-19") is not None
    assert svc.get_report("2026-12-20") is not None


def test_downtime_only_fills_latest_business_date(tmp_path):
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T12:05:00Z")  # 北京 20:05
    conn.execute(
        "INSERT INTO reports(id, business_date, kind, mode, content, summary_json, created_at) VALUES (?,?,?,?,?,?,?)",
        ("rpt_2026-12-17", "2026-12-17", "daily", "rules", "old", "{}", "2026-12-17T12:00:00Z"),
    )
    svc = DigestService(conn, clock)
    row = svc.maybe_generate_scheduled(lambda: _summary())
    assert row is not None
    assert row["business_date"] == "2026-12-19"
    dates = [r["business_date"] for r in conn.execute("SELECT business_date FROM reports ORDER BY business_date").fetchall()]
    assert dates == ["2026-12-17", "2026-12-19"]
    assert svc.get_report("2026-12-18") is None


def test_digest_ai_mode_uses_budget_and_includes_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open(tmp_path)
    clock = FixedClock("2026-12-19T12:00:00Z")
    budget = AIBudget(conn, clock)
    budget.set_enabled(True)

    def budget_factory():
        return budget

    def ai_caller(b, **kwargs):
        kwargs["transport"] = _ok_transport
        return call_with_budget(b, **kwargs)

    svc = DigestService(conn, clock, budget_factory=budget_factory, ai_caller=ai_caller)
    row = svc.generate(_summary(), "2026-12-19", allow_ai=True)
    assert row["mode"] == "ai"
    assert COMPLIANT_TEXT in row["content"]
    assert "规则日报" in row["content"] or "规则版完整日报" in row["content"]
    usage = budget.usage_today()
    assert usage["used"] == 1
    assert usage["digest_used"] == 1
    kind = conn.execute("SELECT kind, status FROM ai_usage").fetchone()
    assert kind["kind"] == "digest"
    assert kind["status"] == "ok"
    assert FAKE_KEY not in row["content"]
    assert FAKE_KEY not in json.dumps(row.get("summary"), ensure_ascii=False)
