"""SteamDT MCP Streamable HTTP client, Open Platform client, and field normalization.

Currency boundary
-----------------
Official Open Platform docs for ``/open/cs2/v1/price/single|batch``,
``/open/cs2/v1/price/avg``, ``/open/cs2/item/v1/kline`` and
``/open/cs2/broad/v1/index|kline`` do **not** return a currency field
(checked 2026-12-19). SteamDT quotes are treated as CNY by default:
``currency="CNY"`` with ``currency_assumed=True`` when ``assume_cny=True``.
If a raw payload includes ``currency`` / ``币种``, that value wins
(``CNY``/``RMB`` → ``CNY``; any other code is kept as-is). Callers that
must not assume CNY pass ``assume_cny=False`` and receive ``UNKNOWN``.

Credentials are read only via ``api_key_provider()`` at request time.
Logs, exception messages, and ``__repr__`` never include the key or a
``Bearer`` token. Redirects are not followed.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Literal
from urllib.parse import urljoin

import httpx

logger = logging.getLogger(__name__)

MCP_URL = "https://mcp.steamdt.com/mcp"
OPEN_BASE = "https://open.steamdt.com"
ALLOWED_MCP_TOOLS = (
    "get_item_prices",
    "get_item_average_price_7d",
    "get_item_kline",
    "get_broad_index",
    "get_broad_kline",
)

ErrorKind = Literal["auth", "quota", "network", "service", "protocol"]

_AUTH_MARKERS = ("开放平台拒绝了凭证",)
_QUOTA_MARKERS = ("该接口已达到配额上限", "当前接口请求已达到上限", "该接口请求已达到上限")
_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_AUTH_HEADER_RE = re.compile(r"Authorization\s*[:=]\s*\S+", re.IGNORECASE)
_PLATFORM_MAP = {
    "buff": "buff",
    "youpin": "youshu",
    "youshu": "youshu",
    "c5": "c5",
    "haloskins": "haloskins",
    "steam": "steam",
}
_MCP_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
_CLIENT_INFO = {"name": "cs2radar", "version": "1.0.0"}


def _sanitize_message(message: str) -> str:
    text = str(message or "")
    text = _BEARER_RE.sub("Bearer [redacted]", text)
    text = _AUTH_HEADER_RE.sub("Authorization: [redacted]", text)
    return text


class SteamDTError(Exception):
    """Adapter error with a stable ``kind`` and optional retry hint."""

    def __init__(
        self,
        kind: ErrorKind | str,
        message: str = "",
        *,
        retry_after_s: int | None = None,
    ) -> None:
        self.kind = str(kind)
        self.retry_after_s = retry_after_s
        self.message = _sanitize_message(message or self.kind)
        super().__init__(self.message)

    def __repr__(self) -> str:
        return (
            f"SteamDTError(kind={self.kind!r}, message={self.message!r}, "
            f"retry_after_s={self.retry_after_s!r})"
        )


def _utc_iso_from_unix(value: int, unit: str) -> str:
    if unit == "ms":
        seconds = value / 1000.0
    else:
        seconds = float(value)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_timestamp(value: Any) -> tuple[Any, str | None]:
    """Return ``(iso_or_original, time_quality)``.

    ``0`` / ``None`` / empty → ``(None, None)``.
    10-digit unix seconds or 13-digit milliseconds → UTC ISO ``Z``.
    Unrecognized values are kept and tagged ``unknown``.
    """
    if value is None or value == "" or value == 0 or value == "0":
        return None, None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "iso"
    if isinstance(value, str) and "T" in value:
        text = value.strip()
        if text.endswith("Z") or "+" in text[10:] or text.endswith("+00:00"):
            return text, "iso"
        return text, "iso"
    try:
        if isinstance(value, bool):
            raise ValueError
        if isinstance(value, float):
            if value.is_integer():
                number = int(value)
            else:
                return value, "unknown"
        else:
            number = int(str(value).strip())
    except (TypeError, ValueError):
        return value, "unknown"
    digits = len(str(abs(number)))
    if digits == 10:
        return _utc_iso_from_unix(number, "s"), "unix_s"
    if digits == 13:
        return _utc_iso_from_unix(number, "ms"), "unix_ms"
    return value, "unknown"


def _as_decimal_price(value: Any) -> tuple[str | None, bool]:
    """Return ``(decimal_string_or_None, invalid)``."""
    if value is None or value == "":
        return None, False
    if isinstance(value, bool):
        return None, True
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None, True
    if not dec.is_finite() or dec < 0:
        return None, True
    text = format(dec, "f")
    return text, False


def _as_count(value: Any) -> tuple[int | None, bool]:
    if value is None or value == "":
        return None, False
    if isinstance(value, bool):
        return None, True
    try:
        if isinstance(value, float) and not value.is_integer():
            return None, True
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None, True
    if number < 0:
        return None, True
    return number, False


def _pick(raw: dict, *names: str) -> Any:
    for name in names:
        if name in raw and raw[name] is not None:
            return raw[name]
    for name in names:
        if name in raw:
            return raw[name]
    return None


def _normalize_currency(raw: dict, *, assume_cny: bool) -> tuple[str, bool]:
    present = None
    for key in ("currency", "币种", "currencyCode", "currency_code"):
        if key in raw and raw[key] not in (None, ""):
            present = raw[key]
            break
    if present is not None:
        code = str(present).strip()
        upper = code.upper()
        if upper in {"CNY", "RMB"}:
            return "CNY", False
        return code, False
    if assume_cny:
        return "CNY", True
    return "UNKNOWN", False


def _platform_keys(raw_platform: Any) -> tuple[str | None, str | None]:
    if raw_platform is None or raw_platform == "":
        return None, None
    raw_text = str(raw_platform)
    mapped = _PLATFORM_MAP.get(raw_text.lower())
    if mapped:
        return mapped, raw_text
    return raw_text.lower(), raw_text


def normalize_platform_quote(
    raw: dict,
    *,
    market_hash_name: str,
    source: str,
    fetched_at: str,
    assume_cny: bool = True,
) -> dict:
    """Map one upstream platform quote to the contract quote object."""
    if not isinstance(raw, dict):
        raise SteamDTError("protocol", "quote_not_object")
    invalid_fields: list[str] = []
    sell_price, bad = _as_decimal_price(_pick(raw, "sellPrice", "sell_price"))
    if bad:
        invalid_fields.append("sell_price")
    bid_price, bad = _as_decimal_price(_pick(raw, "biddingPrice", "bidPrice", "bid_price"))
    if bad:
        invalid_fields.append("bid_price")
    sell_count, bad = _as_count(_pick(raw, "sellCount", "sell_count"))
    if bad:
        invalid_fields.append("sell_count")
    bid_count, bad = _as_count(_pick(raw, "biddingCount", "bidCount", "bid_count"))
    if bad:
        invalid_fields.append("bid_count")
    update_raw = _pick(raw, "updateTime", "update_time")
    update_time, time_quality = normalize_timestamp(update_raw)
    platform, raw_platform = _platform_keys(_pick(raw, "platform", "raw_platform"))
    platform_item_id = _pick(raw, "platformItemId", "platform_item_id")
    if platform_item_id is not None:
        platform_item_id = str(platform_item_id)
    currency, currency_assumed = _normalize_currency(raw, assume_cny=assume_cny)
    name = _pick(raw, "marketHashName", "market_hash_name") or market_hash_name
    out = {
        "market_hash_name": name,
        "platform": platform,
        "raw_platform": raw_platform,
        "platform_item_id": platform_item_id,
        "sell_price": sell_price,
        "sell_count": sell_count,
        "bid_price": bid_price,
        "bid_count": bid_count,
        "currency": currency,
        "currency_assumed": currency_assumed,
        "update_time": update_time,
        "fetched_at": fetched_at,
        "source": source,
        "invalid_fields": invalid_fields,
        "raw": dict(raw),
    }
    if time_quality == "unknown":
        out["time_quality"] = "unknown"
        out["update_time"] = update_raw
    return out


def _quote_rows_from_item(item: Any) -> tuple[str | None, list]:
    if isinstance(item, list):
        return None, item
    if not isinstance(item, dict):
        return None, []
    name = _pick(item, "marketHashName", "market_hash_name")
    for key in ("dataList", "data_list", "prices", "quotes", "list"):
        rows = item.get(key)
        if isinstance(rows, list):
            return name, rows
    if any(k in item for k in ("sellPrice", "sell_price", "platform", "biddingPrice")):
        return name, [item]
    return name, []


def _ensure_open_body(body: Any) -> dict:
    if not isinstance(body, dict):
        raise SteamDTError("protocol", "open_body_not_object")
    return body


def _raise_if_open_business_error(body: dict) -> None:
    success = body.get("success")
    error_code = body.get("errorCode", body.get("error_code"))
    error_msg = str(body.get("errorMsg") or body.get("error_msg") or "")
    failed = success is False or (
        error_code not in (None, 0, "0") and success is not True
    )
    if success is True and error_code in (None, 0, "0"):
        failed = False
    if success is False:
        failed = True
    if not failed:
        return
    kind, retry_after = _classify_text_error(error_msg)
    if kind:
        raise SteamDTError(kind, error_msg or kind, retry_after_s=retry_after)
    raise SteamDTError("service", error_msg or "open_business_error")


def normalize_open_batch_response(body: dict, *, fetched_at: str) -> list[dict]:
    """Flatten an Open Platform batch body into normalized quotes."""
    payload = _ensure_open_body(body)
    _raise_if_open_business_error(payload)
    data = payload.get("data")
    if data is None:
        raise SteamDTError("protocol", "open_batch_missing_data")
    if isinstance(data, dict):
        items = data.get("list") or data.get("items") or data.get("data")
        if items is None:
            items = [data]
        data = items
    if not isinstance(data, list):
        raise SteamDTError("protocol", "open_batch_data_type")
    quotes: list[dict] = []
    for item in data:
        name, rows = _quote_rows_from_item(item)
        for row in rows:
            if not isinstance(row, dict):
                continue
            quotes.append(
                normalize_platform_quote(
                    row,
                    market_hash_name=name or "",
                    source="open:price_batch",
                    fetched_at=fetched_at,
                    assume_cny=True,
                )
            )
    return quotes


def normalize_open_single_response(body: dict, *, fetched_at: str) -> list[dict]:
    """Normalize an Open Platform single-price body."""
    payload = _ensure_open_body(body)
    _raise_if_open_business_error(payload)
    data = payload.get("data")
    if data is None:
        raise SteamDTError("protocol", "open_single_missing_data")
    if isinstance(data, list):
        wrapped = {"success": True, "errorCode": 0, "data": data}
        quotes = normalize_open_batch_response(wrapped, fetched_at=fetched_at)
        for q in quotes:
            q["source"] = "open:price_single"
        return quotes
    if not isinstance(data, dict):
        raise SteamDTError("protocol", "open_single_data_type")
    name, rows = _quote_rows_from_item(data)
    quotes = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        quotes.append(
            normalize_platform_quote(
                row,
                market_hash_name=name or "",
                source="open:price_single",
                fetched_at=fetched_at,
                assume_cny=True,
            )
        )
    return quotes


def _kline_from_array(row: list) -> dict | None:
    if len(row) < 5:
        return None
    time_v, open_v, close_v, high_v, low_v = row[0], row[1], row[2], row[3], row[4]
    time_n, quality = normalize_timestamp(time_v)
    item = {
        "time": time_n if quality != "unknown" else time_v,
        "open": _numeric_or_none(open_v),
        "high": _numeric_or_none(high_v),
        "low": _numeric_or_none(low_v),
        "close": _numeric_or_none(close_v),
    }
    if quality == "unknown":
        item["time_quality"] = "unknown"
    return item


def _kline_from_object(row: dict) -> dict:
    time_v = _pick(row, "time", "updateTime", "t", "timestamp")
    time_n, quality = normalize_timestamp(time_v)
    item = {
        "time": time_n if quality != "unknown" else time_v,
        "open": _numeric_or_none(_pick(row, "open", "openPrice", "o")),
        "high": _numeric_or_none(_pick(row, "high", "highPrice", "h")),
        "low": _numeric_or_none(_pick(row, "low", "lowPrice", "l")),
        "close": _numeric_or_none(_pick(row, "close", "closePrice", "c", "value")),
    }
    if quality == "unknown":
        item["time_quality"] = "unknown"
    return item


def _numeric_or_none(value: Any) -> str | None:
    if value is None or value == "":
        return None
    text, invalid = _as_decimal_price(value)
    if invalid:
        # Index / kline values may be conceptually unsigned prices; keep None.
        try:
            dec = Decimal(str(value).strip())
            if dec.is_finite():
                return format(dec, "f")
        except (InvalidOperation, ValueError):
            return None
        return None
    return text


def _sort_dedupe_klines(rows: list[dict]) -> list[dict]:
    by_time: dict[Any, dict] = {}
    order: list[Any] = []
    for row in rows:
        key = row.get("time")
        if key not in by_time:
            order.append(key)
        by_time[key] = row
    items = [by_time[k] for k in order]

    def sort_key(item: dict) -> tuple:
        t = item.get("time")
        if isinstance(t, str):
            return (0, t)
        if isinstance(t, (int, float)):
            return (1, t)
        return (2, str(t))

    items.sort(key=sort_key)
    return items


def normalize_kline(rows: Any) -> list[dict]:
    """Normalize item kline rows to ``[{time,open,high,low,close}]``.

    Array rows follow ItemKlineAO: ``[time, open, close, high, low]``.
    Object rows accept ``time/open/high/low/close`` (and common aliases).
    Output is sorted and de-duplicated by ``time``.
    """
    if rows is None:
        return []
    if isinstance(rows, dict):
        for key in ("data", "points", "list", "klines", "kline", "items"):
            if isinstance(rows.get(key), list):
                rows = rows[key]
                break
        else:
            rows = [rows]
    if not isinstance(rows, list):
        raise SteamDTError("protocol", "kline_rows_type")
    out: list[dict] = []
    for row in rows:
        if isinstance(row, (list, tuple)):
            item = _kline_from_array(list(row))
            if item:
                out.append(item)
        elif isinstance(row, dict):
            out.append(_kline_from_object(row))
    return _sort_dedupe_klines(out)


def normalize_broad_kline(rows: Any) -> list[dict]:
    """Normalize broad-market kline rows to ``{time,value,open,high,low,close}``.

    Arrays are treated as ``[time, open, close, high, low]``. Object rows
    take ``value`` / ``close`` and OHLC fields when present.
    """
    base = normalize_kline(rows)
    raw_rows: list[Any]
    if isinstance(rows, dict):
        raw_rows = []
        for key in ("data", "points", "list", "klines", "kline", "items"):
            if isinstance(rows.get(key), list):
                raw_rows = rows[key]
                break
    elif isinstance(rows, list):
        raw_rows = rows
    else:
        raw_rows = []
    value_by_time: dict[Any, Any] = {}
    for row in raw_rows:
        if isinstance(row, dict):
            time_v = _pick(row, "time", "updateTime", "t", "timestamp")
            time_n, quality = normalize_timestamp(time_v)
            key = time_n if quality != "unknown" else time_v
            value_by_time[key] = _pick(row, "value", "close", "closePrice", "index")
    out = []
    for item in base:
        value = value_by_time.get(item["time"], item.get("close"))
        out.append(
            {
                "time": item["time"],
                "value": _numeric_or_none(value) if not isinstance(value, str) or value else item.get("close"),
                "open": item.get("open"),
                "high": item.get("high"),
                "low": item.get("low"),
                "close": item.get("close"),
            }
        )
        if item.get("time_quality"):
            out[-1]["time_quality"] = item["time_quality"]
        if out[-1]["value"] is None:
            out[-1]["value"] = item.get("close")
    return out


def normalize_broad_index(data: Any) -> dict:
    """Normalize broad index payload."""
    if isinstance(data, dict) and "data" in data and isinstance(data.get("data"), dict):
        data = data["data"]
    if not isinstance(data, dict):
        raise SteamDTError("protocol", "broad_index_type")
    update_raw = _pick(data, "updateTime", "update_time", "time")
    update_time, quality = normalize_timestamp(update_raw)
    history_raw = _pick(
        data,
        "history",
        "historyMarketIndexList",
        "historyList",
        "list",
    )
    history: list[dict] = []
    if isinstance(history_raw, list):
        for row in history_raw:
            if isinstance(row, dict):
                t_raw = _pick(row, "time", "updateTime", "t")
                t_n, t_q = normalize_timestamp(t_raw)
                history.append(
                    {
                        "time": t_n if t_q != "unknown" else t_raw,
                        "value": _numeric_or_none(
                            _pick(row, "value", "index", "broadMarketIndex", "close")
                        ),
                    }
                )
            elif isinstance(row, (list, tuple)) and len(row) >= 2:
                t_n, t_q = normalize_timestamp(row[0])
                history.append(
                    {
                        "time": t_n if t_q != "unknown" else row[0],
                        "value": _numeric_or_none(row[1]),
                    }
                )
    result = {
        "broad_market_index": _numeric_or_none(
            _pick(data, "broadMarketIndex", "broad_market_index", "index", "value")
        ),
        "update_time": update_time if quality != "unknown" else update_raw,
        "diff_yesterday": _numeric_or_none(
            _pick(data, "diffYesterday", "diff_yesterday")
        ),
        "diff_yesterday_ratio": _numeric_or_none(
            _pick(data, "diffYesterdayRatio", "diff_yesterday_ratio")
        ),
        "history": history,
    }
    if quality == "unknown":
        result["time_quality"] = "unknown"
    return result


def normalize_avg_price(data: Any, *, market_hash_name: str, assume_cny: bool = True) -> dict:
    if isinstance(data, dict) and "data" in data and not any(
        k in data for k in ("avgPrice", "avg_price", "marketHashName")
    ):
        data = data.get("data")
    if not isinstance(data, dict):
        raise SteamDTError("protocol", "avg_price_type")
    avg_raw = _pick(data, "avgPrice", "avg_price", "averagePrice", "price")
    avg_price, invalid = _as_decimal_price(avg_raw)
    data_list = _pick(data, "dataList", "data_list", "list") or []
    if not isinstance(data_list, list):
        data_list = []
    currency, currency_assumed = _normalize_currency(data, assume_cny=assume_cny)
    name = _pick(data, "marketHashName", "market_hash_name") or market_hash_name
    out = {
        "market_hash_name": name,
        "avg_price": avg_price,
        "data_list": data_list,
        "currency": currency,
        "currency_assumed": currency_assumed,
        "invalid_fields": ["avg_price"] if invalid else [],
    }
    return out


def _classify_text_error(text: str) -> tuple[str | None, int | None]:
    blob = text or ""
    if any(marker in blob for marker in _AUTH_MARKERS):
        return "auth", None
    if any(marker in blob for marker in _QUOTA_MARKERS):
        return "quota", _parse_retry_hint(blob)
    return None, None


def _parse_retry_hint(text: str) -> int | None:
    if not text:
        return None
    m = re.search(r"Retry-After\s*[:=]?\s*(\d+)", text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*分钟", text)
    if m:
        return int(m.group(1)) * 60
    m = re.search(r"(\d+)\s*秒", text)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*minutes?", text, re.IGNORECASE)
    if m:
        return int(m.group(1)) * 60
    m = re.search(r"(\d+)\s*seconds?", text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return None


def _parse_retry_after_header(headers: httpx.Headers) -> int | None:
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw is None:
        return None
    raw = str(raw).strip()
    if raw.isdigit():
        return int(raw)
    return _parse_retry_hint(raw)


def _json_type_ok(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "null":
        return value is None
    return True


def validate_against_schema(arguments: dict, schema: dict | None) -> None:
    """Minimal JSON-Schema check: required, type, enum, numeric range."""
    if not schema:
        return
    if not isinstance(arguments, dict):
        raise SteamDTError("protocol", "arguments_not_object")
    required = schema.get("required") or []
    properties = schema.get("properties") or {}
    for field in required:
        if field not in arguments or arguments[field] is None:
            raise SteamDTError("protocol", f"missing_required:{field}")
    for key, value in arguments.items():
        spec = properties.get(key)
        if not isinstance(spec, dict):
            continue
        expected = spec.get("type")
        if expected and value is not None and not _json_type_ok(value, expected):
            raise SteamDTError("protocol", f"type_mismatch:{key}")
        enum = spec.get("enum")
        if enum is not None and value not in enum:
            raise SteamDTError("protocol", f"enum_mismatch:{key}")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in spec and value < spec["minimum"]:
                raise SteamDTError("protocol", f"below_minimum:{key}")
            if "maximum" in spec and value > spec["maximum"]:
                raise SteamDTError("protocol", f"above_maximum:{key}")
            if "exclusiveMinimum" in spec and value <= spec["exclusiveMinimum"]:
                raise SteamDTError("protocol", f"below_exclusive_minimum:{key}")
            if "exclusiveMaximum" in spec and value >= spec["exclusiveMaximum"]:
                raise SteamDTError("protocol", f"above_exclusive_maximum:{key}")


def _granularity_name(type_code: Any) -> str:
    """Map a numeric kline period to the MCP ``granularity`` enum (hour/day/week)."""
    return {1: "hour", 2: "day", 3: "week"}.get(int(type_code) if isinstance(type_code, (int, float)) or str(type_code).isdigit() else 0, "day")


def _schema_arg_name(schema: dict | None, candidates: tuple[str, ...], default: str) -> str:
    properties = (schema or {}).get("properties") or {}
    for name in candidates:
        if name in properties:
            return name
    return default


def _extract_tool_payload(result: dict) -> Any:
    if not isinstance(result, dict):
        raise SteamDTError("protocol", "tool_result_not_object")
    texts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("text") is not None:
                texts.append(str(part.get("text")))
    blob = "\n".join(texts)
    if result.get("isError") is True:
        kind, retry_after = _classify_text_error(blob)
        if kind:
            raise SteamDTError(kind, blob or kind, retry_after_s=retry_after)
        raise SteamDTError("service", blob or "tool_is_error")
    kind, retry_after = _classify_text_error(blob)
    if kind:
        raise SteamDTError(kind, blob or kind, retry_after_s=retry_after)
    if "structuredContent" in result and result.get("structuredContent") is not None:
        return result.get("structuredContent")
    if not texts:
        if "result" in result:
            return result["result"]
        return result
    parsed_any = False
    last_parsed: Any = None
    for text in texts:
        stripped = text.strip()
        if not stripped:
            continue
        try:
            last_parsed = json.loads(stripped)
            parsed_any = True
        except json.JSONDecodeError:
            continue
    if parsed_any:
        return last_parsed
    raise SteamDTError("protocol", "tool_content_not_json")


def parse_mcp_http_body(response: httpx.Response, rpc_id: Any) -> dict:
    """Parse JSON or SSE MCP body and return the JSON-RPC message matching ``rpc_id``."""
    content_type = (response.headers.get("content-type") or "").lower()
    text = response.text or ""
    messages: list[dict] = []
    if "text/event-stream" in content_type or text.lstrip().startswith("event:") or (
        "data:" in text and not text.lstrip().startswith("{")
    ):
        messages.extend(_parse_sse_messages(text))
    else:
        if not text.strip():
            raise SteamDTError("protocol", "empty_mcp_body")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SteamDTError("protocol", "mcp_json_parse_failed") from exc
        if isinstance(parsed, list):
            messages.extend([m for m in parsed if isinstance(m, dict)])
        elif isinstance(parsed, dict):
            messages.append(parsed)
        else:
            raise SteamDTError("protocol", "mcp_json_type")
    matched = None
    for msg in messages:
        if rpc_id is None:
            matched = msg
            break
        if msg.get("id") == rpc_id:
            matched = msg
            break
    if matched is None and messages and rpc_id is not None:
        # Some servers stringify ids.
        for msg in messages:
            if str(msg.get("id")) == str(rpc_id):
                matched = msg
                break
    if matched is None:
        raise SteamDTError("protocol", "mcp_response_id_mismatch")
    if "error" in matched and matched.get("error") is not None:
        err = matched["error"]
        err_text = json.dumps(err, ensure_ascii=False) if not isinstance(err, str) else err
        kind, retry_after = _classify_text_error(err_text)
        if kind:
            raise SteamDTError(kind, err_text, retry_after_s=retry_after)
        raise SteamDTError("protocol", _sanitize_message(err_text))
    if "result" not in matched:
        raise SteamDTError("protocol", "mcp_missing_result")
    return matched


def _parse_sse_messages(text: str) -> list[dict]:
    messages: list[dict] = []
    data_lines: list[str] = []

    def flush() -> None:
        if not data_lines:
            return
        payload = "\n".join(data_lines).strip()
        data_lines.clear()
        if not payload or payload == "[DONE]":
            return
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise SteamDTError("protocol", "sse_json_parse_failed") from exc
        if isinstance(parsed, dict):
            messages.append(parsed)
        elif isinstance(parsed, list):
            messages.extend([m for m in parsed if isinstance(m, dict)])

    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if line == "":
            flush()
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif line.startswith(":"):
            continue
    flush()
    if not messages:
        raise SteamDTError("protocol", "sse_no_data")
    return messages


def _fetched_at_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SteamDTClient:
    """MCP + Open Platform client sharing one API key provider."""

    def __init__(
        self,
        api_key_provider: Callable[[], str | None],
        *,
        allow_network: bool = True,
        open_base: str = OPEN_BASE,
        mcp_url: str = MCP_URL,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key_provider = api_key_provider
        self._allow_network = bool(allow_network)
        self._open_base = open_base.rstrip("/")
        self._mcp_url = mcp_url
        self._timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._session_id: str | None = None
        self._rpc_id = 0
        self._initialized = False
        self._tools: dict[str, dict] = {}
        self._listed_tool_names: list[str] = []
        self._protocol_version = _MCP_PROTOCOL_VERSIONS[0]

    def __repr__(self) -> str:
        return (
            f"SteamDTClient(allow_network={self._allow_network!r}, "
            f"open_base={self._open_base!r}, mcp_url={self._mcp_url!r}, "
            f"timeout={self._timeout!r})"
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    def _require_ready(self) -> str:
        key = None
        try:
            key = self._api_key_provider()
        except Exception:
            key = None
        if key is None or str(key).strip() == "":
            raise SteamDTError("auth", "not_configured")
        if not self._allow_network:
            raise SteamDTError("network", "network_disabled")
        return str(key)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
                follow_redirects=False,
            )
        return self._client

    def _auth_headers(self, key: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json, text/event-stream",
        }

    async def _request(
        self,
        method: str,
        url: str,
        *,
        key: str,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        client = self._get_client()
        req_headers = self._auth_headers(key)
        if headers:
            req_headers.update(headers)
        try:
            response = await client.request(
                method,
                url,
                headers=req_headers,
                json=json_body,
                params=params,
            )
        except httpx.TimeoutException as exc:
            raise SteamDTError("network", "timeout") from exc
        except httpx.TransportError as exc:
            raise SteamDTError("network", "connection_error") from exc
        if 300 <= response.status_code < 400:
            raise SteamDTError("protocol", f"redirect_rejected:{response.status_code}")
        if response.status_code in (401, 403):
            raise SteamDTError("auth", f"http_{response.status_code}")
        if response.status_code == 429:
            retry_after = _parse_retry_after_header(response.headers)
            if retry_after is None:
                retry_after = _parse_retry_hint(response.text or "")
            raise SteamDTError("quota", "http_429", retry_after_s=retry_after)
        if response.status_code >= 500:
            raise SteamDTError("service", f"http_{response.status_code}")
        if response.status_code >= 400:
            raise SteamDTError("protocol", f"http_{response.status_code}")
        return response

    async def _mcp_rpc(self, method: str, params: dict | None, *, notify: bool = False) -> dict | None:
        key = self._require_ready()
        rpc_id = None if notify else self._next_id()
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notify:
            payload["id"] = rpc_id
        if params is not None:
            payload["params"] = params
        headers = {
            "Content-Type": "application/json",
            "MCP-Protocol-Version": self._protocol_version,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        response = await self._request(
            "POST",
            self._mcp_url,
            key=key,
            headers=headers,
            json_body=payload,
        )
        session = response.headers.get("Mcp-Session-Id") or response.headers.get("mcp-session-id")
        if session:
            self._session_id = session
        if notify:
            return None
        message = parse_mcp_http_body(response, rpc_id)
        return message.get("result")

    async def _ensure_mcp(self) -> None:
        if self._initialized and self._tools:
            return
        last_error: SteamDTError | None = None
        for version in _MCP_PROTOCOL_VERSIONS:
            self._protocol_version = version
            self._session_id = None
            try:
                result = await self._mcp_rpc(
                    "initialize",
                    {
                        "protocolVersion": version,
                        "capabilities": {},
                        "clientInfo": dict(_CLIENT_INFO),
                    },
                )
                if not isinstance(result, dict):
                    raise SteamDTError("protocol", "initialize_result_type")
                await self._mcp_rpc("notifications/initialized", {}, notify=True)
                await self._load_tools()
                self._initialized = True
                return
            except SteamDTError as exc:
                last_error = exc
                if exc.kind in {"auth", "quota", "network", "service"}:
                    raise
                if "redirect_rejected" in (exc.message or ""):
                    raise
                continue
        if last_error:
            raise last_error
        raise SteamDTError("protocol", "initialize_failed")

    async def _load_tools(self) -> list[dict]:
        result = await self._mcp_rpc("tools/list", {})
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            raise SteamDTError("protocol", "tools_list_schema")
        allowed: dict[str, dict] = {}
        names: list[str] = []
        for tool in result["tools"]:
            if not isinstance(tool, dict) or not tool.get("name"):
                raise SteamDTError("protocol", "tool_entry_invalid")
            name = str(tool["name"])
            names.append(name)
            schema = tool.get("inputSchema")
            if name in ALLOWED_MCP_TOOLS:
                if schema is not None and not isinstance(schema, dict):
                    raise SteamDTError("protocol", f"tool_schema_invalid:{name}")
                allowed[name] = tool
        missing = [name for name in ALLOWED_MCP_TOOLS if name not in allowed]
        if missing:
            raise SteamDTError("protocol", "allowed_tools_missing")
        self._tools = allowed
        self._listed_tool_names = names
        return [allowed[name] for name in ALLOWED_MCP_TOOLS]

    async def mcp_list_tools(self) -> list[dict]:
        await self._ensure_mcp()
        return [self._tools[name] for name in ALLOWED_MCP_TOOLS if name in self._tools]

    async def mcp_call_tool(self, name: str, arguments: dict | None = None) -> Any:
        if name not in ALLOWED_MCP_TOOLS:
            raise SteamDTError("protocol", "tool_not_allowed")
        await self._ensure_mcp()
        tool = self._tools.get(name)
        if tool is None:
            raise SteamDTError("protocol", "tool_not_listed")
        args = dict(arguments or {})
        validate_against_schema(args, tool.get("inputSchema") if isinstance(tool, dict) else None)
        result = await self._mcp_rpc("tools/call", {"name": name, "arguments": args})
        if not isinstance(result, dict):
            raise SteamDTError("protocol", "tools_call_result_type")
        return _extract_tool_payload(result)

    def _tool_schema(self, name: str) -> dict:
        tool = self._tools.get(name) or {}
        schema = tool.get("inputSchema")
        return schema if isinstance(schema, dict) else {}

    async def get_item_prices(self, market_hash_name: str) -> list[dict]:
        await self._ensure_mcp()
        schema = self._tool_schema("get_item_prices")
        arg = _schema_arg_name(schema, ("marketHashName", "market_hash_name", "name"), "marketHashName")
        payload = await self.mcp_call_tool("get_item_prices", {arg: market_hash_name})
        fetched_at = _fetched_at_now()
        return _normalize_prices_payload(
            payload,
            market_hash_name=market_hash_name,
            source="mcp:get_item_prices",
            fetched_at=fetched_at,
        )

    async def get_item_average_price_7d(self, market_hash_name: str) -> dict:
        await self._ensure_mcp()
        schema = self._tool_schema("get_item_average_price_7d")
        arg = _schema_arg_name(schema, ("marketHashName", "market_hash_name", "name"), "marketHashName")
        payload = await self.mcp_call_tool("get_item_average_price_7d", {arg: market_hash_name})
        return normalize_avg_price(payload, market_hash_name=market_hash_name)

    async def get_item_kline(
        self,
        market_hash_name: str,
        type: int,
        platform: str | None = "ALL",
    ) -> list[dict]:
        await self._ensure_mcp()
        schema = self._tool_schema("get_item_kline")
        name_arg = _schema_arg_name(
            schema, ("marketHashName", "market_hash_name", "name"), "marketHashName"
        )
        props = (schema or {}).get("properties") or {}
        if "granularity" in props:
            # Current SteamDT MCP schema: {"granularity": "hour"|"day"|"week", "platform": ...}
            arguments: dict[str, Any] = {name_arg: market_hash_name, "granularity": _granularity_name(type)}
        else:
            type_arg = _schema_arg_name(schema, ("type", "klineType", "period"), "type")
            arguments = {name_arg: market_hash_name, type_arg: type}
        if platform is not None:
            plat_arg = _schema_arg_name(schema, ("platform", "plat"), "platform")
            arguments[plat_arg] = platform
        payload = await self.mcp_call_tool("get_item_kline", arguments)
        return normalize_kline(payload)

    async def get_broad_index(self) -> dict:
        payload = await self.mcp_call_tool("get_broad_index", {})
        return normalize_broad_index(payload)

    async def get_broad_kline(self, type: int, max_time: int | None = None) -> list[dict]:
        await self._ensure_mcp()
        schema = self._tool_schema("get_broad_kline")
        props = (schema or {}).get("properties") or {}
        if "granularity" in props:
            # Current SteamDT MCP schema: {"granularity": "hour"|"day"|"week"}
            arguments: dict[str, Any] = {"granularity": _granularity_name(type)}
        else:
            type_arg = _schema_arg_name(schema, ("type", "klineType", "period"), "type")
            arguments = {type_arg: type}
        if max_time is not None:
            max_arg = _schema_arg_name(schema, ("maxTime", "max_time"), "maxTime")
            arguments[max_arg] = max_time
        payload = await self.mcp_call_tool("get_broad_kline", arguments)
        return normalize_broad_kline(payload)

    async def _open_json(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
    ) -> dict:
        key = self._require_ready()
        url = urljoin(self._open_base + "/", path.lstrip("/"))
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        response = await self._request(
            method,
            url,
            key=key,
            headers=headers,
            json_body=json_body,
            params=params,
        )
        try:
            body = response.json()
        except json.JSONDecodeError as exc:
            raise SteamDTError("protocol", "open_json_parse_failed") from exc
        if not isinstance(body, dict):
            raise SteamDTError("protocol", "open_body_not_object")
        _raise_if_open_business_error(body)
        return body

    async def open_base(self) -> list[dict]:
        body = await self._open_json("GET", "/open/cs2/v1/base")
        data = body.get("data")
        if not isinstance(data, list):
            raise SteamDTError("protocol", "open_base_data_type")
        out = []
        for item in data:
            if not isinstance(item, dict):
                continue
            out.append(
                {
                    "market_hash_name": _pick(item, "marketHashName", "market_hash_name"),
                    "name": _pick(item, "name", "itemName"),
                    "raw": dict(item),
                }
            )
        return out

    async def open_price_batch(self, names: list[str]) -> list[dict]:
        if not isinstance(names, list):
            raise ValueError("names_must_be_list")
        if not (1 <= len(names) <= 100):
            raise ValueError("batch_size_must_be_1_to_100")
        if len(set(names)) != len(names):
            raise ValueError("batch_names_must_be_unique")
        body = await self._open_json(
            "POST",
            "/open/cs2/v1/price/batch",
            json_body={"marketHashNames": list(names)},
        )
        return normalize_open_batch_response(body, fetched_at=_fetched_at_now())

    async def open_price_single(self, name: str) -> list[dict]:
        body = await self._open_json(
            "GET",
            "/open/cs2/v1/price/single",
            params={"marketHashName": name},
        )
        rows = normalize_open_single_response(body, fetched_at=_fetched_at_now())
        # Flat /single responses contain platform rows without an item identifier.
        for row in rows:
            if row.get("market_hash_name") and row["market_hash_name"] != name:
                raise SteamDTError("protocol", "open_single_name_mismatch")
            row["market_hash_name"] = name
        return rows

    async def open_avg_7d(self, name: str) -> dict:
        body = await self._open_json(
            "GET",
            "/open/cs2/v1/price/avg",
            params={"marketHashName": name},
        )
        data = body.get("data")
        if data is None:
            raise SteamDTError("protocol", "open_avg_missing_data")
        return normalize_avg_price(data, market_hash_name=name)

    async def open_kline(
        self,
        market_hash_name: str,
        type: int,
        platform: str = "ALL",
    ) -> list[dict]:
        body = await self._open_json(
            "POST",
            "/open/cs2/item/v1/kline",
            json_body={
                "marketHashName": market_hash_name,
                "type": type,
                "platform": platform,
            },
        )
        data = body.get("data")
        if data is None:
            raise SteamDTError("protocol", "open_kline_missing_data")
        return normalize_kline(data)

    async def open_broad_index(self) -> dict:
        body = await self._open_json("GET", "/open/cs2/broad/v1/index")
        data = body.get("data")
        if data is None:
            raise SteamDTError("protocol", "open_broad_index_missing_data")
        return normalize_broad_index(data)

    async def open_broad_kline(self, type: int, max_time: int | None = None) -> list[dict]:
        payload: dict[str, Any] = {"type": type}
        if max_time is not None:
            payload["maxTime"] = max_time
        body = await self._open_json(
            "POST",
            "/open/cs2/broad/v1/kline",
            json_body=payload,
        )
        data = body.get("data")
        if data is None:
            raise SteamDTError("protocol", "open_broad_kline_missing_data")
        return normalize_broad_kline(data)


def _normalize_prices_payload(
    payload: Any,
    *,
    market_hash_name: str,
    source: str,
    fetched_at: str,
) -> list[dict]:
    if payload is None:
        raise SteamDTError("protocol", "prices_payload_missing")
    rows: list[Any]
    name = market_hash_name
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        if "data" in payload and isinstance(payload.get("data"), (list, dict)):
            inner = payload["data"]
            if isinstance(inner, list):
                # Could be a list of quotes or a batch-like list.
                if inner and isinstance(inner[0], dict) and (
                    "dataList" in inner[0] or "marketHashName" in inner[0]
                ) and "sellPrice" not in inner[0] and "platform" not in inner[0]:
                    quotes: list[dict] = []
                    for item in inner:
                        item_name, item_rows = _quote_rows_from_item(item)
                        for row in item_rows:
                            if isinstance(row, dict):
                                quotes.append(
                                    normalize_platform_quote(
                                        row,
                                        market_hash_name=item_name or name,
                                        source=source,
                                        fetched_at=fetched_at,
                                    )
                                )
                    return quotes
                rows = inner
            else:
                item_name, rows = _quote_rows_from_item(inner)
                name = item_name or name
        else:
            item_name, rows = _quote_rows_from_item(payload)
            name = item_name or name
    else:
        raise SteamDTError("protocol", "prices_payload_type")
    quotes = []
    for row in rows:
        if isinstance(row, dict):
            quotes.append(
                normalize_platform_quote(
                    row,
                    market_hash_name=name,
                    source=source,
                    fetched_at=fetched_at,
                )
            )
    return quotes
