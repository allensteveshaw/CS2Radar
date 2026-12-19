"""Round-2 live-found adapter fixes (offline, fake upstream).

The real SteamDT MCP server (verified 2026-12-19) exposes `granularity` ("hour"/"day"/"week") on
`get_item_kline` / `get_broad_kline` instead of numeric `type`, and returns daily item kline rows as
`{"points": [{"timestamp", "open", "high", "low", "close"}]}`.  Before the fix the adapter sent
`{"type": 2}` -> upstream `missing_required:granularity`, and `normalize_kline` could not read
`points`, producing a row of Nones.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cs2radar.adapters.steamdt import (  # noqa: E402
    SteamDTClient,
    _granularity_name,
    normalize_broad_kline,
    normalize_kline,
)


def test_granularity_mapping():
    assert _granularity_name(1) == "hour"
    assert _granularity_name(2) == "day"
    assert _granularity_name(3) == "week"
    assert _granularity_name("2") == "day"


def test_normalize_kline_points_payload_from_live_shape():
    payload = {
        "marketHashName": "AK-47 | Case Hardened (Field-Tested)",
        "granularity": "day",
        "platform": "ALL",
        "points": [
            {"timestamp": 1796054400000, "open": 1020, "close": 1025.5, "high": 1030, "low": 1010},
            {"timestamp": 1796140800000, "open": 1025.5, "close": 1018, "high": 1040, "low": 1005},
        ],
    }
    rows = normalize_kline(payload)
    assert len(rows) == 2
    assert all(r["close"] is not None and r["time"] for r in rows)
    assert rows[0]["close"] == "1025.5"
    assert rows[1]["close"] == "1018"


def test_normalize_kline_string_timestamps():
    payload = {"points": [
        {"timestamp": "2026-11-29T16:00:00Z", "open": 1020, "close": 1020, "high": 1020, "low": 1009.99},
    ]}
    rows = normalize_kline(payload)
    assert len(rows) == 1
    assert rows[0]["time"] == "2026-11-29T16:00:00Z"
    assert rows[0]["close"] == "1020"


def test_normalize_broad_kline_points_payload():
    payload = {"points": [
        {"timestamp": 1796054400000, "open": 600, "close": 610.5, "high": 620, "low": 590},
    ]}
    rows = normalize_broad_kline(payload)
    assert len(rows) == 1
    assert rows[0]["value"] in (None, "610.5") or float(rows[0]["value"]) == 610.5
    assert rows[0]["close"] == "610.5"
    assert rows[0]["time"]


class _FakeMCP(SteamDTClient):
    def __init__(self):
        super().__init__(lambda: "test-key", allow_network=False)
        self.calls: list[tuple[str, dict]] = []
        self.schemas = {
            "get_item_kline": {"properties": {"marketHashName": {}, "granularity": {}, "platform": {}}, "required": ["marketHashName", "granularity"]},
            "get_broad_kline": {"properties": {"granularity": {}}, "required": ["granularity"]},
        }

    async def _ensure_mcp(self):  # noqa: D401
        return None

    def _tool_schema(self, name):
        return self.schemas.get(name)

    async def mcp_call_tool(self, name, arguments=None):
        self.calls.append((name, dict(arguments or {})))
        if name == "get_item_kline":
            return {"points": [{"timestamp": 1796054400000, "open": 1, "close": 2, "high": 3, "low": 0.5}]}
        return {"points": [{"timestamp": 1796054400000, "open": 1, "close": 2, "high": 3, "low": 0.5}]}


@pytest.mark.asyncio
async def test_mcp_kline_uses_granularity_when_schema_requires_it():
    c = _FakeMCP()
    rows = await c.get_item_kline("AK", 2, "ALL")
    assert c.calls[-1][0] == "get_item_kline"
    args = c.calls[-1][1]
    assert args == {"marketHashName": "AK", "granularity": "day", "platform": "ALL"}
    assert len(rows) == 1 and rows[0]["close"] == "2"
    broad = await c.get_broad_kline(2)
    assert c.calls[-1][1] == {"granularity": "day"}
    assert len(broad) == 1


@pytest.mark.asyncio
async def test_mcp_kline_keeps_type_for_legacy_schema():
    c = _FakeMCP()
    c.schemas["get_item_kline"] = {"properties": {"marketHashName": {}, "type": {}, "platform": {}}}
    c.schemas["get_broad_kline"] = {"properties": {"type": {}, "maxTime": {}}}
    await c.get_item_kline("AK", 2, "ALL")
    assert c.calls[-1][1] == {"marketHashName": "AK", "type": 2, "platform": "ALL"}
    await c.get_broad_kline(2, 123)
    assert c.calls[-1][1] == {"type": 2, "maxTime": 123}
