"""库存 CSV / 快照 / 身份 / 幂等 / 回退测试。使用 tmp_path 独立 sqlite。"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from cs2radar.inventory.csv_import import (
    CSV_COLUMNS,
    apply_cost_edit,
    apply_import,
    csv_template,
    edit_cost,
    load_holdings,
    make_local_id,
    parse_csv,
    parse_price_cny_to_cents,
    preview_import,
)
from cs2radar.inventory.snapshots import (
    diff_holdings,
    mark_tracking_base,
    merge_identity,
    validate_full_snapshot,
)
from cs2radar.inventory.steam_source import (
    CsvSource,
    InventorySourceUnavailable,
    SteamInventorySource,
    create_source,
    register_source,
)

NOW = "2026-12-19T12:00:00Z"
HEADER = ",".join(CSV_COLUMNS)

MINIMAL_DDL = """
CREATE TABLE holdings(
    item_id TEXT PRIMARY KEY,
    asset_id TEXT,
    market_hash_name TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    tradable INTEGER NULL,
    locked_until TEXT,
    acquired_date TEXT,
    acquired_price_cents INTEGER,
    tracking_base_price_cents INTEGER,
    tracking_base_at TEXT,
    local_only INTEGER NOT NULL DEFAULT 0,
    needs_manual_match INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE inventory_events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    event_type TEXT NOT NULL,
    item_id TEXT,
    asset_id TEXT,
    market_hash_name TEXT,
    quantity INTEGER,
    price_cents INTEGER,
    details_json TEXT
);
CREATE TABLE imports(
    request_id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    mode TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE TABLE kv(
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);
"""


def _csv(*rows: str, bom: bool = False) -> str:
    body = HEADER + "\n" + "\n".join(rows) + ("\n" if rows else "")
    return ("\ufeff" + body) if bom else body


def _row(
    asset_id: str = "000123",
    name: str = "AK-47 | Redline (Field-Tested)",
    quantity: str = "1",
    tradable: str = "true",
    acquired_date: str = "2026-01-15",
    price: str = "88.50",
    notes: str = "",
) -> str:
    return ",".join([asset_id, name, quantity, tradable, acquired_date, price, notes])


def _connect(tmp_path: Path) -> sqlite3.Connection:
    db_path = tmp_path / "inventory.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(MINIMAL_DDL)
    conn.commit()
    return conn


def _holding(
    item_id: str,
    *,
    asset_id: str | None = None,
    name: str = "AK-47 | Redline (Field-Tested)",
    quantity: int = 1,
    tradable: bool | None = True,
    acquired_date: str | None = "2026-01-15",
    price_cents: int | None = 8850,
    notes: str | None = None,
    tracking_base: int | None = None,
    tracking_at: str | None = None,
    local_only: bool = False,
    needs_manual_match: bool = False,
) -> dict:
    return {
        "item_id": item_id,
        "asset_id": asset_id if asset_id is not None else item_id,
        "market_hash_name": name,
        "quantity": quantity,
        "tradable": tradable,
        "locked_until": None,
        "acquired_date": acquired_date,
        "acquired_price_cents": price_cents,
        "tracking_base_price_cents": tracking_base,
        "tracking_base_at": tracking_at,
        "local_only": local_only,
        "needs_manual_match": needs_manual_match,
        "notes": notes,
        "updated_at": NOW,
    }


def _insert_holding(conn: sqlite3.Connection, item: dict) -> None:
    conn.execute(
        """
        INSERT INTO holdings (
            item_id, asset_id, market_hash_name, quantity, tradable, locked_until,
            acquired_date, acquired_price_cents, tracking_base_price_cents, tracking_base_at,
            local_only, needs_manual_match, notes, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item["item_id"],
            item["asset_id"],
            item["market_hash_name"],
            item["quantity"],
            None if item["tradable"] is None else (1 if item["tradable"] else 0),
            item["locked_until"],
            item["acquired_date"],
            item["acquired_price_cents"],
            item["tracking_base_price_cents"],
            item["tracking_base_at"],
            1 if item["local_only"] else 0,
            1 if item["needs_manual_match"] else 0,
            item["notes"],
            item["updated_at"],
        ),
    )
    conn.commit()


def test_csv_columns_fixed():
    assert CSV_COLUMNS == [
        "asset_id",
        "market_hash_name",
        "quantity",
        "tradable",
        "acquired_date",
        "acquired_price_cny",
        "notes",
    ]


