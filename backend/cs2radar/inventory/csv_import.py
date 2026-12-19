"""CSV 模板、解析、预览、确认导入、成本编辑与持仓加载。

金额用 Decimal 转为整数分，禁止浮点运算。时间由调用方显式传入。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import uuid
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Mapping

from .snapshots import diff_holdings

CSV_COLUMNS = [
    "asset_id",
    "market_hash_name",
    "quantity",
    "tradable",
    "acquired_date",
    "acquired_price_cny",
    "notes",
]

MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_LINES = 5000
MAX_NAME_LEN = 200
MAX_NOTES_LEN = 200

_QUANTITY_RE = re.compile(r"^[1-9][0-9]*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PRICE_RE = re.compile(r"^\d+(\.\d{1,2})?$")

_TRADABLE_TRUE = {"true", "1", "可交易"}
_TRADABLE_FALSE = {"false", "0", "不可交易"}

HOLDING_COLUMNS = (
    "item_id",
    "asset_id",
    "market_hash_name",
    "quantity",
    "tradable",
    "locked_until",
    "acquired_date",
    "acquired_price_cents",
    "tracking_base_price_cents",
    "tracking_base_at",
    "local_only",
    "needs_manual_match",
    "notes",
    "updated_at",
)

_UPDATEABLE_FIELDS = (
    "asset_id",
    "market_hash_name",
    "quantity",
    "tradable",
    "acquired_date",
    "acquired_price_cents",
    "notes",
)


def csv_template() -> str:
    """返回带 UTF-8 BOM 的模板：表头 + 1 行示例（asset_id 保留前导零）。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    writer.writerow(
        [
            "000123",
            "AK-47 | Redline (Field-Tested)",
            "1",
            "可交易",
            "2026-01-15",
            "88.50",
            "模板示例",
        ]
    )
    return "\ufeff" + buf.getvalue()


def make_local_id(
    market_hash_name: str,
    acquired_date: str | None,
    acquired_price_cents: int | None,
    seq: int = 0,
) -> str:
    price_part = "" if acquired_price_cents is None else str(acquired_price_cents)
    payload = f"local|{market_hash_name}|{acquired_date or ''}|{price_part}|{seq}"
    digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]
    return f"loc_{digest}"


def _issue(line: int | None, field: str | None, message: str) -> dict[str, Any]:
    return {"line": line, "field": field, "message": message}


def _strip_bom(text: str) -> str:
    if text.startswith("\ufeff"):
        return text[1:]
    return text


def _parse_tradable(raw: str) -> tuple[bool | None, str | None]:
    value = raw.strip()
    if value == "":
        return None, None
    key = value.lower() if value.isascii() else value
    if key in _TRADABLE_TRUE or value in _TRADABLE_TRUE:
        return True, None
    if key in _TRADABLE_FALSE or value in _TRADABLE_FALSE:
        return False, None
    return None, "tradable 必须为 true/false/1/0/可交易/不可交易 或空"


def _parse_date(raw: str) -> tuple[str | None, str | None]:
    value = raw.strip()
    if value == "":
        return None, None
    if not _DATE_RE.fullmatch(value):
        return None, "acquired_date 必须为 YYYY-MM-DD 或空"
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None, "acquired_date 不是真实日期"
    if parsed.isoformat() != value:
        return None, "acquired_date 不是真实日期"
    return value, None


def parse_price_cny_to_cents(raw: str | None) -> tuple[int | None, str | None]:
    """将元字符串解析为分。None/空 → None。非负、最多两位小数。"""
    if raw is None:
        return None, None
    value = str(raw).strip()
    if value == "":
        return None, None
    if not _PRICE_RE.fullmatch(value):
        return None, "acquired_price_cny 必须为非负十进制且最多两位小数"
    amount = Decimal(value)
    cents = amount * Decimal(100)
    if cents != cents.to_integral_value():
        return None, "acquired_price_cny 小数位无效"
    return int(cents), None


