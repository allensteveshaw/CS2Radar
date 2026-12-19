"""Worker G: AI 预算、降级、并发与去重。伪 transport，不联网，不读真实密钥。"""

from __future__ import annotations

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from cs2radar import config, db
from cs2radar.ai.budget import (
    COUNTED_STATUSES,
    DAILY_LIMIT,
    DIGEST_RESERVE,
    AIBudget,
    BudgetExceeded,
    DuplicateTrigger,
)
from cs2radar.ai.deepseek import AIResult, call_deepseek, call_with_budget
from cs2radar.clock import FixedClock

FAKE_KEY = "sk-FAKE-TEST-0000"
CLOCK_ISO = "2026-12-19T12:00:00Z"
COMPLIANT_TEXT = (
    "持仓估值覆盖完整，建议继续观察价格与求购深度，"
    "并在下一时段复核信号是否仍然成立。"
)
FALLBACK = "规则结论：继续观察，不构成交易指令。"


def _ok_body(text: str = COMPLIANT_TEXT) -> str:
    return json.dumps({"choices": [{"message": {"content": text}}]}, ensure_ascii=False)


class RecordingTransport:
    def __init__(self, handler):
        self.handler = handler
        self.calls = 0
        self.requests: list[tuple] = []
        self._lock = threading.Lock()

    def __call__(self, url, headers, body, timeout):
        with self._lock:
            self.calls += 1
            self.requests.append((url, dict(headers), body, timeout))
        return self.handler(url, headers, body, timeout)


def _ok_handler(url, headers, body, timeout):
    return 200, _ok_body()


def _boom_if_called(url, headers, body, timeout):
    raise AssertionError("transport must not be called")


def _open_db(tmp_path: Path, name: str = "ai.db"):
    path = tmp_path / name
    conn = db.init_db(path)
    return path, conn


def _budget(conn, clock=None) -> AIBudget:
    return AIBudget(conn, clock or FixedClock(CLOCK_ISO))


def _enable(budget: AIBudget) -> None:
    budget.set_enabled(True)


def _usage_count(conn) -> int:
    return int(conn.execute("SELECT COUNT(*) AS n FROM ai_usage").fetchone()["n"])


def _usage_rows(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT at, business_date, kind, model, status, prompt_chars, output_chars, note, dedupe_key, request_id FROM ai_usage ORDER BY id"
    ).fetchall()
    return [dict(r) for r in rows]


def _dump_has_secret(obj) -> bool:
    blob = json.dumps(obj, ensure_ascii=False, default=str)
    return FAKE_KEY in blob or f"Bearer {FAKE_KEY}" in blob


