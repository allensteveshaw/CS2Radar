# -*- coding: utf-8 -*-
"""Round-2 service integration tests (main-owned service.py).

Covers:
  * performance comparison excludes external cash flows (flow-adjusted return)
  * batch fan-out: each external request consumes its own quota window
  * item refresh queues price_batch only; same name price_batch + kline coexist
  * discover candidates are evaluated (relation=discovered) with quota-bounded kline backfill

Fixed clock, temp DB, fake Steam client (no network).
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from cs2radar.clock import FixedClock
from cs2radar.config import Settings
from cs2radar.service import AppService

NOW = "2026-12-19T10:00:00Z"
AK = "AK-47 | Case Hardened (Field-Tested)"
VULCAN = "AK-47 | Vulcan (Field-Tested)"
STARLIGHT = "MP9 | Starlight Protector (Minimal Wear)"
KILL = "USP-S | Kill Confirmed (Field-Tested)"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> datetime:
    return datetime.fromisoformat(NOW.replace("Z", "+00:00"))


class FakeSteam:
    """Fake SteamDT adapter recording every external call; no network."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.fail_next: list[Exception] = []
        self.avg_quotes: list[dict] = [
            {"market_hash_name": AK, "platform": "buff", "raw_platform": "BUFF", "sell_price": "100.00", "sell_count": 3,
             "bid_price": "98.00", "bid_count": 2, "currency": "CNY", "update_time": NOW, "fetched_at": NOW, "source": "mcp:get_item_prices"},
            {"market_hash_name": AK, "platform": "youshu", "raw_platform": "YOUPIN", "sell_price": "112.00", "sell_count": 2,
             "bid_price": "108.00", "bid_count": 4, "currency": "CNY", "update_time": NOW, "fetched_at": NOW, "source": "mcp:get_item_prices"},
        ]
        self.kline_rows: dict[str, list[dict]] = {}

    def _maybe_fail(self) -> None:
        if self.fail_next:
            raise self.fail_next.pop(0)

    async def open_price_batch(self, names: list[str]) -> list[dict]:
        self._maybe_fail()
        self.calls.append(("open_price_batch", list(names)))
        if names == [AK]:
            return [dict(q) for q in self.avg_quotes]
        return [{"market_hash_name": AK, "platform": "buff", "raw_platform": "BUFF", "sell_price": "100.00", "sell_count": 3,
                 "bid_price": "98.00", "bid_count": 2, "currency": "CNY", "update_time": NOW, "fetched_at": NOW, "source": "fake"}] if AK in names else []

    async def open_price_single(self, name: str) -> list[dict]:
        self._maybe_fail()
        self.calls.append(("open_price_single", name))
        return []

    async def get_item_kline(self, name: str, type: int, platform: str | None = "ALL") -> list[dict]:
        self._maybe_fail()
        self.calls.append(("get_item_kline", (name, type, platform)))
        return list(self.kline_rows.get(name, []))

    async def get_broad_index(self) -> dict:
        self._maybe_fail()
        self.calls.append(("get_broad_index", None))
        return {"broad_market_index": 1000.0, "update_time": NOW}

    async def get_broad_kline(self, type: int, max_time=None) -> list[dict]:
        self._maybe_fail()
        self.calls.append(("get_broad_kline", (type, max_time)))
        return [{"time": NOW, "value": 1000.0}]

    async def open_base(self) -> list[dict]:
        self._maybe_fail()
        self.calls.append(("open_base", None))
        return []

    async def get_item_average_price_7d(self, name: str) -> dict:
        self._maybe_fail()
        self.calls.append(("get_item_average_price_7d", name))
        return {"market_hash_name": name, "avg_price": "101.50", "data_list": [], "currency": "CNY", "currency_assumed": True}

    async def aclose(self) -> None:
        pass


def _make_svc(tmp_path, name: str = "svc.db", *, fixed_now: str = NOW, steam: FakeSteam | None = None):
    iso_dir = tmp_path / name
    iso_dir.mkdir(parents=True, exist_ok=True)
    db_path = iso_dir / "cs2radar.db"
    svc = AppService(Settings(db_path=db_path), clock=FixedClock(fixed_now), steam_client=steam or FakeSteam(), run_loop=False)
    return svc