def test_template_roundtrip_no_errors():
    text = csv_template()
    assert text.startswith("\ufeff")
    parsed = parse_csv(text)
    assert parsed["errors"] == []
    assert len(parsed["rows"]) == 1
    row = parsed["rows"][0]
    assert row["asset_id"] == "000123"
    assert row["item_id"] == "000123"
    assert row["acquired_price_cents"] == 8850
    assert row["tradable"] is True


def test_leading_zero_asset_id_preserved():
    parsed = parse_csv(_csv(_row(asset_id="000123")))
    assert parsed["errors"] == []
    assert parsed["rows"][0]["asset_id"] == "000123"
    assert parsed["rows"][0]["item_id"] == "000123"


def test_large_integer_asset_id_preserved():
    big = ("7656119" + "0" * 9 + "1")
    parsed = parse_csv(_csv(_row(asset_id=big)))
    assert parsed["errors"] == []
    assert parsed["rows"][0]["asset_id"] == big
    assert isinstance(parsed["rows"][0]["asset_id"], str)


def test_invalid_quantity_rejected():
    for qty in ("1.5", "0", "", "-1"):
        parsed = parse_csv(_csv(_row(quantity=qty)))
        assert parsed["rows"] == []
        assert any(err["field"] == "quantity" for err in parsed["errors"])


def test_invalid_date_rejected():
    parsed = parse_csv(_csv(_row(acquired_date="2026-02-30")))
    assert parsed["rows"] == []
    assert any(err["field"] == "acquired_date" for err in parsed["errors"])
    parsed2 = parse_csv(_csv(_row(acquired_date="2026/01/15")))
    assert any(err["field"] == "acquired_date" for err in parsed2["errors"])


def test_price_three_decimals_rejected():
    parsed = parse_csv(_csv(_row(price="1.234")))
    assert parsed["rows"] == []
    assert any(err["field"] == "acquired_price_cny" for err in parsed["errors"])


def test_empty_name_rejected():
    parsed = parse_csv(_csv(_row(name="")))
    assert parsed["rows"] == []
    assert any(err["field"] == "market_hash_name" for err in parsed["errors"])


def test_valid_row_kept_when_other_row_errors():
    parsed = parse_csv(
        _csv(
            _row(asset_id="000123"),
            _row(asset_id="000124", quantity="0"),
        )
    )
    assert len(parsed["rows"]) == 1
    assert parsed["rows"][0]["asset_id"] == "000123"
    assert parsed["errors"]


def test_duplicate_asset_id_name_conflict():
    parsed = parse_csv(
        _csv(
            _row(asset_id="000123", name="AK-47 | Redline (Field-Tested)"),
            _row(asset_id="000123", name="AWP | Asiimov (Field-Tested)"),
        )
    )
    assert len(parsed["rows"]) == 1
    assert parsed["rows"][0]["market_hash_name"] == "AK-47 | Redline (Field-Tested)"
    assert any(err["message"] == "duplicate_asset_id_name_conflict" for err in parsed["errors"])


def test_duplicate_asset_id_same_name_merge():
    parsed = parse_csv(
        _csv(
            _row(asset_id="000123", quantity="1", price="10.00"),
            _row(asset_id="000123", quantity="2", price="12.00"),
        )
    )
    assert parsed["errors"] == []
    assert len(parsed["rows"]) == 1
    assert parsed["rows"][0]["quantity"] == 3
    assert parsed["rows"][0]["acquired_price_cents"] == 1000
    messages = [w["message"] for w in parsed["warnings"]]
    assert any(msg.startswith("duplicate_asset_merged") for msg in messages)
    assert "duplicate_asset_price_kept_first" in messages


def test_empty_asset_id_stable_local_id():
    csv_text = _csv(_row(asset_id="", name="Glock-18 | Fade (Factory New)", price="99.00"))
    first = parse_csv(csv_text)
    second = parse_csv(csv_text)
    assert first["errors"] == []
    row = first["rows"][0]
    assert row["local_only"] is True
    assert row["needs_manual_match"] is False
    assert row["item_id"].startswith("loc_")
    assert row["item_id"] == second["rows"][0]["item_id"]
    assert row["item_id"] == make_local_id("Glock-18 | Fade (Factory New)", "2026-01-15", 9900, 0)


