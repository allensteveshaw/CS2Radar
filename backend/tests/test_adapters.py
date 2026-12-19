"""Adapter, normalization, and scheduler tests. No real network, no secrets."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from cs2radar.adapters.scheduler import (
    DEFAULT_LIMITS,
    MemoryQuotaStore,
    Scheduler,
    Task,
    auth_key_fingerprint,
    split_batch,
)
from cs2radar.adapters.steamdt import (
    ALLOWED_MCP_TOOLS,
    SteamDTClient,
    SteamDTError,
    normalize_broad_index,
    normalize_broad_kline,
    normalize_kline,
    normalize_open_batch_response,
    normalize_open_single_response,
    normalize_platform_quote,
    parse_mcp_http_body,
)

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
MCP_URL = "https://mcp.example.test/mcp"
OPEN_BASE = "https://open.example.test"


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 19, 4, 0, 0, tzinfo=timezone.utc)

    def now_utc(self) -> datetime:
        return self._now

    def now_cn(self) -> datetime:
        return self._now.astimezone(timezone(timedelta(hours=8)))

    def today_cn(self) -> str:
        return self.now_cn().date().isoformat()

    def to_iso(self, dt: datetime) -> str:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def parse_iso(self, value: str) -> datetime:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def advance(self, seconds: int) -> None:
        self._now = self._now + timedelta(seconds=seconds)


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
        redirect=False,
        timeout=False,
    ) -> None:
        self.sse = sse
        self.call_handler = call_handler
        self.tools = tools if tools is not None else FIXTURE["mcp"]["tools_list"]["result"]["tools"]
        self.status_for = status_for or {}
        self.redirect = redirect
        self.timeout = timeout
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
        if self.redirect:
            return httpx.Response(302, headers={"location": "https://evil.example/steal"})
        if request.url.path.endswith("/mcp") or str(request.url).startswith(MCP_URL):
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
                result = {
                    "content": [{"type": "text", "text": json.dumps({"ignored": True})}],
                    "structuredContent": structured,
                }
                return self._response(rpc_id, result)
        return httpx.Response(404, json={"error": "not_found"})


def _client(handler, key=FAKE_KEY, allow_network=True) -> SteamDTClient:
    return SteamDTClient(
        lambda: key,
        allow_network=allow_network,
        open_base=OPEN_BASE,
        mcp_url=MCP_URL,
        timeout=2.0,
        transport=httpx.MockTransport(handler),
    )


def _task(tid, kind, key, priority, clock: FakeClock) -> Task:
    return Task(
        id=tid,
        kind=kind,
        key=key,
        priority=priority,
        payload={},
        requested_at=clock.to_iso(clock.now_utc()),
    )


def test_fixture_is_simulated_and_has_no_secrets():
    text = FIXTURE_PATH.read_text(encoding="utf-8")
    assert FIXTURE["simulated"] is True
    assert "STEAMDT_API_KEY" not in text
    assert "Bearer " not in text
    names = [t["name"] for t in FIXTURE["mcp"]["tools_list"]["result"]["tools"]]
    assert "search_items" in names
    for allowed in ALLOWED_MCP_TOOLS:
        assert allowed in names
    platforms = [row["platform"] for row in FIXTURE["mcp"]["get_item_prices"]["dataList"]]
    assert platforms == ["BUFF", "YOUPIN", "C5", "HALOSKINS", "Steam"]


def test_mcp_initialize_json_and_session():
    fake = FakeMCP(sse=False)
    client = _client(fake)

    async def go():
        tools = await client.mcp_list_tools()
        await client.aclose()
        return tools

    tools = _run(go())
    assert [t["name"] for t in tools] == list(ALLOWED_MCP_TOOLS)
    methods = [json.loads(r.content.decode())["method"] for r in fake.requests if r.content]
    assert methods[0] == "initialize"
    assert "notifications/initialized" in methods
    assert "tools/list" in methods
    init_body = json.loads(fake.requests[0].content.decode())
    assert init_body["params"]["protocolVersion"] in {"2025-03-26", "2024-11-05"}
    assert init_body["params"]["clientInfo"] == {"name": "cs2radar", "version": "1.0.0"}
    later = fake.requests[-1]
    assert later.headers.get("mcp-session-id") == "sess-sim-1"
    assert later.headers.get("authorization") == f"Bearer {FAKE_KEY}"


def test_mcp_sse_response_parse():
    fake = FakeMCP(sse=True)
    client = _client(fake)

    async def go():
        quotes = await client.get_item_prices(ITEM)
        await client.aclose()
        return quotes

    quotes = _run(go())
    assert len(quotes) == 5
    assert quotes[0]["platform"] == "buff"
    assert quotes[1]["platform"] == "youshu"
    assert quotes[1]["raw_platform"] == "YOUPIN"


def test_parse_mcp_http_body_matches_id():
    payload = {"jsonrpc": "2.0", "id": 7, "result": {"ok": True}}
    response = httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        text=f"data: {json.dumps(payload)}\n\n",
    )
    msg = parse_mcp_http_body(response, 7)
    assert msg["result"]["ok"] is True


def test_tools_list_schema_validation_rejects_bad_entry():
    bad_tools = [{"description": "missing name"}]
    fake = FakeMCP(tools=bad_tools)
    client = _client(fake)

    async def go():
        try:
            await client.mcp_list_tools()
        finally:
            await client.aclose()

    try:
        _run(go())
        raise AssertionError("expected protocol error")
    except SteamDTError as exc:
        assert exc.kind == "protocol"


def test_search_items_is_rejected_and_not_called():
    fake = FakeMCP()
    client = _client(fake)

    async def go():
        await client.mcp_list_tools()
        try:
            await client.mcp_call_tool("search_items", {"keyword": "ak"})
            raise AssertionError("search_items should be rejected")
        except SteamDTError as exc:
            assert exc.kind == "protocol"
            assert "tool_not_allowed" in exc.message
        await client.aclose()

    _run(go())
    assert "search_items" not in fake.called_tools


def test_structured_content_preferred_over_text():
    def handler(request, body, fake):
        rpc_id = body["id"]
        result = {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "dataList": [
                                {
                                    "platform": "BUFF",
                                    "sellPrice": "99.99",
                                    "sellCount": 1,
                                }
                            ]
                        }
                    ),
                }
            ],
            "structuredContent": FIXTURE["mcp"]["get_item_prices"],
        }
        return fake._response(rpc_id, result)

    fake = FakeMCP(call_handler=handler)
    client = _client(fake)

    async def go():
        quotes = await client.get_item_prices(ITEM)
        await client.aclose()
        return quotes

    quotes = _run(go())
    assert quotes[0]["sell_price"] == "11.11"


def test_content_text_json_fallback_when_no_structured():
    def handler(request, body, fake):
        rpc_id = body["id"]
        result = {
            "content": [
                {"type": "text", "text": json.dumps(FIXTURE["mcp"]["get_item_prices"])}
            ]
        }
        return fake._response(rpc_id, result)

    fake = FakeMCP(call_handler=handler)
    client = _client(fake)
    quotes = _run(client.get_item_prices(ITEM))
    _run(client.aclose())
    assert quotes[2]["platform"] == "c5"


def test_iserror_auth_text():
    def handler(request, body, fake):
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "mcp-session-id": "sess-sim-1"},
            json={**FIXTURE["mcp"]["auth_error"], "id": body["id"]},
        )

    fake = FakeMCP(call_handler=handler)
    client = _client(fake)

    async def go():
        try:
            await client.get_item_prices(ITEM)
        finally:
            await client.aclose()

    try:
        _run(go())
        raise AssertionError("expected auth")
    except SteamDTError as exc:
        assert exc.kind == "auth"
        assert FAKE_KEY not in str(exc)
        assert "Bearer" not in str(exc)


def test_iserror_quota_text_parses_minutes():
    def handler(request, body, fake):
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "mcp-session-id": "sess-sim-1"},
            json={**FIXTURE["mcp"]["quota_error"], "id": body["id"]},
        )

    fake = FakeMCP(call_handler=handler)
    client = _client(fake)
    try:
        _run(client.get_broad_index())
        raise AssertionError("expected quota")
    except SteamDTError as exc:
        assert exc.kind == "quota"
        assert exc.retry_after_s == 120
    _run(client.aclose())


def test_http_429_retry_after_header():
    fake = FakeMCP(status_for={"initialize": {"status": 429, "headers": {"Retry-After": "120"}}})
    client = _client(fake)
    try:
        _run(client.mcp_list_tools())
        raise AssertionError("expected quota")
    except SteamDTError as exc:
        assert exc.kind == "quota"
        assert exc.retry_after_s == 120
    _run(client.aclose())


def test_http_5xx_is_service():
    fake = FakeMCP(status_for={"initialize": {"status": 503, "text": "unavailable"}})
    client = _client(fake)
    try:
        _run(client.mcp_list_tools())
        raise AssertionError("expected service")
    except SteamDTError as exc:
        assert exc.kind == "service"
    _run(client.aclose())


def test_timeout_is_network():
    fake = FakeMCP(timeout=True)
    client = _client(fake)
    try:
        _run(client.mcp_list_tools())
        raise AssertionError("expected network")
    except SteamDTError as exc:
        assert exc.kind == "network"
    _run(client.aclose())


def test_redirect_rejected_and_not_followed():
    fake = FakeMCP(redirect=True)
    client = _client(fake)
    try:
        _run(client.mcp_list_tools())
        raise AssertionError("expected protocol")
    except SteamDTError as exc:
        assert exc.kind == "protocol"
        assert "redirect" in exc.message
    assert len(fake.requests) == 1
    assert all("evil.example" not in str(req.url) for req in fake.requests)
    _run(client.aclose())


def test_no_key_does_not_send_request():
    fake = FakeMCP()
    client = _client(fake, key=None)
    try:
        _run(client.get_item_prices(ITEM))
        raise AssertionError("expected auth")
    except SteamDTError as exc:
        assert exc.kind == "auth"
        assert exc.message == "not_configured"
    assert fake.requests == []
    _run(client.aclose())


def test_allow_network_false_does_not_send_request():
    fake = FakeMCP()
    client = _client(fake, allow_network=False)
    try:
        _run(client.open_base())
        raise AssertionError("expected network")
    except SteamDTError as exc:
        assert exc.kind == "network"
    assert fake.requests == []
    _run(client.aclose())


def test_client_repr_hides_key():
    client = _client(FakeMCP())
    text = repr(client)
    assert FAKE_KEY not in text
    assert "Bearer" not in text
    _run(client.aclose())


def test_schema_rejects_wrong_argument_type():
    fake = FakeMCP()
    client = _client(fake)

    async def go():
        await client.mcp_list_tools()
        try:
            await client.mcp_call_tool("get_item_kline", {"marketHashName": ITEM, "type": "day"})
            raise AssertionError("expected protocol")
        except SteamDTError as exc:
            assert exc.kind == "protocol"
        await client.aclose()

    _run(go())
    assert fake.called_tools == []


def _open_handler(routes):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        key = (request.method, request.url.path)
        if key not in routes:
            return httpx.Response(404, json={"success": False, "errorMsg": "missing"})
        spec = routes[key]
        return httpx.Response(spec.get("status", 200), json=spec["body"])

    handler.requests = requests  # type: ignore[attr-defined]
    return handler


def test_open_base_and_batch_normalize():
    handler = _open_handler(
        {
            ("GET", "/open/cs2/v1/base"): {"body": FIXTURE["open"]["base"]},
            ("POST", "/open/cs2/v1/price/batch"): {"body": FIXTURE["open"]["price_batch"]},
        }
    )
    client = _client(handler)

    async def go():
        base = await client.open_base()
        quotes = await client.open_price_batch([ITEM])
        await client.aclose()
        return base, quotes

    base, quotes = _run(go())
    assert base[0]["market_hash_name"] == ITEM
    assert quotes[0]["sell_price"] == "11.11"
    assert quotes[1]["platform"] == "youshu"
    assert quotes[0]["currency"] == "CNY"
    assert quotes[0]["currency_assumed"] is True


def test_open_batch_rejects_101_and_duplicates():
    client = _client(lambda request: httpx.Response(500))
    names = [f"item-{i}" for i in range(101)]
    try:
        _run(client.open_price_batch(names))
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
    try:
        _run(client.open_price_batch(["a", "a"]))
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
    _run(client.aclose())


def test_open_business_auth_and_quota():
    handler = _open_handler(
        {
            ("GET", "/open/cs2/v1/price/single"): {"body": FIXTURE["open"]["auth_error"]},
            ("GET", "/open/cs2/v1/price/avg"): {"body": FIXTURE["open"]["quota_error"]},
        }
    )
    client = _client(handler)
    try:
        _run(client.open_price_single(ITEM))
        raise AssertionError("expected auth")
    except SteamDTError as exc:
        assert exc.kind == "auth"
    try:
        _run(client.open_avg_7d(ITEM))
        raise AssertionError("expected quota")
    except SteamDTError as exc:
        assert exc.kind == "quota"
    _run(client.aclose())


def test_normalize_missing_fields_remain_none():
    quote = normalize_platform_quote(
        {"platform": "BUFF"},
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
    )
    assert quote["sell_price"] is None
    assert quote["bid_price"] is None
    assert quote["sell_count"] is None
    assert quote["bid_count"] is None
    assert quote["update_time"] is None


def test_normalize_negative_and_invalid_prices():
    quote = normalize_platform_quote(
        {
            "platform": "C5",
            "sellPrice": "-1.00",
            "biddingPrice": "abc",
            "sellCount": -3,
            "biddingCount": "x",
        },
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
    )
    assert quote["sell_price"] is None
    assert quote["bid_price"] is None
    assert "sell_price" in quote["invalid_fields"]
    assert "bid_price" in quote["invalid_fields"]
    assert quote["sell_count"] is None
    assert quote["bid_count"] is None


def test_normalize_second_and_millisecond_timestamps():
    q1 = normalize_platform_quote(
        {"platform": "BUFF", "sellPrice": "1.10", "updateTime": 1766140200},
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
    )
    q2 = normalize_platform_quote(
        {"platform": "BUFF", "sellPrice": "1.10", "updateTime": 1766140200000},
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
    )
    assert q1["update_time"] == q2["update_time"]
    assert q1["update_time"].endswith("Z")
    q0 = normalize_platform_quote(
        {"platform": "BUFF", "updateTime": 0},
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
    )
    assert q0["update_time"] is None


def test_currency_assume_cny_and_unknown_and_explicit():
    assumed = normalize_platform_quote(
        {"platform": "BUFF", "sellPrice": "1.00"},
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
        assume_cny=True,
    )
    unknown = normalize_platform_quote(
        {"platform": "BUFF", "sellPrice": "1.00"},
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
        assume_cny=False,
    )
    explicit = normalize_platform_quote(
        {"platform": "BUFF", "sellPrice": "1.00", "currency": "USD"},
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
    )
    rmb = normalize_platform_quote(
        {"platform": "BUFF", "sellPrice": "1.00", "币种": "RMB"},
        market_hash_name=ITEM,
        source="test",
        fetched_at="2026-12-19T12:00:00Z",
    )
    assert assumed["currency"] == "CNY" and assumed["currency_assumed"] is True
    assert unknown["currency"] == "UNKNOWN"
    assert explicit["currency"] == "USD" and explicit["currency_assumed"] is False
    assert rmb["currency"] == "CNY"


def test_normalize_open_batch_and_single_pure():
    batch = normalize_open_batch_response(
        FIXTURE["open"]["price_batch"], fetched_at="2026-12-19T12:00:00Z"
    )
    single = normalize_open_single_response(
        FIXTURE["open"]["price_single"], fetched_at="2026-12-19T12:00:00Z"
    )
    assert len(batch) == 2
    assert single[0]["platform"] == "c5"
    assert batch[0]["source"] == "open:price_batch"


def test_normalize_kline_array_object_sort_dedupe():
    rows = [
        [1766140200, "10.50", "11.00", "11.20", "10.40"],
        {"time": 1766053800, "open": "10.00", "close": "10.50", "high": "10.80", "low": "9.90"},
        [1766140200000, "10.50", "11.10", "11.20", "10.40"],
    ]
    out = normalize_kline(rows)
    assert len(out) == 2
    assert out[0]["time"] < out[1]["time"]
    assert out[1]["close"] == "11.10"
    assert out[0]["open"] == "10.00"


def test_normalize_broad_index_and_kline():
    index = normalize_broad_index(FIXTURE["mcp"]["get_broad_index"])
    assert index["broad_market_index"] == "1000.00"
    assert index["history"][0]["value"] == "999.00"
    kline = normalize_broad_kline(FIXTURE["mcp"]["get_broad_kline"]["data"])
    assert kline[0]["value"] == "999.00"
    assert kline[1]["close"] == "1000.00"
    assert "open" in kline[1]


def test_avg_price_wrapper_uses_fixture():
    fake = FakeMCP()
    client = _client(fake)
    avg = _run(client.get_item_average_price_7d(ITEM))
    _run(client.aclose())
    assert avg["market_hash_name"] == ITEM
    assert avg["avg_price"] == "11.00"
    assert avg["currency_assumed"] is True
    assert FIXTURE["mcp"]["get_item_average_price_7d"]["simulated"] is True


def test_split_batch_101_and_dedupe():
    names = [f"n{i}" for i in range(101)]
    batches = split_batch(names)
    assert [len(b) for b in batches] == [100, 1]
    clock = FakeClock()
    sched = Scheduler(MemoryQuotaStore(), DEFAULT_LIMITS, clock)
    assert [len(b) for b in sched.split_batch(names + ["n0"])] == [100, 1]


def test_batch_second_next_due_within_60s_is_none():
    clock = FakeClock()
    store = MemoryQuotaStore()
    sched = Scheduler(store, DEFAULT_LIMITS, clock)
    assert sched.enqueue(_task("b1", "price_batch", None, 0, clock)) is True
    first = sched.next_due()
    assert first is not None
    sched.mark_success(first)
    clock.advance(10)
    assert sched.enqueue(_task("b2", "open_price_batch", None, 0, clock)) is True
    assert sched.next_due() is None
    clock.advance(50)
    second = sched.next_due()
    assert second is not None
    assert second.id == "b2"


def test_auth_disables_until_resume_or_fingerprint_change():
    clock = FakeClock()
    store = MemoryQuotaStore()
    sched = Scheduler(store, DEFAULT_LIMITS, clock)
    fp_old = auth_key_fingerprint("old-key")
    sched.set_key_fingerprint(fp_old)
    sched.enqueue(_task("a1", "single", ITEM, 0, clock))
    task = sched.next_due()
    assert task is not None
    sched.mark_failure(task, SteamDTError("auth", "开放平台拒绝了凭证"))
    assert sched.state()["auth_disabled"] is True
    assert sched.enqueue(_task("a2", "kline", "other", 1, clock)) is True
    assert sched.next_due() is None
    assert sched.maybe_resume_on_key_change(fp_old) is False
    assert sched.state()["auth_disabled"] is True
    fp_new = auth_key_fingerprint("new-key")
    assert sched.maybe_resume_on_key_change(fp_new) is True
    assert sched.state()["auth_disabled"] is False
    resumed = sched.next_due()
    assert resumed is not None


def test_resume_clears_auth_disabled():
    clock = FakeClock()
    sched = Scheduler(MemoryQuotaStore(), DEFAULT_LIMITS, clock)
    sched.enqueue(_task("r1", "broad_index", None, 0, clock))
    task = sched.next_due()
    sched.mark_failure(task, SteamDTError("auth", "http_401"))
    assert sched.next_due() is None
    sched.resume()
    assert sched.next_due() is not None


def test_quota_retry_after_120_blocks_dispatch():
    clock = FakeClock()
    sched = Scheduler(MemoryQuotaStore(), DEFAULT_LIMITS, clock)
    sched.enqueue(_task("q1", "single", ITEM, 0, clock))
    task = sched.next_due()
    sched.mark_failure(task, SteamDTError("quota", "http_429", retry_after_s=120))
    sched.enqueue(_task("q2", "get_item_prices", "other-item", 0, clock))
    clock.advance(119)
    assert sched.next_due() is None
    clock.advance(1)
    nxt = sched.next_due()
    assert nxt is not None
    assert nxt.id == "q2"


def test_quota_shared_between_mcp_and_open_kinds():
    clock = FakeClock()
    limits = dict(DEFAULT_LIMITS)
    limits["single"] = {"limit": 1, "window_s": 60}
    sched = Scheduler(MemoryQuotaStore(), limits, clock)
    sched.enqueue(_task("m1", "get_item_prices", "item-a", 0, clock))
    first = sched.next_due()
    assert first is not None
    sched.mark_success(first)
    sched.enqueue(_task("o1", "open_price_single", "item-b", 0, clock))
    assert sched.next_due() is None
    clock.advance(60)
    second = sched.next_due()
    assert second is not None
    assert second.id == "o1"


def test_starvation_protection_picks_low_after_four_high():
    clock = FakeClock()
    limits = dict(DEFAULT_LIMITS)
    limits["single"] = {"limit": 20, "window_s": 60}
    sched = Scheduler(MemoryQuotaStore(), limits, clock)
    for i in range(5):
        sched.enqueue(_task(f"h{i}", "single", f"high-{i}", 0, clock))
        clock.advance(1)
    sched.enqueue(_task("low", "single", "low-item", 3, clock))
    picked = []
    for _ in range(5):
        task = sched.next_due()
        assert task is not None
        picked.append(task.id)
        sched.mark_success(task)
    assert picked[:4] == ["h0", "h1", "h2", "h3"]
    assert picked[4] == "low"


def test_same_market_hash_name_global_dedup():
    """Round-2 semantics: dedup identity is (kind, key), so a quote and a kline for the same name coexist;
    same-kind duplicates are still deduped and a higher-priority enqueue still promotes the pending task."""
    clock = FakeClock()
    sched = Scheduler(MemoryQuotaStore(), DEFAULT_LIMITS, clock)
    assert sched.enqueue(_task("d1", "single", ITEM, 1, clock)) is True
    assert sched.enqueue(_task("d2", "kline", ITEM, 0, clock)) is True
    assert sched.state()["pending"] == 2
    # same kind + same key again is deduped, with priority promotion
    assert sched.enqueue(_task("d3", "kline", ITEM, 0, clock)) is False
    assert sched.state()["pending"] == 2
    kline = [t for t in sched._pending if t.kind == "kline"]
    assert len(kline) == 1 and kline[0].priority == 0
    # both kinds can then be dispatched (the single had priority 1, the kline 0 -> kline first)
    task = sched.next_due()
    assert task is not None and task.kind == "kline"
    task2 = sched.next_due()
    assert task2 is not None and task2.kind == "single"


def test_restart_restores_queue_cooldown_and_auth():
    clock = FakeClock()
    store = MemoryQuotaStore()
    sched = Scheduler(store, DEFAULT_LIMITS, clock)
    sched.set_key_fingerprint(auth_key_fingerprint("k1"))
    sched.enqueue(_task("p1", "avg", "keep-me", 1, clock))
    sched.enqueue(_task("p2", "price_batch", None, 0, clock))
    batch = sched.next_due()
    assert batch is not None and batch.kind == "price_batch"
    sched.mark_failure(batch, SteamDTError("quota", "quota", retry_after_s=120))
    avg = sched.next_due()
    assert avg is not None
    sched.mark_failure(avg, SteamDTError("auth", "开放平台拒绝了凭证"))

    restored = Scheduler(store, DEFAULT_LIMITS, clock)
    st = restored.state()
    assert st["auth_disabled"] is True
    assert st["pending"] >= 1
    assert restored.next_due() is None
    restored.resume()
    # batch kind still cooling
    restored.enqueue(_task("p3", "price_batch", None, 0, clock))
    due = restored.next_due()
    assert due is not None
    assert due.kind != "price_batch"
    clock.advance(120)
    later = restored.next_due()
    assert later is not None
    assert later.kind == "price_batch"


def test_priority_fifo_same_priority():
    clock = FakeClock()
    sched = Scheduler(MemoryQuotaStore(), DEFAULT_LIMITS, clock)
    sched.enqueue(_task("f1", "single", "one", 2, clock))
    clock.advance(1)
    sched.enqueue(_task("f2", "single", "two", 2, clock))
    first = sched.next_due()
    second = sched.next_due()
    assert first.id == "f1"
    assert second.id == "f2"


def test_http_401_is_auth():
    fake = FakeMCP(status_for={"initialize": {"status": 401, "text": "nope"}})
    client = _client(fake)
    try:
        _run(client.mcp_list_tools())
        raise AssertionError("expected auth")
    except SteamDTError as exc:
        assert exc.kind == "auth"
    _run(client.aclose())


def test_mcp_kline_and_broad_wrappers():
    fake = FakeMCP()
    client = _client(fake)

    async def go():
        kline = await client.get_item_kline(ITEM, 1, "ALL")
        index = await client.get_broad_index()
        broad = await client.get_broad_kline(1)
        await client.aclose()
        return kline, index, broad

    kline, index, broad = _run(go())
    assert kline[0]["open"] == "10.00"
    assert index["broad_market_index"] == "1000.00"
    assert broad[1]["value"] == "1000.00"
    assert set(fake.called_tools) <= set(ALLOWED_MCP_TOOLS)