def _next_due_kind(svc: AppService, now, kind: str, *, skip_kinds: tuple[str, ...] = ("kline", "base", "broad_index", "broad_kline", "single", "avg")):
    """Drop unrelated pending tasks (fakes for other kinds) so ``kind`` is dispatched at ``now`` without advancing the clock."""
    svc.scheduler._pending = [t for t in svc.scheduler._pending if t.kind not in skip_kinds]  # noqa: SLF001
    return svc.scheduler.next_due(now)


def _insert_holding(svc: AppService, item_id: str, name: str, qty: int = 1, *, acquired: int | None = 10000) -> None:
    with svc.db.tx():
        svc.db.conn.execute(
            "INSERT INTO holdings(item_id, asset_id, market_hash_name, quantity, acquired_price_cents, tradable, locked_until, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (item_id, item_id, name, qty, acquired, 1, None, NOW),
        )


def _insert_snapshot(svc: AppService, at: str, mv: int, positions: list[dict]) -> None:
    payload = {"at": at, "market_value_cents": mv, "positions": positions}
    with svc.db.tx():
        svc.db.conn.execute(
            "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
            (at, mv, mv, None, json.dumps(payload, ensure_ascii=False)),
        )


def _insert_flow(svc: AppService, at: str, event_type: str, item_id: str, name: str, qty: int, price_cents: int | None) -> None:
    with svc.db.tx():
        svc.db.conn.execute(
            "INSERT INTO inventory_events(at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (at, event_type, item_id, item_id, name, qty, price_cents, "{}"),
        )


def _insert_index(svc: AppService, at: str, value: float) -> None:
    with svc.db.tx():
        svc.db.conn.execute(
            "INSERT INTO market_index_history(at, value, source) VALUES (?,?,?) ON CONFLICT(at) DO UPDATE SET value=excluded.value",
            (at, float(value), "test"),
        )


# --------------------------------------------------------------------- (1) performance
def test_performance_series_excludes_cash_flow(tmp_path):
    """100000 -> 105000 -> +50000 deposit -> 155000 must be +5%, not +55%."""
    svc = _make_svc(tmp_path, "perf")
    try:
        _insert_index(svc, "2026-12-18T16:00:00Z", 1000.0)
        _insert_index(svc, "2026-12-19T10:00:00Z", 1000.0)
        pos_a = [{"item_id": "A", "market_hash_name": "Item A", "quantity": 1, "price_cents": 100000}]
        _insert_snapshot(svc, "2026-12-18T16:00:00Z", 100000, pos_a)
        _insert_snapshot(svc, "2026-12-19T02:00:00Z", 105000, [{"item_id": "A", "market_hash_name": "Item A", "quantity": 1, "price_cents": 105000}])
        _insert_flow(svc, "2026-12-19T05:00:00Z", "added", "new", AK, 1, 50000)
        _insert_snapshot(svc, "2026-12-19T06:00:00Z", 155000, [
            {"item_id": "A", "market_hash_name": "Item A", "quantity": 1, "price_cents": 105000},
            {"item_id": "new", "market_hash_name": AK, "quantity": 1, "price_cents": 50000},
        ])
        dash = svc.compute_dashboard("7d")
        perf = dash["performance"]
        assert perf["gaps"] is False
        assert perf["series"], "series must not be empty"
        last = perf["series"][-1]
        assert last["portfolio_return"] == pytest.approx(0.05, abs=1e-6), f"got {last['portfolio_return']}"
        assert last["benchmark_return"] == pytest.approx(0.0, abs=1e-9)
        assert perf.get("total_portfolio_return") == pytest.approx(0.05, abs=1e-6)
        assert perf.get("market_change_cents") == 5000
        assert perf.get("inflow_cents") == 50000
        assert perf.get("outflow_cents") == 0
        today = dash["today"]
        assert today["market_change_cents"] == 5000
        assert today["inflow_cents"] == 50000
        assert today["outflow_cents"] == 0
        assert today["market_return"] == pytest.approx(0.05, abs=1e-6)
    finally:
        svc.db.close()