def test_empty_asset_id_duplicate_combo_needs_manual_match():
    parsed = parse_csv(
        _csv(
            _row(asset_id="", name="Glock-18 | Fade (Factory New)", price="99.00"),
            _row(asset_id="", name="Glock-18 | Fade (Factory New)", price="99.00"),
        )
    )
    assert parsed["errors"] == []
    assert len(parsed["rows"]) == 2
    ids = [row["item_id"] for row in parsed["rows"]]
    assert ids[0] != ids[1]
    assert all(row["needs_manual_match"] is True for row in parsed["rows"])
    assert all(row["local_only"] is True for row in parsed["rows"])


def test_header_mismatch_is_global_error():
    parsed = parse_csv("asset_id,market_hash_name,quantity\n000123,AK,1\n")
    assert parsed["rows"] == []
    assert parsed["errors"]
    parsed2 = parse_csv(
        "market_hash_name,asset_id,quantity,tradable,acquired_date,acquired_price_cny,notes\n"
        + _row()
        + "\n"
    )
    assert parsed2["rows"] == []
    assert parsed2["errors"][0]["field"] == "header"


def test_tradable_unknown_and_chinese_flags():
    parsed = parse_csv(
        _csv(
            _row(asset_id="a1", tradable=""),
            _row(asset_id="a2", tradable="可交易"),
            _row(asset_id="a3", tradable="不可交易"),
            _row(asset_id="a4", tradable="0"),
        )
    )
    assert parsed["errors"] == []
    flags = {row["asset_id"]: row["tradable"] for row in parsed["rows"]}
    assert flags["a1"] is None
    assert flags["a2"] is True
    assert flags["a3"] is False
    assert flags["a4"] is False


def test_decimal_price_no_float_error():
    cents_a, err_a = parse_price_cny_to_cents("0.1")
    cents_b, err_b = parse_price_cny_to_cents("0.2")
    assert err_a is None and err_b is None
    assert cents_a == 10
    assert cents_b == 20
    assert cents_a + cents_b == 30
    parsed = parse_csv(_csv(_row(price="0.1")))
    assert parsed["rows"][0]["acquired_price_cents"] == 10


def test_snapshot_added_removed_changed_unchanged():
    existing = [
        _holding("keep", quantity=1, price_cents=1000),
        _holding("gone", name="AWP | Asiimov (Field-Tested)", quantity=1),
        _holding("chg", name="M4A1-S | Printstream (Factory New)", quantity=1, price_cents=2000),
    ]
    parsed = parse_csv(
        _csv(
            _row(asset_id="keep", quantity="1", price="10.00"),
            _row(
                asset_id="chg",
                name="M4A1-S | Printstream (Factory New)",
                quantity="2",
                price="20.00",
            ),
            _row(asset_id="new1", name="Glock-18 | Fade (Factory New)", price="50.00"),
        )
    )
    preview = preview_import(existing, parsed, "snapshot")
    assert preview["can_confirm"] is True
    assert {row["item_id"] for row in preview["added"]} == {"new1"}
    assert {row["item_id"] for row in preview["removed"]} == {"gone"}
    assert preview["changed"][0]["item_id"] == "chg"
    assert preview["changed"][0]["changes"]["quantity"] == [1, 2]
    assert preview["unchanged_count"] == 1
    assert preview["summary"]["added"] == 1
    assert preview["summary"]["removed"] == 1
    assert preview["summary"]["changed"] == 1
    assert preview["summary"]["unchanged"] == 1


def test_empty_snapshot_without_confirm_does_not_clear(tmp_path):
    conn = _connect(tmp_path)
    _insert_holding(conn, _holding("000123"))
    empty = HEADER + "\n"
    parsed = parse_csv(empty)
    preview = preview_import(load_holdings(conn), parsed, "snapshot")
    assert preview["needs_clear_confirm"] is True
    assert preview["can_confirm"] is False
    assert any(
        w["message"] == "empty_snapshot_requires_explicit_clear_confirm"
        for w in preview["warnings"]
    )
    result = apply_import(
        conn,
        load_holdings(conn),
        empty,
        mode="snapshot",
        confirm=True,
        confirm_clear=False,
        now=NOW,
        request_id="imp_empty_no",
    )
    assert result["applied"] is False
    assert result["reason"] == "empty_snapshot_requires_clear_confirm"
    assert len(load_holdings(conn)) == 1
    conn.close()


