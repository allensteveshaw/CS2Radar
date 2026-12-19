# -*- coding: utf-8 -*-
"""Worker T: round-2 HTTP acceptance tests. Isolated tmp DBs; HTTP + SQL fixtures only."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

NOW = "2026-12-19T10:00:00Z"
ORIGIN_OK = {"Origin": "http://127.0.0.1:8765"}
FEES = {"buff": 0.025, "youshu": 0.025, "c5": 0.025, "haloskins": 0.025}
VULCAN = "AK-47 | Vulcan (Field-Tested)"
STARLIGHT = "MP9 | Starlight Protector (Minimal Wear)"
KILL_CONFIRMED = "USP-S | Kill Confirmed (Field-Tested)"
CASE_HARDENED = "AK-47 | Case Hardened (Field-Tested)"
HISTORY_SIGNAL_TYPES = ("low_percentile_reversal", "breakout_persistence", "relative_strength")


def _iso_hours_ago(hours: float, *, now: str = NOW) -> str:
    dt = datetime.fromisoformat(now.replace("Z", "+00:00")) - timedelta(hours=hours)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _patch_fees(client) -> None:
    r = client.patch("/api/settings", json={"fees": FEES}, headers=ORIGIN_OK)
    assert r.status_code == 200, r.text
    fees = r.json().get("fees") or {}
    assert fees.get("buff") == 0.025
    assert fees.get("youshu") == 0.025


def _insert_snapshot(conn, at: str, value: int, positions: list[dict]) -> None:
    payload = {"at": at, "market_value_cents": value, "positions": positions}
    conn.execute(
        "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) "
        "VALUES (?,?,?,?,?)",
        (at, value, value, None, json.dumps(payload, ensure_ascii=False)),
    )


def _insert_quote(
    conn,
    name: str,
    platform: str,
    *,
    sell: int | None,
    sell_count: int | None,
    bid: int | None,
    bid_count: int | None,
    fetched_at: str,
    raw_platform: str | None = None,
) -> None:
    raw = raw_platform or ("YOUPIN" if platform == "youshu" else platform.upper())
    conn.execute(
        "INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, "
        "bid_price_cents, bid_count, currency, update_time, fetched_at, source) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (name, platform, raw, sell, sell_count, bid, bid_count, "CNY", fetched_at, fetched_at, "fixture"),
    )


def _insert_catalog(conn, name: str, fetched_at: str = NOW) -> None:
    conn.execute(
        "INSERT INTO base_catalog(market_hash_name, name, platform_list_json, fetched_at) VALUES (?,?,?,?)",
        (name, name, json.dumps(["buff", "youshu"]), fetched_at),
    )


def _insert_holding(conn, item_id: str, name: str, *, quantity: int = 1, price_cents: int | None = 10000) -> None:
    conn.execute(
        "INSERT INTO holdings(item_id, asset_id, market_hash_name, quantity, tradable, acquired_price_cents, "
        "local_only, needs_manual_match, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (item_id, item_id, name, quantity, 1, price_cents, 0, 0, NOW),
    )


def _queue_rows(svc) -> list[dict]:
    rows = svc.db.conn.execute(
        "SELECT id, kind, key, payload_json FROM task_queue ORDER BY requested_at, id"
    ).fetchall()
    out = []
    for r in rows:
        payload = {}
        try:
            payload = json.loads(r["payload_json"] or "{}")
        except Exception:
            payload = {}
        out.append({"id": r["id"], "kind": r["kind"], "key": r["key"], "payload": payload})
    return out


def _price_batch_names(task: dict) -> list[str]:
    names = (task.get("payload") or {}).get("names") or []
    return [str(n) for n in names]


def _spread_signal(signals: list[dict], subject: str) -> dict | None:
    for s in signals or []:
        if s.get("signal_type") == "cross_platform_spread" and s.get("subject") == subject:
            return s
    return None


def _names_from_holdings(body: dict) -> set[str]:
    return {str(it.get("market_hash_name")) for it in (body.get("items") or [])}


def test_health_ok_and_unknown_api_404_json(make_app_client):
    client, _svc = make_app_client(demo=False, fixed_now=NOW)
    health = client.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"

    missing = client.get("/api/this-route-does-not-exist")
    assert missing.status_code == 404
    payload = missing.json()
    assert isinstance(payload, dict)
    err = payload.get("error") or {}
    assert err.get("code") == "not_found" or "detail" in payload or "error" in payload


def test_dashboard_market_value_matches_holdings_sum(make_app_client):
    client, svc = make_app_client(demo=False, fixed_now=NOW)
    conn = svc.db.conn
    _insert_holding(conn, "h1", "AK-47 | Redline (Field-Tested)", quantity=1, price_cents=8000)
    _insert_holding(conn, "h2", "AWP | Asiimov (Field-Tested)", quantity=2, price_cents=40000)
    _insert_quote(
        conn, "AK-47 | Redline (Field-Tested)", "buff",
        sell=10000, sell_count=3, bid=9800, bid_count=2, fetched_at=NOW,
    )
    _insert_quote(
        conn, "AWP | Asiimov (Field-Tested)", "buff",
        sell=20000, sell_count=4, bid=19000, bid_count=3, fetched_at=NOW,
    )

    dash = client.get("/api/dashboard?range=7d")
    holdings = client.get("/api/holdings")
    assert dash.status_code == 200
    assert holdings.status_code == 200
    dash_mv = dash.json()["holdings"]["market_value_cents"]
    items = holdings.json()["items"]
    summed = 0
    any_priced = False
    for it in items:
        mv = it.get("market_value_cents")
        if mv is not None:
            summed += int(mv)
            any_priced = True
    assert any_priced
    assert dash_mv == summed
    assert dash_mv == 10000 * 1 + 20000 * 2


def test_dashboard_performance_excludes_cash_flows(make_app_client):
    client, svc = make_app_client(demo=False, fixed_now=NOW)
    conn = svc.db.conn
    pos_a = [{"item_id": "A", "market_hash_name": "A", "quantity": 1, "price_cents": 100000}]
    pos_b = [
        {"item_id": "A", "market_hash_name": "A", "quantity": 1, "price_cents": 105000},
        {"item_id": "new", "market_hash_name": CASE_HARDENED, "quantity": 1, "price_cents": 50000},
    ]
    _insert_snapshot(conn, "2026-12-18T16:00:00Z", 100000, pos_a)
    _insert_snapshot(
        conn,
        "2026-12-19T02:00:00Z",
        105000,
        [{"item_id": "A", "market_hash_name": "A", "quantity": 1, "price_cents": 105000}],
    )
    _insert_snapshot(conn, "2026-12-19T06:00:00Z", 155000, pos_b)
    conn.execute(
        "INSERT INTO inventory_events(at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("2026-12-19T06:00:00Z", "added", "new", "new", CASE_HARDENED, 1, 50000, "{}"),
    )
    conn.execute(
        "INSERT INTO market_index_history(at, value, source) VALUES (?,?,?)",
        ("2026-12-18T16:00:00Z", 1000.0, "fixture"),
    )
    conn.execute(
        "INSERT INTO market_index_history(at, value, source) VALUES (?,?,?)",
        ("2026-12-19T10:00:00Z", 1000.0, "fixture"),
    )

    dash_r = client.get("/api/dashboard?range=7d")
    assert dash_r.status_code == 200
    dash = dash_r.json()
    today = dash["today"]
    assert today["market_change_cents"] == 5000
    assert today["inflow_cents"] == 50000
    assert today["outflow_cents"] == 0
    if today.get("market_return") is not None:
        assert today["market_return"] == pytest.approx(0.05, abs=1e-4)
    if today.get("benchmark_return") is not None:
        assert today["benchmark_return"] == pytest.approx(0.0, abs=1e-9)

    perf = dash["performance"]
    series = perf.get("series") or []
    assert series, "performance.series must contain points for the 7d window"
    last = series[-1]
    assert last["portfolio_return"] == pytest.approx(0.05, abs=1e-4)
    assert last["benchmark_return"] == pytest.approx(0.0, abs=1e-9)
    if "total_portfolio_return" in perf:
        assert perf["total_portfolio_return"] == pytest.approx(0.05, abs=1e-4)
    if "total_portfolio_return" in dash:
        assert dash["total_portfolio_return"] == pytest.approx(0.05, abs=1e-4)

    market_r = client.get("/api/market?range=7d")
    assert market_r.status_code == 200
    market = market_r.json()
    index = market["index"]
    assert index["value"] == pytest.approx(1000.0)
    assert index["points"] == 2
    kline = market.get("kline") or []
    assert len(kline) == 2
    values = [float(p["value"]) for p in kline]
    assert values == [1000.0, 1000.0]
    times = [p["time"] for p in kline]
    assert times == ["2026-12-18T16:00:00Z", "2026-12-19T10:00:00Z"]

    gen = client.post("/api/reports/generate", json={}, headers=ORIGIN_OK)
    assert gen.status_code == 200, gen.text
    reports = client.get("/api/reports")
    assert reports.status_code == 200
    detail = client.get("/api/reports/2026-12-19")
    assert detail.status_code == 200
    report = detail.json()
    content = str(report.get("content") or "")
    summary = report.get("summary") or {}
    summary_today = (summary.get("today") or {}) if isinstance(summary, dict) else {}
    digest_blob = content + json.dumps(summary, ensure_ascii=False)
    assert "+55.00%" not in digest_blob
    assert "+5.00%" in digest_blob or summary_today.get("market_return") == pytest.approx(0.05, abs=1e-4)
    assert (
        "50000" in digest_blob
        or "50,000" in digest_blob
        or "\u00a5500.00" in digest_blob
        or summary_today.get("inflow_cents") == 50000
        or today["inflow_cents"] == 50000
    )


def _seed_discover_catalog(conn) -> None:
    stale_at = _iso_hours_ago(30)
    fresh_at = _iso_hours_ago(1)
    for name in (VULCAN, STARLIGHT, KILL_CONFIRMED):
        _insert_catalog(conn, name)

    _insert_quote(conn, VULCAN, "buff", sell=10000, sell_count=3, bid=9800, bid_count=2, fetched_at=fresh_at)
    _insert_quote(conn, VULCAN, "youshu", sell=11200, sell_count=2, bid=10800, bid_count=4, fetched_at=fresh_at)

    _insert_quote(conn, STARLIGHT, "buff", sell=10000, sell_count=3, bid=9800, bid_count=2, fetched_at=stale_at)
    _insert_quote(conn, STARLIGHT, "youshu", sell=11200, sell_count=2, bid=10800, bid_count=4, fetched_at=stale_at)

    _insert_quote(conn, KILL_CONFIRMED, "buff", sell=10000, sell_count=3, bid=9800, bid_count=2, fetched_at=NOW)
    _insert_quote(
        conn, KILL_CONFIRMED, "youshu", sell=11200, sell_count=2, bid=10800, bid_count=None, fetched_at=NOW,
    )


def test_discover_cross_platform_spread_candidates(make_app_client):
    client, svc = make_app_client(demo=False, fixed_now=NOW)
    _patch_fees(client)
    _seed_discover_catalog(svc.db.conn)

    holdings = client.get("/api/holdings")
    watch = client.get("/api/watchlist")
    assert holdings.status_code == 200
    assert watch.status_code == 200
    held = _names_from_holdings(holdings.json())
    watched = _names_from_holdings(watch.json())
    assert VULCAN not in held
    assert VULCAN not in watched

    priced = client.get("/api/discover?has_price=1")
    assert priced.status_code == 200
    priced_items = {it["market_hash_name"]: it for it in priced.json().get("items") or []}
    assert VULCAN in priced_items
    vulcan_item = priced_items[VULCAN]
    vulcan_sig = _spread_signal(vulcan_item.get("signals") or [], VULCAN)
    assert vulcan_sig is not None, "Vulcan discover item must include cross_platform_spread"
    metrics = vulcan_sig.get("metrics") or {}
    spread_val = metrics.get("net_spread", vulcan_item.get("spread"))
    assert spread_val == pytest.approx(0.053, abs=1e-4)
    assert metrics.get("ask_platform") == "buff"
    assert metrics.get("bid_platform") == "youshu"
    assert metrics.get("fee_basis") == "\u6263\u8d39\u540e"
    assert vulcan_sig.get("holdings_relation") == "discovered"
    assert vulcan_sig.get("degraded") is False

    spread_r = client.get("/api/discover?spread=1&has_price=1")
    assert spread_r.status_code == 200
    spread_items = spread_r.json().get("items") or []
    spread_names = {it["market_hash_name"] for it in spread_items}
    assert VULCAN in spread_names
    assert STARLIGHT not in spread_names
    assert KILL_CONFIRMED not in spread_names
    for it in spread_items:
        for sig in it.get("signals") or []:
            if sig.get("signal_type") == "cross_platform_spread":
                assert sig.get("degraded") is False

    for name in (STARLIGHT, KILL_CONFIRMED):
        item = priced_items.get(name)
        if item is None:
            continue
        for sig in item.get("signals") or []:
            if sig.get("signal_type") == "cross_platform_spread":
                assert sig.get("degraded") is True
                assert sig.get("direction") == "observe"

    listed = client.get("/api/signals?type=cross_platform_spread")
    assert listed.status_code == 200
    listed_items = listed.json().get("items") or []
    listed_vulcan = _spread_signal(listed_items, VULCAN)
    assert listed_vulcan is not None, "GET /api/signals must include discovered Vulcan spread"
    sid = listed_vulcan.get("id")
    assert sid
    detail_r = client.get(f"/api/signals/{sid}")
    assert detail_r.status_code == 200
    detail = detail_r.json()

    for field in ("signal_type", "subject", "direction", "direction_summary"):
        assert vulcan_sig.get(field) == listed_vulcan.get(field) == detail.get(field)
    assert (vulcan_sig.get("metrics") or {}).get("net_spread") == pytest.approx(
        (listed_vulcan.get("metrics") or {}).get("net_spread"), abs=1e-9
    )
    assert (listed_vulcan.get("metrics") or {}).get("net_spread") == pytest.approx(
        (detail.get("metrics") or {}).get("net_spread"), abs=1e-9
    )
    assert listed_vulcan.get("signal_type") == "cross_platform_spread"
    assert listed_vulcan.get("subject") == VULCAN

    discover_types = {
        s.get("signal_type")
        for it in (priced.json().get("items") or [])
        for s in (it.get("signals") or [])
    }
    all_signals = client.get("/api/signals")
    assert all_signals.status_code == 200
    all_types_for_candidates = {
        s.get("signal_type")
        for s in (all_signals.json().get("items") or [])
        if s.get("subject") in (VULCAN, STARLIGHT, KILL_CONFIRMED)
    }
    for banned in HISTORY_SIGNAL_TYPES:
        assert banned not in discover_types
        assert banned not in all_types_for_candidates


def test_item_refresh_queues_only_price_batch(make_app_client, monkeypatch):
    client, svc = make_app_client(demo=False, fixed_now=NOW)
    monkeypatch.setenv("STEAMDT_API_KEY", "test-dummy")

    first = client.post(
        "/api/sync/refresh",
        json={"scope": "item", "market_hash_name": "Example"},
        headers=ORIGIN_OK,
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body.get("queued") == 1
    scheduler = body.get("scheduler") or {}
    pending = scheduler.get("pending", scheduler.get("pending_count"))
    assert pending == 1

    settings = client.get("/api/settings")
    assert settings.status_code == 200
    st = (settings.json().get("scheduler") or {})
    assert st.get("pending", st.get("pending_count")) == 1

    rows = _queue_rows(svc)
    assert len(rows) == 1
    assert rows[0]["kind"] == "price_batch"
    assert _price_batch_names(rows[0]) == ["Example"]
    assert all(r["kind"] != "kline" for r in rows)

    second_name = client.post(
        "/api/sync/refresh",
        json={"scope": "item", "market_hash_name": "Example2"},
        headers=ORIGIN_OK,
    )
    assert second_name.status_code == 200, second_name.text
    assert second_name.json().get("queued") == 1
    rows = _queue_rows(svc)
    price_rows = [r for r in rows if r["kind"] == "price_batch"]
    names = sorted(n for r in price_rows for n in _price_batch_names(r))
    assert names == ["Example", "Example2"]
    assert len(price_rows) == 2
    pending2 = (second_name.json().get("scheduler") or {}).get("pending")
    assert pending2 == len(rows)

    repeat = client.post(
        "/api/sync/refresh",
        json={"scope": "item", "market_hash_name": "Example"},
        headers=ORIGIN_OK,
    )
    assert repeat.status_code == 200, repeat.text
    assert repeat.json().get("queued") == 0
    rows = _queue_rows(svc)
    price_rows = [r for r in rows if r["kind"] == "price_batch"]
    names = sorted(n for r in price_rows for n in _price_batch_names(r))
    assert names == ["Example", "Example2"]


def test_holdings_refresh_splits_101_names(make_app_client, monkeypatch):
    client, svc = make_app_client(demo=False, fixed_now=NOW)
    monkeypatch.setenv("STEAMDT_API_KEY", "test-dummy")
    conn = svc.db.conn
    expected = []
    for i in range(101):
        name = f"Fixture Weapon | Skin {i:03d} (Field-Tested)"
        expected.append(name)
        _insert_holding(conn, f"hold_{i:03d}", name, quantity=1, price_cents=1000)

    resp = client.post("/api/sync/refresh", json={"scope": "holdings"}, headers=ORIGIN_OK)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    rows = _queue_rows(svc)
    price_rows = [r for r in rows if r["kind"] == "price_batch"]
    assert price_rows, "holdings refresh must enqueue price_batch tasks"

    if len(price_rows) == 1 and len(_price_batch_names(price_rows[0])) == 101:
        pytest.fail("101 holding names were left in a single price_batch; expected a split into 2 batches")

    assert len(price_rows) == 2, f"expected 2 price_batch tasks, got {len(price_rows)}"
    batch_sizes = [len(_price_batch_names(r)) for r in price_rows]
    assert all(n <= 100 for n in batch_sizes)
    combined = []
    for r in price_rows:
        combined.extend(_price_batch_names(r))
    assert len(combined) == 101
    assert set(combined) == set(expected)

    scheduler = body.get("scheduler") or {}
    pending = scheduler.get("pending", scheduler.get("pending_count"))
    assert pending == len(rows)
    kline_rows = [r for r in rows if r["kind"] == "kline"]
    assert len(kline_rows) <= 30