def test_default_disabled_does_not_reserve_or_call_transport(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    settings = budget.status()
    assert settings["enabled"] is False
    assert settings["paused"] is False
    transport = RecordingTransport(_boom_if_called)
    result = call_with_budget(
        budget,
        kind="analyze",
        prompt="请解释今日持仓风险",
        fallback_rules=FALLBACK,
        transport=transport,
    )
    assert isinstance(result, AIResult)
    assert result.ok is False
    assert result.mode == "rules"
    assert result.status == "disabled"
    assert result.content == FALLBACK
    assert transport.calls == 0
    assert _usage_count(conn) == 0


def test_enabled_without_key_is_not_configured(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.setattr(config, "dashscope_key", lambda: None)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)
    assert budget.status()["enabled"] is True
    transport = RecordingTransport(_boom_if_called)
    result = call_with_budget(
        budget,
        kind="analyze",
        prompt="请解释今日持仓风险",
        fallback_rules=FALLBACK,
        transport=transport,
    )
    assert result.ok is False
    assert result.mode == "rules"
    assert result.status == "not_configured"
    assert result.content == FALLBACK
    assert transport.calls == 0
    assert _usage_count(conn) == 0


def test_success_call_records_usage_without_leaking_key(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)
    transport = RecordingTransport(_ok_handler)
    prompt = "请根据脱敏指标解释今日持仓与风险，不要编造价格。"
    result = call_with_budget(
        budget,
        kind="analyze",
        prompt=prompt,
        fallback_rules=FALLBACK,
        request_id="req_ok_1",
        transport=transport,
    )
    assert result.ok is True
    assert result.mode == "ai"
    assert result.status == "ok"
    assert result.content == COMPLIANT_TEXT
    assert transport.calls == 1
    rows = _usage_rows(conn)
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "ok"
    assert row["kind"] == "analyze"
    assert row["prompt_chars"] <= 6000
    assert row["output_chars"] > 0
    assert row["request_id"] == "req_ok_1"
    assert not _dump_has_secret(result.__dict__)
    assert not _dump_has_secret(rows)
    assert not _dump_has_secret(budget.recent_usage())
    sent = json.loads(transport.requests[0][2].decode("utf-8"))
    assert FAKE_KEY not in json.dumps(sent, ensure_ascii=False)


def test_daily_limit_reserves_digest_slot(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)
    transport = RecordingTransport(_ok_handler)

    for i in range(19):
        res = call_with_budget(
            budget,
            kind="analyze",
            prompt=f"分析请求 {i} 的脱敏指标解释",
            fallback_rules=FALLBACK,
            request_id=f"analyze_{i}",
            transport=transport,
        )
        assert res.ok is True
        assert res.mode == "ai"

    assert _usage_count(conn) == 19
    assert transport.calls == 19

    rejected = call_with_budget(
        budget,
        kind="analyze",
        prompt="第 20 次一般调用应被预算拒绝",
        fallback_rules=FALLBACK,
        request_id="analyze_19",
        transport=transport,
    )
    assert rejected.ok is False
    assert rejected.mode == "rules"
    assert rejected.status == "budget"
    assert rejected.content == FALLBACK
    assert _usage_count(conn) == 19
    assert transport.calls == 19

    digest = call_with_budget(
        budget,
        kind="digest",
        prompt="生成今日脱敏日报解释",
        fallback_rules=FALLBACK,
        request_id="digest_1",
        dedupe_key="digest:2026-12-19",
        transport=transport,
    )
    assert digest.ok is True
    assert digest.mode == "ai"
    assert _usage_count(conn) == 20
    assert transport.calls == 20

    digest2 = call_with_budget(
        budget,
        kind="digest",
        prompt="同日第二次日报应被拒",
        fallback_rules=FALLBACK,
        request_id="digest_2",
        dedupe_key="digest:2026-12-19-b",
        transport=transport,
    )
    assert digest2.ok is False
    assert digest2.mode == "rules"
    assert digest2.status == "budget"
    assert digest2.content == FALLBACK
    assert _usage_count(conn) == 20
    assert transport.calls == 20

    extra = call_with_budget(
        budget,
        kind="analyze",
        prompt="第 21 次触发不得调用 transport",
        fallback_rules=FALLBACK,
        request_id="analyze_21",
        transport=transport,
    )
    assert extra.ok is False
    assert extra.status == "budget"
    assert extra.content == FALLBACK
    assert transport.calls <= 20
    assert transport.calls == 20
    assert _usage_count(conn) == 20


def test_concurrent_reserve_caps_at_nineteen(tmp_path):
    path, init_conn = _open_db(tmp_path, "concurrent.db")
    init_conn.close()
    clock = FixedClock(CLOCK_ISO)
    n_threads = 25
    barrier = threading.Barrier(n_threads)
    outcomes: list[str] = []
    escaped: list[BaseException] = []
    lock = threading.Lock()

    def worker(idx: int) -> None:
        conn = db.connect(path)
        try:
            budget = AIBudget(conn, clock)
            barrier.wait(timeout=30)
            try:
                budget.reserve(kind="analyze", request_id=f"conc_{idx}")
                with lock:
                    outcomes.append("ok")
            except BudgetExceeded:
                with lock:
                    outcomes.append("budget")
            except BaseException as exc:  # noqa: BLE001 — 记录逃逸异常，不弱化断言
                with lock:
                    escaped.append(exc)
                    outcomes.append(f"escaped:{type(exc).__name__}")
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=n_threads) as pool:
        futs = [pool.submit(worker, i) for i in range(n_threads)]
        for fut in as_completed(futs):
            fut.result()

    assert escaped == [], f"concurrent reserve escaped exceptions: {escaped!r}; outcomes={outcomes!r}"
    assert len(outcomes) == n_threads
    assert outcomes.count("ok") + outcomes.count("budget") == n_threads
    assert outcomes.count("ok") == 19
    assert outcomes.count("budget") == n_threads - 19

    conn = db.connect(path)
    try:
        reserved = int(
            conn.execute("SELECT COUNT(*) AS n FROM ai_usage WHERE status='reserved'").fetchone()["n"]
        )
        total = int(conn.execute("SELECT COUNT(*) AS n FROM ai_usage").fetchone()["n"])
        assert reserved == 19
        assert total == 19
        assert reserved <= DAILY_LIMIT - DIGEST_RESERVE
    finally:
        conn.close()