def test_empty_snapshot_confirm_clear_clears_and_records_removed(tmp_path):
    conn = _connect(tmp_path)
    _insert_holding(conn, _holding("000123", quantity=2))
    empty = HEADER + "\n"
    result = apply_import(
        conn,
        load_holdings(conn),
        empty,
        mode="snapshot",
        confirm=True,
        confirm_clear=True,
        now=NOW,
        request_id="imp_empty_yes",
    )
    assert result["applied"] is True
    assert result["removed"] == 1
    assert load_holdings(conn) == []
    events = conn.execute(
        "SELECT event_type, item_id, quantity, price_cents FROM inventory_events"
    ).fetchall()
    assert events == [("removed", "000123", 2, None)]
    conn.close()


def test_partial_error_snapshot_cannot_confirm():
    existing = [_holding("000123")]
    parsed = parse_csv(
        _csv(
            _row(asset_id="000123"),
            _row(asset_id="000124", quantity="1.5"),
        )
    )
    preview = preview_import(existing, parsed, "snapshot")
    assert parsed["errors"]
    assert preview["can_confirm"] is False
    assert preview["summary"]["error_count"] >= 1


def test_incremental_does_not_remove_unseen(tmp_path):
    conn = _connect(tmp_path)
    _insert_holding(conn, _holding("keep"))
    _insert_holding(conn, _holding("stay", name="AWP | Asiimov (Field-Tested)"))
    csv_text = _csv(_row(asset_id="keep", quantity="3", price="88.50"))
    parsed = parse_csv(csv_text)
    preview = preview_import(load_holdings(conn), parsed, "incremental")
    assert preview["removed"] == []
    assert preview["changed"][0]["item_id"] == "keep"
    result = apply_import(
        conn,
        load_holdings(conn),
        csv_text,
        mode="incremental",
        confirm=True,
        confirm_clear=False,
        now=NOW,
        request_id="imp_inc",
    )
    assert result["applied"] is True
    ids = {item["item_id"] for item in load_holdings(conn)}
    assert ids == {"keep", "stay"}
    keep = next(item for item in load_holdings(conn) if item["item_id"] == "keep")
    assert keep["quantity"] == 3
    conn.close()


def test_idempotent_replay_same_request_id(tmp_path):
    conn = _connect(tmp_path)
    csv_text = _csv(_row(asset_id="000123"))
    first = apply_import(
        conn,
        load_holdings(conn),
        csv_text,
        mode="snapshot",
        confirm=True,
        confirm_clear=False,
        now=NOW,
        request_id="imp_same",
    )
    assert first["applied"] is True
    assert first["replayed"] is False
    event_count = conn.execute("SELECT COUNT(*) FROM inventory_events").fetchone()[0]
    second = apply_import(
        conn,
        load_holdings(conn),
        csv_text,
        mode="snapshot",
        confirm=True,
        confirm_clear=False,
        now=NOW,
        request_id="imp_same",
    )
    assert second["replayed"] is True
    assert second["import_id"] == "imp_same"
    assert conn.execute("SELECT COUNT(*) FROM inventory_events").fetchone()[0] == event_count
    assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 1
    conn.close()


def test_cost_edit_does_not_overwrite_tracking_base(tmp_path):
    conn = _connect(tmp_path)
    _insert_holding(
        conn,
        _holding("000123", price_cents=8850, tracking_base=12000, tracking_at=NOW),
    )
    updated = apply_cost_edit(conn, "000123", "99.90", "2026-02-01", NOW)
    conn.commit()
    assert updated["acquired_price_cents"] == 9990
    assert updated["acquired_date"] == "2026-02-01"
    assert updated["tracking_base_price_cents"] == 12000
    assert updated["tracking_base_at"] == NOW
    loaded = load_holdings(conn)[0]
    assert loaded["tracking_base_price_cents"] == 12000

    parsed = parse_csv(_csv(_row(asset_id="000123", price="99.90", acquired_date="2026-02-01")))
    preview = preview_import(load_holdings(conn), parsed, "snapshot")
    assert preview["changed"] == []
    assert preview["unchanged_count"] == 1

    parsed_cost_only = parse_csv(
        _csv(_row(asset_id="000123", price="77.00", acquired_date="2026-02-01"))
    )
    preview2 = preview_import(load_holdings(conn), parsed_cost_only, "snapshot")
    assert preview2["changed"][0]["changes"].keys() == {"acquired_price_cents"}
    conn.close()