# --------------------------------------------------------------------- (2) batch quota
def test_batch_101_names_split_and_each_external_request_consumes_quota(tmp_path):
    svc = _make_svc(tmp_path, "batch101")
    names = [f"Item {i}" for i in range(101)]
    for i, n in enumerate(names):
        _insert_holding(svc, f"h{i}", n, 1, acquired=None)
    try:
        svc.db.conn.execute("DELETE FROM base_catalog") if svc.db.conn.execute("SELECT COUNT(*) AS n FROM base_catalog").fetchone()["n"] else None
        added = svc.enqueue_scope("holdings", priority=0)
        assert added >= 1
        t0 = svc.clock.now_utc()
        first = _next_due_kind(svc, t0, "price_batch")
        assert first is not None
        assert len(first.payload["names"]) == 100, "first external request carries at most 100 names"
        # dispatch 1: after fan-out the remaining chunk stays queued, quota = 1/60
        asyncio.run(svc.run_task(first))
        batches = [c for c in svc.steam.calls if c[0] == "open_price_batch"]
        assert len(batches) == 1 and len(batches[0][1]) == 100
        # no second external price request inside the same 60s window, regardless of other kinds
        for sec in (1, 30, 59):
            tk = svc.scheduler.next_due(t0 + timedelta(seconds=sec))
            assert not (tk is not None and tk.kind == "price_batch"), f"price_batch dispatched at +{sec}s"
        st = svc.scheduler.state(t0 + timedelta(seconds=59))
        assert st["kinds"]["price_batch"]["remaining"] == 0
        # at 60s the second batch (1 name) is due and consumes its own quota
        t60 = t0 + timedelta(seconds=60)
        second = _next_due_kind(svc, t0 + timedelta(seconds=60), "price_batch")
        assert second is not None and len(second.payload["names"]) == 1
        asyncio.run(svc.run_task(second))
        batches = [c for c in svc.steam.calls if c[0] == "open_price_batch"]
        assert len(batches) == 2 and len(batches[1][1]) == 1
        # both requests consumed quota -> next price_batch blocked until 120s
        st60 = svc.scheduler.state(t0 + timedelta(seconds=119))
        assert st60["kinds"]["price_batch"]["remaining"] == 0
        tk = svc.scheduler.next_due(t0 + timedelta(seconds=119))
        assert not (tk is not None and tk.kind == "price_batch")
        st120 = svc.scheduler.state(t0 + timedelta(seconds=120))
        assert st120["kinds"]["price_batch"]["remaining"] == 1
    finally:
        svc.db.close()


def test_batch_101_second_batch_not_dispatched_inside_first_window(tmp_path):
    """Regression: the old code consumed quota once and sent 100+1 requests back-to-back."""
    svc = _make_svc(tmp_path, "batch101b")
    names = [f"Item {i}" for i in range(101)]
    for i, n in enumerate(names):
        _insert_holding(svc, f"h{i}", n, 1, acquired=None)
    try:
        svc.refresh["holdings_s"] = 3600  # avoid periodic re-enqueue inside this test
        svc.refresh["discover_s"] = 21600
        svc.enqueue_scope("holdings", priority=0)
        t0 = svc.clock.now_utc()
        # tick at t0: may run up to 3 tasks; kline (120/60) and price_batch (1/60) are independent kinds
        asyncio.run(svc.tick())
        batches = [c for c in svc.steam.calls if c[0] == "open_price_batch"]
        assert len(batches) == 1, f"within one window only one external request allowed, got {len(batches)}"
        assert len(batches[0][1]) == 100
        for sec in (30, 59, 60, 89, 119):
            svc.clock.set(_iso(t0 + timedelta(seconds=sec)))
            asyncio.run(svc.tick())
            n = len([c for c in svc.steam.calls if c[0] == "open_price_batch"])
            # second chunk only allowed at +60s (window measured from t=0 dispatch)
            expected = 2 if sec >= 60 else 1
            assert n == expected, f"at +{sec}s got {n} price batches, expected {expected}"
            if sec >= 60:
                break
        batches = [c for c in svc.steam.calls if c[0] == "open_price_batch"]
        assert len(batches[1][1]) == 1
        # after both batches: no third request within 60s of the second one
        svc.clock.set(_iso(t0 + timedelta(seconds=119)))
        asyncio.run(svc.tick())
        assert len([c for c in svc.steam.calls if c[0] == "open_price_batch"]) == 2
    finally:
        svc.db.close()


