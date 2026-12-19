"""库存快照差异、完整性校验、跟踪基准与单件身份合并。

纯逻辑函数，不依赖 Clock；时间由调用方显式传入。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

COMPARE_FIELDS = (
    "market_hash_name",
    "quantity",
    "tradable",
    "acquired_date",
    "acquired_price_cents",
    "notes",
    "asset_id",
)


def _as_mapping(item: Any) -> Mapping[str, Any]:
    if isinstance(item, Mapping):
        return item
    raise TypeError("holding/row must be a mapping")


def _norm_notes(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text != "" else None


def _norm_asset_id(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text != "" else None


def _field_value(item: Mapping[str, Any], field: str) -> Any:
    value = item.get(field)
    if field == "notes":
        return _norm_notes(value)
    if field == "asset_id":
        return _norm_asset_id(value)
    if field == "tradable":
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        if value in (0, 1):
            return bool(value)
        return value
    return value


def diff_holdings(
    existing: Iterable[Mapping[str, Any]],
    incoming_rows: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """按 item_id 对比现有持仓与导入行。

    返回 added / removed / changed / unchanged_count。
    changed 项为 {"item_id", "changes": {field: [old, new]}}。
    """
    existing_map: dict[str, Mapping[str, Any]] = {}
    for item in existing:
        mapped = _as_mapping(item)
        existing_map[str(mapped["item_id"])] = mapped

    incoming_map: dict[str, Mapping[str, Any]] = {}
    incoming_order: list[str] = []
    for row in incoming_rows:
        mapped = _as_mapping(row)
        item_id = str(mapped["item_id"])
        if item_id not in incoming_map:
            incoming_order.append(item_id)
        incoming_map[item_id] = mapped

    added: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    unchanged_count = 0

    for item_id in incoming_order:
        row = incoming_map[item_id]
        old = existing_map.get(item_id)
        if old is None:
            added.append(dict(row))
            continue
        changes: dict[str, list[Any]] = {}
        for field in COMPARE_FIELDS:
            before = _field_value(old, field)
            after = _field_value(row, field)
            if before != after:
                changes[field] = [before, after]
        if changes:
            changed.append({"item_id": item_id, "changes": changes})
        else:
            unchanged_count += 1

    removed = [
        dict(existing_map[item_id])
        for item_id in existing_map
        if item_id not in incoming_map
    ]
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged_count": unchanged_count,
    }


def validate_full_snapshot(
    parsed: Mapping[str, Any],
    *,
    pagination_complete: bool = True,
    is_private: bool = False,
    network_ok: bool = True,
) -> dict[str, Any]:
    """校验全量快照是否可原子生效。不完整时不得清仓。"""
    reasons: list[str] = []
    if not pagination_complete:
        reasons.append("pagination_incomplete")
    if is_private:
        reasons.append("inventory_private")
    if not network_ok:
        reasons.append("network_failed")
    errors = parsed.get("errors") or []
    if errors:
        reasons.append("parse_errors")
    rows = parsed.get("rows") or []
    if not rows:
        reasons.append("empty_snapshot")
    return {"valid": len(reasons) == 0, "reasons": reasons}


def mark_tracking_base(
    item: Mapping[str, Any],
    price_cents: int | None,
    at: str,
) -> dict[str, Any]:
    """仅在尚无跟踪基准时写入首次有效报价及时间；后续不改。"""
    result = dict(item)
    if result.get("tracking_base_price_cents") is None and price_cents is not None:
        result["tracking_base_price_cents"] = int(price_cents)
        result["tracking_base_at"] = at
    return result


def merge_identity(
    old_item: Mapping[str, Any],
    new_row: Mapping[str, Any],
) -> dict[str, Any]:
    """asset_id 变化无法匹配时标记人工匹配，且不自动改写成本。"""
    result = dict(old_item)
    old_asset = _norm_asset_id(old_item.get("asset_id"))
    new_asset = _norm_asset_id(new_row.get("asset_id"))
    old_id = str(old_item.get("item_id") or "")
    new_id = str(new_row.get("item_id") or "")
    identity_changed = (old_asset != new_asset) or (old_id and new_id and old_id != new_id)
    if identity_changed:
        result["needs_manual_match"] = True
        # 成本、日期、跟踪基准保持原值，禁止仅凭名称串改。
        result["acquired_price_cents"] = old_item.get("acquired_price_cents")
        result["acquired_date"] = old_item.get("acquired_date")
        result["tracking_base_price_cents"] = old_item.get("tracking_base_price_cents")
        result["tracking_base_at"] = old_item.get("tracking_base_at")
    return result