def _parse_quantity(raw: str) -> tuple[int | None, str | None]:
    value = raw.strip()
    if value == "" or not _QUANTITY_RE.fullmatch(value):
        return None, "quantity 必须为正整数且 ≥1"
    return int(value), None


def parse_csv(text: str) -> dict[str, Any]:
    """解析 CSV。全局错误时 rows 为空；单行错误不丢弃其他合法行。"""
    if text is None:
        text = ""
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig")
    else:
        text = _strip_bom(str(text))

    encoded = text.encode("utf-8")
    total_lines = 0 if text == "" else len(text.splitlines())
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if len(encoded) > MAX_CSV_BYTES:
        errors.append(_issue(None, None, "csv_too_large"))
        return {
            "rows": [],
            "errors": errors,
            "warnings": warnings,
            "total_lines": total_lines,
        }
    if total_lines > MAX_CSV_LINES:
        errors.append(_issue(None, None, "csv_too_many_lines"))
        return {
            "rows": [],
            "errors": errors,
            "warnings": warnings,
            "total_lines": total_lines,
        }
    if text.strip() == "":
        errors.append(_issue(1, "header", "missing_header"))
        return {
            "rows": [],
            "errors": errors,
            "warnings": warnings,
            "total_lines": total_lines,
        }

    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        errors.append(_issue(1, "header", "missing_header"))
        return {
            "rows": [],
            "errors": errors,
            "warnings": warnings,
            "total_lines": total_lines,
        }

    header_norm = [cell.strip() for cell in header]
    if header_norm != CSV_COLUMNS:
        errors.append(_issue(1, "header", "header_must_match_exactly_7_columns"))
        return {
            "rows": [],
            "errors": errors,
            "warnings": warnings,
            "total_lines": total_lines,
        }

    validated: list[dict[str, Any]] = []
    line_no = 1
    for raw_row in reader:
        line_no += 1
        if not raw_row or all(str(cell).strip() == "" for cell in raw_row):
            continue
        if len(raw_row) != 7:
            errors.append(_issue(line_no, None, "row_must_have_exactly_7_columns"))
            continue

        cells = {CSV_COLUMNS[i]: (raw_row[i] if raw_row[i] is not None else "") for i in range(7)}
        row_errors: list[dict[str, Any]] = []

        asset_id_raw = str(cells["asset_id"]).strip()
        asset_id = asset_id_raw if asset_id_raw != "" else None

        name = str(cells["market_hash_name"]).strip()
        if name == "":
            row_errors.append(_issue(line_no, "market_hash_name", "market_hash_name 必填"))
        elif len(name) > MAX_NAME_LEN:
            row_errors.append(_issue(line_no, "market_hash_name", "market_hash_name 不得超过 200 字符"))

        quantity, qty_err = _parse_quantity(str(cells["quantity"]))
        if qty_err:
            row_errors.append(_issue(line_no, "quantity", qty_err))

        tradable, tradable_err = _parse_tradable(str(cells["tradable"]))
        if tradable_err:
            row_errors.append(_issue(line_no, "tradable", tradable_err))

        acquired_date, date_err = _parse_date(str(cells["acquired_date"]))
        if date_err:
            row_errors.append(_issue(line_no, "acquired_date", date_err))

        price_cents, price_err = parse_price_cny_to_cents(str(cells["acquired_price_cny"]))
        if price_err:
            row_errors.append(_issue(line_no, "acquired_price_cny", price_err))

        notes_raw = str(cells["notes"]).strip()
        notes: str | None
        if notes_raw == "":
            notes = None
        elif len(notes_raw) > MAX_NOTES_LEN:
            row_errors.append(_issue(line_no, "notes", "notes 不得超过 200 字符"))
            notes = None
        else:
            notes = notes_raw

        if row_errors:
            errors.extend(row_errors)
            continue

        validated.append(
            {
                "item_id": asset_id or "",
                "asset_id": asset_id,
                "market_hash_name": name,
                "quantity": quantity,
                "tradable": tradable,
                "acquired_date": acquired_date,
                "acquired_price_cents": price_cents,
                "notes": notes,
                "local_only": False,
                "needs_manual_match": False,
                "line": line_no,
            }
        )

    merged: list[dict[str, Any]] = []
    seen_asset: dict[str, int] = {}
    for row in validated:
        asset_id = row["asset_id"]
        if asset_id:
            if asset_id in seen_asset:
                prev = merged[seen_asset[asset_id]]
                if prev["market_hash_name"] != row["market_hash_name"]:
                    errors.append(
                        _issue(
                            row["line"],
                            "asset_id",
                            "duplicate_asset_id_name_conflict",
                        )
                    )
                    continue
                prev["quantity"] = int(prev["quantity"]) + int(row["quantity"])
                warnings.append(
                    _issue(
                        row["line"],
                        "asset_id",
                        f"duplicate_asset_merged:lines={prev['line']},{row['line']}",
                    )
                )
                if prev["acquired_price_cents"] != row["acquired_price_cents"]:
                    warnings.append(
                        _issue(row["line"], "acquired_price_cny", "duplicate_asset_price_kept_first")
                    )
                continue
            seen_asset[asset_id] = len(merged)
            row["item_id"] = asset_id
            merged.append(row)
        else:
            merged.append(row)

    combo_counts: Counter[tuple[Any, ...]] = Counter()
    for row in merged:
        if not row["asset_id"]:
            combo_counts[
                (row["market_hash_name"], row["acquired_date"], row["acquired_price_cents"])
            ] += 1

    combo_seq: dict[tuple[Any, ...], int] = defaultdict(int)
    rows: list[dict[str, Any]] = []
    for row in merged:
        if not row["asset_id"]:
            combo = (row["market_hash_name"], row["acquired_date"], row["acquired_price_cents"])
            seq = combo_seq[combo]
            combo_seq[combo] += 1
            row["item_id"] = make_local_id(
                row["market_hash_name"],
                row["acquired_date"],
                row["acquired_price_cents"],
                seq,
            )
            row["local_only"] = True
            row["needs_manual_match"] = combo_counts[combo] > 1
            row["asset_id"] = None
        else:
            row["item_id"] = row["asset_id"]
            row["local_only"] = False
            row["needs_manual_match"] = False
        rows.append(row)

    return {
        "rows": rows,
        "errors": errors,
        "warnings": warnings,
        "total_lines": total_lines,
    }