def test_apply_import_does_not_set_tracking_base_from_cost(tmp_path):
    conn = _connect(tmp_path)
    csv_text = _csv(_row(asset_id="000123", price="88.50"))
    apply_import(
        conn,
        [],
        csv_text,
        mode="snapshot",
        confirm=True,
        confirm_clear=False,
        now=NOW,
        request_id="imp_base",
    )
    item = load_holdings(conn)[0]
    assert item["acquired_price_cents"] == 8850
    assert item["tracking_base_price_cents"] is None
    assert item["tracking_base_at"] is None
    conn.close()


def test_changed_import_does_not_overwrite_tracking_base(tmp_path):
    conn = _connect(tmp_path)
    _insert_holding(
        conn,
        _holding("000123", quantity=1, price_cents=8850, tracking_base=15000, tracking_at=NOW),
    )
    csv_text = _csv(_row(asset_id="000123", quantity="4", price="10.00"))
    apply_import(
        conn,
        load_holdings(conn),
        csv_text,
        mode="snapshot",
        confirm=True,
        confirm_clear=False,
        now=NOW,
        request_id="imp_chg_base",
    )
    item = load_holdings(conn)[0]
    assert item["quantity"] == 4
    assert item["acquired_price_cents"] == 1000
    assert item["tracking_base_price_cents"] == 15000
    assert item["tracking_base_at"] == NOW
    events = conn.execute("SELECT event_type FROM inventory_events").fetchall()
    assert events == [("updated",)]
    conn.close()


def test_steam_source_unavailable_no_network():
    src = SteamInventorySource()
    status = src.status()
    assert status == {
        "available": False,
        "mode": "csv",
        "reason": "requires_publisher_key_and_explicit_license",
        "verified": False,
    }
    with pytest.raises(InventorySourceUnavailable):
        asyncio.run(src.fetch_full(("7656119" + "0" * 9 + "0")))
    default = create_source(("7656119" + "0" * 9 + "0"), publisher_key_present=True)
    assert isinstance(default, CsvSource)
    assert default.status()["available"] is True
    assert default.status()["mode"] == "csv"
    assert default.status()["verified"] is True
    steam = create_source(
        ("7656119" + "0" * 9 + "0"),
        publisher_key_present=True,
        allow_steam_auto=True,
    )
    assert isinstance(steam, SteamInventorySource)
    assert steam.status()["verified"] is False
    with pytest.raises(InventorySourceUnavailable):
        asyncio.run(steam.fetch_full(("7656119" + "0" * 9 + "0")))


def test_apply_rollback_on_mid_failure(tmp_path):
    conn = _connect(tmp_path)
    _insert_holding(conn, _holding("keep", quantity=1))
    conn.execute(
        """
        CREATE TRIGGER fail_on_event
        AFTER INSERT ON inventory_events
        BEGIN
            SELECT RAISE(ABORT, 'simulated failure');
        END;
        """
    )
    conn.commit()
    csv_text = _csv(_row(asset_id="new1", name="Glock-18 | Fade (Factory New)"))
    with pytest.raises(sqlite3.Error):
        apply_import(
            conn,
            load_holdings(conn),
            csv_text,
            mode="snapshot",
            confirm=True,
            confirm_clear=False,
            now=NOW,
            request_id="imp_fail",
        )
    holdings = load_holdings(conn)
    assert [item["item_id"] for item in holdings] == ["keep"]
    assert conn.execute("SELECT COUNT(*) FROM inventory_events").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0
    conn.close()


def test_not_confirmed_does_not_write(tmp_path):
    conn = _connect(tmp_path)
    result = apply_import(
        conn,
        [],
        _csv(_row()),
        mode="snapshot",
        confirm=False,
        confirm_clear=False,
        now=NOW,
        request_id="imp_nc",
    )
    assert result == {"applied": False, "reason": "not_confirmed"}
    assert load_holdings(conn) == []
    conn.close()


def test_partial_error_apply_does_not_write(tmp_path):
    conn = _connect(tmp_path)
    _insert_holding(conn, _holding("000123"))
    csv_text = _csv(
        _row(asset_id="000123"),
        _row(asset_id="000124", quantity="0"),
    )
    result = apply_import(
        conn,
        load_holdings(conn),
        csv_text,
        mode="snapshot",
        confirm=True,
        confirm_clear=False,
        now=NOW,
        request_id="imp_partial",
    )
    assert result["applied"] is False
    assert result["reason"] == "has_errors"
    assert [item["item_id"] for item in load_holdings(conn)] == ["000123"]
    conn.close()


