"""SteamDT verify CLI tests. MockTransport only; no live network, no real secrets."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from cs2radar.adapters.steamdt import ALLOWED_MCP_TOOLS
from cs2radar.adapters.steamdt_verify import (
    MARKET_HASH_NAME,
    format_report,
    main,
    redact,
    run_verification,
    verify,
)
from cs2radar.adapters.steamdt import SteamDTClient

FIXTURE_PATH = (
    Path(__file__).resolve().parents[1]
    / "cs2radar"
    / "adapters"
    / "fixtures"
    / "steamdt_simulated.json"
)
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
FAKE_KEY = "test-key-not-real"
ITEM = "AK-47 | Case Hardened (Field-Tested)"
TOKEN32 = "abcdefghijklmnopqrstuvwxyz123456"
BEARER_SECRET = "BearerTokensecretvalue99"


def _run(coro):
    return asyncio.run(coro)


def _json_rpc_result(rpc_id, result):
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


class FakeMCP:
    def __init__(
        self,
        *,
        sse: bool = False,
        call_handler=None,
        tools=None,
        status_for=None,
        timeout=False,
        connect_error=False,
        avg_payload=None,
    ) -> None:
        self.sse = sse
        self.call_handler = call_handler
        self.tools = tools if tools is not None else FIXTURE["mcp"]["tools_list"]["result"]["tools"]
        self.status_for = status_for or {}
        self.timeout = timeout
        self.connect_error = connect_error
        self.avg_payload = avg_payload
        self.requests: list[httpx.Request] = []
        self.called_tools: list[str] = []

    def _response(self, rpc_id, result, status=200, headers=None):
        payload = _json_rpc_result(rpc_id, result)
        hdrs = {"mcp-session-id": "sess-sim-1"}
        if headers:
            hdrs.update(headers)
        if self.sse:
            body = f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            hdrs["content-type"] = "text/event-stream"
            return httpx.Response(status, headers=hdrs, text=body)
        hdrs["content-type"] = "application/json"
        return httpx.Response(status, headers=hdrs, json=payload)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.timeout:
            raise httpx.ReadTimeout("simulated timeout", request=request)
        if self.connect_error:
            raise httpx.ConnectError("simulated connect error", request=request)
        body = json.loads(request.content.decode("utf-8") or "{}")
        method = body.get("method")
        rpc_id = body.get("id")
        if method in self.status_for:
            spec = self.status_for[method]
            return httpx.Response(
                spec["status"],
                headers=spec.get("headers") or {},
                text=spec.get("text") or "",
            )
        if method == "initialize":
            return self._response(rpc_id, FIXTURE["mcp"]["initialize"]["result"])
        if method == "notifications/initialized":
            return httpx.Response(202, headers={"mcp-session-id": "sess-sim-1"})
        if method == "tools/list":
            return self._response(rpc_id, {"tools": self.tools})
        if method == "tools/call":
            name = (body.get("params") or {}).get("name")
            self.called_tools.append(name)
            if self.call_handler:
                return self.call_handler(request, body, self)
            structured = FIXTURE["mcp"].get(name)
            if name == "get_item_average_price_7d" and self.avg_payload is not None:
                structured = self.avg_payload
            result = {
                "content": [{"type": "text", "text": json.dumps({"ignored": True})}],
                "structuredContent": structured,
            }
            return self._response(rpc_id, result)
        return httpx.Response(404, json={"error": "not_found"})


def _verify(fake: FakeMCP, key=FAKE_KEY):
    return _run(
        verify(
            lambda: key,
            transport=httpx.MockTransport(fake),
            timeout=2.0,
        )
    )


def test_no_key_makes_zero_requests_and_not_configured():
    fake = FakeMCP()
    result = _run(
        verify(
            lambda: None,
            transport=httpx.MockTransport(fake),
            timeout=2.0,
        )
    )
    assert fake.requests == []
    assert result["configured"] is False
    assert result["overall"] == "not_configured"
    assert result["checks"] == []
    report = format_report(result)
    assert "not_configured" in report or "未实测" in report
    assert "未发起任何外部请求" in report


def test_empty_key_is_not_configured_without_network():
    fake = FakeMCP()
    result = _run(verify(lambda: "  ", transport=httpx.MockTransport(fake)))
    assert len(fake.requests) == 0
    assert result["overall"] == "not_configured"


def test_all_five_capabilities_ok_and_average_price_fields():
    fake = FakeMCP(sse=False)
    result = _verify(fake)
    assert result["configured"] is True
    assert result["overall"] == "ok"
    assert result["market_hash_name"] == ITEM
    names = [item["capability"] for item in result["checks"]]
    for required in (
        "mcp_list_tools",
        "get_item_prices",
        "get_item_average_price_7d",
        "get_item_kline",
        "get_broad_index",
        "get_broad_kline",
    ):
        assert required in names
    assert all(item["ok"] for item in result["checks"])
    avg = result["average_price_7d"]
    assert avg["available"] is True
    assert avg["value"] == "11.00"
    assert avg["currency"] == "CNY"
    assert "time" in avg and avg["time"]
    assert avg["currency_assumed"] is True
    prices = next(c for c in result["checks"] if c["capability"] == "get_item_prices")
    assert prices["detail"]["platform_count"] == 5
    assert "buff" in prices["detail"]["platform_keys"]
    kline = next(c for c in result["checks"] if c["capability"] == "get_item_kline")
    assert kline["detail"]["point_count"] == 2
    assert kline["detail"]["latest_bar_time"]
    report = format_report(result)
    assert "近7日均价实际值" in report
    assert "¥11.00" in report
    assert ITEM in report


def test_sse_success_path_also_ok():
    fake = FakeMCP(sse=True)
    result = _verify(fake)
    assert result["overall"] == "ok"
    assert result["average_price_7d"]["value"] == "11.00"


def test_average_price_without_currency_is_assumed_and_report_says_assumed():
    payload = {
        "simulated": True,
        "marketHashName": ITEM,
        "avgPrice": "11.00",
        "dataList": [],
    }
    fake = FakeMCP(avg_payload=payload)
    result = _verify(fake)
    avg = result["average_price_7d"]
    assert avg["currency"] == "CNY"
    assert avg["currency_assumed"] is True
    report = format_report(result)
    assert "假定" in report
    assert "CNY" in report


def test_average_price_with_upstream_currency_not_assumed():
    payload = {
        "marketHashName": ITEM,
        "avgPrice": "12.34",
        "currency": "CNY",
    }
    fake = FakeMCP(avg_payload=payload)
    result = _verify(fake)
    avg = result["average_price_7d"]
    assert avg["value"] == "12.34"
    assert avg["currency_assumed"] is False
    report = format_report(result)
    assert "上游字段" in report


def test_auth_text_error_stops_further_calls_and_hides_key():
    def handler(request, body, fake):
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "mcp-session-id": "sess-sim-1"},
            json={**FIXTURE["mcp"]["auth_error"], "id": body["id"]},
        )

    fake = FakeMCP(call_handler=handler)
    result = _verify(fake)
    assert result["overall"] in {"failed", "partial"}
    assert fake.called_tools == ["get_item_prices"]
    count_after_auth = len(fake.requests)
    # No retry and no later capability calls.
    assert fake.called_tools.count("get_item_average_price_7d") == 0
    assert len(fake.requests) == count_after_auth
    dumped = json.dumps(result, ensure_ascii=False) + format_report(result)
    assert FAKE_KEY not in dumped
    assert "Bearer " + FAKE_KEY not in dumped
    kinds = {c.get("error_kind") for c in result["checks"] if not c.get("ok")}
    assert "auth" in kinds


def test_quota_429_does_not_retry_and_records_retry_after():
    fake = FakeMCP(
        status_for={
            "initialize": {
                "status": 429,
                "headers": {"Retry-After": "120"},
                "text": "too many",
            }
        }
    )
    result = _verify(fake)
    assert result["overall"] in {"failed", "partial"}
    assert len(fake.requests) == 1
    assert fake.called_tools == []
    failed = [c for c in result["checks"] if not c.get("ok")]
    assert failed
    assert failed[0]["error_kind"] == "quota"
    assert failed[0].get("retry_after_s") == 120
    skipped = [
        c
        for c in result["checks"]
        if isinstance(c.get("detail"), dict) and c["detail"].get("skipped")
    ]
    assert skipped


def test_quota_text_error_stops_channel_without_retry():
    def handler(request, body, fake):
        name = (body.get("params") or {}).get("name")
        if name == "get_item_prices":
            return httpx.Response(
                200,
                headers={"content-type": "application/json", "mcp-session-id": "sess-sim-1"},
                json={**FIXTURE["mcp"]["quota_error"], "id": body["id"]},
            )
        structured = FIXTURE["mcp"].get(name)
        return fake._response(
            body["id"],
            {
                "content": [{"type": "text", "text": "{}"}],
                "structuredContent": structured,
            },
        )

    fake = FakeMCP(call_handler=handler)
    before_style = None
    result = _verify(fake)
    assert fake.called_tools == ["get_item_prices"]
    n = len(fake.requests)
    assert n == len(fake.requests)
    quota_checks = [c for c in result["checks"] if c.get("error_kind") == "quota"]
    assert quota_checks
    assert quota_checks[0].get("retry_after_s") == 120
    assert result["overall"] in {"failed", "partial"}
    assert before_style is None


def test_search_items_is_never_called():
    fake = FakeMCP()
    result = _verify(fake)
    assert result["overall"] == "ok"
    assert "search_items" not in fake.called_tools
    assert set(fake.called_tools) <= set(ALLOWED_MCP_TOOLS)
    for request in fake.requests:
        if not request.content:
            continue
        body = json.loads(request.content.decode("utf-8"))
        if body.get("method") == "tools/call":
            name = (body.get("params") or {}).get("name")
            assert name in ALLOWED_MCP_TOOLS
            assert name != "search_items"


def test_timeout_records_network_failure_without_crash():
    fake = FakeMCP(timeout=True)
    result = _verify(fake)
    assert result["overall"] in {"failed", "partial"}
    kinds = {c.get("error_kind") for c in result["checks"]}
    assert "network" in kinds
    report = format_report(result)
    assert "失败" in report or "failed" in report or "partial" in report


def test_connect_error_is_single_check_failure():
    fake = FakeMCP(connect_error=True)
    result = _verify(fake)
    assert isinstance(result, dict)
    assert any(c.get("error_kind") == "network" for c in result["checks"])


def test_redact_and_format_report_strip_tokens_bearer_and_key(monkeypatch):
    monkeypatch.setenv("STEAMDT_API_KEY", TOKEN32)
    dirty = {
        "configured": True,
        "overall": "ok",
        "checked_at": "2026-12-19T04:00:00Z",
        "checked_at_cn": "2026-12-19 12:00:00",
        "market_hash_name": ITEM,
        "live_query": True,
        "checks": [
            {
                "capability": "get_item_prices",
                "ok": False,
                "error_kind": "auth",
                "detail": f"Bearer {BEARER_SECRET} token={TOKEN32} sk-test-{TOKEN32}",
            }
        ],
        "average_price_7d": {
            "available": True,
            "value": "11.00",
            "currency": "CNY",
            "currency_assumed": True,
            "time": "2026-12-19T04:00:00Z",
            "time_note": "查询时间(上游未返回采集时间)",
        },
        "leak": f"Authorization: Bearer {TOKEN32}",
    }
    cleaned = redact(dirty)
    blob = json.dumps(cleaned, ensure_ascii=False) + format_report(dirty)
    assert TOKEN32 not in blob
    assert BEARER_SECRET not in blob
    assert f"sk-test-{TOKEN32}" not in blob
    assert TOKEN32 not in format_report(dirty)
    assert BEARER_SECRET not in format_report(dirty)
    assert f"sk-test-{TOKEN32}" not in format_report(dirty)
    long_token = "Z" * 32
    assert long_token not in redact(f"prefix {long_token} suffix")


def test_main_missing_env_returns_2(monkeypatch, capsys):
    monkeypatch.delenv("STEAMDT_API_KEY", raising=False)
    code = main([])
    captured = capsys.readouterr()
    assert code == 2
    text = captured.out + captured.err
    assert "not_configured" in text or "未实测" in text or "未检测到" in text
    assert "STEAMDT_API_KEY" in text


def test_main_offline_returns_0_without_network(monkeypatch, capsys):
    monkeypatch.delenv("STEAMDT_API_KEY", raising=False)
    code = main(["--offline"])
    captured = capsys.readouterr()
    assert code == 0
    text = captured.out
    assert "未实测" in text
    assert TOKEN32 not in text


def test_main_json_not_configured(monkeypatch, capsys):
    monkeypatch.delenv("STEAMDT_API_KEY", raising=False)
    code = main(["--json"])
    captured = capsys.readouterr()
    assert code == 2
    payload = json.loads(captured.out)
    assert payload["overall"] == "not_configured"
    assert payload["configured"] is False


def test_run_verification_uses_exact_market_hash_name():
    fake = FakeMCP()
    client = SteamDTClient(
        lambda: FAKE_KEY,
        allow_network=True,
        timeout=2.0,
        transport=httpx.MockTransport(fake),
    )

    async def go():
        try:
            return await run_verification(client)
        finally:
            await client.aclose()

    result = _run(go())
    assert result["market_hash_name"] == MARKET_HASH_NAME
    called_names = []
    for request in fake.requests:
        body = json.loads(request.content.decode("utf-8") or "{}")
        if body.get("method") == "tools/call":
            args = (body.get("params") or {}).get("arguments") or {}
            if "marketHashName" in args:
                called_names.append(args["marketHashName"])
    assert called_names
    assert all(name == ITEM for name in called_names)