def preview_import(
    existing: list[Mapping[str, Any]],
    parsed: Mapping[str, Any],
    mode: Literal["snapshot", "incremental"],
) -> dict[str, Any]:
    if mode not in ("snapshot", "incremental"):
        raise ValueError("mode must be snapshot or incremental")

    rows = list(parsed.get("rows") or [])
    errors = list(parsed.get("errors") or [])
    warnings = list(parsed.get("warnings") or [])
    diff = diff_holdings(existing, rows)

    added = diff["added"]
    removed = diff["removed"] if mode == "snapshot" else []
    changed = diff["changed"]
    unchanged_count = diff["unchanged_count"]

    needs_clear_confirm = False
    can_confirm = len(errors) == 0

    if mode == "snapshot" and len(rows) == 0 and len(existing) > 0:
        needs_clear_confirm = True
        can_confirm = False
        warnings.append(_issue(None, None, "empty_snapshot_requires_explicit_clear_confirm"))

    if errors:
        can_confirm = False

    summary = {
        "added": len(added),
        "removed": len(removed),
        "changed": len(changed),
        "unchanged": unchanged_count,
        "error_count": len(errors),
    }
    return {
        "mode": mode,
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged_count": unchanged_count,
        "errors": errors,
        "warnings": warnings,
        "needs_clear_confirm": needs_clear_confirm,
        "can_confirm": can_confirm,
        "summary": summary,
    }


def _tradable_to_db(value: Any) -> int | None:
    if value is None:
        return None
    return 1 if bool(value) else 0