def test_mark_tracking_base_first_only():
    item = _holding("000123", tracking_base=None, tracking_at=None)
    first = mark_tracking_base(item, 12345, NOW)
    assert first["tracking_base_price_cents"] == 12345
    assert first["tracking_base_at"] == NOW
    second = mark_tracking_base(first, 99999, "2026-12-20T00:00:00Z")
    assert second["tracking_base_price_cents"] == 12345
    assert second["tracking_base_at"] == NOW


def test_validate_full_snapshot_rejects_incomplete():
    parsed = parse_csv(_csv(_row()))
    ok = validate_full_snapshot(parsed)
    assert ok["valid"] is True
    bad = validate_full_snapshot(
        parsed,
        pagination_complete=False,
        is_private=True,
        network_ok=False,
    )
    assert bad["valid"] is False
    assert "pagination_incomplete" in bad["reasons"]
    assert "inventory_private" in bad["reasons"]
    assert "network_failed" in bad["reasons"]
    empty = validate_full_snapshot({"rows": [], "errors": []})
    assert empty["valid"] is False
    assert "empty_snapshot" in empty["reasons"]


def test_merge_identity_does_not_rewrite_cost():
    old = _holding(
        "000123",
        price_cents=8850,
        acquired_date="2026-01-15",
        tracking_base=12000,
        tracking_at=NOW,
    )
    new_row = {
        "item_id": "999999",
        "asset_id": "999999",
        "market_hash_name": old["market_hash_name"],
        "acquired_price_cents": 1,
        "acquired_date": "2020-01-01",
    }
    merged = merge_identity(old, new_row)
    assert merged["needs_manual_match"] is True
    assert merged["acquired_price_cents"] == 8850
    assert merged["acquired_date"] == "2026-01-15"
    assert merged["tracking_base_price_cents"] == 12000
    assert merged["item_id"] == "000123"


def test_diff_holdings_helper():
    existing = [_holding("a"), _holding("b", name="AWP | Asiimov (Field-Tested)")]
    incoming = [
        _holding("a"),
        _holding("c", name="Glock-18 | Fade (Factory New)"),
    ]
    diff = diff_holdings(existing, incoming)
    assert [row["item_id"] for row in diff["added"]] == ["c"]
    assert [row["item_id"] for row in diff["removed"]] == ["b"]
    assert diff["unchanged_count"] == 1


def test_edit_cost_validation_and_clear():
    ok = edit_cost("000123", "12.34", "2026-03-01")
    assert ok["ok"] is True
    assert ok["acquired_price_cents"] == 1234
    cleared = edit_cost("000123", None, None)
    assert cleared["ok"] is True
    assert cleared["acquired_price_cents"] is None
    assert cleared["acquired_date"] is None
    bad = edit_cost("000123", "1.234", "2026-13-01")
    assert bad["ok"] is False


def test_apply_cost_edit_missing_item_raises(tmp_path):
    conn = _connect(tmp_path)
    with pytest.raises(KeyError):
        apply_cost_edit(conn, "missing", "1.00", "2026-01-01", NOW)
    conn.close()


def test_register_source_and_csv_status():
    register_source("csv", lambda **_kwargs: CsvSource())
    src = create_source(None, False)
    assert src.status()["mode"] == "csv"


def test_bom_parse_and_size_limits():
    parsed = parse_csv(_csv(_row(), bom=True))
    assert parsed["errors"] == []
    too_big = "x" * (2 * 1024 * 1024 + 10)
    parsed_big = parse_csv(too_big)
    assert parsed_big["rows"] == []
    assert parsed_big["errors"][0]["message"] == "csv_too_large"


def test_tradable_stored_as_int_or_null(tmp_path):
    conn = _connect(tmp_path)
    csv_text = _csv(
        _row(asset_id="t1", tradable=""),
        _row(asset_id="t2", tradable="false"),
        _row(asset_id="t3", tradable="1"),
    )
    apply_import(
        conn,
        [],
        csv_text,
        mode="snapshot",
        confirm=True,
        confirm_clear=False,
        now=NOW,
        request_id="imp_tradable",
    )
    rows = {
        rec[0]: rec[1]
        for rec in conn.execute("SELECT item_id, tradable FROM holdings").fetchall()
    }
    assert rows["t1"] is None
    assert rows["t2"] == 0
    assert rows["t3"] == 1
    conn.close()