def test_other_kinds_not_blocked_while_price_batch_waits(tmp_path):
    svc = _make_svc(tmp_path, "nonblock")
    _insert_index(svc, "2026-12-18T00:00:00Z", 999.0)
    try:
        # put a price_batch into cooldown via quota failure
        from cs2radar.adapters.steamdt import SteamDTError
        from cs2radar.adapters.scheduler import Task

        now = svc.clock.now_utc()
        tb = Task(id="b1", kind="price_batch", key="_holdings", priority=0, payload={"names": [AK]}, requested_at=NOW)
        svc.scheduler.enqueue(tb)
        t = svc.scheduler.next_due(now)
        assert t is not None
        svc.scheduler.mark_failure(t, SteamDTError("quota", "quota", retry_after_s=60), now)
        svc.enqueue_scope("market", priority=0)
        # market tasks (broad_index with key=None) must still be dispatchable immediately
        nxt = svc.scheduler.next_due(now)
        assert nxt is not None and nxt.kind in ("broad_index", "broad_kline")
    finally:
        svc.db.close()


# --------------------------------------------------------------------- (3) item refresh / dedupe
def test_item_refresh_queues_price_batch_only(tmp_path):
    svc = _make_svc(tmp_path, "item")
    try:
        added = svc.enqueue_scope("item", market_hash_name="Example")
        assert added == 1
        rows = svc.db.conn.execute("SELECT kind, key, payload_json FROM task_queue").fetchall()
        assert len(rows) == 1
        assert rows[0]["kind"] == "price_batch"
        assert rows[0]["key"] == "Example"
        # duplicate same item -> deduped
        assert svc.enqueue_scope("item", market_hash_name="Example") == 0
        # kline for same name can coexist with price_batch and is deduped by kind+name
        from cs2radar.adapters.scheduler import Task

        kt = Task(id="k1", kind="kline", key="Example", priority=2, payload={"market_hash_name": "Example", "type": 2}, requested_at=NOW)
        assert svc.scheduler.enqueue(kt) is True
        assert svc.scheduler.enqueue(Task(id="k2", kind="kline", key="Example", priority=1, payload={"market_hash_name": "Example", "type": 2}, requested_at=NOW)) is False
        kinds = sorted(r["kind"] for r in svc.db.conn.execute("SELECT kind FROM task_queue").fetchall())
        assert kinds == ["kline", "price_batch"]
    finally:
        svc.db.close()


