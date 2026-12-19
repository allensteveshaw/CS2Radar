# -*- coding: utf-8 -*-
"""Worker H: HTTP API integration tests. Isolated tmp DBs only."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import pytest

CSV_HEADER = "asset_id,market_hash_name,quantity,tradable,acquired_date,acquired_price_cny,notes"
SAMPLE_CSV = (
    CSV_HEADER
    + "\n"
    + "000123,AK-47 | Redline (Field-Tested),1,可交易,2026-01-15,88.50,测试\n"
    + "000124,AWP | Asiimov (Field-Tested),2,可交易,2026-02-01,410.00,\n"
)
ERROR_CSV = (
    CSV_HEADER
    + "\n"
    + ",,abc,可交易,2026-01-15,10.00,\n"
    + "A1,AK-47 | Redline (Field-Tested),1,可交易,2026-01-15,-1.00,\n"
    + "A2,AWP | Asiimov (Field-Tested),1,可交易,2026-13-40,10.00,\n"
    + "DUP,AK-47 | Redline (Field-Tested),1,可交易,2026-01-15,10.00,\n"
    + "DUP,AWP | Asiimov (Field-Tested),1,可交易,2026-01-15,10.00,\n"
)
ORIGIN_OK = {"Origin": "http://127.0.0.1:8765"}
SIGNAL_FIELDS = (
    "id",
    "signal_type",
    "direction",
    "counter_evidence",
    "risks",
    "invalidation",
    "next_review",
    "rule_version",
)


def _err_code(resp) -> str:
    body = resp.json()
    return (body.get("error") or {}).get("code") or ""


def _holding_count(svc) -> int:
    return int(svc.db.conn.execute("SELECT COUNT(*) AS n FROM holdings").fetchone()["n"])


def _event_count(svc) -> int:
    return int(svc.db.conn.execute("SELECT COUNT(*) AS n FROM inventory_events").fetchone()["n"])


def _quote_count(svc) -> int:
    return int(svc.db.conn.execute("SELECT COUNT(*) AS n FROM quotes").fetchone()["n"])


def test_health_ok(prod_client):
    r = prod_client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"


def test_bootstrap_prod_empty(prod_client):
    r = prod_client.get("/api/bootstrap")
    assert r.status_code == 200
    body = r.json()
    assert body["first_run"] is True
    assert body["demo"] is False
    assert body["steamdt"]["configured"] is False
    assert body["ai"]["enabled"] is False
    assert body["ai"]["model"] == "deepseek-v4.1-flash-1214"
    assert body["inventory"]["count"] == 0
    assert body["price_quotes_count"] == 0


def test_bootstrap_demo_isolated_from_prod(make_app_client, tmp_path):
    client, svc = make_app_client(demo=True)
    r = client.get("/api/bootstrap")
    assert r.status_code == 200
    body = r.json()
    assert body["demo"] is True
    assert body["first_run"] is False
    assert body["inventory"]["count"] >= 5
    assert body["price_quotes_count"] > 0
    data_dir = tmp_path / "data"
    demo_db = data_dir / "demo.db"
    prod_db = data_dir / "cs2radar.db"
    assert demo_db.exists()
    assert Path(svc.db.path) == demo_db
    if prod_db.exists():
        conn = sqlite3.connect(str(prod_db))
        try:
            n = conn.execute("SELECT COUNT(*) FROM holdings").fetchone()[0]
        except sqlite3.OperationalError:
            n = 0
        finally:
            conn.close()
        assert n == 0
        assert demo_db.resolve() != prod_db.resolve()


def test_host_not_allowed(prod_client):
    r = prod_client.get("/api/health", headers={"host": "evil.example"})
    assert r.status_code == 403
    assert _err_code(r) == "host_not_allowed"


def test_origin_not_allowed_on_write(prod_client):
    r = prod_client.post(
        "/api/watchlist",
        json={"market_hash_name": "AK-47 | Redline (Field-Tested)"},
        headers={"Origin": "http://evil.example"},
    )
    assert r.status_code == 403
    assert _err_code(r) == "origin_not_allowed"


def test_cross_site_write_blocked(prod_client):
    r = prod_client.post(
        "/api/watchlist",
        json={"market_hash_name": "AK-47 | Redline (Field-Tested)"},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r.status_code == 403


def test_same_origin_post_ok(prod_client):
    r = prod_client.post(
        "/api/watchlist",
        json={"market_hash_name": "AK-47 | Redline (Field-Tested)", "target_price_cny": "160"},
        headers=ORIGIN_OK,
    )
    assert r.status_code == 200
    assert r.json()["target_price_cents"] == 16000


def test_payload_too_large_content_length(prod_client):
    r = prod_client.post(
        "/api/watchlist",
        content=b'{"market_hash_name":"x"}',
        headers={"content-type": "application/json", "content-length": str(3 * 1024 * 1024 + 1)},
    )
    assert r.status_code == 413
    assert _err_code(r) == "payload_too_large"


def test_payload_too_large_body(prod_client):
    huge = {"market_hash_name": "AK-47 | Redline (Field-Tested)", "note": "x" * (3 * 1024 * 1024)}
    r = prod_client.post("/api/watchlist", json=huge)
    assert r.status_code == 413


def test_invalid_json_400(prod_client):
    r = prod_client.post(
        "/api/watchlist",
        content=b"{not-json",
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 400


def test_prod_refresh_without_key_no_quotes(make_app_client):
    client, svc = make_app_client(demo=False)
    r = client.post("/api/sync/refresh", json={"scope": "all"})
    assert r.status_code == 409
    assert _err_code(r) == "not_configured"
    assert _quote_count(svc) == 0
    r2 = client.post("/api/sync/catalog")
    assert r2.status_code == 409
    assert _err_code(r2) == "not_configured"
    assert _quote_count(svc) == 0


def test_dashboard_empty_prod(prod_client):
    r = prod_client.get("/api/dashboard")
    assert r.status_code == 200
    body = r.json()
    assert body["holdings"]["count"] == 0
    assert body["holdings"]["market_value_cents"] is None
    assert body["today"]["market_change_cents"] is None
    assert body.get("banner") or body["freshness"]["status"] == "empty"


def test_inventory_template_bom_and_headers(prod_client):
    r = prod_client.get("/api/inventory/template")
    assert r.status_code == 200
    raw = r.content
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    header = text.splitlines()[0]
    for col in ("asset_id", "market_hash_name", "quantity", "acquired_price_cny"):
        assert col in header


def test_import_preview_json(prod_client):
    r = prod_client.post("/api/inventory/import/preview", json={"csv": SAMPLE_CSV, "mode": "snapshot"})
    assert r.status_code == 200
    preview = r.json()["preview"]
    assert "added" in preview and "changed" in preview and "removed" in preview
    assert preview["summary"]["added"] == 2


def test_import_preview_multipart(prod_client):
    files = {"file": ("inv.csv", SAMPLE_CSV.encode("utf-8"), "text/csv")}
    r2 = prod_client.post("/api/inventory/import/preview", files=files, data={"mode": "snapshot"})
    assert r2.status_code == 200
    assert r2.json()["preview"]["summary"]["added"] == 2


def test_import_preview_row_errors_have_line_numbers(prod_client):
    r = prod_client.post("/api/inventory/import/preview", json={"csv": ERROR_CSV, "mode": "snapshot"})
    assert r.status_code == 200
    body = r.json()
    errors = body.get("errors") or body["preview"].get("errors") or []
    assert errors
    assert all(e.get("line") is not None for e in errors)
    assert body["preview"]["can_confirm"] is False


def test_import_confirm_requires_flag_and_is_idempotent(make_app_client):
    client, svc = make_app_client(demo=False)
    r = client.post(
        "/api/inventory/import/confirm",
        json={"csv": SAMPLE_CSV, "mode": "snapshot", "confirm": False, "request_id": "req-1"},
    )
    assert r.status_code == 400
    assert _err_code(r) == "confirmation_required"
    assert _holding_count(svc) == 0

    r2 = client.post(
        "/api/inventory/import/confirm",
        json={"csv": SAMPLE_CSV, "mode": "snapshot", "confirm": True, "request_id": "req-1"},
    )
    assert r2.status_code == 200
    body = r2.json()
    assert body["applied"] is True
    assert body["added"] == 2
    assert _holding_count(svc) == 2
    events_after = _event_count(svc)

    r3 = client.post(
        "/api/inventory/import/confirm",
        json={"csv": SAMPLE_CSV, "mode": "snapshot", "confirm": True, "request_id": "req-1"},
    )
    assert r3.status_code == 200
    replay = r3.json()
    assert replay.get("replayed") is True or replay.get("idempotent") is True or replay.get("duplicate") is True
    assert _holding_count(svc) == 2
    assert _event_count(svc) == events_after


def test_empty_snapshot_requires_clear_confirm(make_app_client):
    client, svc = make_app_client(demo=False)
    client.post(
        "/api/inventory/import/confirm",
        json={"csv": SAMPLE_CSV, "mode": "snapshot", "confirm": True, "request_id": "seed-1"},
    )
    assert _holding_count(svc) == 2
    header_only = CSV_HEADER + "\n"
    r = client.post(
        "/api/inventory/import/confirm",
        json={
            "csv": header_only,
            "mode": "snapshot",
            "confirm": True,
            "confirm_clear": False,
            "request_id": "clear-no",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body.get("applied") is False
    assert _holding_count(svc) == 2

    r2 = client.post(
        "/api/inventory/import/confirm",
        json={
            "csv": header_only,
            "mode": "snapshot",
            "confirm": True,
            "confirm_clear": True,
            "request_id": "clear-yes",
        },
    )
    assert r2.status_code == 200
    assert r2.json().get("applied") is True
    assert _holding_count(svc) == 0
    removed = svc.db.conn.execute(
        "SELECT COUNT(*) AS n FROM inventory_events WHERE event_type='removed'"
    ).fetchone()["n"]
    assert int(removed) >= 2


def test_incremental_import_does_not_delete(make_app_client):
    client, svc = make_app_client(demo=False)
    client.post(
        "/api/inventory/import/confirm",
        json={"csv": SAMPLE_CSV, "mode": "snapshot", "confirm": True, "request_id": "inc-seed"},
    )
    extra = CSV_HEADER + "\n000999,Glock-18 | Fade (Factory New),1,可交易,2026-03-01,100.00,\n"
    r = client.post(
        "/api/inventory/import/confirm",
        json={"csv": extra, "mode": "incremental", "confirm": True, "request_id": "inc-1"},
    )
    assert r.status_code == 200
    assert r.json().get("applied") is True
    assert _holding_count(svc) == 3


def test_cost_edit_preserves_tracking_base(make_app_client):
    client, svc = make_app_client(demo=False)
    created = client.post(
        "/api/inventory/items",
        json={
            "market_hash_name": "AK-47 | Redline (Field-Tested)",
            "quantity": 1,
            "tradable": True,
            "acquired_price_cny": "80.00",
            "asset_id": "cost-1",
        },
    )
    assert created.status_code in (200, 201)
    item_id = created.json()["item_id"]
    svc.db.conn.execute(
        "UPDATE holdings SET tracking_base_price_cents=?, tracking_base_at=? WHERE item_id=?",
        (12345, "2026-12-01T00:00:00Z", item_id),
    )
    r = client.put(f"/api/inventory/items/{item_id}/cost", json={"acquired_price_cny": "99.50"})
    assert r.status_code == 200
    item = r.json()["item"]
    assert item["acquired_price_cents"] == 9950
    row = svc.db.conn.execute(
        "SELECT acquired_price_cents, tracking_base_price_cents FROM holdings WHERE item_id=?",
        (item_id,),
    ).fetchone()
    assert int(row["acquired_price_cents"]) == 9950
    assert int(row["tracking_base_price_cents"]) == 12345

    missing = client.put("/api/inventory/items/does-not-exist/cost", json={"acquired_price_cny": "1.00"})
    assert missing.status_code == 404
    bad = client.put(f"/api/inventory/items/{item_id}/cost", json={"acquired_price_cny": "-1"})
    assert bad.status_code == 422


def test_manual_add_delete_and_snapshots(make_app_client):
    client, svc = make_app_client(demo=False)
    bad_name = client.post("/api/inventory/items", json={"market_hash_name": "", "quantity": 1})
    assert bad_name.status_code == 422

    created = client.post(
        "/api/inventory/items",
        json={
            "market_hash_name": "AK-47 | Redline (Field-Tested)",
            "quantity": 1,
            "tradable": True,
            "acquired_price_cny": "88.00",
        },
    )
    assert created.status_code in (200, 201)
    item_id = created.json()["item_id"]
    added = svc.db.conn.execute(
        "SELECT COUNT(*) AS n FROM inventory_events WHERE item_id=? AND event_type='added'",
        (item_id,),
    ).fetchone()["n"]
    assert int(added) == 1
    snaps = svc.db.conn.execute("SELECT COUNT(*) AS n FROM holdings_snapshots").fetchone()["n"]
    assert int(snaps) >= 1

    deleted = client.delete(f"/api/inventory/items/{item_id}")
    assert deleted.status_code == 200
    removed = svc.db.conn.execute(
        "SELECT COUNT(*) AS n FROM inventory_events WHERE item_id=? AND event_type='removed'",
        (item_id,),
    ).fetchone()["n"]
    assert int(removed) == 1
    again = client.delete(f"/api/inventory/items/{item_id}")
    assert again.status_code == 404


def test_manual_add_rejects_non_positive_quantity(prod_client):
    bad_qty = prod_client.post(
        "/api/inventory/items",
        json={"market_hash_name": "AK-47 | Redline (Field-Tested)", "quantity": 0},
    )
    assert bad_qty.status_code == 422


def test_watchlist_crud_and_target_hit(make_app_client, demo_client):
    client, svc = make_app_client(demo=False)
    r = client.post(
        "/api/watchlist",
        json={"market_hash_name": "AK-47 | Redline (Field-Tested)", "target_price_cny": "160"},
    )
    assert r.status_code == 200
    assert r.json()["target_price_cents"] == 16000
    r2 = client.post(
        "/api/watchlist",
        json={"market_hash_name": "AK-47 | Redline (Field-Tested)", "target_price_cny": "170"},
    )
    assert r2.status_code == 200
    listed = client.get("/api/watchlist").json()
    assert listed["total"] == 1
    assert listed["items"][0]["target_price_cents"] == 17000
    wid = listed["items"][0]["id"]

    patched = client.patch(f"/api/watchlist/{wid}", json={"target_price_cny": "150.5"})
    assert patched.status_code == 200
    assert patched.json()["target_price_cents"] == 15050
    neg = client.patch(f"/api/watchlist/{wid}", json={"target_price_cny": "-1"})
    assert neg.status_code == 422
    deleted = client.delete(f"/api/watchlist/{wid}")
    assert deleted.status_code == 200
    missing = client.delete(f"/api/watchlist/{wid}")
    assert missing.status_code == 404

    demo_list = demo_client.get("/api/watchlist").json()
    priced = [i for i in demo_list["items"] if i.get("current_price_cents") is not None]
    assert priced
    demo_id = priced[0]["id"]
    demo_client.patch(f"/api/watchlist/{demo_id}", json={"target_price_cny": "999999"})
    after = demo_client.get("/api/watchlist").json()
    hit_row = next(i for i in after["items"] if i["id"] == demo_id)
    assert hit_row["current_price_cents"] is not None
    assert hit_row["target_hit"] is True


def test_watchlist_rejects_non_numeric_target(prod_client):
    nan = prod_client.post(
        "/api/watchlist",
        json={"market_hash_name": "USP-S | Kill Confirmed (Field-Tested)", "target_price_cny": "abc"},
    )
    assert nan.status_code == 422


def test_demo_dashboard_discover_market_signals(demo_client):
    dash = demo_client.get("/api/dashboard").json()
    assert dash["holdings"]["count"] >= 5
    assert dash["holdings"]["market_value_cents"] > 0
    qs = dash["quick_sale"]
    assert qs["known_quantity"] >= 0
    assert qs["total_cents"] is None or qs["total_cents"] >= 0
    assert len(dash["positions"]) == dash["holdings"]["count"]
    assert dash["signals"]
    for sig in dash["signals"]:
        for field in SIGNAL_FIELDS:
            assert field in sig and sig[field] not in (None, "")
        assert "evidence" in sig or "trigger_text" in sig

    disc = demo_client.get("/api/discover").json()
    assert disc["total"] >= 3
    assert disc["covered"] > 0

    market = demo_client.get("/api/market").json()
    assert market["index"]["value"] is not None
    assert len(market["kline"]) > 0

    sigs = demo_client.get("/api/signals?include_history=1").json()
    assert sigs["items"]
    assert all("is_current" in s for s in sigs["items"])
    sid = sigs["items"][0]["id"]
    detail = demo_client.get(f"/api/signals/{sid}")
    assert detail.status_code == 200
    dbody = detail.json()
    for field in SIGNAL_FIELDS:
        assert field in dbody
    missing = demo_client.get("/api/signals/sig_does_not_exist")
    assert missing.status_code == 404

    replay = demo_client.post("/api/signals/replay", json={}).json()
    assert replay["rows"]
    assert replay["sample_size"] == len(replay["rows"]) or replay["sample_size"] >= len(replay["rows"])
    assert replay["rule_version"]
    for row in replay["rows"]:
        assert row.get("as_of")
        assert row.get("rule_version")


def test_notifications_shape_and_missing(make_app_client, demo_client):
    demo_svc = demo_client.app.state.service
    demo_svc.finalize_tick()
    listed = demo_client.get("/api/notifications")
    assert listed.status_code == 200
    body = listed.json()
    assert "items" in body and "total" in body and "unread" in body
    if body["items"]:
        item = body["items"][0]
        for key in ("id", "created_at", "kind", "title"):
            assert key in item

    client, _svc = make_app_client(demo=False)
    read_all = client.post("/api/notifications/read-all")
    assert read_all.status_code == 200
    missing = client.post("/api/notifications/nonexistent/read")
    assert missing.status_code == 404


def test_ai_digest_and_reports_degraded(make_app_client):
    client, svc = make_app_client(demo=False)
    analyze = client.post("/api/ai/analyze", json={})
    assert analyze.status_code == 200
    abody = analyze.json()
    assert abody.get("mode") == "rules" or abody.get("status") in ("disabled", "not_configured")
    assert abody["degraded"] is True
    assert abody["content"]
    ok_rows = svc.db.conn.execute("SELECT COUNT(*) AS n FROM ai_usage WHERE status='ok'").fetchone()["n"]
    assert int(ok_rows) == 0

    digest = client.post("/api/ai/digest", json={})
    assert digest.status_code == 200
    dbody = digest.json()
    assert dbody.get("mode") == "rules"
    assert "规则日报" in (dbody.get("content") or "")
    assert dbody.get("copyable_summary")
    day = dbody.get("business_date") or svc.clock.today_cn()

    listed = client.get("/api/reports")
    assert listed.status_code == 200
    assert listed.json()["total"] >= 1

    again = client.post("/api/ai/digest", json={"business_date": day})
    assert again.status_code == 200
    abody2 = again.json()
    assert abody2.get("replayed") is True or abody2.get("content") == dbody.get("content")

    detail = client.get(f"/api/reports/{day}")
    assert detail.status_code == 200
    unknown = client.get("/api/reports/1999-01-01")
    assert unknown.status_code == 404

    enable = client.patch("/api/settings", json={"ai": {"enabled": True}})
    assert enable.status_code == 422
    assert _err_code(enable) == "invalid_settings"
    settings = client.get("/api/settings").json()
    assert settings["ai"]["enabled"] is False


def test_settings_get_patch_and_secrets_not_stored(make_app_client):
    client, svc = make_app_client(demo=False)
    got = client.get("/api/settings")
    assert got.status_code == 200
    body = got.json()
    assert body["ai"]["model"]
    assert body["ai"]["daily_limit"] == 20
    assert body["ai"]["digest_reserve"] == 1
    assert "used_today" in body["ai"]
    assert body["notifications"]["browser"] is False
    assert body["notifications"]["cooldown_minutes"] == 60
    assert "fees" in body and "signal_params" in body
    assert "default_signal_params" in body and "rule_version" in body and "steamdt" in body

    patched = client.patch(
        "/api/settings",
        json={
            "notifications": {"cooldown_minutes": 30},
            "fees": {"buff": 0.025},
            "refresh": {"holdings_s": 120},
            "signal_params": {"low_percentile": {"threshold": 0.25}},
            "ai": {"api_key": "SHOULD_NOT_STORE_KEY_H", "enabled": False},
            "steamdt_api_key": "SHOULD_NOT_STORE_STEAM_H",
        },
    )
    assert patched.status_code == 200
    again = client.get("/api/settings").json()
    assert again["notifications"]["cooldown_minutes"] == 30
    assert again["fees"]["buff"] == 0.025
    assert again["refresh"]["holdings_s"] == 120
    assert again["signal_params"]["low_percentile"]["threshold"] == 0.25

    bad_fee = client.patch("/api/settings", json={"fees": {"buff": 1.5, "c5": -0.1}})
    assert bad_fee.status_code == 200
    after_bad = client.get("/api/settings").json()
    assert after_bad["fees"]["buff"] == 0.025
    assert after_bad["fees"].get("c5") in (None, 0.025) or after_bad["fees"].get("c5") is None

    kv_rows = svc.db.conn.execute("SELECT key, value_json FROM kv").fetchall()
    blob = " ".join(f"{r['key']} {r['value_json']}" for r in kv_rows)
    assert "SHOULD_NOT_STORE_KEY_H" not in blob
    assert "SHOULD_NOT_STORE_STEAM_H" not in blob

    resumed = client.post("/api/sync/resume")
    assert resumed.status_code == 200
    assert resumed.json()["scheduler"]["auth_disabled"] is False


def test_backup_creates_file_and_lists(make_app_client, tmp_path):
    client, _svc = make_app_client(demo=False)
    r = client.post("/api/backup")
    assert r.status_code == 200
    body = r.json()
    assert body.get("path")
    assert body.get("bytes", 0) > 0
    backup_dir = tmp_path / "backups"
    files = list(backup_dir.glob("cs2radar-*.db"))
    assert files
    conn = sqlite3.connect(str(files[0]))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()
    listed = client.get("/api/backup/list")
    assert listed.status_code == 200
    names = [i["name"] for i in listed.json()["items"]]
    assert files[0].name in names


def test_demo_start_stop_isolates_prod_db(make_app_client, tmp_path):
    client, svc = make_app_client(demo=False)
    prod_db = tmp_path / "data" / "cs2radar.db"
    start = client.post("/api/demo/start")
    assert start.status_code == 200
    assert start.json()["demo"] is True
    boot = client.get("/api/bootstrap").json()
    assert boot["demo"] is True
    assert boot["first_run"] is False
    assert boot["inventory"]["count"] >= 5

    stop = client.post("/api/demo/stop")
    assert stop.status_code == 200
    assert stop.json()["demo"] is False
    boot2 = client.get("/api/bootstrap").json()
    assert boot2["demo"] is False
    assert boot2["first_run"] is True
    assert boot2["inventory"]["count"] == 0
    if prod_db.exists():
        conn = sqlite3.connect(str(prod_db))
        try:
            n = conn.execute("SELECT COUNT(*) FROM holdings").fetchone()[0]
        finally:
            conn.close()
        assert n == 0
    assert Path(svc.db.path).name == "cs2radar.db"


@pytest.mark.asyncio
async def test_sse_snapshot_event(prod_client):
    # TestClient buffers until EOF. Disconnect the ASGI client after the first complete frame.
    import asyncio

    disconnected = asyncio.Event()
    sent_request = False
    frames = bytearray()

    async def receive():
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
            assert dict(message["headers"])[b"content-type"].startswith(b"text/event-stream")
        elif message["type"] == "http.response.body":
            frames.extend(message["body"])
            if b"event: snapshot" in frames and frames.endswith(b"\n\n"):
                disconnected.set()

    scope = {"type": "http", "method": "GET", "path": "/api/events", "scheme": "http",
             "query_string": b"", "headers": [(b"host", b"127.0.0.1:8765")],
             "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1"}
    await asyncio.wait_for(prod_client.app(scope, receive, send), timeout=3)
    assert disconnected.is_set()
    frame = frames.decode().split("event: snapshot\n", 1)[1]
    assert frame.startswith("data: ")
    assert "holdings" in json.loads(frame.removeprefix("data: "))
    assert not prod_client.app.state.service._subscribers


def test_live_snapshot_shape(prod_client):
    r = prod_client.get("/api/live")
    assert r.status_code == 200
    body = r.json()
    assert "as_of" in body
    assert "freshness" in body
    assert "holdings" in body