def test_concurrent_same_dedupe_key_only_one_wins(tmp_path):
    path, init_conn = _open_db(tmp_path, "dedupe.db")
    init_conn.close()
    clock = FixedClock(CLOCK_ISO)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    escaped: list[BaseException] = []
    lock = threading.Lock()

    def worker(idx: int) -> None:
        conn = db.connect(path)
        try:
            budget = AIBudget(conn, clock)
            barrier.wait(timeout=30)
            try:
                budget.reserve(kind="analyze", request_id=f"dup_{idx}", dedupe_key="same-trigger")
                with lock:
                    outcomes.append("ok")
            except DuplicateTrigger:
                with lock:
                    outcomes.append("dup")
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    escaped.append(exc)
                    outcomes.append(f"escaped:{type(exc).__name__}")
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert escaped == [], f"dedupe reserve escaped: {escaped!r}; outcomes={outcomes!r}"
    assert outcomes.count("ok") == 1
    assert outcomes.count("dup") == 1
    conn = db.connect(path)
    try:
        n = int(conn.execute("SELECT COUNT(*) AS n FROM ai_usage").fetchone()["n"])
        assert n == 1
    finally:
        conn.close()


def test_usage_persists_across_reconnect(tmp_path):
    path, conn = _open_db(tmp_path, "persist.db")
    clock = FixedClock(CLOCK_ISO)
    budget = AIBudget(conn, clock)
    for i in range(3):
        rid = budget.reserve(kind="analyze", request_id=f"persist_{i}")
        budget.finalize(rid, "ok", output_chars=24)
    snap = budget.usage_today()
    assert snap["used"] == 3
    assert snap["limit"] == 20
    assert snap["digest_reserve"] == 1
    conn.close()

    conn2 = db.connect(path)
    try:
        budget2 = AIBudget(conn2, clock)
        again = budget2.usage_today()
        assert again["used"] == 3
        assert again["limit"] == 20
        assert again["digest_reserve"] == 1
        assert again["digest_used"] == 0
    finally:
        conn2.close()


def test_pause_switch_blocks_without_counting(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)
    budget.set_paused(True)
    transport = RecordingTransport(_boom_if_called)
    paused = call_with_budget(
        budget,
        kind="analyze",
        prompt="暂停后不应调用",
        fallback_rules=FALLBACK,
        transport=transport,
    )
    assert paused.ok is False
    assert paused.mode == "rules"
    assert paused.status == "disabled"
    assert paused.content == FALLBACK
    assert transport.calls == 0
    assert _usage_count(conn) == 0

    budget.set_paused(False)
    transport_ok = RecordingTransport(_ok_handler)
    resumed = call_with_budget(
        budget,
        kind="analyze",
        prompt="恢复后应可调用",
        fallback_rules=FALLBACK,
        request_id="after_pause",
        transport=transport_ok,
    )
    assert resumed.ok is True
    assert resumed.mode == "ai"
    assert transport_ok.calls == 1
    assert _usage_count(conn) == 1


def test_timeout_falls_back_and_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)

    def timeout_handler(url, headers, body, timeout):
        raise TimeoutError("simulated timeout")

    transport = RecordingTransport(timeout_handler)
    result = call_with_budget(
        budget,
        kind="analyze",
        prompt="超时应降级为规则结论",
        fallback_rules=FALLBACK,
        request_id="timeout_1",
        transport=transport,
    )
    assert result.ok is False
    assert result.mode == "rules"
    assert result.status == "timeout"
    assert result.content == FALLBACK
    assert transport.calls == 1
    rows = _usage_rows(conn)
    assert len(rows) == 1
    assert rows[0]["status"] == "timeout"
    assert rows[0]["status"] in COUNTED_STATUSES
    assert budget.usage_today()["used"] == 1


def test_noncompliant_output_rejected_and_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)

    def bad_handler(url, headers, body, timeout):
        return 200, _ok_body("保证收益，必涨")

    transport = RecordingTransport(bad_handler)
    result = call_with_budget(
        budget,
        kind="analyze",
        prompt="不合规输出应被拒",
        fallback_rules=FALLBACK,
        request_id="bad_1",
        transport=transport,
    )
    assert result.ok is False
    assert result.mode == "rules"
    assert result.status == "rejected_noncompliant"
    assert result.content == FALLBACK
    rows = _usage_rows(conn)
    assert len(rows) == 1
    assert rows[0]["status"] == "rejected_noncompliant"
    assert budget.usage_today()["used"] == 1