def test_kline_rotation_beyond_first_30_holdings_and_20_watchlist(tmp_path):
    """Holdings/watchlist beyond the first 30/20 must still get kline slots over rounds."""
    svc = _make_svc(tmp_path, "rotation")
    try:
        for i in range(30):
            _insert_holding(svc, f"h{i:02d}", f"Hold {i:02d}", 1, acquired=None)
        for i in range(20):
            with svc.db.tx():
                svc.db.conn.execute(
                    "INSERT INTO watchlist(market_hash_name, target_price_cents, created_at) VALUES (?,?,?)",
                    (f"Watch {i:02d}", None, NOW),
                )
        seen_hold: set[str] = set()
        seen_watch: set[str] = set()
        # 30 holdings fit one slice (cap 30) so every round covers all of them; watchlist has 25 names with
        # cap 20 so rotation must reach the 5 names beyond the first 20 within ceil(25/20) = 2 rounds.
        for i in range(20, 25):
            with svc.db.tx():
                svc.db.conn.execute(
                    "INSERT INTO watchlist(market_hash_name, target_price_cents, created_at) VALUES (?,?,?)",
                    (f"Watch {i:02d}", None, NOW),
                )
        for rnd in range(5):
            svc.enqueue_scope("holdings", priority=0)
            svc.enqueue_scope("watchlist", priority=1)
            rows = svc.db.conn.execute("SELECT kind, key, payload_json FROM task_queue WHERE kind='kline'").fetchall()
            for r in rows:
                (seen_hold if r["key"].startswith("Hold") else seen_watch).add(r["key"])
            # drain queue AND scheduler memory completely before next scope enqueue
            with svc.db.tx():
                svc.db.conn.execute("DELETE FROM task_queue")
            svc.scheduler._pending = []  # noqa: SLF001
        assert len(seen_hold) == 30, f"all 30 holdings should be covered, got {len(seen_hold)}"
        assert len(seen_watch) == 25, f"rotation must reach watchlist names beyond the first 20, got {len(seen_watch)}"
    finally:
        svc.db.close()