def _bool_to_db(value: Any) -> int:
    return 1 if bool(value) else 0


def _tradable_from_db(value: Any) -> bool | None:
    if value is None:
        return None
    return bool(int(value))


def row_to_holding(row: Mapping[str, Any] | sqlite3.Row | tuple[Any, ...]) -> dict[str, Any]:
    if isinstance(row, sqlite3.Row):
        data = {key: row[key] for key in row.keys()}
    elif isinstance(row, Mapping):
        data = dict(row)
    else:
        data = {HOLDING_COLUMNS[i]: row[i] for i in range(len(HOLDING_COLUMNS))}
    return {
        "item_id": str(data["item_id"]),
        "asset_id": None if data.get("asset_id") in (None, "") else str(data["asset_id"]),
        "market_hash_name": data["market_hash_name"],
        "quantity": int(data["quantity"]),
        "tradable": _tradable_from_db(data.get("tradable")),
        "locked_until": data.get("locked_until"),
        "acquired_date": data.get("acquired_date"),
        "acquired_price_cents": (
            None if data.get("acquired_price_cents") is None else int(data["acquired_price_cents"])
        ),
        "tracking_base_price_cents": (
            None
            if data.get("tracking_base_price_cents") is None
            else int(data["tracking_base_price_cents"])
        ),
        "tracking_base_at": data.get("tracking_base_at"),
        "local_only": bool(int(data.get("local_only") or 0)),
        "needs_manual_match": bool(int(data.get("needs_manual_match") or 0)),
        "notes": data.get("notes"),
        "updated_at": data["updated_at"],
    }


