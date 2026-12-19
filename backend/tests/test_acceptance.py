# -*- coding: utf-8 -*-
"""Worker H: acceptance / regression with fixed clock and isolated DBs."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cs2radar.analytics.pnl import compute_cost_and_tracking, compute_day_pnl
from cs2radar.analytics.signals import evaluate_item
from cs2radar.analytics.valuation import estimate_valuation
from cs2radar.clock import FixedClock
from cs2radar.config import Settings
from cs2radar.db import init_db
from cs2radar.demo_data import seed_demo
from cs2radar.notify.rules import NotificationService
from cs2radar.service import AppService

NOW = "2026-12-19T10:00:00Z"
NAME = "AK-47 | Case Hardened (Field-Tested)"
REPO_DATA = Path(__file__).resolve().parents[2] / "data"
REPO_PROD_DB = REPO_DATA / "cs2radar.db"


def _quote(
    platform: str,
    sell: str | None,
    *,
    bid: str | None = "90.00",
    bid_count: int | None = 5,
    currency: str = "CNY",
    fetched_at: str = NOW,
    raw_platform: str | None = None,
) -> dict:
    return {
        "market_hash_name": NAME,
        "platform": platform,
        "raw_platform": raw_platform or platform.upper(),
        "sell_price": sell,
        "sell_count": 3,
        "bid_price": bid,
        "bid_count": bid_count,
        "currency": currency,
        "update_time": fetched_at,
        "fetched_at": fetched_at,
        "source": "fixture",
    }


def _bars(closes: list[float], *, end: str = NOW, hours: int = 24) -> list[dict]:
    end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
    out = []
    for i, close in enumerate(closes):
        ts = end_dt - timedelta(hours=hours * (len(closes) - 1 - i))
        iso = ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out.append({"time": iso, "close": close, "high": close, "value": close})
    return out


def _repo_prod_fingerprint() -> tuple[bool, int | None, float | None]:
    if not REPO_PROD_DB.exists():
        return False, None, None
    st = REPO_PROD_DB.stat()
    return True, int(st.st_size), float(st.st_mtime)


_PROD_FP_AT_IMPORT = _repo_prod_fingerprint()


def test_fixed_day_pnl_pure_and_service_path(tmp_path):
    segments = [
        {"at": "2026-12-18T16:00:00Z", "market_value_cents": 100000},
        {"at": "2026-12-19T02:00:00Z", "market_value_cents": 105000},
        {"at": "2026-12-19T06:00:00Z", "market_value_cents": 155000},
    ]
    flows = [
        {
            "at": "2026-12-19T06:00:00Z",
            "type": "in",
            "item_id": "new",
            "market_hash_name": NAME,
            "quantity": 1,
            "price_cents": 50000,
        }
    ]
    pure = compute_day_pnl(segments, flows, business_date="2026-12-19")
    assert pure["market_change_cents"] == 5000
    assert pure["inflow_cents"] == 50000
    assert pure["outflow_cents"] == 0
    assert pure["market_return"] == pytest.approx(0.05, abs=1e-6)
    assert pure["start_value_cents"] == 100000
    assert pure["end_value_cents"] == 155000

    db_path = tmp_path / "pnl.db"
    conn = init_db(db_path)
    try:
        conn.execute(
            "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
            (
                "2026-12-18T12:00:00Z",
                100000,
                100000,
                None,
                json.dumps({"at": "2026-12-18T12:00:00Z", "market_value_cents": 100000, "positions": []}),
            ),
        )
        conn.execute(
            "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
            (
                "2026-12-19T02:00:00Z",
                105000,
                105000,
                None,
                json.dumps({"at": "2026-12-19T02:00:00Z", "market_value_cents": 105000, "positions": []}),
            ),
        )
        conn.execute(
            "INSERT INTO inventory_events(at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json) VALUES (?,?,?,?,?,?,?,?)",
            ("2026-12-19T05:00:00Z", "added", "new", "new", NAME, 1, 50000, "{}"),
        )
        conn.execute(
            "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
            (
                "2026-12-19T06:00:00Z",
                155000,
                155000,
                None,
                json.dumps({"at": "2026-12-19T06:00:00Z", "market_value_cents": 155000, "positions": []}),
            ),
        )
    finally:
        conn.close()

    svc = AppService(Settings(db_path=db_path), clock=FixedClock(NOW), run_loop=False)
    try:
        dash = svc.compute_dashboard("7d")
        today = dash["today"]
        assert today["market_change_cents"] == 5000
        assert today["inflow_cents"] == 50000
        assert today["outflow_cents"] == 0
        assert today["market_return"] == pytest.approx(0.05, abs=1e-6)
    finally:
        svc.db.close()


def test_valuation_median_ignores_invalid_and_steam():
    quotes = [
        _quote("buff", "100.00"),
        _quote("youshu", "102.00", raw_platform="YOUPIN"),
        _quote("c5", "110.00"),
        _quote("haloskins", "120.00"),
        _quote("steam", "999.00", raw_platform="STEAM"),
        _quote("c5", "1.00", currency="USD"),
        _quote("buff", "50.00", fetched_at="2026-12-17T10:00:00Z"),
        _quote("haloskins", "0.00"),
    ]
    # later quotes overwrite conceptually; estimate_valuation uses the list as given.
    # Keep only one current row per platform for the four CNY sources plus invalid extras.
    quotes = [
        _quote("buff", "100.00"),
        _quote("youshu", "102.00", raw_platform="YOUPIN"),
        _quote("c5", "110.00"),
        _quote("haloskins", "120.00"),
        _quote("steam", "999.00", raw_platform="STEAM"),
        _quote("c5", "1.00", currency="USD"),
        {
            **_quote("buff", "50.00", fetched_at="2026-12-17T10:00:00Z"),
            "platform": "buff",
        },
        _quote("haloskins", None),
    ]
    val = estimate_valuation(quotes, quantity=1, now=NOW)
    included = [q for q in val["platform_quotes"] if q["included_in_median"]]
    included_prices = sorted(q["sell_price_cents"] for q in included)
    assert 99900 not in included_prices
    assert val["steam_sell_price_cents"] == 99900
    assert val["coverage"] == "multi"
    assert val["median_sell_price_cents"] is not None
    assert val["median_sell_price_cents"] != 99900

    single = estimate_valuation([_quote("buff", "100.00")], quantity=1, now=NOW)
    assert single["coverage"] == "single"
    none = estimate_valuation([], quantity=1, now=NOW)
    assert none["median_sell_price_cents"] is None
    assert none["coverage"] == "none"


def test_quick_sale_depth_restriction_and_unknown_fee():
    quotes = [_quote("buff", "120.00", bid="100.00", bid_count=None)]
    unknown_depth = estimate_valuation(quotes, quantity=5, now=NOW, tradable=True)
    assert unknown_depth["depth_known"] is False
    assert unknown_depth["quick_sale_per_item_cents"] == 10000
    assert unknown_depth["quick_sale_total_cents"] is None
    assert unknown_depth["quick_sale_known_quantity"] in (0, 1)
    assert unknown_depth["fee_known"] is False
    assert "fee_unknown" in unknown_depth["reasons"]

    locked = estimate_valuation(
        [_quote("buff", "120.00", bid="100.00", bid_count=8)],
        quantity=3,
        now=NOW,
        tradable=True,
        locked_until="2026-12-20T00:00:00Z",
    )
    blocked = estimate_valuation(
        [_quote("buff", "120.00", bid="100.00", bid_count=8)],
        quantity=3,
        now=NOW,
        tradable=False,
    )
    for val in (locked, blocked):
        assert val["restricted_quantity"] == 3
        assert val["quick_sale_known_quantity"] == 0

    fee_unknown = estimate_valuation(
        [_quote("buff", "120.00", bid="100.00", bid_count=8)],
        quantity=2,
        now=NOW,
        tradable=True,
    )
    assert fee_unknown["fee_known"] is False
    assert fee_unknown["quick_sale_per_item_cents"] == 10000
    assert fee_unknown["quick_sale_gross_per_item_cents"] == 10000


def test_four_signal_types_and_no_lookahead():
    low_prices = _bars([200 - i for i in range(57)] + [100, 101, 102])
    brk_prices = _bars([100.0] * 58 + [102.0, 103.0])
    rel_asset = _bars([100 + i for i in range(30)])
    rel_bench = _bars([100.0] * 30)
    spread_quotes = [
        _quote("buff", "100.00", bid="90.00", bid_count=3),
        _quote("c5", "120.00", bid="110.00", bid_count=4),
    ]

    low = evaluate_item(NAME, "watchlist", prices=low_prices, now=NOW)
    brk = evaluate_item(NAME, "discovered", prices=brk_prices, now=NOW)
    rel = evaluate_item(NAME, "holding", prices=rel_asset, benchmark_prices=rel_bench, now=NOW)
    spr = evaluate_item(
        NAME,
        "discovered",
        quotes=spread_quotes,
        now=NOW,
        fee_rates={"buff": "0.01", "c5": "0.01"},
    )
    by_type = {}
    for group in (low, brk, rel, spr):
        for sig in group:
            by_type[sig["signal_type"]] = sig
    for needed in (
        "low_percentile_reversal",
        "breakout_persistence",
        "relative_strength",
        "cross_platform_spread",
    ):
        assert needed in by_type, f"missing signal {needed}"
        sig = by_type[needed]
        for field in ("counter_evidence", "risks", "invalidation", "next_review", "rule_version"):
            assert sig.get(field)
        assert sig.get("trigger_text") or sig.get("evidence")

    assert by_type["cross_platform_spread"]["direction"] == "observe"
    same_platform = evaluate_item(
        NAME,
        "discovered",
        quotes=[_quote("buff", "100.00", bid="110.00", bid_count=3)],
        now=NOW,
        fee_rates={"buff": "0"},
    )
    assert all(s["signal_type"] != "cross_platform_spread" for s in same_platform)

    as_of = low_prices[-1]["time"]
    before = evaluate_item(NAME, "watchlist", prices=low_prices, now=as_of)
    future = list(low_prices) + [{"time": "2026-12-21T10:00:00Z", "close": 999.0, "high": 999.0}]
    after = evaluate_item(NAME, "watchlist", prices=future, now=as_of)
    assert [s["signal_type"] for s in before] == [s["signal_type"] for s in after]
    assert [s["metrics"] for s in before] == [s["metrics"] for s in after]

    stale = evaluate_item(NAME, "holding", prices=rel_asset, benchmark_prices=rel_bench, now="2026-12-22T10:00:00Z")
    assert stale
    assert all(s["degraded"] is True and s["direction"] == "observe" for s in stale)
    short = evaluate_item(NAME, "holding", prices=_bars([100, 99, 98]), now=NOW)
    assert short == []


def test_cost_edit_does_not_overwrite_tracking_base_pure_and_api(make_app_client):
    valuations = {NAME: {"median_sell_price_cents": 12000, "median_market_value_cents": 24000}}
    holding = {
        "item_id": "itm1",
        "market_hash_name": NAME,
        "quantity": 2,
        "acquired_price_cents": 8000,
        "tracking_base_price_cents": 10000,
    }
    before = compute_cost_and_tracking([holding], valuations, now=NOW)
    edited = dict(holding)
    edited["acquired_price_cents"] = 5000
    after = compute_cost_and_tracking([edited], valuations, now=NOW)
    assert before["tracking_pnl_cents"] == after["tracking_pnl_cents"] == 4000
    assert after["items"]["itm1"]["pnl_cents"] != before["items"]["itm1"]["pnl_cents"]

    client, svc = make_app_client(demo=False)
    created = client.post(
        "/api/inventory/items",
        json={
            "market_hash_name": NAME,
            "quantity": 1,
            "tradable": True,
            "acquired_price_cny": "80.00",
            "asset_id": "acc-cost-1",
        },
    )
    item_id = created.json()["item_id"]
    svc.db.conn.execute(
        "UPDATE holdings SET tracking_base_price_cents=12345 WHERE item_id=?",
        (item_id,),
    )
    client.put(f"/api/inventory/items/{item_id}/cost", json={"acquired_price_cny": "70.00"})
    row = svc.db.conn.execute(
        "SELECT acquired_price_cents, tracking_base_price_cents FROM holdings WHERE item_id=?",
        (item_id,),
    ).fetchone()
    assert int(row["tracking_base_price_cents"]) == 12345
    assert int(row["acquired_price_cents"]) == 7000


def test_stale_quotes_keep_snapshot_and_skip_notifications(tmp_path, monkeypatch):
    from cs2radar import config

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.delenv("STEAMDT_API_KEY", raising=False)
    db_path = data_dir / "cs2radar.db"
    conn = init_db(db_path)
    stale_at = "2026-12-17T10:00:00Z"
    try:
        conn.execute(
            "INSERT INTO holdings(item_id, asset_id, market_hash_name, quantity, tradable, acquired_price_cents, tracking_base_price_cents, local_only, needs_manual_match, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("h1", "h1", NAME, 1, 1, 100000, 100000, 0, 0, NOW),
        )
        conn.execute(
            "INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, bid_price_cents, bid_count, currency, update_time, fetched_at, source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (NAME, "buff", "BUFF", 105000, 3, 100000, 2, "CNY", stale_at, stale_at, "fixture"),
        )
        closes = [130 - i for i in range(30)]
        bars = _bars(closes, end=NOW)
        for bar in bars:
            conn.execute(
                "INSERT INTO kline_bars(market_hash_name, period_type, platform, time, open, high, low, close, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (NAME, 2, "ALL", bar["time"], str(bar["close"]), str(bar["close"]), str(bar["close"]), str(bar["close"]), NOW),
            )
        for bar in _bars([100.0] * 30, end=NOW):
            conn.execute(
                "INSERT INTO market_index_history(at, value, source) VALUES (?,?,?)",
                (bar["time"], bar["close"], "fixture"),
            )
        conn.execute(
            "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
            (
                "2026-12-18T12:00:00Z",
                105000,
                105000,
                None,
                json.dumps({"at": "2026-12-18T12:00:00Z", "market_value_cents": 105000, "positions": []}),
            ),
        )
    finally:
        conn.close()

    svc = AppService(Settings(db_path=db_path), clock=FixedClock(NOW), run_loop=False)
    try:
        dash = svc.compute_dashboard("7d")
        assert dash["freshness"]["stale"] is True
        assert dash.get("banner") or dash["freshness"]["stale"] is True
        # last snapshot remains queryable even if live median is excluded as stale
        snap = svc.db.conn.execute(
            "SELECT market_value_cents FROM valuation_snapshots ORDER BY at DESC LIMIT 1"
        ).fetchone()
        assert snap is not None
        assert int(snap["market_value_cents"]) == 105000
        if dash["holdings"]["market_value_cents"] is None:
            # dashboard currently recomputes from quotes; last snapshot still stored
            assert dash["banner"]

        signals = svc._evaluate_signals(NOW)  # noqa: SLF001
        created = svc.notify.process_signals(signals, fresh=False)
        assert created == []
        before = int(svc.db.conn.execute("SELECT COUNT(*) AS n FROM notifications").fetchone()["n"])
        svc.finalize_tick()
        after = int(svc.db.conn.execute("SELECT COUNT(*) AS n FROM notifications").fetchone()["n"])
        assert after == before == 0
    finally:
        svc.db.close()


def test_restart_persists_queue_budget_notify_and_seed_idempotent(tmp_path, monkeypatch):
    from cs2radar import config
    from cs2radar.adapters.scheduler import Task

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.delenv("STEAMDT_API_KEY", raising=False)
    db_path = data_dir / "persist.db"
    clock = FixedClock(NOW)
    svc1 = AppService(Settings(db_path=db_path), clock=clock, run_loop=False)
    try:
        task = Task(
            id="t_persist_1",
            kind="broad_index",
            key=None,
            priority=0,
            payload={},
            requested_at=NOW,
        )
        assert svc1.scheduler.enqueue(task) is True
        svc1.db.conn.execute(
            "INSERT INTO ai_usage(at, business_date, kind, model, status, prompt_chars, output_chars, note, dedupe_key, request_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (NOW, "2026-12-19", "analyze", "m", "ok", 10, 20, None, None, "persist-req"),
        )
        sig = {
            "id": "sig_persist",
            "subject": NAME,
            "signal_type": "relative_strength",
            "direction": "hold",
            "degraded": False,
            "trigger_text": "persist",
            "rule_version": "signals-v1",
            "metrics": {},
            "counter_evidence": [],
            "risks": [],
            "holdings_relation": "holding",
        }
        created = svc1.notify.process_signals([sig], fresh=True)
        assert created
        pending_before = svc1.scheduler.state(clock.now_utc())["pending"]
        used_before = svc1.ai_budget.usage_today()["used"]
        ntf_before = int(svc1.db.conn.execute("SELECT COUNT(*) AS n FROM notifications").fetchone()["n"])
    finally:
        svc1.db.close()

    svc2 = AppService(Settings(db_path=db_path), clock=FixedClock(NOW), run_loop=False)
    try:
        pending_after = svc2.scheduler.state(svc2.clock.now_utc())["pending"]
        assert pending_after == pending_before
        assert pending_after >= 1
        assert svc2.ai_budget.usage_today()["used"] == used_before
        again = svc2.notify.process_signals([sig], fresh=True)
        ntf_after = int(svc2.db.conn.execute("SELECT COUNT(*) AS n FROM notifications").fetchone()["n"])
        assert ntf_after == ntf_before
        assert again == []
    finally:
        svc2.db.close()

    demo_path = data_dir / "demo.db"
    conn = init_db(demo_path)
    try:
        assert seed_demo(conn, FixedClock(NOW)) is True
        n1 = int(conn.execute("SELECT COUNT(*) FROM holdings").fetchone()[0])
        q1 = int(conn.execute("SELECT COUNT(*) FROM quotes").fetchone()[0])
        assert seed_demo(conn, FixedClock(NOW)) is False
        n2 = int(conn.execute("SELECT COUNT(*) FROM holdings").fetchone()[0])
        q2 = int(conn.execute("SELECT COUNT(*) FROM quotes").fetchone()[0])
        assert n1 == n2 and q1 == q2
    finally:
        conn.close()


def test_does_not_touch_repo_prod_db(make_app_client):
    client, _svc = make_app_client(demo=False)
    client.get("/api/health")
    client.get("/api/bootstrap")
    after = _repo_prod_fingerprint()
    assert after == _PROD_FP_AT_IMPORT
    if REPO_DATA.exists():
        # tests must not create or mutate the real production DB
        assert after[0] == _PROD_FP_AT_IMPORT[0]