# --------------------------------------------------------------------- (4) discover signals
def _seed_discover(svc: AppService, fs: FakeSteam) -> None:
    c = svc.db.conn
    with svc.db.tx():
        for n in (VULCAN, STARLIGHT, KILL):
            c.execute("INSERT INTO base_catalog(market_hash_name, name, platform_list_json, fetched_at) VALUES (?,?,?,?)", (n, n, "[]", NOW))
        # fresh, fee-known, depth-known profitable spread
        c.execute("INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, bid_price_cents, bid_count, currency, update_time, fetched_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (VULCAN, "buff", "BUFF", 10000, 3, 9800, 2, "CNY", NOW, NOW, "test"))
        c.execute("INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, bid_price_cents, bid_count, currency, update_time, fetched_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (VULCAN, "youshu", "YOUPIN", 11200, 2, 10800, 4, "CNY", NOW, NOW, "test"))
        # stale quote counter-example
        old = _iso(_now() - timedelta(hours=30))
        c.execute("INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, bid_price_cents, bid_count, currency, update_time, fetched_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (STARLIGHT, "buff", "BUFF", 10000, 3, 9800, 2, "CNY", old, old, "test"))
        c.execute("INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, bid_price_cents, bid_count, currency, update_time, fetched_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (STARLIGHT, "youshu", "YOUPIN", 11200, 2, 10800, 4, "CNY", old, old, "test"))
        # unknown depth counter-example
        c.execute("INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, bid_price_cents, bid_count, currency, update_time, fetched_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (KILL, "buff", "BUFF", 10000, 3, 9800, 2, "CNY", NOW, NOW, "test"))
        c.execute("INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, bid_price_cents, bid_count, currency, update_time, fetched_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (KILL, "youshu", "YOUPIN", 11200, 2, 10800, None, "CNY", NOW, NOW, "test"))
        c.execute("INSERT INTO kv(key, value_json) VALUES ('settings', ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                  (json.dumps({"fees": {"buff": 0.025, "youshu": 0.025, "c5": 0.025, "haloskins": 0.025}}),))


def _discover_sigs(res: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for it in res["items"]:
        for s in it.get("signals") or []:
            if s.get("signal_type") == "cross_platform_spread":
                out[it["market_hash_name"]] = {"item": it, "signal": s}
    return out


def test_discover_candidates_evaluated_fresh_fee_depth_known_spread(tmp_path):
    fs = FakeSteam()
    svc = _make_svc(tmp_path, "discover", steam=fs)
    try:
        _seed_discover(svc, fs)
        res = svc.discover(has_price=True, limit=50)
        by = _discover_sigs(res)
        assert VULCAN in by, f"candidate must be evaluated; items={[i['market_hash_name'] for i in res['items']]}"
        v = by[VULCAN]
        sig = v["signal"]
        assert sig["holdings_relation"] == "discovered"
        assert sig["degraded"] is False
        assert sig["degrade_reasons"] == []
        m = sig["metrics"]
        assert m["ask_platform"] == "buff" and m["bid_platform"] == "youshu"
        assert m["ask_cents"] == 10000 and m["bid_cents"] == 10800
        assert m["net_bid_cents"] == 10530
        assert m["net_spread"] == pytest.approx((10530 - 10000) / 10000, abs=1e-6)
        assert v["item"]["spread"] == pytest.approx(m["net_spread"], abs=1e-6)
        assert v["item"]["fee_known"] is True
        # signals_list matches discover signal
        sigs = svc.signals_list(signal_type="cross_platform_spread")
        same = [s for s in sigs if s.get("subject") == VULCAN]
        assert same, "signals list must include discovered spread"
        assert same[0]["metrics"]["net_spread"] == pytest.approx(m["net_spread"], abs=1e-6)
        assert same[0]["holdings_relation"] == "discovered"
        # spread filter only returns eligible spreads
        filtered = svc.discover(spread=True, has_price=True, limit=50)
        fnames = [i["market_hash_name"] for i in filtered["items"]]
        assert VULCAN in fnames
        assert STARLIGHT not in fnames, "stale quotes must not pass spread filter"
        assert KILL not in fnames, "unknown depth must not pass spread filter"
        # the two counter-examples may still carry degraded observe signals, never valid ones
        by_all = _discover_sigs(res)
        for bad in (STARLIGHT, KILL):
            if bad in by_all:
                bs = by_all[bad]["signal"]
                assert bs["degraded"] is True
                assert bs["direction_summary"] == "observe"
        # no kline history loaded -> no history-based signals for candidates
        for it in res["items"]:
            for s in it.get("signals") or []:
                assert s["signal_type"] in ("cross_platform_spread",), f"unexpected {s['signal_type']} without history"
        # no background external requests happened during discover read
        assert fs.calls == []
    finally:
        svc.db.close()


def test_quote_rows_chunks_large_name_list_beyond_sqlite_variable_limit(tmp_path):
    """A real base catalog has thousands of names; _quote_rows must not bind them in one IN(...) statement."""
    svc = _make_svc(tmp_path, "chunked")
    try:
        names = [f"Item {i}" for i in range(1205)]
        with svc.db.tx():
            for i in (0, 500, 999, 1204):
                svc.db.conn.execute(
                    "INSERT INTO quotes(market_hash_name, platform, raw_platform, sell_price_cents, sell_count, bid_price_cents, bid_count, "
                    "currency, currency_assumed, update_time, fetched_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (names[i], "buff", "BUFF", 1000 + i, 1, 900 + i, 1, "CNY", 1, NOW, NOW, "test"),
                )
        rows = svc._quote_rows(names)
        assert set(rows.keys()) == {names[0], names[500], names[999], names[1204]}
        assert rows[names[1204]][0]["sell_price_cents"] == 1000 + 1204
        assert svc._quote_rows([names[0], names[0], names[999]]).keys() == {names[0], names[999]}
    finally:
        svc.db.close()


def test_discover_kline_backfill_is_quota_bounded_and_enables_history_signals(tmp_path):
    fs = FakeSteam()
    # build 25 daily bars for VULCAN: long downtrend, last 3 bars stabilize at low percentile
    base = _now()
    closes = [200.0 - i * 2.0 for i in range(22)] + [156.0, 157.0, 158.0]
    bars = []
    for i, cl in enumerate(closes):
        t = base - timedelta(days=len(closes) - 1 - i)
        bars.append({"time": _iso(t), "open": str(cl), "high": str(cl), "low": str(cl), "close": str(cl)})
    fs.kline_rows[VULCAN] = bars
    svc = _make_svc(tmp_path, "backfill", steam=fs)
    try:
        _seed_discover(svc, fs)
        # add more catalog candidates without quotes to check bounded backfill
        with svc.db.tx():
            for i in range(20):
                n = f"Extra {i}"
                svc.db.conn.execute("INSERT INTO base_catalog(market_hash_name, name, platform_list_json, fetched_at) VALUES (?,?,?,?)", (n, n, "[]", NOW))
        n = svc.enqueue_scope("discover", priority=3)
        assert n >= 1
        rows = svc.db.conn.execute("SELECT kind, payload_json FROM task_queue WHERE kind='kline'").fetchall()
        assert rows, "discover must enqueue kline backfill for candidates lacking history"
        # bounded: per round kline backfill small (<=10) and the rotation page is persisted (kv rot:discover_kline_rotation)
        assert len(rows) <= 10, f"kline backfill must be bounded per round, got {len(rows)}"
        assert svc.db.conn.execute("SELECT value_json FROM kv WHERE key='rot:discover_kline_rotation'").fetchone() is not None
        # drain the backfill like the scheduler would (one kline request per task) until VULCAN is fetched
        fetched: list[str] = []
        t = svc.clock.now_utc()
        for _ in range(300):
            # drop non-kline fakes so quota only limits kline kind (120/60)
            svc.scheduler._pending = [x for x in svc.scheduler._pending if x.kind == "kline"]  # noqa: SLF001
            task = svc.scheduler.next_due(t)
            if task is None:
                t = t + timedelta(seconds=60)
                task = svc.scheduler.next_due(t)
                if task is None:
                    break
            asyncio.run(svc.run_task(task))
            name = task.payload.get("market_hash_name")
            if not task.payload.get("discover_backfill"):
                continue
            fetched.append(name)
            if name == VULCAN:
                break
        assert VULCAN in fetched, f"kline backfill rotation must reach VULCAN; fetched={fetched}"
        assert len(fetched) <= 10, "one discover backfill round must stay bounded"
        assert svc.db.conn.execute("SELECT COUNT(*) AS n FROM kline_bars WHERE market_hash_name=?", (VULCAN,)).fetchone()["n"] == 25
        res = svc.discover(has_price=True, limit=50)
        by = _discover_sigs(res)
        assert VULCAN in by
        sigs = {s["signal_type"]: s for s in by[VULCAN]["item"]["signals"]}
        assert "low_percentile_reversal" in sigs, f"history signals expected, got {list(sigs)}"
        assert sigs["low_percentile_reversal"]["holdings_relation"] == "discovered"
        assert sigs["low_percentile_reversal"]["direction_summary"] == "observe"
        # after backfill VULCAN has enough history and is not enqueued again in the next round
        with svc.db.tx():
            svc.db.conn.execute("DELETE FROM task_queue")
        svc.scheduler._pending = []  # noqa: SLF001
        svc.enqueue_scope("discover", priority=3)
        keys = [json.loads(r["payload_json"])["market_hash_name"] for r in svc.db.conn.execute("SELECT payload_json FROM task_queue WHERE kind='kline'").fetchall()]
        assert VULCAN not in keys
        assert len(keys) == len(set(keys))
    finally:
        svc.db.close()


def test_discover_does_not_backfill_more_than_quota_budget_per_round(tmp_path):
    fs = FakeSteam()
    svc = _make_svc(tmp_path, "bounded", steam=fs)
    try:
        with svc.db.tx():
            for i in range(260):
                n = f"Cat {i:03d}"
                svc.db.conn.execute("INSERT INTO base_catalog(market_hash_name, name, platform_list_json, fetched_at) VALUES (?,?,?,?)", (n, n, "[]", NOW))
        svc.enqueue_scope("discover", priority=3)
        rows = svc.db.conn.execute("SELECT id FROM task_queue WHERE kind='kline'").fetchall()
        assert 0 < len(rows) <= 10
        # price_batch discover rotation also bounded to 100 names
        pb = svc.db.conn.execute("SELECT payload_json FROM task_queue WHERE kind='price_batch' AND key='_discover'").fetchall()
        assert len(pb) == 1 and len(json.loads(pb[0]["payload_json"])["names"]) == 100
    finally:
        svc.db.close()


def test_429_on_second_batch_does_not_retry_immediately_and_keeps_first(tmp_path):
    from cs2radar.adapters.steamdt import SteamDTError

    fs = FakeSteam()
    svc = _make_svc(tmp_path, "q429", steam=fs)
    try:
        names = [f"Item {i}" for i in range(101)]
        for i, n in enumerate(names):
            _insert_holding(svc, f"h{i}", n, 1, acquired=None)
        svc.enqueue_scope("holdings", priority=0)
        t0 = svc.clock.now_utc()
        first = _next_due_kind(svc, t0, "price_batch")
        assert first is not None and len(first.payload["names"]) == 100
        # make the fake raise on the *next* external request (2nd batch), not on the 1st
        fs.fail_next = []
        asyncio.run(svc.run_task(first))
        assert len([c for c in fs.calls if c[0] == "open_price_batch"]) == 1
        # second chunk is 429-limited: cool down the kind, no immediate retry
        fs.fail_next = [SteamDTError("quota", "quota", retry_after_s=60)]
        t60 = t0 + timedelta(seconds=60)
        svc.clock.set(_iso(t60))  # the external request happens at t60 (the scenario's second window)
        second = _next_due_kind(svc, t60, "price_batch")
        assert second is not None and len(second.payload["names"]) == 1
        # the FakeSteam raises before recording a call; track attempts explicitly to prove the 2nd request was attempted
        attempts: list[list[str]] = []
        orig_batch = fs.open_price_batch
        async def _counting_batch(names):
            attempts.append(list(names))
            return await orig_batch(names)
        fs.open_price_batch = _counting_batch  # type: ignore[method-assign]
        assert not attempts, "precondition: 2nd request not sent yet"
        asyncio.run(svc.run_task(second))
        assert len(attempts) == 1 and attempts[0] == ["Item 99"], f"second external request must be attempted once, got {attempts}"
        t429 = t0 + timedelta(seconds=60)
        # cooldown is set by retry_after_s=60 from the failure instant (t429) -> now+60
        # inside cooldown (even after the 60s quota window of the first stamp would expire) price_batch cannot dispatch
        assert svc.scheduler.has_capacity("price_batch", t429 + timedelta(seconds=1)) is False
        assert svc.scheduler.has_capacity("price_batch", t429 + timedelta(seconds=30)) is False
        from cs2radar.adapters.scheduler import Task as _Task
        svc.scheduler.enqueue(_Task(id="retry-probe", kind="price_batch", key="_probe", priority=0, payload={"names": ["Probe"]}, requested_at=_iso(t429)))
        assert svc.scheduler.next_due(t429 + timedelta(seconds=2)) is None
        assert svc.scheduler.next_due(t429 + timedelta(seconds=30)) is None
        assert len(attempts) == 1, f"429 must not be retried immediately; attempts={attempts}"
        # other kind still works during price_batch cooldown
        svc.enqueue_scope("market", priority=0)
        nxt = svc.scheduler.next_due(t429 + timedelta(seconds=31))
        assert nxt is not None and nxt.kind in ("broad_index", "broad_kline")
    finally:
        svc.db.close()


def test_auth_failure_stops_scheduling_until_resume(tmp_path):
    from cs2radar.adapters.steamdt import SteamDTError

    fs = FakeSteam()
    fs.fail_next = [SteamDTError("auth", "开放平台拒绝了凭证")]
    svc = _make_svc(tmp_path, "auth", steam=fs)
    try:
        svc.enqueue_scope("item", market_hash_name="Example")
        t0 = svc.clock.now_utc()
        task = svc.scheduler.next_due(t0)
        asyncio.run(svc.run_task(task))
        assert svc.scheduler.state(t0)["auth_disabled"] is True
        svc.enqueue_scope("market", priority=0)
        assert svc.scheduler.next_due(t0 + timedelta(seconds=120)) is None
        svc.scheduler.resume()
        assert svc.scheduler.next_due(t0 + timedelta(seconds=120)) is not None
    finally:
        svc.db.close()
