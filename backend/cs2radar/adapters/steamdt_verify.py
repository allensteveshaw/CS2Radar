"""Desensitized SteamDT capability check CLI.

Run: ``python -m cs2radar.adapters.steamdt_verify``

Reads ``STEAMDT_API_KEY`` only at runtime via a provider. Never prints the
key, request headers, or raw upstream bodies. Development and tests must
not perform live network calls; live queries are for the owner on this
machine only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from cs2radar.adapters.steamdt import ALLOWED_MCP_TOOLS, SteamDTClient, SteamDTError
from cs2radar.config import steamdt_key

MARKET_HASH_NAME = "AK-47 | Case Hardened (Field-Tested)"
CN_TZ = timezone(timedelta(hours=8))
UTC = timezone.utc

_TOKEN_RE = re.compile(r"[A-Za-z0-9]{16,}")
_BEARER_RE = re.compile(r"(Bearer\s+)(\S+)", re.IGNORECASE)
_AUTH_HEADER_RE = re.compile(r"(Authorization\s*[:=]\s*)(\S+)", re.IGNORECASE)

NOT_CONFIGURED_MESSAGE = (
    "未检测到本机环境变量 STEAMDT_API_KEY；未发起任何外部请求。"
    "请本人在本机设置后重试。"
)
OFFLINE_MESSAGE = (
    "离线模式：未实测。未读取密钥值用于请求，未发起任何外部请求。"
    "开发验收未联网。"
)
LIVE_NOTE = (
    "本次为真实只读查询，由本人在本机执行；开发验收未联网。"
)


def _now_pair() -> tuple[str, str]:
    now = datetime.now(UTC).replace(microsecond=0)
    iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    cn = now.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    return iso, cn


def _iso_to_cn(iso: str | None) -> str | None:
    if not iso or not isinstance(iso, str):
        return None
    text = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _empty_avg() -> dict[str, Any]:
    return {
        "available": False,
        "value": None,
        "currency": None,
        "currency_assumed": False,
        "time": None,
        "time_cn": None,
        "time_note": None,
    }


def _not_configured_result() -> dict[str, Any]:
    return {
        "configured": False,
        "overall": "not_configured",
        "message": NOT_CONFIGURED_MESSAGE,
        "checks": [],
        "average_price_7d": {
            "available": False,
            "value": None,
            "currency": None,
            "time": None,
        },
    }


def _runtime_secret() -> str | None:
    """Return the runtime key for equality redaction only; never log it."""
    try:
        value = steamdt_key()
    except Exception:
        value = None
    if value:
        return value
    raw = os.environ.get("STEAMDT_API_KEY")
    if raw and str(raw).strip():
        return str(raw).strip()
    return None


def _config_present() -> bool:
    """Existence check only; the value is not returned or printed."""
    raw = os.environ.get("STEAMDT_API_KEY", "")
    present = bool(str(raw).strip())
    raw = ""
    return present


def redact(obj: Any) -> Any:
    """Replace secrets and long tokens with ``***``. Recurses into containers."""
    secret = _runtime_secret()

    def scrub_text(text: str) -> str:
        out = text
        if secret:
            out = out.replace(secret, "***")
        out = _BEARER_RE.sub(r"\1***", out)
        out = _AUTH_HEADER_RE.sub(r"\1***", out)
        out = _TOKEN_RE.sub("***", out)
        return out

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return scrub_text(value)
        if isinstance(value, dict):
            return {walk(k) if isinstance(k, str) else k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, tuple):
            return tuple(walk(item) for item in value)
        return value

    return walk(obj)


def _safe_error_detail(exc: BaseException) -> str:
    if isinstance(exc, SteamDTError):
        return str(exc.message or exc.kind)
    return type(exc).__name__


def _check(
    capability: str,
    ok: bool,
    *,
    error_kind: str | None = None,
    detail: Any = None,
    retry_after_s: int | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {"capability": capability, "ok": ok}
    if error_kind:
        item["error_kind"] = error_kind
    if detail is not None:
        item["detail"] = detail
    if retry_after_s is not None:
        item["retry_after_s"] = retry_after_s
    return item


def _skipped(capability: str, reason: str, error_kind: str) -> dict[str, Any]:
    return _check(
        capability,
        False,
        error_kind=error_kind,
        detail={"skipped": True, "reason": reason},
    )


def _overall(checks: list[dict[str, Any]]) -> str:
    if not checks:
        return "failed"
    oks = [bool(item.get("ok")) for item in checks]
    if all(oks):
        return "ok"
    if any(oks):
        return "partial"
    return "failed"


def _prices_detail(quotes: list[dict[str, Any]]) -> dict[str, Any]:
    keys: list[str] = []
    assumed = False
    currencies: list[str] = []
    for quote in quotes:
        platform = quote.get("platform")
        if platform and platform not in keys:
            keys.append(str(platform))
        if quote.get("currency_assumed"):
            assumed = True
        currency = quote.get("currency")
        if currency and currency not in currencies:
            currencies.append(str(currency))
    return {
        "platform_count": len(quotes),
        "platform_keys": keys,
        "currency_assumed": assumed,
        "currencies": currencies,
    }


def _avg_block(payload: dict[str, Any], queried_at: str, queried_at_cn: str) -> dict[str, Any]:
    value = payload.get("avg_price")
    currency = payload.get("currency") or "CNY"
    assumed = bool(payload.get("currency_assumed"))
    upstream_time = payload.get("update_time") or payload.get("time") or payload.get("collected_at")
    if upstream_time in (None, "", 0, "0"):
        time_value = queried_at
        time_cn = queried_at_cn
        time_note = "查询时间(上游未返回采集时间)"
        upstream_missing = True
    else:
        time_value = str(upstream_time)
        time_cn = _iso_to_cn(time_value) or queried_at_cn
        time_note = "上游返回时间"
        upstream_missing = False
    available = value is not None and value != ""
    return {
        "available": available,
        "value": value,
        "currency": currency,
        "currency_assumed": assumed,
        "time": time_value if available else None,
        "time_cn": time_cn if available else None,
        "time_note": time_note if available else None,
        "upstream_time": None if upstream_missing else upstream_time,
        "market_hash_name": payload.get("market_hash_name") or MARKET_HASH_NAME,
    }


async def run_verification(client: Any) -> dict[str, Any]:
    """Run the five allowed MCP capabilities and return a redacted summary."""
    checked_at, checked_at_cn = _now_pair()
    checks: list[dict[str, Any]] = []
    average = _empty_avg()
    stop_kind: str | None = None
    remaining = [
        "mcp_list_tools",
        "get_item_prices",
        "get_item_average_price_7d",
        "get_item_kline",
        "get_broad_index",
        "get_broad_kline",
    ]

    async def guarded(capability: str, factory):
        nonlocal stop_kind
        if stop_kind:
            checks.append(
                _skipped(
                    capability,
                    "auth_stop" if stop_kind == "auth" else "quota_stop",
                    stop_kind,
                )
            )
            return None
        try:
            return await factory()
        except SteamDTError as exc:
            item = _check(
                capability,
                False,
                error_kind=exc.kind,
                detail=_safe_error_detail(exc),
                retry_after_s=exc.retry_after_s,
            )
            checks.append(item)
            if exc.kind == "auth":
                stop_kind = "auth"
            elif exc.kind == "quota":
                stop_kind = "quota"
            return None
        except Exception as exc:
            checks.append(
                _check(
                    capability,
                    False,
                    error_kind="protocol",
                    detail=_safe_error_detail(exc),
                )
            )
            return None

    tools = await guarded("mcp_list_tools", client.mcp_list_tools)
    if tools is not None:
        names = []
        for tool in tools:
            if isinstance(tool, dict) and tool.get("name"):
                names.append(str(tool["name"]))
            elif isinstance(tool, str):
                names.append(tool)
        missing = [name for name in ALLOWED_MCP_TOOLS if name not in names]
        checks.append(
            _check(
                "mcp_list_tools",
                not missing,
                error_kind=None if not missing else "protocol",
                detail={
                    "tool_names": names,
                    "required": list(ALLOWED_MCP_TOOLS),
                    "missing": missing,
                    "extra_tools_not_called": True,
                },
            )
        )

    quotes = await guarded(
        "get_item_prices",
        lambda: client.get_item_prices(MARKET_HASH_NAME),
    )
    if quotes is not None:
        if not isinstance(quotes, list):
            checks.append(
                _check(
                    "get_item_prices",
                    False,
                    error_kind="protocol",
                    detail="prices_not_list",
                )
            )
        else:
            checks.append(
                _check("get_item_prices", True, detail=_prices_detail(quotes))
            )

    avg_payload = await guarded(
        "get_item_average_price_7d",
        lambda: client.get_item_average_price_7d(MARKET_HASH_NAME),
    )
    if avg_payload is not None:
        if not isinstance(avg_payload, dict):
            checks.append(
                _check(
                    "get_item_average_price_7d",
                    False,
                    error_kind="protocol",
                    detail="avg_not_object",
                )
            )
        else:
            average = _avg_block(avg_payload, checked_at, checked_at_cn)
            name_ok = (avg_payload.get("market_hash_name") or MARKET_HASH_NAME) == MARKET_HASH_NAME
            ok = bool(average["available"] and name_ok)
            checks.append(
                _check(
                    "get_item_average_price_7d",
                    ok,
                    error_kind=None if ok else "protocol",
                    detail={
                        "market_hash_name": MARKET_HASH_NAME,
                        "avg_price": average["value"],
                        "currency": average["currency"],
                        "currency_assumed": average["currency_assumed"],
                        "time": average["time"],
                        "time_cn": average["time_cn"],
                        "time_note": average["time_note"],
                    },
                )
            )

    kline = await guarded(
        "get_item_kline",
        lambda: client.get_item_kline(MARKET_HASH_NAME, 2, platform="ALL"),
    )
    if kline is not None:
        rows = kline if isinstance(kline, list) else []
        latest = rows[-1].get("time") if rows else None
        checks.append(
            _check(
                "get_item_kline",
                isinstance(kline, list),
                error_kind=None if isinstance(kline, list) else "protocol",
                detail={"point_count": len(rows), "latest_bar_time": latest, "type": 2, "platform": "ALL"},
            )
        )

    index = await guarded("get_broad_index", client.get_broad_index)
    if index is not None:
        if not isinstance(index, dict):
            checks.append(
                _check("get_broad_index", False, error_kind="protocol", detail="index_not_object")
            )
        else:
            history = index.get("history") if isinstance(index.get("history"), list) else []
            checks.append(
                _check(
                    "get_broad_index",
                    True,
                    detail={
                        "index_value": index.get("broad_market_index"),
                        "update_time": index.get("update_time"),
                        "history_points": len(history),
                    },
                )
            )

    broad_kline = await guarded(
        "get_broad_kline",
        lambda: client.get_broad_kline(2),
    )
    if broad_kline is not None:
        rows = broad_kline if isinstance(broad_kline, list) else []
        latest = rows[-1].get("time") if rows else None
        checks.append(
            _check(
                "get_broad_kline",
                isinstance(broad_kline, list),
                error_kind=None if isinstance(broad_kline, list) else "protocol",
                detail={"point_count": len(rows), "latest_bar_time": latest, "type": 2},
            )
        )

    # Keep a stable capability order even if a skip path appended late.
    order = {name: idx for idx, name in enumerate(remaining)}
    checks.sort(key=lambda item: order.get(str(item.get("capability")), 99))

    result = {
        "configured": True,
        "checked_at": checked_at,
        "checked_at_cn": checked_at_cn,
        "market_hash_name": MARKET_HASH_NAME,
        "checks": checks,
        "average_price_7d": average,
        "overall": _overall(checks),
        "live_query": True,
        "note": LIVE_NOTE,
    }
    return redact(result)


def _default_provider() -> str | None:
    return steamdt_key()


async def verify(
    api_key_provider: Callable[[], str | None] | None = None,
    *,
    transport: Any = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    provider = api_key_provider or _default_provider
    key = None
    try:
        key = provider()
    except Exception:
        key = None
    if key is None or str(key).strip() == "":
        return _not_configured_result()

    client = SteamDTClient(
        provider,
        allow_network=True,
        timeout=timeout,
        transport=transport,
    )
    try:
        return await run_verification(client)
    except SteamDTError as exc:
        checked_at, checked_at_cn = _now_pair()
        return redact(
            {
                "configured": True,
                "checked_at": checked_at,
                "checked_at_cn": checked_at_cn,
                "market_hash_name": MARKET_HASH_NAME,
                "checks": [
                    _check(
                        "verify",
                        False,
                        error_kind=exc.kind,
                        detail=_safe_error_detail(exc),
                        retry_after_s=exc.retry_after_s,
                    )
                ],
                "average_price_7d": _empty_avg(),
                "overall": "failed",
            }
        )
    except Exception as exc:
        checked_at, checked_at_cn = _now_pair()
        return redact(
            {
                "configured": True,
                "checked_at": checked_at,
                "checked_at_cn": checked_at_cn,
                "market_hash_name": MARKET_HASH_NAME,
                "checks": [
                    _check(
                        "verify",
                        False,
                        error_kind="protocol",
                        detail=_safe_error_detail(exc),
                    )
                ],
                "average_price_7d": _empty_avg(),
                "overall": "failed",
            }
        )
    finally:
        await client.aclose()


def format_report(result: dict[str, Any]) -> str:
    """Human-readable Chinese report. Output is redacted."""
    data = redact(result if isinstance(result, dict) else {"overall": "failed"})
    overall = data.get("overall")
    lines: list[str] = ["CS2Radar SteamDT 脱敏验证", "=" * 28]

    if overall == "not_configured" or data.get("configured") is False:
        lines.append("状态：not_configured / 未实测")
        lines.append(str(data.get("message") or NOT_CONFIGURED_MESSAGE))
        lines.append("开发验收未联网。")
        return redact("\n".join(lines))

    if overall == "offline" or data.get("offline"):
        lines.append("状态：未实测")
        present = data.get("configured")
        if present is True:
            lines.append("本机配置：已检测到环境变量名 STEAMDT_API_KEY（未读取值用于请求）。")
        elif present is False:
            lines.append("本机配置：未检测到环境变量 STEAMDT_API_KEY。")
        lines.append(str(data.get("message") or OFFLINE_MESSAGE))
        return redact("\n".join(lines))

    lines.append(f"总体：{overall}")
    lines.append(f"查询时间 UTC：{data.get('checked_at')}")
    lines.append(f"查询时间 北京：{data.get('checked_at_cn')}")
    lines.append(f"market_hash_name：{data.get('market_hash_name') or MARKET_HASH_NAME}")
    lines.append("")
    lines.append("能力检查：")
    for item in data.get("checks") or []:
        cap = item.get("capability")
        mark = "通过" if item.get("ok") else "失败"
        extra = ""
        if item.get("error_kind"):
            extra += f" kind={item.get('error_kind')}"
        if item.get("retry_after_s") is not None:
            extra += f" retry_after_s={item.get('retry_after_s')}"
        detail = item.get("detail")
        detail_text = ""
        if isinstance(detail, dict):
            parts = []
            if "tool_names" in detail:
                parts.append("工具=" + ",".join(detail.get("tool_names") or []))
            if "platform_count" in detail:
                parts.append(f"平台数={detail.get('platform_count')}")
                parts.append("平台键=" + ",".join(detail.get("platform_keys") or []))
                if detail.get("currency_assumed"):
                    parts.append("币种假定")
            if "avg_price" in detail:
                parts.append(f"avg_price={detail.get('avg_price')}")
            if "point_count" in detail:
                parts.append(f"点数={detail.get('point_count')}")
            if "latest_bar_time" in detail:
                parts.append(f"最新bar={detail.get('latest_bar_time')}")
            if "index_value" in detail:
                parts.append(f"指数={detail.get('index_value')}")
            if "update_time" in detail:
                parts.append(f"更新时间={detail.get('update_time')}")
            if detail.get("skipped"):
                parts.append(f"已跳过:{detail.get('reason')}")
            detail_text = " " + " ".join(str(p) for p in parts if p)
        elif detail:
            detail_text = f" {detail}"
        lines.append(f"- {cap}: {mark}{extra}{detail_text}")

    avg = data.get("average_price_7d") or {}
    lines.append("")
    if avg.get("available"):
        value = avg.get("value")
        currency = avg.get("currency") or "CNY"
        assumed = bool(avg.get("currency_assumed"))
        currency_label = f"{currency}，假定" if assumed else f"{currency}，上游字段"
        time_value = avg.get("time")
        time_cn = avg.get("time_cn") or _iso_to_cn(time_value if isinstance(time_value, str) else None)
        note = avg.get("time_note") or ""
        note_text = f"（{note}）" if note else ""
        lines.append(
            f"近7日均价实际值：¥{value}（币种：{currency_label}）；"
            f"时间：采集 {time_value} / 北京 {time_cn}{note_text}"
        )
    else:
        lines.append("近7日均价：不可用")

    if data.get("live_query"):
        lines.append("")
        lines.append(LIVE_NOTE)
    return redact("\n".join(lines))


def _offline_result() -> dict[str, Any]:
    return {
        "configured": _config_present(),
        "offline": True,
        "overall": "offline",
        "message": OFFLINE_MESSAGE,
        "checks": [],
        "average_price_7d": {
            "available": False,
            "value": None,
            "currency": None,
            "time": None,
        },
        "measured": False,
    }


def _emit(result: dict[str, Any], as_json: bool) -> None:
    safe = redact(result)
    if as_json:
        text = json.dumps(safe, ensure_ascii=False, indent=2)
    else:
        text = format_report(safe)
    sys.stdout.write(redact(text) + "\n")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = argparse.ArgumentParser(
        prog="python -m cs2radar.adapters.steamdt_verify",
        description="SteamDT 脱敏只读验证（不打印密钥）",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="不联网；仅检查配置是否存在并输出未实测说明",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    if args.offline:
        _emit(_offline_result(), args.json)
        return 0

    result = asyncio.run(verify())
    _emit(result, args.json)
    overall = result.get("overall")
    if overall == "ok":
        return 0
    if overall == "not_configured":
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