def load_holdings(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    cur = conn.execute(
        "SELECT " + ", ".join(HOLDING_COLUMNS) + " FROM holdings ORDER BY item_id"
    )
    cols = [d[0] for d in cur.description]
    return [row_to_holding(dict(zip(cols, rec))) for rec in cur.fetchall()]


def _load_holding(conn: sqlite3.Connection, item_id: str) -> dict[str, Any] | None:
    cur = conn.execute(
        "SELECT " + ", ".join(HOLDING_COLUMNS) + " FROM holdings WHERE item_id = ?",
        (item_id,),
    )
    rec = cur.fetchone()
    if rec is None:
        return None
    cols = [d[0] for d in cur.description]
    return row_to_holding(dict(zip(cols, rec)))


def edit_cost(
    item_id: str,
    acquired_price_cny: str | None,
    acquired_date: str | None,
) -> dict[str, Any]:
    """纯校验：日期/金额→分。None 表示清空。"""
    errors: list[dict[str, Any]] = []
    if not item_id or not str(item_id).strip():
        errors.append(_issue(None, "item_id", "item_id 必填"))

    price_cents: int | None
    if acquired_price_cny is None:
        price_cents = None
    else:
        price_cents, price_err = parse_price_cny_to_cents(acquired_price_cny)
        if price_err:
            errors.append(_issue(None, "acquired_price_cny", price_err))

    date_value: str | None
    if acquired_date is None:
        date_value = None
    else:
        date_value, date_err = _parse_date(str(acquired_date))
        if date_err:
            errors.append(_issue(None, "acquired_date", date_err))

    return {
        "ok": len(errors) == 0,
        "item_id": item_id,
        "acquired_price_cents": price_cents if not errors else None,
        "acquired_date": date_value if not errors else None,
        "errors": errors,
    }


def apply_cost_edit(
    conn: sqlite3.Connection,
    item_id: str,
    acquired_price_cny: str | None,
    acquired_date: str | None,
    now: str,
) -> dict[str, Any]:
    checked = edit_cost(item_id, acquired_price_cny, acquired_date)
    if not checked["ok"]:
        raise ValueError(checked["errors"])
    existing = _load_holding(conn, item_id)
    if existing is None:
        raise KeyError(item_id)
    conn.execute(
        """
        UPDATE holdings
           SET acquired_price_cents = ?,
               acquired_date = ?,
               updated_at = ?
         WHERE item_id = ?
        """,
        (checked["acquired_price_cents"], checked["acquired_date"], now, item_id),
    )
    updated = _load_holding(conn, item_id)
    if updated is None:
        raise KeyError(item_id)
    return updated


def _existing_by_id(existing: list[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {str(item["item_id"]): item for item in existing}


def _insert_holding(conn: sqlite3.Connection, row: Mapping[str, Any], now: str) -> None:
    conn.execute(
        """
        INSERT INTO holdings (
            item_id, asset_id, market_hash_name, quantity, tradable, locked_until,
            acquired_date, acquired_price_cents, tracking_base_price_cents, tracking_base_at,
            local_only, needs_manual_match, notes, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["item_id"],
            row.get("asset_id"),
            row["market_hash_name"],
            int(row["quantity"]),
            _tradable_to_db(row.get("tradable")),
            None,
            row.get("acquired_date"),
            row.get("acquired_price_cents"),
            None,
            None,
            _bool_to_db(row.get("local_only")),
            _bool_to_db(row.get("needs_manual_match")),
            row.get("notes"),
            now,
        ),
    )


def _update_holding(
    conn: sqlite3.Connection,
    item_id: str,
    incoming: Mapping[str, Any],
    changes: Mapping[str, Any],
    now: str,
) -> None:
    assignments: list[str] = []
    values: list[Any] = []
    for field in _UPDATEABLE_FIELDS:
        if field in changes:
            assignments.append(f"{field} = ?")
            raw = incoming.get(field)
            if field == "tradable":
                values.append(_tradable_to_db(raw))
            else:
                values.append(raw)
    assignments.append("updated_at = ?")
    values.append(now)
    values.append(item_id)
    conn.execute(
        f"UPDATE holdings SET {', '.join(assignments)} WHERE item_id = ?",
        values,
    )


def _insert_event(
    conn: sqlite3.Connection,
    *,
    at: str,
    event_type: str,
    item_id: str | None,
    asset_id: str | None,
    market_hash_name: str | None,
    quantity: int | None,
    price_cents: int | None,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    details_json = json.dumps(details or {}, ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO inventory_events (
            at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            at,
            event_type,
            item_id,
            asset_id,
            market_hash_name,
            quantity,
            price_cents,
            details_json,
        ),
    )
    return {
        "event_type": event_type,
        "item_id": item_id,
        "market_hash_name": market_hash_name,
        "quantity": quantity,
        "price_cents": price_cents,
        "at": at,
    }


def _replay_if_present(conn: sqlite3.Connection, request_id: str | None) -> dict[str, Any] | None:
    if not request_id:
        return None
    cur = conn.execute(
        "SELECT result_json FROM imports WHERE request_id = ?",
        (request_id,),
    )
    rec = cur.fetchone()
    if rec is None:
        return None
    payload = rec[0] if not isinstance(rec, sqlite3.Row) else rec["result_json"]
    result = json.loads(payload)
    result["replayed"] = True
    return result


def apply_import(
    conn: sqlite3.Connection,
    existing: list[Mapping[str, Any]],
    csv_text: str,
    *,
    mode: str,
    confirm: bool,
    confirm_clear: bool,
    now: str,
    request_id: str | None = None,
) -> dict[str, Any]:
    if not confirm:
        return {"applied": False, "reason": "not_confirmed"}

    replayed = _replay_if_present(conn, request_id)
    if replayed is not None:
        return replayed

    parsed = parse_csv(csv_text)
    preview = preview_import(existing, parsed, mode)  # type: ignore[arg-type]

    if parsed.get("errors"):
        return {
            "applied": False,
            "reason": "has_errors",
            "errors": parsed["errors"],
            "preview": preview,
        }

    if (
        mode == "snapshot"
        and len(parsed.get("rows") or []) == 0
        and len(existing) > 0
        and not confirm_clear
    ):
        return {
            "applied": False,
            "reason": "empty_snapshot_requires_clear_confirm",
            "needs_clear_confirm": True,
            "preview": preview,
        }

    if not preview["can_confirm"] and not (
        preview.get("needs_clear_confirm") and confirm_clear and not parsed.get("errors")
    ):
        reason = (
            "empty_snapshot_requires_clear_confirm"
            if preview.get("needs_clear_confirm")
            else "has_errors"
        )
        return {
            "applied": False,
            "reason": reason,
            "needs_clear_confirm": bool(preview.get("needs_clear_confirm")),
            "preview": preview,
        }

    import_id = request_id or f"imp_{uuid.uuid4()}"
    incoming_by_id = {str(row["item_id"]): row for row in parsed["rows"]}
    existing_by_id = _existing_by_id(existing)

    old_isolation = conn.isolation_level
    began = False
    used_savepoint = False
    try:
        if conn.in_transaction:
            conn.execute("SAVEPOINT apply_import")
            used_savepoint = True
        else:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            began = True

        replayed = _replay_if_present(conn, import_id if request_id else None)
        if replayed is not None:
            if used_savepoint:
                conn.execute("RELEASE SAVEPOINT apply_import")
            elif began:
                conn.execute("COMMIT")
                began = False
            return replayed

        events: list[dict[str, Any]] = []

        for item in preview["removed"]:
            item_id = str(item["item_id"])
            conn.execute("DELETE FROM holdings WHERE item_id = ?", (item_id,))
            events.append(
                _insert_event(
                    conn,
                    at=now,
                    event_type="removed",
                    item_id=item_id,
                    asset_id=item.get("asset_id"),
                    market_hash_name=item.get("market_hash_name"),
                    quantity=int(item.get("quantity") or 0),
                    price_cents=None,
                    details={"mode": mode},
                )
            )

        for row in preview["added"]:
            _insert_holding(conn, row, now)
            events.append(
                _insert_event(
                    conn,
                    at=now,
                    event_type="added",
                    item_id=str(row["item_id"]),
                    asset_id=row.get("asset_id"),
                    market_hash_name=row.get("market_hash_name"),
                    quantity=int(row["quantity"]),
                    price_cents=row.get("acquired_price_cents"),
                    details={"mode": mode},
                )
            )

        for change in preview["changed"]:
            item_id = str(change["item_id"])
            incoming = incoming_by_id[item_id]
            _update_holding(conn, item_id, incoming, change.get("changes") or {}, now)
            old = existing_by_id.get(item_id) or {}
            events.append(
                _insert_event(
                    conn,
                    at=now,
                    event_type="updated",
                    item_id=item_id,
                    asset_id=incoming.get("asset_id"),
                    market_hash_name=incoming.get("market_hash_name"),
                    quantity=int(incoming["quantity"]),
                    price_cents=incoming.get("acquired_price_cents"),
                    details={
                        "mode": mode,
                        "changes": change.get("changes"),
                        "before_quantity": old.get("quantity"),
                    },
                )
            )

        result = {
            "import_id": import_id,
            "applied": True,
            "replayed": False,
            "added": len(preview["added"]),
            "removed": len(preview["removed"]),
            "changed": len(preview["changed"]),
            "unchanged": preview["unchanged_count"],
            "events": events,
            "summary": preview["summary"],
        }
        conn.execute(
            "INSERT INTO imports (request_id, at, mode, result_json) VALUES (?, ?, ?, ?)",
            (import_id, now, mode, json.dumps(result, ensure_ascii=False)),
        )
        if used_savepoint:
            conn.execute("RELEASE SAVEPOINT apply_import")
        else:
            conn.execute("COMMIT")
            began = False
        return result
    except Exception:
        if used_savepoint:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT apply_import")
                conn.execute("RELEASE SAVEPOINT apply_import")
            except sqlite3.Error:
                pass
        elif began:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        if not used_savepoint:
            conn.isolation_level = old_isolation