def test_too_short_output_rejected_and_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)

    def short_handler(url, headers, body, timeout):
        return 200, _ok_body("太短")

    result = call_with_budget(
        budget,
        kind="analyze",
        prompt="过短输出应被拒",
        fallback_rules=FALLBACK,
        request_id="short_1",
        transport=RecordingTransport(short_handler),
    )
    assert result.ok is False
    assert result.mode == "rules"
    assert result.status == "rejected_noncompliant"
    assert _usage_rows(conn)[0]["status"] == "rejected_noncompliant"
    assert budget.usage_today()["used"] == 1


def test_unavailable_model_does_not_switch_model(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)
    expected_model = config.ai_model()

    def missing_model(url, headers, body, timeout):
        return 400, "model not found"

    transport = RecordingTransport(missing_model)
    result = call_with_budget(
        budget,
        kind="analyze",
        prompt="模型不可用应回退规则",
        fallback_rules=FALLBACK,
        request_id="model_1",
        transport=transport,
    )
    assert result.ok is False
    assert result.mode == "rules"
    assert result.status == "unavailable_model"
    assert result.content == FALLBACK
    assert transport.calls == 1
    payload = json.loads(transport.requests[0][2].decode("utf-8"))
    assert payload["model"] == expected_model
    assert payload["model"] == config.AI_MODEL_DEFAULT or payload["model"] == expected_model
    assert all(json.loads(req[2].decode("utf-8"))["model"] == expected_model for req in transport.requests)


def test_default_model_constant():
    assert config.AI_MODEL_DEFAULT == "deepseek-v4.1-flash-1214"



def _auth_handler(status_code: int):
    def handler(url, headers, body, timeout):
        return status_code, "unauthorized"

    return handler



def test_call_deepseek_401_hides_key(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    captured = {}

    def handler(url, headers, body, timeout):
        captured["authorization"] = headers.get("Authorization")
        return 401, "invalid api key"

    result = call_deepseek("请解释风险", transport=handler)
    assert result["ok"] is False
    assert result["status"] == "error"
    assert "鉴权" in (result.get("note") or "")
    assert FAKE_KEY not in (result.get("text") or "")
    assert FAKE_KEY not in (result.get("note") or "")
    assert captured["authorization"] == f"Bearer {FAKE_KEY}"


def test_call_deepseek_403_hides_key(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    captured = {}

    def handler(url, headers, body, timeout):
        captured["authorization"] = headers.get("Authorization")
        return 403, "forbidden"

    result = call_deepseek("请解释风险", transport=handler)
    assert result["ok"] is False
    assert result["status"] == "error"
    assert "鉴权" in (result.get("note") or "")
    assert FAKE_KEY not in (result.get("text") or "")
    assert FAKE_KEY not in (result.get("note") or "")
    assert captured["authorization"] == f"Bearer {FAKE_KEY}"


def test_long_prompt_truncated_and_max_tokens_capped(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    transport = RecordingTransport(_ok_handler)
    prompt = "脱" * 10000
    assert len(prompt) == 10000
    result = call_deepseek(prompt, transport=transport)
    assert result["ok"] is True
    payload = json.loads(transport.requests[0][2].decode("utf-8"))
    user_content = payload["messages"][1]["content"]
    assert len(user_content) <= 6000
    assert payload["max_tokens"] <= 700


def test_digest_same_dedupe_key_second_call_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", FAKE_KEY)
    _, conn = _open_db(tmp_path)
    budget = _budget(conn)
    _enable(budget)
    transport = RecordingTransport(_ok_handler)
    first = call_with_budget(
        budget,
        kind="digest",
        prompt="首次日报解释",
        fallback_rules=FALLBACK,
        dedupe_key="digest:2026-12-19",
        request_id="digest_same_1",
        transport=transport,
    )
    assert first.ok is True
    assert first.mode == "ai"
    assert _usage_count(conn) == 1
    assert transport.calls == 1

    second = call_with_budget(
        budget,
        kind="digest",
        prompt="同日同 key 再次触发",
        fallback_rules=FALLBACK,
        dedupe_key="digest:2026-12-19",
        request_id="digest_same_2",
        transport=transport,
    )
    assert second.ok is False
    assert second.mode == "rules"
    assert second.status == "budget"
    assert second.content == FALLBACK
    assert _usage_count(conn) == 1
    assert transport.calls == 1
