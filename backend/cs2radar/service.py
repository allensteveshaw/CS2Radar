"""Core application service: background refresh loop, snapshot persistence, dashboard assembly."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from . import config
from .adapters.steamdt import SteamDTClient, SteamDTError
from .adapters.scheduler import DEFAULT_LIMITS, QuotaStore, Scheduler, Task, auth_key_fingerprint, split_batch
from .ai.budget import AIBudget
from .ai.deepseek import AIResult, call_with_budget, is_configured as ai_is_configured
from .analytics import pnl as pnl_mod
from .analytics import signals as sig_mod
from .analytics import research
from .ai_key import credential
from .analytics import valuation as val_mod
from .clock import Clock, cn_day_start_utc, parse_iso, to_iso
from .db import Database, get_kv, get_sync, set_kv, set_sync
from .demo_data import is_seeded, seed_demo
from .inventory import csv_import as inv_csv
from .inventory import snapshots as inv_snap
from .notify.digest import DigestService, build_rules_digest, redact_metrics
from .notify.rules import NotificationService

ACTIONABLE = {"hold", "accumulate", "buy", "trim", "sell", "avoid_default"}
DIRECTION_RANK = {"sell": 4, "avoid_default": 4, "trim": 3, "accumulate": 2, "buy": 2, "hold": 1, "observe": 0}
CATEGORY_RULES = [
    ("匕首", ("★", "Karambit", "Knife", "Bayonet", "M9", "Huntsman", "Butterfly", "Talon", "Flip")),
    ("AK-47", ("AK-47",)),
    ("M4", ("M4A4", "M4A1-S")),
    ("AWP", ("AWP",)),
    ("手枪", ("USP-S", "Glock-18", "Desert Eagle", "P250", "Five-SeveN", "Tec-9", "CZ75")),
    ("手套", ("★", "Gloves", "Hand Wraps", "Sport Gloves", "Driver Gloves", "Specialist Gloves")),
]


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return parse_iso(s)
    except Exception:
        return None


def _now_dt(clock: Clock) -> datetime:
    v = clock.now_utc()
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.astimezone(timezone.utc)


def _yuan_to_cents(v: Any) -> int | None:
    if v is None or v == "":
        return None
    try:
        from decimal import Decimal, ROUND_HALF_UP

        return int((Decimal(str(v)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except Exception:
        return None


class SqliteQuotaStore:
    """Persist scheduler pending tasks + quota state in sqlite (task_queue / quota_state)."""

    def __init__(self, db: Database):
        self.db = db
        self._lock = threading.RLock()

    def load_pending(self) -> list[dict]:
        with self._lock:
            rows = self.db.conn.execute("SELECT id, kind, key, priority, payload_json, requested_at FROM task_queue").fetchall()
            out = []
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"] or "{}")
                except Exception:
                    payload = {}
                out.append({"id": r["id"], "kind": r["kind"], "key": r["key"], "priority": r["priority"],
                            "payload": payload, "requested_at": r["requested_at"], "not_before": payload.pop("_retry_after_at", None)})
            return out

    def save_pending(self, tasks: list[dict]) -> None:
        with self._lock:
            c = self.db.conn
            c.execute("BEGIN IMMEDIATE")
            try:
                c.execute("DELETE FROM task_queue")
                for t in tasks:
                    payload = dict(t.get("payload") or {})
                    if t.get("not_before"):
                        payload["_retry_after_at"] = t["not_before"]
                    c.execute(
                        "INSERT INTO task_queue(id, kind, key, priority, payload_json, requested_at) VALUES (?,?,?,?,?,?)",
                        (str(t.get("id") or uuid.uuid4().hex), t.get("kind"), t.get("key"), int(t.get("priority", 2)),
                         json.dumps(payload, ensure_ascii=False), t.get("requested_at") or ""),
                    )
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    def load_state(self) -> dict:
        with self._lock:
            row = self.db.conn.execute("SELECT value_json FROM quota_state WHERE key='scheduler'").fetchone()
            if not row:
                return {}
            try:
                return json.loads(row["value_json"])
            except Exception:
                return {}

    def save_state(self, state: dict) -> None:
        with self._lock:
            self.db.conn.execute(
                "INSERT INTO quota_state(key, value_json) VALUES ('scheduler', ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (json.dumps(state, ensure_ascii=False),),
            )


class AppService:
    def __init__(self, settings: config.Settings, clock: Clock | None = None, *, steam_client: SteamDTClient | None = None,
                 run_loop: bool = True, tick_interval: float = 1.0, refresh_intervals: dict[str, int] | None = None):
        self.settings = settings
        self.clock = clock or Clock()
        self.db = Database(settings.db_path)
        self.started_at = self.clock.now_iso()
        self.scheduler = Scheduler(SqliteQuotaStore(self.db), dict(DEFAULT_LIMITS), self.clock)
        self.steam = steam_client or SteamDTClient(lambda: (None if settings.demo else config.steamdt_key()))
        self._managed_steam = steam_client is None
        self.run_loop = run_loop
        self.tick_interval = tick_interval
        self.refresh = {"holdings_s": 180, "watchlist_s": 600, "discover_s": 1800, "market_s": 180}
        if refresh_intervals:
            self.refresh.update(refresh_intervals)
        self.demo = bool(settings.demo)
        self.ai_budget = AIBudget(self.db.conn, self.clock)
        self.notify = NotificationService(self.db, self.clock)
        self.digest = DigestService(self.db, self.clock, budget_factory=lambda: self.ai_budget)
        self._loop_task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self._subscribers: set[asyncio.Queue] = set()
        self._last_tick: str | None = None
        self._tick_lock = asyncio.Lock()
        self._last_dashboard: dict[str, Any] | None = None
        self._last_dashboard_at: datetime | None = None
        self._cache_quotes: dict[str, Any] = {}
        self._discover_batch_sent_at: datetime | None = None
        self._tick_backoff_ids: set[str] = set()
        self._init_sync_state()

    # ------------------------------------------------------------------ lifecycle
    def _init_sync_state(self) -> None:
        # Demo mode: simulated data, no network, no key.
        if self.demo and not is_seeded(self.db.conn):
            seed_demo(self.db.conn, self.clock)
        if self.demo:
            self._seed_demo_showcase()
        self._after_init_sync_state()

    def _seed_demo_showcase(self) -> None:
        """First-time demo DB enrichment (simulated only; isolated demo DB)."""
        if not (self.demo and not (get_kv(self.db.conn, "demo_bootstrap_done", False))):
            return
        if True:
            # 演示库首次启动：生成演示预警（通知）与一份规则日报样本、当前估值快照；
            # 均显式标记 demo/simulated，仅存在于独立演示库。
            try:
                from .clock import cn_day_start_utc

                now_dt = _now_dt(self.clock)
                now_iso = to_iso(now_dt)
                demo_notifs = [
                    ("ntf_demo_1", to_iso(now_dt - timedelta(minutes=25)), "escalation", "Glock-18 | Fade (Factory New)", "trim",
                     "【演示·模拟】风险提示：首次出现不利信号",
                     "演示数据：Glock-18 | Fade (Factory New) 相对大盘走强后逼近减仓关注区间；仅为模拟样例，不代表实时行情。",
                     {"signal_id": "sig_demo_1", "signal_type": "breakout_persistence", "rule_version": "signals-v1:demo", "risks": ["演示模拟数据"], "relation": "watchlist"}),
                    ("ntf_demo_2", to_iso(now_dt - timedelta(hours=3)), "signal", "AK-47 | Redline (Field-Tested)", "hold",
                     "【演示·模拟】机会提示：首次出现关注信号",
                     "演示数据：AK-47 | Redline (Field-Tested) 近 40 日低位且连续 3 根企稳，仅作观察；不构成买入依据。",
                     {"signal_id": "sig_demo_2", "signal_type": "low_percentile_reversal", "rule_version": "signals-v1:demo", "risks": ["缺少成交活跃度数据"], "relation": "watchlist"}),
                ]
                with self.db.tx():
                    for nid, at, kind, subject, direction, title, body, ev in demo_notifs:
                        self.db.conn.execute(
                            "INSERT OR IGNORE INTO notifications(id, created_at, kind, subject, direction, title, body, evidence_json, dedupe_key) VALUES (?,?,?,?,?,?,?,?,?)",
                            (nid, at, kind, subject, direction, title, body, json.dumps(ev, ensure_ascii=False), f"demo|{nid}"),
                        )
                dash_init = self.compute_dashboard("7d")
                self.record_valuation_snapshot(dash_init)
                # 一个更早的当日点位，让首页对比曲线与今日损益有可计算的演示样本（仅演示库）
                try:
                    day_start = to_iso(cn_day_start_utc(self.clock.today_cn()))
                    early_at = to_iso(now_dt - timedelta(hours=5))
                    base_positions = []
                    for p in dash_init.get("positions") or []:
                        if p.get("median_sell_price_cents") is not None:
                            base_positions.append({"item_id": p["item_id"], "market_hash_name": p["market_hash_name"],
                                                   "quantity": p["quantity"], "price_cents": int(round(p["median_sell_price_cents"] * 0.985))})
                    base_mv = sum(p["price_cents"] * p["quantity"] for p in base_positions) if base_positions else None
                    if base_mv:
                        with self.db.tx():
                            self.db.conn.execute(
                                "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
                                (early_at, base_mv, base_mv, None, json.dumps({"at": early_at, "market_value_cents": base_mv, "positions": base_positions}, ensure_ascii=False)),
                            )
                        # 早盘大盘点位 + 15:00 收盘点位，形成当日对比
                        idx_row = self.db.conn.execute("SELECT at, value FROM market_index_history ORDER BY at DESC LIMIT 1").fetchone()
                        if idx_row is not None:
                            with self.db.tx():
                                self.db.conn.execute(
                                    "INSERT OR IGNORE INTO market_index_history(at, value, source) VALUES (?,?,?)",
                                    (early_at, float(idx_row["value"]) * 0.994, "demo:simulated"),
                                )
                        bench = None
                        b_rows = self.db.conn.execute("SELECT at, value FROM market_index_history WHERE at >= ? ORDER BY at ASC", (day_start,)).fetchall()
                        bench = [{"time": r["at"], "value": r["value"]} for r in b_rows]
                        for bidx, (b_at, ratio) in enumerate(((now_dt - timedelta(hours=2, minutes=30), 0.998), (now_dt - timedelta(minutes=20), 1.0))):
                            bv = int(round(base_mv * (1 + 0.003 * (bidx + 1))))
                            b_pos = [{"item_id": p["item_id"], "market_hash_name": p["market_hash_name"], "quantity": p["quantity"],
                                      "price_cents": int(round(p["price_cents"] * (1 + 0.0025 * (bidx + 1))))} for p in base_positions]
                            with self.db.tx():
                                self.db.conn.execute(
                                    "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
                                    (to_iso(b_at), bv, bv, None, json.dumps({"at": to_iso(b_at), "market_value_cents": bv, "positions": b_pos}, ensure_ascii=False)),
                                )
                        bench = [{"time": r["at"], "value": r["value"]} for r in self.db.conn.execute(
                            "SELECT at, value FROM market_index_history WHERE at >= ? ORDER BY at ASC", (day_start,)).fetchall()]
                        if bench:
                            demo_flows = [{"at": now_iso, "type": "in", "market_hash_name": "AK-47 | Case Hardened (Field-Tested)",
                                           "quantity": 1, "price_cents": 128800}]
                            # flows 为真实入账记录（演示种子写入的 added 事件会被 _compute_today_pnl 读取）
                except Exception:
                    pass
                self._last_dashboard = self.compute_dashboard("7d")
                self.record_valuation_snapshot(self._last_dashboard)
                self._last_dashboard_at = now_dt
                with self.db.tx():
                    set_kv(self.db.conn, "demo_bootstrap_done", True)
            except Exception:
                pass

    def _after_init_sync_state(self) -> None:
        # detect key fingerprint changes to auto-resume after auth failure
        key = config.steamdt_key() if not self.demo else None
        fp = auth_key_fingerprint(key)
        if key:
            try:
                self.scheduler.maybe_resume_on_key_change(fp, _now_dt(self.clock))
            except Exception:
                pass
        # defaults
        st = get_sync(self.db.conn, "service_state", {}) or {}
        st.setdefault("demo", self.demo)
        set_sync(self.db.conn, "service_state", st)

    async def startup(self, *, start_loop: bool | None = None) -> None:
        if (self.run_loop if start_loop is None else start_loop):
            if self._loop_task is None:
                self._stop_event = asyncio.Event()
                self._loop_task = asyncio.create_task(self._loop(), name="cs2radar-refresh-loop")

    async def shutdown(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._loop_task is not None:
            try:
                await asyncio.wait_for(self._loop_task, timeout=5)
            except Exception:
                self._loop_task.cancel()
            self._loop_task = None
        try:
            await self.market_close()
        except Exception:
            pass

    async def market_close(self) -> None:
        if hasattr(self.steam, "aclose"):
            try:
                await self.steam.aclose()
            except Exception:
                pass

    async def apply_desktop_settings(self, new_keys):
        """Apply native changes between network tasks. Keep API secrets out of the web UI."""
        import desktop_keys
        async with self._tick_lock:
            old = desktop_keys.keys
            desktop_keys.keys = dict(new_keys)
            if (old.get("ai"), old.get("provider")) != (new_keys.get("ai"), new_keys.get("provider")):
                self.ai_budget.set_enabled(False)
            if old.get("steamdt") != new_keys.get("steamdt"):
                await self.steam.aclose()
                self.steam = SteamDTClient(lambda: None if self.demo else config.steamdt_key())
                state = get_sync(self.db.conn, "service_state", {}) or {}
                for name in ("last_success_at", "last_attempt_at", "last_error", "last_schedule"):
                    state.pop(name, None)
                set_sync(self.db.conn, "service_state", state)
                self._after_init_sync_state()

    # ------------------------------------------------------------------ demo switching
    def switch_demo(self, enable: bool) -> dict[str, Any]:
        target = (config.DATA_DIR / config.DB_DEMO_NAME) if enable else (config.DATA_DIR / config.DB_PROD_NAME)
        flag = config.DATA_DIR / config.DEMO_FLAG_NAME
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.db.switch(target)
        if enable:
            flag.write_text("1", encoding="utf-8")
            if not is_seeded(self.db.conn):
                seed_demo(self.db.conn, self.clock)
        else:
            try:
                flag.unlink()
            except FileNotFoundError:
                pass
        self.demo = enable
        self.settings.db_path = target
        self.settings.demo = enable
        self.ai_budget = AIBudget(self.db.conn, self.clock)
        self.scheduler = Scheduler(SqliteQuotaStore(self.db), dict(DEFAULT_LIMITS), self.clock)
        self._cache_quotes = {}
        self._discover_batch_sent_at = None
        self._last_dashboard = None
        self._last_dashboard_at = None
        if enable:
            self._seed_demo_showcase()
        set_sync(self.db.conn, "service_state", {"demo": enable})
        self._after_init_sync_state()
        return {"demo": enable, "db": target.name}

    # ------------------------------------------------------------------ helpers
    def _quote_rows(self, names: list[str] | None = None) -> dict[str, list[dict]]:
        """Latest quote row per (market_hash_name, platform)."""
        conn = self.db.conn
        if names:
            # A full real catalog can exceed SQLite's bound-parameter limit; query in chunks of 400.
            uniq = list(dict.fromkeys(names))
            rows = []
            for i in range(0, len(uniq), 400):
                chunk = uniq[i:i + 400]
                marks = ",".join("?" for _ in chunk)
                rows.extend(conn.execute(
                    f"SELECT * FROM quotes WHERE market_hash_name IN ({marks}) ORDER BY fetched_at ASC, id ASC", tuple(chunk)
                ).fetchall())
            rows.sort(key=lambda r: (r["fetched_at"] or "", r["id"]))
        else:
            rows = conn.execute("SELECT * FROM quotes ORDER BY fetched_at ASC, id ASC").fetchall()
        latest: dict[tuple[str, str], dict] = {}
        for r in rows:
            d = dict(r)
            latest[(d["market_hash_name"], d["platform"] or "")] = d
        out: dict[str, list[dict]] = {}
        for (name, _p), d in latest.items():
            out.setdefault(name, []).append(self._to_val_quote(d))
        return out

    @staticmethod
    def _to_val_quote(d: dict) -> dict:
        bid, ask = d.get("bid_price_cents"), d.get("sell_price_cents")
        # Same-venue crossed quotes can reflect stale or special-item orders.
        crossed = bool(ask and ask > 0 and bid and bid > ask)
        return {
            "excluded_bid_cents": bid if crossed else None,
            "platform": d.get("platform"),
            "raw_platform": d.get("raw_platform") or d.get("platform"),
            "market_hash_name": d.get("market_hash_name"),
            "sell_price_cents": d.get("sell_price_cents"),
            "sell_count": d.get("sell_count"),
            "bid_price_cents": None if crossed else bid,
            "bid_count": None if crossed else d.get("bid_count"),
            "currency": d.get("currency") or "UNKNOWN",
            "update_time": d.get("update_time"),
            "fetched_at": d.get("fetched_at"),
            "source": d.get("source"),
        }

    def _fees(self) -> dict[str, Any]:
        s = get_kv(self.db.conn, "settings", {}) or {}
        fees = s.get("fees") or {}
        out = {}
        for k in ("buff", "youshu", "c5", "haloskins"):
            v = fees.get(k)
            if v is not None and v != "":
                try:
                    x = float(v)
                    if 0 <= x < 1:
                        out[k] = x
                except Exception:
                    pass
        return out

    def _signal_params(self) -> dict[str, Any]:
        s = get_kv(self.db.conn, "settings", {}) or {}
        return s.get("signal_params") or {}

    def _settings(self) -> dict[str, Any]:
        base = {
            "notifications": {"browser": False, "cooldown_minutes": 60},
            "refresh": dict(self.refresh),
            "fees": {"buff": None, "youshu": None, "c5": None, "haloskins": None},
            "signal_params": {},
        }
        s = get_kv(self.db.conn, "settings", {}) or {}
        for k, v in s.items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                base[k].update(v)
            else:
                base[k] = v
        return base

    def _save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        s = get_kv(self.db.conn, "settings", {}) or {}
        for k, v in (patch or {}).items():
            if isinstance(v, dict) and isinstance(s.get(k), dict):
                s[k].update(v)
            else:
                s[k] = v
        set_kv(self.db.conn, "settings", s)
        cur = self._settings()
        self.refresh.update({k: int(v) for k, v in cur.get("refresh", {}).items() if k in self.refresh and isinstance(v, (int, float))})
        return cur

    def _load_holdings(self) -> list[dict]:
        return inv_csv.load_holdings(self.db.conn)

    def _freshness(self, latest_quote_at: str | None, last_sync: str | None, last_attempt: str | None, holdings_count: int) -> dict[str, Any]:
        now = _now_dt(self.clock)
        stale = True
        if latest_quote_at:
            dt = _parse_dt(latest_quote_at)
            if dt is not None:
                stale = (now - dt) > timedelta(hours=24)
        status = "empty"
        if self.demo:
            status = "demo"
            stale = False
        elif self.scheduler.state(_now_dt(self.clock)).get("auth_disabled"):
            status = "offline"
            stale = True
        elif latest_quote_at:
            status = "stale" if stale else "live"
        elif holdings_count > 0:
            status = "offline" if not config.steamdt_key() else ("stale" if last_attempt else "empty")
        return {
            "quote_latest_at": latest_quote_at,
            "last_sync_at": last_sync,
            "last_attempt_at": last_attempt,
            "stale": stale,
            "status": status,
        }

    def _latest_quote_at(self) -> str | None:
        row = self.db.conn.execute("SELECT MAX(fetched_at) AS m FROM quotes").fetchone()
        return row["m"] if row and row["m"] else None

    def _last_sync(self) -> tuple[str | None, str | None]:
        st = get_sync(self.db.conn, "service_state", {}) or {}
        return st.get("last_success_at"), st.get("last_attempt_at")

    # ------------------------------------------------------------------ dashboard
    def compute_dashboard(self, range_key: str = "7d") -> dict[str, Any]:
        now_dt = _now_dt(self.clock)
        now_iso = to_iso(now_dt)
        today = self.clock.today_cn()
        holdings = self._load_holdings()
        names = list({h["market_hash_name"] for h in holdings})
        quotes_by_name = self._quote_rows(names) if names else {}
        fees = self._fees()

        portfolio = val_mod.valuation_portfolio(quotes_by_name, holdings, now=now_iso, fee_rates=fees)
        val_items = portfolio["items"]
        grouped: dict[str, list[dict]] = {}
        for h in holdings:
            grouped.setdefault(h["market_hash_name"], []).append(h)
        try:
            cost = pnl_mod.compute_cost_and_tracking(holdings, val_items, now=now_iso)
        except Exception:
            cost = {"cost_known_cents": 0, "cost_unknown_market_value_cents": 0, "cost_coverage": 0.0,
                    "tracking_pnl_cents": None, "tracking_base_coverage": 0.0, "items": {}}

        # --- aggregate
        priced_qty = 0
        unpriced_qty = 0
        total_qty = 0
        mv_sum = 0
        any_priced = False
        single_source_qty = 0
        quick_total = 0
        quick_known_qty = 0
        quick_restricted_qty = 0
        quick_fee_known = len(fees) > 0
        quick_depth_known = True
        quick_any = False
        steam_ref = 0
        steam_any = False
        reasons: list[str] = []
        for name, hs in grouped.items():
            v = val_items[name]
            qty = sum(int(h["quantity"]) for h in hs)
            total_qty += qty
            if v.get("median_market_value_cents") is not None:
                mv_sum += int(v["median_market_value_cents"])
                priced_qty += qty
                any_priced = True
                if v.get("coverage") == "single":
                    single_source_qty += qty
            else:
                unpriced_qty += qty
            if v.get("quick_sale_total_cents") is not None:
                quick_total += int(v["quick_sale_total_cents"])
                quick_known_qty += int(v.get("quick_sale_known_quantity") or 0)
                quick_any = True
            else:
                quick_depth_known = False
            quick_restricted_qty += int(v.get("restricted_quantity") or 0)
            if not v.get("fee_known") and quick_any:
                quick_fee_known = False
            if v.get("steam_sell_price_cents") is not None:
                steam_ref += int(v["steam_sell_price_cents"]) * qty
                steam_any = True
            for r in v.get("reasons") or []:
                if r not in reasons:
                    reasons.append(r)

        # Allocate an order book once across duplicate assets, in stable item ID order.
        positions = []
        remaining = {name: val["quick_sale_known_quantity"] for name, val in val_items.items()}
        for h in holdings:
            name = h["market_hash_name"]
            v = val_items[name]
            qty = int(h["quantity"])
            price = v.get("median_sell_price_cents")
            mv = price * qty if price is not None else None
            quick = None
            if v.get("quick_sale_per_item_cents") is not None and v.get("depth_known"):
                locked = _parse_dt(h.get("locked_until"))
                if h.get("tradable") is True and (not h.get("locked_until") or (locked and locked <= now_dt)):
                    allocated = min(qty, remaining[name])
                    remaining[name] -= allocated
                    if allocated:
                        quick = int(v["quick_sale_per_item_cents"]) * allocated
            ci = (cost.get("items") or {}).get(h["item_id"])
            positions.append({
                "item_id": h["item_id"],
                "market_hash_name": h["market_hash_name"],
                "quantity": qty,
                "market_value_cents": mv,
                "median_sell_price_cents": v.get("median_sell_price_cents"),
                "quick_sale_total_cents": quick,
                "pnl_cents": (ci or {}).get("pnl_cents") if isinstance(ci, dict) else None,
                "cost_known": h.get("acquired_price_cents") is not None,
                "tradable": h.get("tradable"),
                "stale": bool(v.get("stale", True)),
            })

        # --- today PnL (last snapshot before CN day start as baseline + segments since day start)
        day_start = to_iso(cn_day_start_utc(today))
        today_res = self._compute_today_pnl(day_start, today, now_iso, holdings, current_mv=mv_sum if any_priced else None)

        # --- performance series
        perf = self._performance(range_key)

        # --- signals (holdings + watchlist only; discover candidates are evaluated in discover/signals views
        #     to avoid a full-market recompute on every dashboard refresh)
        signals_all = self._evaluate_signals(now_iso, val_quotes_pairs=quotes_by_name)
        actionable = [s for s in signals_all if s.get("direction") in ACTIONABLE or s.get("direction_summary") in ACTIONABLE]
        top_signals = sorted(actionable, key=lambda s: (-DIRECTION_RANK.get(str(s.get("direction_summary") or s.get("direction")), 0), s.get("subject") or ""))[:5]
        if len(top_signals) < 5:
            others = [s for s in signals_all if s not in top_signals]
            top_signals = (top_signals + others)[:5]

        # --- index
        idx_row = self.db.conn.execute("SELECT at, value FROM market_index_history ORDER BY at DESC LIMIT 1").fetchone()
        idx_prev = self.db.conn.execute("SELECT value FROM market_index_history ORDER BY at DESC LIMIT 1 OFFSET 1").fetchone()
        index = {"value": None, "change_pct": None, "as_of": None}
        if idx_row is not None:
            index["value"] = idx_row["value"]
            index["as_of"] = idx_row["at"]
            if idx_prev is not None and idx_prev["value"]:
                index["change_pct"] = (idx_row["value"] / idx_prev["value"]) - 1.0
        last_success, last_attempt = self._last_sync()
        freshness = self._freshness(self._latest_quote_at(), last_success, last_attempt, len(holdings))

        banner = None
        if freshness["status"] == "stale":
            banner = "报价已陈旧：信号与建议已降级，请检查数据源或手动刷新。"
        elif freshness["status"] == "offline" and holdings:
            banner = "数据源未配置或凭证被拒绝：当前显示最后有效快照/空态，未进行外部调用。"

        out = {
            "demo": self.demo,
            "as_of": now_iso,
            "first_run": len(holdings) == 0,
            "freshness": freshness,
            "holdings": {
                "count": len(holdings),
                "quantity": total_qty,
                "market_value_cents": mv_sum if any_priced else None,
                "priced_quantity": priced_qty,
                "unpriced_quantity": unpriced_qty,
                "cost_known_cents": int(cost.get("cost_known_cents") or 0),
                "cost_unknown_market_value_cents": int(cost.get("cost_unknown_market_value_cents") or 0),
                "cost_coverage": float(cost.get("cost_coverage") or 0.0),
                "tracking_pnl_cents": cost.get("tracking_pnl_cents"),
                "tracking_base_coverage": float(cost.get("tracking_base_coverage") or 0.0),
                "coverage": (priced_qty / total_qty) if total_qty else 0.0,
            },
            "valuation": {
                "valuation_source": "steamdt_multi_platform_median",
                "median": {
                    "value_cents": mv_sum if any_priced else None,
                    "priced_quantity": priced_qty,
                    "unpriced_quantity": unpriced_qty,
                    "single_source_quantity": single_source_qty,
                    "steam_reference_cents": steam_ref if steam_any else None,
                },
                "reasons": reasons,
            },
            "quick_sale": {
                "total_cents": quick_total if quick_known_qty else None,
                "known_quantity": quick_known_qty,
                "restricted_quantity": quick_restricted_qty,
                "unpriced_quantity": unpriced_qty,
                "coverage": (quick_known_qty / total_qty) if total_qty else 0.0,
                "fee_known": bool(quick_fee_known and quick_any),
                "depth_known": bool(quick_depth_known and quick_any),
            },
            "today": today_res,
            "performance": perf,
            "signals": top_signals,
            "positions": positions,
            "index": index,
            "banner": banner,
        }
        return out

    def _compute_today_pnl(self, day_start: str, today: str, now_iso: str, holdings: list[dict], *, current_mv: int | None) -> dict[str, Any]:
        out: dict[str, Any] = {"business_date": today, "market_change_cents": None, "market_return": None, "inflow_cents": 0,
                               "outflow_cents": 0, "benchmark_return": None, "excess_return": None, "reasons": []}
        snaps = self.db.conn.execute(
            "SELECT at, payload_json FROM valuation_snapshots WHERE at >= ? ORDER BY at ASC, id ASC", (day_start,)
        ).fetchall()
        segs: list[dict] = []
        # baseline: last snapshot strictly before the day start (yesterday's close)
        base_row = self.db.conn.execute(
            "SELECT at, payload_json FROM valuation_snapshots WHERE at < ? ORDER BY at DESC, id DESC LIMIT 1", (day_start,)
        ).fetchone()
        if base_row is not None:
            try:
                base = json.loads(base_row["payload_json"])
                base["at"] = day_start  # 以昨日最后快照作为日界基线
                segs.append(base)
            except Exception:
                pass
        for r in snaps:
            try:
                p = json.loads(r["payload_json"])
            except Exception:
                continue
            segs.append(p)
        events = self.db.conn.execute(
            "SELECT at, event_type, market_hash_name, quantity, price_cents FROM inventory_events WHERE at >= ? ORDER BY at ASC", (day_start,)
        ).fetchall()
        # flows since day start (only added/removed; updated is not a flow)
        flows = []
        for e in events:
            et = e["event_type"]
            if et not in ("added", "removed"):
                continue
            price = e["price_cents"]
            if price is None and e["market_hash_name"]:
                # price at event time: latest quote before event
                q = self.db.conn.execute(
                    "SELECT sell_price_cents FROM quotes WHERE market_hash_name=? AND fetched_at <= ? AND sell_price_cents IS NOT NULL ORDER BY fetched_at DESC LIMIT 1",
                    (e["market_hash_name"], e["at"]),
                ).fetchone()
                price = q["sell_price_cents"] if q else None
            flows.append({"at": e["at"], "type": "in" if et == "added" else "out", "market_hash_name": e["market_hash_name"],
                          "quantity": e["quantity"] or 0, "price_cents": price, "item_id": None})
        # benchmark points for today (include the last point before day start as baseline)
        bench_rows = self.db.conn.execute("SELECT at, value FROM market_index_history WHERE at >= ? ORDER BY at ASC", (day_start,)).fetchall()
        bench = [{"time": r["at"], "value": r["value"]} for r in bench_rows]
        b_base = self.db.conn.execute("SELECT at, value FROM market_index_history WHERE at < ? ORDER BY at DESC LIMIT 1", (day_start,)).fetchone()
        if b_base is not None:
            bench.insert(0, {"time": day_start, "value": b_base["value"]})
        if not segs:
            out["inflow_cents"] = sum(f["quantity"] * (f["price_cents"] or 0) for f in flows if f["type"] == "in" and f["price_cents"] is not None)
            out["outflow_cents"] = sum(f["quantity"] * (f["price_cents"] or 0) for f in flows if f["type"] == "out" and f["price_cents"] is not None)
            out["reasons"].append("no_baseline")
            return out
        # build segments for compute_day_pnl; ensure snapshot at/after day start with flows attached
        try:
            day_return = pnl_mod.compute_day_pnl(segs, flows, business_date=today, benchmark=bench)
        except Exception as e:  # defensive
            out["reasons"].append("pnl_error")
            out["error"] = type(e).__name__
            return out
        out["market_change_cents"] = day_return.get("market_change_cents")
        out["market_return"] = day_return.get("market_return")
        out["inflow_cents"] = int(day_return.get("inflow_cents") or 0)
        out["outflow_cents"] = int(day_return.get("outflow_cents") or 0)
        out["benchmark_return"] = day_return.get("benchmark_return")
        out["excess_return"] = day_return.get("excess_return")
        out["reasons"] = list(day_return.get("reasons") or [])
        return out

    def _performance(self, range_key: str, *, mark_known: bool = False) -> dict[str, Any]:
        range_key = range_key if range_key in ("1d", "7d", "30d", "90d", "all") else "7d"
        conn = self.db.conn
        snapshots: list[dict] = []
        for r in conn.execute("SELECT at, payload_json FROM valuation_snapshots ORDER BY at ASC").fetchall():
            try:
                p = json.loads(r["payload_json"])
            except Exception:
                continue
            if not isinstance(p, dict):
                continue
            p = dict(p)
            p["at"] = p.get("at") or r["at"]
            snapshots.append(p)
        flows: list[dict] = []
        for e in conn.execute(
            "SELECT at, event_type, item_id, market_hash_name, quantity, price_cents FROM inventory_events "
            "WHERE event_type IN ('added','removed') ORDER BY at ASC"
        ).fetchall():
            price = e["price_cents"]
            if price is None and e["market_hash_name"]:
                # valuation at event time: latest quote strictly at/before the event (never a future price)
                q = conn.execute(
                    "SELECT sell_price_cents FROM quotes WHERE market_hash_name=? AND fetched_at <= ? AND sell_price_cents IS NOT NULL "
                    "ORDER BY fetched_at DESC LIMIT 1",
                    (e["market_hash_name"], e["at"]),
                ).fetchone()
                price = q["sell_price_cents"] if q else None
            flows.append({"at": e["at"], "type": "in" if e["event_type"] == "added" else "out",
                          "item_id": e["item_id"], "market_hash_name": e["market_hash_name"],
                          "quantity": e["quantity"] or 0, "price_cents": price})
        bench_pts = [{"time": r["at"], "value": float(r["value"])}
                     for r in conn.execute("SELECT at, value FROM market_index_history ORDER BY at ASC").fetchall()]
        try:
            res = pnl_mod.flow_adjusted_series(snapshots, flows, bench_pts, range_key=range_key)
        except Exception:
            return {"range": range_key, "series": [], "gaps": True, "reasons": ["performance_error"]}
        # Do not fabricate a "real-time" mark from stale legacy snapshots: expose the latest mark time/as_of.
        if mark_known:
            res["last_snapshot_at"] = snapshots[-1]["at"] if snapshots else None
            trend = []
            for pt in res.get("series") or []:
                pr = pt.get("portfolio_return")
                if pr is not None and pt.get("portfolio_value_cents") is not None:
                    # first point defines the base; later points are the flow-adjusted path
                    trend.append(pr)
            res["trend_returns_ok"] = all(x is not None for x in trend)
        return res

    # ------------------------------------------------------------------ signals
    DISCOVER_EVAL_TTL_S = 30.0
    DISCOVER_EVAL_MAX_NAMES = 400

    def _discover_signal_inputs(self, candidates: list[str], qbn: dict[str, list[dict]]) -> list[str]:
        """Discover candidates that have stored quotes or daily kline history (nothing to evaluate otherwise)."""
        if not candidates:
            return []
        conn = self.db.conn
        with_kline = {r["market_hash_name"] for r in conn.execute(
            "SELECT DISTINCT market_hash_name FROM kline_bars WHERE period_type=2 AND platform='ALL'"
        ).fetchall()}
        return [n for n in candidates if qbn.get(n) or n in with_kline]

    def _discover_signals(self, now_iso: str, candidates: list[str], qbn: dict[str, list[dict]]) -> list[dict]:
        """Evaluate discovered candidates from stored data only; short-TTL in-memory cache so a page refresh
        (or several API calls in the same view) does not re-run the whole-market evaluation each time."""
        names = self._discover_signal_inputs(candidates, qbn)[: self.DISCOVER_EVAL_MAX_NAMES]
        if not names:
            return []
        fee_sig = json.dumps(self._signal_params() or {}, sort_keys=True, default=str) + "|" + json.dumps(self._fees() or {}, sort_keys=True, default=str)
        quote_sig = json.dumps(
            {n: [(q.get("platform"), q.get("fetched_at"), q.get("sell_price_cents"), q.get("bid_price_cents")) for q in (qbn.get(n) or [])]
             for n in names},
            sort_keys=True, default=str,
        )
        cache_key = hashlib.sha1(f"{names}|{quote_sig}|{fee_sig}".encode()).hexdigest()
        now_dt = _now_dt(self.clock)
        cached = getattr(self, "_discover_sig_cache", None)
        if cached and cached.get("key") == cache_key and cached.get("at") is not None:
            try:
                if (now_dt - cached["at"]).total_seconds() < self.DISCOVER_EVAL_TTL_S:
                    return [dict(s) for s in cached["sigs"]]
            except Exception:
                pass
        sigs = self._evaluate_signals(now_iso, val_quotes_pairs=qbn, extra_names=names)
        self._discover_sig_cache = {"key": cache_key, "at": now_dt, "sigs": [dict(s) for s in sigs]}
        return sigs

    def _evaluate_signals(self, now_iso: str, *, val_quotes_pairs: dict[str, list[dict]] | None = None,
                          extra_names: list[str] | None = None) -> list[dict]:
        conn = self.db.conn
        holdings = self._load_holdings()
        watch = [dict(r) for r in conn.execute("SELECT * FROM watchlist ORDER BY created_at").fetchall()]
        params = self._signal_params() or None
        fees = self._fees() or None
        bench_rows = conn.execute("SELECT at, value FROM market_index_history ORDER BY at ASC").fetchall()
        benchmark_prices = list({research.date_cn(x["at"]):{"time":x["at"],"value":x["value"]} for x in bench_rows}.values())
        # relation map: holdings first, then watchlist, then discovered candidates
        hold_set = {h["market_hash_name"] for h in holdings}
        watch_set = {w["market_hash_name"] for w in watch}
        rel_by_name: dict[str, str] = {}
        target_by_name: dict[str, int | None] = {}
        for name in hold_set:
            rel_by_name[name] = "holding"
        for w in watch:
            name = w["market_hash_name"]
            target_by_name[name] = w.get("target_price_cents")
            if name not in hold_set:
                rel_by_name[name] = "watchlist"
        for name in extra_names or []:
            if name and name not in hold_set and name not in watch_set:
                rel_by_name.setdefault(name, "discovered")
        all_signals: list[dict] = []
        names = sorted(rel_by_name.keys())
        for name in names:
            bars = conn.execute(
                "SELECT time, close FROM kline_bars WHERE market_hash_name=? AND period_type=2 AND platform='ALL' ORDER BY time ASC", (name,)
            ).fetchall()
            prices = [{"time": r["time"], "close": float(r["close"])} for r in research.series(bars)]
            quotes = (val_quotes_pairs or {}).get(name) or self._quote_rows([name]).get(name) or []
            # bids series from quotes fetched over time: approximate from latest two distinct fetched_at for each platform
            bids = self._bid_series(name)
            try:
                sigs = sig_mod.evaluate_item(
                    name, rel_by_name.get(name, "discovered"), prices=prices, benchmark_prices=benchmark_prices if benchmark_prices else None,
                    quotes=quotes, bids=bids, target_price_cents=target_by_name.get(name), now=now_iso, params=params, fee_rates=fees,
                )
            except Exception:
                sigs = []
            all_signals.extend(sigs)
        try:
            all_signals = sig_mod.resolve_conflicts(all_signals)
        except Exception:
            pass
        # persisted ids for display
        for s in all_signals:
            sid = hashlib.sha1(f"{s.get('signal_type')}|{s.get('subject')}".encode()).hexdigest()[:12]
            s["id"] = "sig_" + sid
        return all_signals

    def _bid_series(self, name: str) -> list[dict]:
        rows = self.db.conn.execute(
            "SELECT fetched_at, platform, bid_price_cents FROM quotes WHERE market_hash_name=? AND bid_price_cents IS NOT NULL AND (sell_price_cents IS NULL OR sell_price_cents <= 0 OR bid_price_cents <= sell_price_cents) ORDER BY fetched_at ASC",
            (name,),
        ).fetchall()
        by_time: dict[str, list[int]] = {}
        for r in rows:
            by_time.setdefault(r["fetched_at"], []).append(int(r["bid_price_cents"]))
        out = []
        for t in sorted(by_time):
            vals = by_time[t]
            out.append({"time": t, "bid_price_cents": int(sum(vals) / len(vals))})
        return out

    def persist_signals(self, signals: list[dict], *, now_iso: str) -> None:
        conn = self.db.conn
        with self.db.tx():
            for s in signals:
                sid = s.get("id")
                if not sid:
                    continue
                payload = json.dumps(s, ensure_ascii=False)
                row = conn.execute("SELECT id FROM signals WHERE id=?", (sid,)).fetchone()
                if row:
                    conn.execute(
                        "UPDATE signals SET direction=?, rule_version=?, last_seen_at=?, as_of=?, payload_json=? WHERE id=?",
                        (s.get("direction"), s.get("rule_version"), now_iso, s.get("as_of"), payload, sid),
                    )
                else:
                    conn.execute(
                        "INSERT INTO signals(id, signal_type, direction, subject, holdings_relation, rule_version, first_seen_at, last_seen_at, as_of, payload_json) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (sid, s.get("signal_type"), s.get("direction"), s.get("subject"), s.get("holdings_relation"),
                         s.get("rule_version"), now_iso, now_iso, s.get("as_of"), payload),
                    )

    # ------------------------------------------------------------------ snapshots
    def record_valuation_snapshot(self, dash: dict[str, Any]) -> None:
        conn = self.db.conn
        at = dash.get("as_of") or self.clock.now_iso()
        mv = (dash.get("holdings") or {}).get("market_value_cents")
        positions = [
            {"item_id": p["item_id"], "market_hash_name": p["market_hash_name"], "quantity": p["quantity"],
             "price_cents": p["median_sell_price_cents"]}
            for p in dash.get("positions") or []
            if p.get("median_sell_price_cents") is not None
        ]
        payload = {"at": at, "market_value_cents": mv, "positions": positions}
        with self.db.tx():
            set_kv(conn, "latest_dashboard", {"at": at, "freshness": dash.get("freshness"), "holdings": dash.get("holdings"),
                                               "valuation": dash.get("valuation"), "quick_sale": dash.get("quick_sale"),
                                               "today": dash.get("today"), "index": dash.get("index"), "as_of": at})
            last = conn.execute("SELECT at, payload_json FROM valuation_snapshots ORDER BY at DESC, id DESC LIMIT 1").fetchone()
            same = False
            if last and last["at"][:16] == at[:16]:
                try:
                    prev = json.loads(last["payload_json"])
                    same = prev.get("market_value_cents") == mv and prev.get("positions") == positions
                except Exception:
                    same = False
            if not same:
                conn.execute(
                    "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
                    (at, mv, mv, (dash.get("quick_sale") or {}).get("total_cents"), json.dumps(payload, ensure_ascii=False)),
                )
                # prune: keep at most 4000 snapshots
                conn.execute("DELETE FROM valuation_snapshots WHERE id NOT IN (SELECT id FROM valuation_snapshots ORDER BY id DESC LIMIT 4000)")

    def record_holdings_snapshot(self, reason: str, *, now_iso: str | None = None) -> None:
        now_iso = now_iso or self.clock.now_iso()
        holdings = self._load_holdings()
        payload = {"at": now_iso, "reason": reason, "items": [
            {"item_id": h["item_id"], "market_hash_name": h["market_hash_name"], "quantity": h["quantity"],
             "tradable": h.get("tradable"), "acquired_price_cents": h.get("acquired_price_cents")} for h in holdings
        ]}
        # A single INSERT is atomic and also participates in an enclosing inventory transaction.
        self.db.conn.execute("INSERT INTO holdings_snapshots(at, kind, payload_json) VALUES (?,?,?)",
                             (now_iso, reason, json.dumps(payload, ensure_ascii=False)))

    def fill_tracking_bases(self, now_iso: str) -> None:
        """First valid quote per item becomes tracking base; cost edits never overwrite it."""
        conn = self.db.conn
        rows = conn.execute("SELECT item_id, market_hash_name FROM holdings WHERE tracking_base_price_cents IS NULL").fetchall()
        for r in rows:
            q = conn.execute(
                "SELECT sell_price_cents FROM quotes WHERE market_hash_name=? AND platform IN ('buff','youshu','c5','haloskins') AND currency='CNY' AND sell_price_cents IS NOT NULL AND sell_price_cents>0 ORDER BY fetched_at DESC LIMIT 1",
                (r["market_hash_name"],),
            ).fetchone()
            if not q:
                continue
            v = val_mod.estimate_valuation(self._quote_rows([r["market_hash_name"]]).get(r["market_hash_name"], []), quantity=1, now=now_iso)
            price = v.get("median_sell_price_cents")
            if price is not None:
                with self.db.tx():
                    conn.execute(
                        "UPDATE holdings SET tracking_base_price_cents=?, tracking_base_at=? WHERE item_id=? AND tracking_base_price_cents IS NULL",
                        (price, now_iso, r["item_id"]),
                    )

    # ------------------------------------------------------------------ queue & refresh loop
    def _rotating_kline_names(self, kind_key: str, names: list[str], cap: int) -> list[str]:
        """Pick up to ``cap`` names in rotation so names beyond the head still get kline slots.

        Rotation advances only when the picked names are not already queued, so re-running an
        enqueue while tasks are still pending does not skip a slice.
        """
        if not names or cap <= 0:
            return []
        conn = self.db.conn
        row = conn.execute("SELECT value_json FROM kv WHERE key=?", (f"rot:{kind_key}",)).fetchone()
        try:
            rot = int(json.loads(row["value_json"])) if row is not None else 0
        except Exception:
            rot = 0
        start = (rot * cap) % len(names)
        pick = (names[start:] + names[:start])[:cap]
        # The cursor advances only when the slice is actually accepted as new work: callers enqueue, then
        # we bump it if at least one picked name was not already pending.  Look at pending before returning.
        pending_kline = {t.key for t in self.scheduler._pending if t.kind == "kline"}  # noqa: SLF001
        fresh = [n for n in pick if n not in pending_kline]
        if not fresh:
            return []
        # In rotation, a name that is already waiting for its kline fetch simply stays in the pending set;
        # skipping it here is enough, and the next page is picked fresh.  Only the fresh names are returned.
        pick = fresh
        pages = max(1, math.ceil(len(names) / cap))
        if pages > 1:
            # multi-page: advance to the next page; single page (all names fit) stays at 0.
            # Use kv (sync_state values equal to "0" get normalized back to the default by get_sync,
            # so the page counter lives in kv where the stored JSON is read verbatim).
            conn.execute(
                "INSERT INTO kv(key, value_json) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (f"rot:{kind_key}", json.dumps((rot + 1) % pages)),
            )
        return pick


    def enqueue_scope(self, scope: str, *, priority: int = 2, market_hash_name: str | None = None) -> int:
        """Enqueue tasks; batch tasks are fanned out so each external request owns one quota unit."""
        now_iso = self.clock.now_iso()
        tasks: list[Task] = []
        conn = self.db.conn
        holdings = self._load_holdings()
        hold_names = list(dict.fromkeys(h["market_hash_name"] for h in holdings))
        watch_names = [r["market_hash_name"] for r in conn.execute("SELECT market_hash_name FROM watchlist").fetchall()]
        watch_names = [n for n in watch_names if n not in hold_names]
        want = lambda s: scope == "all" or scope == s  # noqa: E731

        if want("market"):
            tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="broad_index", key=None, priority=0, payload={}, requested_at=now_iso))
            tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="broad_kline", key="market", priority=0, payload={"type": 2}, requested_at=now_iso))
        if want("holdings"):
            # one price_batch task per <=100-name external request, queued now; the shared price_batch
            # quota (1/60s) makes the scheduler dispatch them one per window in order.
            # A quota failure can drop a later chunk. On the next scheduled refresh
            # quote unseen names first, then the oldest prices. Keep K-line order stable.
            last_quotes = {}
            if len(hold_names) > 100:
                last_quotes = dict(conn.execute(
                    "SELECT market_hash_name, MAX(fetched_at) FROM quotes "
                    "WHERE market_hash_name IN (SELECT market_hash_name FROM holdings) "
                    "GROUP BY market_hash_name"
                ))
            chunks = split_batch(sorted(hold_names, key=lambda n: last_quotes.get(n) or ""))
            for i, chunk in enumerate(chunks):
                key = "_holdings" if len(chunks) == 1 else f"_holdings:{i}"
                tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="price_batch", key=key, priority=0,
                                  payload={"names": list(chunk), "group": "holdings", "_part": i}, requested_at=now_iso))
            # per-name kline for signals (bounded per round; rotates over ALL holdings)
            for name in self._rotating_kline_names("holdings_kline_rotation", hold_names, 30):
                tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="kline", key=name, priority=2,
                                  payload={"market_hash_name": name, "type": 2}, requested_at=now_iso))
            if not conn.execute("SELECT 1 FROM base_catalog LIMIT 1").fetchone():
                tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="base", key="_catalog", priority=1, payload={}, requested_at=now_iso))
        if want("watchlist"):
            if watch_names:
                wchunks = split_batch(watch_names)
                for i, chunk in enumerate(wchunks):
                    key = "_watchlist" if len(wchunks) == 1 else f"_watchlist:{i}"
                    tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="price_batch", key=key, priority=1,
                                      payload={"names": list(chunk), "group": "watchlist", "_part": i}, requested_at=now_iso))
                for name in self._rotating_kline_names("watchlist_kline_rotation", watch_names, 20):
                    tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="kline", key=name, priority=3,
                                      payload={"market_hash_name": name, "type": 2}, requested_at=now_iso))
        if want("discover"):
            # Do not queue another discover price batch while the previous one could not be sent yet
            # (quota window / cooldown), otherwise rotation would overwrite unrefreshed names.
            st = self.scheduler.state(_now_dt(self.clock))
            pb_state = (st.get("kinds") or {}).get("price_batch") or {}
            wait_pb = self._discover_batch_sent_at is not None and (
                (_now_dt(self.clock) - self._discover_batch_sent_at).total_seconds() < 60)
            if not pb_state.get("cooling") and not wait_pb:
                self._enqueue_discover_rotation(tasks, now_iso, exclude=set(hold_names) | set(watch_names), priority=3)
            for name in self._rotating_kline_names("discover_kline_rotation", self._discover_kline_candidates(exclude=set(hold_names) | set(watch_names)), 10):
                tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="kline", key=name, priority=3,
                                  payload={"market_hash_name": name, "type": 2, "discover_backfill": True}, requested_at=now_iso))
            if not conn.execute("SELECT 1 FROM base_catalog LIMIT 1").fetchone():
                tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="base", key="_catalog", priority=3, payload={}, requested_at=now_iso))
        if scope == "research" and market_hash_name:
            for kind in ("single", "kline", "avg"):
                tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind=kind, key=market_hash_name, priority=0,
                                  payload={"market_hash_name": market_hash_name, "type": 2}, requested_at=now_iso))
        if scope == "item_detail" and market_hash_name:
            for kind in ("kline", "avg"):
                tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind=kind, key=market_hash_name, priority=1,
                                  payload={"market_hash_name": market_hash_name, "type": 2}, requested_at=now_iso))
        if (want("item") or scope == "item_detail") and market_hash_name:
            tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="price_batch", key=market_hash_name, priority=2,
                              payload={"names": [market_hash_name], "group": "manual", "scope_exact": True}, requested_at=now_iso))
        if want("catalog"):
            tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="base", key="_catalog", priority=2, payload={}, requested_at=now_iso))
        added = 0
        for t in tasks:
            try:
                if self.scheduler.enqueue(t):
                    added += 1
            except Exception:
                continue
        return added

    def _enqueue_discover_rotation(self, tasks: list[Task], now_iso: str, *, exclude: set[str], priority: int) -> None:
        conn = self.db.conn
        rows = conn.execute("SELECT market_hash_name FROM base_catalog ORDER BY market_hash_name").fetchall()
        names = [r["market_hash_name"] for r in rows if r["market_hash_name"] not in exclude]
        if not names:
            return
        rot = int(get_sync(conn, "discover_rotation", 0) or 0)
        per_round = 100
        start = (rot * per_round) % len(names)
        pick = (names[start:] + names[:start])[:per_round]
        set_sync(conn, "discover_rotation", (rot + 1) % max(1, math.ceil(len(names) / per_round)))
        dchunks = split_batch(pick)
        for i, chunk in enumerate(dchunks):
            key = "_discover" if len(dchunks) == 1 else f"_discover:{i}"
            tasks.append(Task(id=f"t_{uuid.uuid4().hex[:10]}", kind="price_batch", key=key, priority=priority,
                              payload={"names": list(chunk), "group": "discover", "_part": i}, requested_at=now_iso))

    def _discover_kline_candidates(self, *, exclude: set[str]) -> list[str]:
        """Catalog names (not held/watched) lacking enough daily kline history for signals."""
        conn = self.db.conn
        rows = conn.execute(
            "SELECT c.market_hash_name AS name, "
            "(SELECT COUNT(*) FROM kline_bars k WHERE k.market_hash_name=c.market_hash_name AND k.period_type=2 AND k.platform='ALL') AS bars "
            "FROM base_catalog c ORDER BY c.market_hash_name"
        ).fetchall()
        min_bars = int((sig_mod.merge_params(self._signal_params()).get("common") or {}).get("min_bars", 20))
        out = []
        for r in rows:
            if r["name"] in exclude:
                continue
            if int(r["bars"] or 0) < min_bars:
                out.append(r["name"])
        return out

    async def run_task(self, task: Task) -> None:
        now_dt = _now_dt(self.clock)
        now_iso = to_iso(now_dt)
        conn = self.db.conn
        kind = task.kind
        if not task.payload.get("names") and task.kind != "price_batch":
            pass
        try:
            if self.demo and not self._is_demo_task(task):
                # demo: simulated data only, no external calls.
                self.scheduler.mark_success(task, now_dt)
                return
            if kind in ("price_batch", "open_price_batch"):
                names = list(dict.fromkeys(task.payload.get("names") or ([] if not task.key else [task.key])))
                # One dispatched task == one external request. Multi-request batches were fanned out
                # by the scheduler (next_due -> split_task); a larger payload is handled one chunk at a time.
                chunks = split_batch(names)
                if not chunks:
                    self.scheduler.mark_success(task, now_dt)
                    return
                res = await self.steam.open_price_batch(chunks[0])
                self._store_quotes(res, now_iso)
                if len(chunks) > 1:
                    self.scheduler.mark_success(task, now_dt)
                    for i, extra in enumerate(chunks[1:], start=1):
                        self.scheduler.enqueue(Task(
                            id=f"{task.id}_rest{i}", kind="price_batch", key=f"{task.key or 'batch'}:rest{i}",
                            priority=task.priority, payload={**task.payload, "names": extra, "_part": i},
                            requested_at=task.requested_at,
                        ))
                    self._record_success(conn, now_iso)
                    return
                if task.payload.get("group") == "discover":
                    self._discover_batch_sent_at = now_dt
            elif kind == "single":
                res = await self.steam.open_price_single(task.key or task.payload.get("market_hash_name"))
                self._store_quotes(res, now_iso)
            elif kind == "avg":
                result = await self.steam.get_item_average_price_7d(task.key)
                cents = _yuan_to_cents(result.get("avg_price"))
                if not cents or cents < 0 or result.get("currency") != "CNY" or result.get("market_hash_name") != task.key:
                    raise SteamDTError("protocol", "invalid average")
                set_kv(conn, "avg7:" + task.key, {"price_cents": cents, "fetched_at": now_iso,
                                                "currency_assumed": bool(result.get("currency_assumed"))})
            elif kind == "kline":
                getter = getattr(self.steam, 'open_kline', None) or self.steam.get_item_kline
                rows = await getter(task.payload.get("market_hash_name") or task.key, int(task.payload.get("type") or 2), "ALL")
                self._store_kline(task.payload.get("market_hash_name") or task.key, rows, now_iso)
            elif kind == "broad_index":
                data = await self.steam.get_broad_index()
                self._store_broad_index(data, now_iso)
            elif kind == "broad_kline":
                getter = getattr(self.steam, 'open_broad_kline', None) or self.steam.get_broad_kline
                rows = await getter(int(task.payload.get("type") or 2), task.payload.get("max_time"))
                self._store_broad_kline(rows, int(task.payload.get("type") or 2), now_iso)
            elif kind == "base":
                data = await self.steam.open_base()
                self._store_catalog(data, now_iso)
            else:
                raise SteamDTError("protocol", f"unknown task kind {kind}")
            self.scheduler.mark_success(task, now_dt)
            self._record_success(conn, now_iso)
        except Exception as e:  # noqa: BLE001
            err = e if isinstance(e, SteamDTError) else SteamDTError("service", f"{type(e).__name__}")
            try:
                self.scheduler.mark_failure(task, err, now_dt)
            except Exception:
                pass
            st = get_sync(conn, "service_state", {}) or {}
            st["last_attempt_at"] = now_iso
            st["last_error"] = {"kind": getattr(err, "kind", "service"), "at": now_iso}
            set_sync(conn, "service_state", st)

    def _record_success(self, conn, now_iso: str) -> None:
        st = get_sync(conn, "service_state", {}) or {}
        st["last_success_at"] = now_iso
        st["last_attempt_at"] = now_iso
        st["last_error"] = None
        set_sync(conn, "service_state", st)

    def _is_demo_task(self, task: Task) -> bool:
        return task.kind in ("kline", "broad_kline")

    def _store_quotes(self, rows: list[dict], fetched_at: str) -> int:
        if not rows:
            return 0
        n = 0
        with self.db.tx():
            for q in rows:
                sell = _yuan_to_cents(q.get("sell_price")) if q.get("sell_price") not in (None, "") else q.get("sell_price_cents")
                bid = _yuan_to_cents(q.get("bid_price")) if q.get("bid_price") not in (None, "") else q.get("bid_price_cents")
                conn = self.db.conn
                conn.execute(
                    "INSERT INTO quotes(market_hash_name, platform, raw_platform, platform_item_id, sell_price_cents, sell_count, bid_price_cents, bid_count, "
                    "currency, currency_assumed, update_time, fetched_at, source, raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (q.get("market_hash_name"), q.get("platform"), q.get("raw_platform"), q.get("platform_item_id"), sell, q.get("sell_count"),
                     bid, q.get("bid_count"), q.get("currency") or "UNKNOWN", 1 if q.get("currency_assumed") else 0,
                     q.get("update_time"), q.get("fetched_at") or fetched_at, q.get("source"),
                     json.dumps(q.get("raw"), ensure_ascii=False) if q.get("raw") is not None else None),
                )
                n += 1
        return n

    def _store_kline(self, name: str, rows: list[dict], fetched_at: str) -> None:
        with self.db.tx():
            for r in rows or []:
                t = r.get("time")
                close = r.get("close")
                if not t or close is None:
                    continue
                self.db.conn.execute(
                    "INSERT INTO kline_bars(market_hash_name, period_type, platform, time, open, high, low, close, fetched_at) VALUES (?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(market_hash_name, period_type, platform, time) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, fetched_at=excluded.fetched_at",
                    (name, 2, "ALL", t, str(r.get("open") or close), str(r.get("high") or close), str(r.get("low") or close), str(close), fetched_at),
                )

    def _store_broad_index(self, data: dict, fetched_at: str) -> None:
        value = data.get("broad_market_index") if isinstance(data, dict) else None
        if value is None:
            raise SteamDTError("protocol", "broad index value missing")
        at = data.get("update_time") or fetched_at
        with self.db.tx():
            self.db.conn.execute(
                "INSERT INTO market_index_history(at, value, source) VALUES (?,?,?) ON CONFLICT(at) DO UPDATE SET value=excluded.value",
                (at, float(value), "mcp:get_broad_index"),
            )

    def _store_broad_kline(self, rows: list[dict], period_type: int, fetched_at: str) -> None:
        with self.db.tx():
            for r in rows or []:
                t = r.get("time")
                v = r.get("value") if r.get("value") is not None else r.get("close")
                if not t or v is None:
                    continue
                self.db.conn.execute(
                    "INSERT INTO broad_kline_bars(period_type, time, value, open, high, low, fetched_at) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(period_type, time) DO UPDATE SET value=excluded.value, open=excluded.open, high=excluded.high, low=excluded.low, fetched_at=excluded.fetched_at",
                    (period_type, t, float(v), r.get("open"), r.get("high"), r.get("low"), fetched_at),
                )
                if period_type == 2:
                    self.db.conn.execute(
                        "INSERT INTO market_index_history(at, value, source) VALUES (?,?,?) ON CONFLICT(at) DO UPDATE SET value=excluded.value",
                        (t, float(v), "mcp:get_broad_kline"),
                    )

    def _store_catalog(self, data: list[dict], fetched_at: str) -> None:
        with self.db.tx():
            for item in data or []:
                name = item.get("marketHashName") or item.get("market_hash_name")
                if not name:
                    continue
                self.db.conn.execute(
                    "INSERT INTO base_catalog(market_hash_name, name, platform_list_json, fetched_at) VALUES (?,?,?,?) "
                    "ON CONFLICT(market_hash_name) DO UPDATE SET name=excluded.name, platform_list_json=excluded.platform_list_json, fetched_at=excluded.fetched_at",
                    (name, item.get("name"), json.dumps(item.get("platformList") or item.get("platform_list") or [], ensure_ascii=False), fetched_at),
                )

    def _maybe_schedule_round_robin(self, now_dt: datetime) -> None:
        st = get_sync(self.db.conn, "service_state", {}) or {}
        last_ms = st.get("last_schedule") or {}
        due = False
        def _elapsed(key: str, secs: int) -> bool:
            t = _parse_dt(last_ms.get(key))
            return t is None or (now_dt - t) >= timedelta(seconds=secs)
        holdings = self._load_holdings()
        if holdings and _elapsed("holdings", self.refresh["holdings_s"]):
            self.queue_with_auth_gate(lambda: self.enqueue_scope("holdings", priority=0))
            last_ms["holdings"] = to_iso(now_dt)
            due = True
        # Separate daily and weekly history calls, which share the provider's quota.
        if (not self.demo and config.steamdt_key() and _elapsed("week_history", 86400)
                and last_ms.get("market") and _elapsed("market", min(80, self.refresh["market_s"]-5))):
            self.queue_with_auth_gate(lambda: self.scheduler.enqueue(Task(
                id=f"t_{uuid.uuid4().hex[:10]}", kind="broad_kline", key="weekly",
                priority=1, payload={"type":3}, requested_at=to_iso(now_dt))))
            last_ms["week_history"] = to_iso(now_dt)
            due = True
        if _elapsed("market", self.refresh["market_s"]):
            self.queue_with_auth_gate(lambda: self.enqueue_scope("market", priority=0))
            last_ms["market"] = to_iso(now_dt)
            due = True
        wl = self.db.conn.execute("SELECT COUNT(*) AS n FROM watchlist").fetchone()["n"]
        if wl and _elapsed("watchlist", self.refresh["watchlist_s"]):
            self.queue_with_auth_gate(lambda: self.enqueue_scope("watchlist", priority=1))
            last_ms["watchlist"] = to_iso(now_dt)
            due = True
        if config.steamdt_key() and last_ms.get("catalog_day") != self.clock.today_cn():
            self.queue_with_auth_gate(lambda: self.enqueue_scope("catalog", priority=3))
            last_ms["catalog_day"] = self.clock.today_cn()
            due = True
        if _elapsed("discover", self.refresh["discover_s"]):
            cat = self.db.conn.execute("SELECT COUNT(*) AS n FROM base_catalog").fetchone()["n"]
            if cat:
                self.queue_with_auth_gate(lambda: self.enqueue_scope("discover", priority=3))
            last_ms["discover"] = to_iso(now_dt)
            due = True
        if due:
            st["last_schedule"] = last_ms
            set_sync(self.db.conn, "service_state", st)

    def queue_with_auth_gate(self, fn) -> None:
        sched_state = self.scheduler.state(_now_dt(self.clock))
        if sched_state.get("auth_disabled"):
            return
        fn()

    async def _loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.tick_interval)
            except asyncio.TimeoutError:
                continue

    async def tick(self) -> None:
        """One scheduler iteration: schedule due periodic work, run at most a few due tasks, record snapshot, emit SSE."""
        async with self._tick_lock:
            now_dt = _now_dt(self.clock)
            now_iso = to_iso(now_dt)
            self._last_tick = now_iso
            self._tick_backoff_ids: set[str] = set()
            offline = self._managed_steam and not self.demo and not config.steamdt_key()
            if not self.demo and not offline:
                try:
                    self._maybe_schedule_round_robin(now_dt)
                except Exception:
                    pass
            # run up to 3 due tasks per tick
            for _ in range(0 if offline else 3):
                # 每次派发只取一次额度；若网络/协议退避把任务留在队列，下一轮同 tick 再次 next_due 会得到同一任务，
                # 用 not_before 跳过（不睡眠，其他任务仍在后面的 tick 处理）。
                task = self.scheduler.next_due(now_dt, skip_not_before=self._tick_backoff_ids)
                if task is None:
                    break
                await self.run_task(task)
                nb = _parse_dt(getattr(task, "not_before", None))
                if nb is not None and nb > now_dt:
                    self._tick_backoff_ids.add(task.id)
            # refresh derived state
            try:
                self.finalize_tick()
            except Exception:
                pass

    def finalize_tick(self) -> dict[str, Any]:
        now_dt = _now_dt(self.clock)
        now_iso = to_iso(now_dt)
        self.fill_tracking_bases(now_iso)
        dash = self.compute_dashboard("7d")
        self.record_valuation_snapshot(dash)
        # holdings + watchlist (+ any discovered candidate already folded in by compute_dashboard);
        # finalize_tick never evaluates the whole catalog on its own.
        signals = self._evaluate_signals(dash["as_of"])
        self.persist_signals(signals, now_iso=now_iso)
        fresh_status = (dash.get("freshness") or {}).get("status")
        fresh = fresh_status in ("live", "demo") and not (dash.get("freshness") or {}).get("stale")
        if fresh:
            try:
                self.notify.process_signals(signals, fresh=True)
            except Exception:
                pass
        # daily digest at 20:00 CN after data is fresh (or rules fallback always)
        try:
            self.digest.maybe_generate_scheduled(lambda: {**dash, "signals": signals}, now_iso=now_iso)
        except Exception:
            pass
        self._last_dashboard = dash
        self._last_dashboard_at = now_dt
        self._publish_snapshot()
        return dash

    def _publish_snapshot(self) -> None:
        d = self._last_dashboard or {}
        payload = {
            "as_of": d.get("as_of"),
            "freshness": d.get("freshness"),
            "holdings": {"market_value_cents": (d.get("holdings") or {}).get("market_value_cents"), "count": (d.get("holdings") or {}).get("count")},
            "unread": self.notify.unread_count(),
            "demo": self.demo,
        }
        for q in list(self._subscribers):
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except Exception:
                        pass
                q.put_nowait(payload)
            except Exception:
                pass

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=8)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def live_snapshot(self) -> dict[str, Any]:
        d = self._last_dashboard
        if d is None:
            saved = get_kv(self.db.conn, "latest_dashboard", None)
            if saved:
                d = saved
            else:
                d = {"as_of": self.clock.now_iso(), "freshness": self._freshness(self._latest_quote_at(), *self._last_sync(), len(self._load_holdings()))}
        return {
            "as_of": d.get("as_of"),
            "freshness": d.get("freshness"),
            "holdings": {"market_value_cents": (d.get("holdings") or {}).get("market_value_cents"), "count": (d.get("holdings") or {}).get("count")},
            "unread": self.notify.unread_count(),
            "demo": self.demo,
        }

    # ------------------------------------------------------------------ public API helpers used by app.py
    def bootstrap(self) -> dict[str, Any]:
        holdings = self._load_holdings()
        st = self.scheduler.state(_now_dt(self.clock))
        key = config.steamdt_key() if not self.demo else None
        ai_settings = get_kv(self.db.conn, "ai_settings", {"enabled": False, "paused": False}) or {}
        return {
            "first_run": len(holdings) == 0,
            "demo": self.demo,
            "steamdt": {
                "configured": bool(key),
                "enabled": bool(key) and not st.get("auth_disabled"),
                "auth_disabled": bool(st.get("auth_disabled")),
                "last_success_at": self._last_sync()[0],
                "error_kind": ((get_sync(self.db.conn, "service_state", {}) or {}).get("last_error") or {}).get("kind"),
                "degraded": (["demo_simulated"] if self.demo else ([] if key else ["not_configured"])),
            },
            "ai": {"enabled": bool(ai_settings.get("enabled")) and ai_is_configured(), "configured": ai_is_configured(), "model": config.ai_model(), "paused":bool(ai_settings.get("paused"))},
            "inventory": {"count": len(holdings), "total_quantity": sum(int(h["quantity"]) for h in holdings), "source": "steam" if get_kv(self.db.conn, "steam_profile") else "csv"},
            "inventory_source": {"available": True, "mode": "steam_manual_or_csv", "automatic": False},
            "steam_coverage": get_kv(self.db.conn, "steam_profile", {}).get("coverage"),
            "buff_pending": sum(h["quantity"] for h in holdings if h["local_only"] and (h["notes"] or "").startswith("[BUFF待匹配]")),
            "scheduler": {
                "pending": st.get("pending_count", st.get("pending", 0)),
                "auth_disabled": bool(st.get("auth_disabled")),
                "next_due_at": st.get("next_due_at"),
                "kinds": st.get("kinds", {}),
                "coverage": self._coverage_summary(),
                "last_success_by_kind": st.get("last_success_by_kind", {}),
            },
            "price_quotes_count": int(self.db.conn.execute("SELECT COUNT(*) AS n FROM quotes").fetchone()["n"]),
            "business_date": self.clock.today_cn(),
            "quality": "demo_simulated" if self.demo else ("live_or_cached" if key else "not_configured"),
        }

    def _coverage_summary(self) -> dict[str, Any]:
        conn = self.db.conn
        total = int(conn.execute("SELECT COUNT(*) AS n FROM base_catalog").fetchone()["n"])
        covered = int(conn.execute("SELECT COUNT(DISTINCT market_hash_name) AS n FROM quotes WHERE market_hash_name IN (SELECT market_hash_name FROM base_catalog)").fetchone()["n"])
        holdings_names = {h["market_hash_name"] for h in self._load_holdings()}
        covered_h = int(conn.execute(
            "SELECT COUNT(DISTINCT market_hash_name) AS n FROM quotes WHERE currency='CNY' AND sell_price_cents IS NOT NULL"
        ).fetchone()["n"])
        return {"catalog_total": total, "catalog_covered": covered, "holdings_markets_priced": min(covered_h, len(holdings_names)), "holdings_markets": len(holdings_names),
                "note": "受额度限制，候选轮扫按批次轮转，不承诺全市场实时刷新"}

    def item_history(self, name: str) -> dict:
        bars = self.db.conn.execute(
            "SELECT time, open, close, low, high FROM kline_bars WHERE market_hash_name=? "
            "AND period_type=2 AND platform='ALL' ORDER BY time DESC LIMIT 1800", (name,)
        ).fetchall()
        return {"average_7d": get_kv(self.db.conn, "avg7:" + name), "daily_bars": research.series(bars)}

    def broad_history(self, period=2):
        rows = self.db.conn.execute(
            "SELECT time,open,high,low,value AS close FROM broad_kline_bars WHERE period_type=? ORDER BY time", (period,)
        ).fetchall()
        bars = research.series(rows)
        if period == 3:
            bars = list({research.date_cn(b['time']).isocalendar()[:2]:b for b in bars}.values())
        return bars

    def research_item(self, name):
        if not isinstance(name,str) or not name.strip() or len(name)>200:
            raise ValueError("缺少市场名称")
        item = self.market_item(name)
        held = [h for h in self._load_holdings() if h["market_hash_name"]==name]
        val = val_mod.estimate_valuation(item["quotes"], quantity=1, now=self.clock.now_iso(), fee_rates=self._fees())
        def available(h):
            until = _parse_dt(h.get("locked_until"))
            return h.get("tradable") is True and (not h.get("locked_until") or (until and until <= _now_dt(self.clock)))
        result = research.setup(item["daily_bars"], self.broad_history(), val, self.clock.now_iso(),
                                held=bool(held), locked=bool(held) and not all(available(h) for h in held),
                                special="Doppler" in name or "Case Hardened" in name)
        previous = get_kv(self.db.conn, "review:" + name)
        if previous and previous.get("schema") != 2:
            previous = None
        if previous:
            previous["changed"] = previous.get("snapshot") != research.review_key(result)
        item.update(advice=result, prompt=research.review_prompt(result), demo=self.demo, last_review=previous,
                    ai_enabled=not self.demo and self.bootstrap()["ai"]["enabled"] and not self.ai_budget._settings().get("paused"),
                    token_plan=credential()[0]=="token-plan")
        return item

    def market_item(self, name: str | None) -> dict:
        if not name:
            row = self.db.conn.execute(
                "SELECT substr(key,6) FROM kv WHERE key LIKE 'avg7:%' "
                "ORDER BY json_extract(value_json,'$.fetched_at') DESC LIMIT 1"
            ).fetchone()
            if not row:
                return {}
            name = row[0]
        quotes = self._quote_rows([name]).get(name, [])
        val = val_mod.estimate_valuation(quotes, quantity=1, now=self.clock.now_iso(), fee_rates=self._fees())
        return {"name": name, "quotes": quotes, "median_cents": val["median_sell_price_cents"],
                "bid_cents": val["quick_sale_gross_per_item_cents"], **self.item_history(name)}

    def holdings_detail(self, item_id: str) -> dict[str, Any] | None:
        holdings = self._load_holdings()
        h = next((x for x in holdings if x["item_id"] == item_id), None)
        if h is None:
            return None
        now_iso = self.clock.now_iso()
        quotes = self._quote_rows([h["market_hash_name"]]).get(h["market_hash_name"], [])
        try:
            v = val_mod.estimate_valuation(quotes, quantity=int(h["quantity"]), now=now_iso, fee_rates=self._fees(),
                                           tradable=h.get("tradable"), locked_until=h.get("locked_until"))
        except Exception:
            v = None
        excluded = {q["platform"]: q["excluded_bid_cents"] for q in quotes if q.get("excluded_bid_cents")}
        for platform in (v or {}).get("platform_quotes", []):
            platform["excluded_bid_cents"] = excluded.get(platform["platform"])
        sigs = self._evaluate_signals(now_iso, val_quotes_pairs={h["market_hash_name"]: quotes})
        sigs = [s for s in sigs if s.get("subject") == h["market_hash_name"]]
        events = [dict(r) for r in self.db.conn.execute(
            "SELECT id, at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json FROM inventory_events WHERE item_id=? ORDER BY at DESC, id DESC LIMIT 50",
            (item_id,),
        ).fetchall()]
        for e in events:
            try:
                e["details"] = json.loads(e.pop("details_json") or "null")
            except Exception:
                e["details"] = None
        mv = (v or {}).get("median_sell_price_cents")
        mv_total = (mv * int(h["quantity"])) if mv is not None else None
        pnl = None
        if mv_total is not None and h.get("acquired_price_cents") is not None:
            pnl = mv_total - int(h["acquired_price_cents"]) * int(h["quantity"])
        tracking_pnl = None
        tracking_pct = None
        tb = h.get("tracking_base_price_cents")
        if mv is not None and tb:
            tracking_pnl = (mv - int(tb)) * int(h["quantity"])
            tracking_pct = (mv - int(tb)) / int(tb)
        out = dict(h)
        out.update(self.item_history(h["market_hash_name"]))
        out.update({"valuation": v, "signals": sigs, "events": events, "market_value_cents": mv_total, "pnl_cents": pnl,
                    "tracking_pnl_cents": tracking_pnl, "tracking_pct": tracking_pct, "stale": bool((v or {}).get("stale", True))})
        return out

    def holdings_list(self) -> list[dict[str, Any]]:
        now_iso = self.clock.now_iso()
        holdings = self._load_holdings()
        names = list({h["market_hash_name"] for h in holdings})
        qbn = self._quote_rows(names) if names else {}
        fees = self._fees()
        out = []
        for h in holdings:
            quotes = qbn.get(h["market_hash_name"], [])
            try:
                v = val_mod.estimate_valuation(quotes, quantity=int(h["quantity"]), now=now_iso, fee_rates=fees,
                                               tradable=h.get("tradable"), locked_until=h.get("locked_until"))
            except Exception:
                v = None
            mv = (v or {}).get("median_sell_price_cents")
            mv_total = (mv * int(h["quantity"])) if mv is not None else None
            pnl = None
            if mv_total is not None and h.get("acquired_price_cents") is not None:
                pnl = mv_total - int(h["acquired_price_cents"]) * int(h["quantity"])
            tracking_pnl = None
            tb = h.get("tracking_base_price_cents")
            if mv is not None and tb:
                tracking_pnl = (mv - int(tb)) * int(h["quantity"])
            d = dict(h)
            d.update({"valuation": v, "market_value_cents": mv_total, "pnl_cents": pnl, "tracking_pnl_cents": tracking_pnl,
                      "stale": bool((v or {}).get("stale", True))})
            out.append(d)
        return out

    def market_view(self, range_key: str = "7d") -> dict[str, Any]:
        conn = self.db.conn
        range_key = range_key if range_key in ("1d", "7d", "30d", "90d", "all") else "7d"
        days = {"1d": 1, "7d": 7, "30d": 30, "90d": 90, "all": 3650}[range_key]
        cutoff = to_iso(_now_dt(self.clock) - timedelta(days=days))
        rows = conn.execute("SELECT at, value FROM market_index_history WHERE at >= ? ORDER BY at ASC", (cutoff,)).fetchall()
        kline = [{"time": r["at"], "value": r["value"]} for r in rows]
        latest = conn.execute("SELECT at, value FROM market_index_history ORDER BY at DESC LIMIT 1").fetchone()
        first_in_range = kline[0]["value"] if kline else None
        index = {"value": latest["value"] if latest else None, "as_of": latest["at"] if latest else None,
                 "change_pct": (latest["value"] / first_in_range - 1.0) if (latest and first_in_range) else None,
                 "range": range_key, "points": len(kline)}
        note = "从本地开始积累（上游历史长度受限时仅保留本地已获取点位）" if len(kline) < 30 else f"共 {len(kline)} 个点位"
        return {"index": index, "kline": kline, "history_note": note, "demo": self.demo, "as_of": self.clock.now_iso(),
                "daily":self.broad_history(), "weekly":self.broad_history(3)}

    def watchlist_list(self) -> list[dict[str, Any]]:
        now_iso = self.clock.now_iso()
        rows = [dict(r) for r in self.db.conn.execute("SELECT * FROM watchlist ORDER BY created_at ASC").fetchall()]
        names = [r["market_hash_name"] for r in rows]
        qbn = self._quote_rows(names) if names else {}
        out = []
        for r in rows:
            quotes = qbn.get(r["market_hash_name"], [])
            try:
                v = val_mod.estimate_valuation(quotes, quantity=1, now=now_iso, fee_rates=self._fees())
            except Exception:
                v = None
            price = (v or {}).get("median_sell_price_cents")
            target = r.get("target_price_cents")
            hit = price is not None and target is not None and price <= target
            d = dict(r)
            d.update({"current_price_cents": price, "valuation": v, "target_hit": hit, "stale": bool((v or {}).get("stale", True)),
                      "distance_to_target": ((price - target) / target) if (price is not None and target) else None})
            out.append(d)
        return out

    def watchlist_add(self, market_hash_name: str, target_price_cny: str | float | None) -> dict[str, Any]:
        name = (market_hash_name or "").strip()
        if not name or len(name) > 200:
            raise ValueError("market_hash_name 必填且不超过200字符")
        if target_price_cny is None or target_price_cny == "":
            target_cents = None
        else:
            if isinstance(target_price_cny, bool):
                raise ValueError("目标价必须为数字")
            target_cents = _yuan_to_cents(target_price_cny)
            if target_cents is None:
                raise ValueError("目标价必须为数字（单位：元）")
            if target_cents <= 0:
                raise ValueError("目标价必须为正数")
        wid = "watch_" + uuid.uuid4().hex[:10]
        now_iso = self.clock.now_iso()
        with self.db.tx():
            self.db.conn.execute(
                "INSERT INTO watchlist(id, market_hash_name, target_price_cents, created_at, note) VALUES (?,?,?,?,?) "
                "ON CONFLICT(market_hash_name) DO UPDATE SET target_price_cents=excluded.target_price_cents",
                (wid, name, target_cents, now_iso, None),
            )
        self.enqueue_scope("item", priority=2, market_hash_name=name)
        return {"id": wid, "market_hash_name": name, "target_price_cents": target_cents, "created_at": now_iso}

    def discover(self, *, budget_max_cents: int | None = None, category: str | None = None, min_coverage: str | None = None,
                 spread: bool = False, has_price: bool = False, offset: int = 0, limit: int = 50) -> dict[str, Any]:
        now_iso = self.clock.now_iso()
        conn = self.db.conn
        holdings = self._load_holdings()
        held_names = {h["market_hash_name"] for h in holdings}
        watch_names = {r["market_hash_name"] for r in conn.execute("SELECT market_hash_name FROM watchlist").fetchall()}
        catalog = [r["market_hash_name"] for r in conn.execute("SELECT market_hash_name FROM base_catalog ORDER BY market_hash_name").fetchall()]
        candidates = [n for n in catalog if n not in held_names and n not in watch_names]
        if not candidates:
            return {"total": 0, "covered": 0, "items": [], "note": "尚未获取真实名录（开放平台 base 接口每日一次）。配置 SteamDT 后刷新名录，或查看演示模式。", "catalog_total": len(catalog)}
        qbn = self._quote_rows(candidates)
        fees = self._fees() or None
        params = self._signal_params() or None
        # Discover candidates are evaluated with relation="discovered" from stored quotes/klines only;
        # no external requests happen here.  To avoid a full-market recompute per call, only names that
        # actually carry stored quotes or kline history are evaluated, and the result is cached for
        # DISCOVER_EVAL_TTL_S seconds keyed by the candidate/quote state + fee/param state.
        sigs = self._discover_signals(now_iso, candidates, qbn)
        sig_by_subject: dict[str, list[dict]] = {}
        for s in sigs:
            sig_by_subject.setdefault(s.get("subject") or "", []).append(s)
        eligible_spread = getattr(sig_mod, "spread_eligible", None)
        items = []
        covered = 0
        for name in candidates:
            quotes = qbn.get(name, [])
            if quotes:
                covered += 1
            try:
                v = val_mod.estimate_valuation(quotes, quantity=1, now=now_iso, fee_rates=fees)
            except Exception:
                v = None
            price = (v or {}).get("median_sell_price_cents")
            if budget_max_cents is not None and (price is None or price > budget_max_cents):
                continue
            cat = self._category_of(name)
            if category and cat != category:
                continue
            cov = (v or {}).get("coverage", "none")
            if min_coverage == "multi" and cov != "multi":
                continue
            if min_coverage == "any" and cov == "none":
                continue
            item_sigs = sig_by_subject.get(name, [])
            spr = [s for s in item_sigs if s.get("signal_type") == "cross_platform_spread"]
            valid_spr = [s for s in spr if (eligible_spread(s) if callable(eligible_spread) else not s.get("degraded"))]
            if spread and not valid_spr:
                continue
            if has_price and price is None:
                continue
            spread_val = None
            if valid_spr:
                spread_val = (valid_spr[0].get("metrics") or {}).get("net_spread")
            items.append({"market_hash_name": name, "category": cat, "valuation": v, "signals": item_sigs,
                          "spread": spread_val, "has_quotes": bool(quotes), "fee_known": bool((v or {}).get("fee_known"))})
        items.sort(key=lambda x: (0 if x["has_quotes"] else 1, -(DIRECTION_RANK.get(max([DIRECTION_RANK.get(str(s.get("direction_summary") or s.get("direction")), 0) for s in x["signals"]] or [0]), 0) or 0), x["market_hash_name"]))
        total = len(items)
        page = items[max(0, offset): max(0, offset) + max(1, min(200, limit))]
        return {"total": total, "covered": covered, "items": page, "catalog_total": len(candidates), "as_of": now_iso,
                "note": "发现页来自真实名录跨品类轮扫；受额度限制并非全市场实时报价。" if covered == 0 else "受额度限制，按批次轮转刷新。"}

    @staticmethod
    def _category_of(name: str) -> str:
        is_sticker = "(Holo)" in name or "(Foil)" in name or "Sticker" in name or "Autograph" in name
        if is_sticker:
            return "贴纸/挂件"
        for label, keys in CATEGORY_RULES:
            if any(k in name for k in keys):
                return label
        if " | " in name:
            return "其他武器皮肤"
        return "其他"

    def _discover_candidate_names(self) -> list[str]:
        conn = self.db.conn
        gone: set[str] = {h["market_hash_name"] for h in self._load_holdings()}
        gone |= {r["market_hash_name"] for r in conn.execute("SELECT market_hash_name FROM watchlist").fetchall()}
        return [r["market_hash_name"] for r in conn.execute("SELECT market_hash_name FROM base_catalog ORDER BY market_hash_name").fetchall()
                if r["market_hash_name"] not in gone]

    def signals_list(self, *, signal_type: str | None = None, direction: str | None = None, include_history: bool = False, limit: int = 200) -> list[dict[str, Any]]:
        now_iso = self.clock.now_iso()
        # holdings + watchlist are always evaluated; discovered candidates with stored quotes/klines use the
        # same short-TTL cached evaluation as discover() so the lists stay consistent and cheap.
        cand_names = self._discover_candidate_names()
        cand_quotes = self._quote_rows(cand_names) if cand_names else {}
        disc_sigs = self._discover_signals(now_iso, cand_names, cand_quotes)
        base_sigs = self._evaluate_signals(now_iso)
        # discovered signals were already conflict-resolved inside the cached evaluation; merge defensively
        seen = set()
        current: list[dict] = []
        for s in list(base_sigs) + list(disc_sigs):
            key = (s.get("id"), s.get("subject"))
            if key in seen:
                continue
            seen.add(key)
            current.append(s)
        rows: list[dict] = []
        for s in current:
            d = dict(s)
            d["is_current"] = True
            rows.append(d)
        if include_history:
            db_rows = self.db.conn.execute("SELECT id, payload_json, first_seen_at, last_seen_at FROM signals ORDER BY last_seen_at DESC LIMIT ?", (max(1, min(1000, limit)),)).fetchall()
            cur_ids = {s.get("id") for s in current}
            for r in db_rows:
                if r["id"] in cur_ids:
                    continue
                try:
                    d = json.loads(r["payload_json"])
                except Exception:
                    continue
                d["is_current"] = False
                d["first_seen_at"] = r["first_seen_at"]
                d["last_seen_at"] = r["last_seen_at"]
                rows.append(d)
        if signal_type:
            rows = [s for s in rows if s.get("signal_type") == signal_type]
        if direction:
            rows = [s for s in rows if (s.get("direction_summary") or s.get("direction")) == direction]
        return rows[: max(1, min(1000, limit))]

    def signal_detail(self, signal_id: str) -> dict[str, Any] | None:
        for s in self.signals_list(include_history=True, limit=1000):
            if s.get("id") == signal_id:
                return s
        return None

    def signal_replay(self, *, params: dict | None = None, as_of: str | None = None) -> dict[str, Any]:
        now_iso = as_of or self.clock.now_iso()
        merged = sig_mod.merge_params({**(self._signal_params() or {}), **(params or {})})
        conn = self.db.conn
        bench_rows = conn.execute("SELECT at, value FROM market_index_history ORDER BY at ASC").fetchall()
        bench = [{"time": r["at"], "value": r["value"]} for r in bench_rows]
        series: list[dict] = []
        names = [r["market_hash_name"] for r in conn.execute("SELECT DISTINCT market_hash_name FROM kline_bars WHERE period_type=2").fetchall()]
        for name in names[:20]:
            bars = conn.execute("SELECT time, close FROM kline_bars WHERE market_hash_name=? AND period_type=2 AND platform='ALL' ORDER BY time ASC", (name,)).fetchall()
            prices = [{"time": r["time"], "close": float(r["close"])} for r in bars]
            for i in range(1, len(prices) + 1):
                series.append({"subject": name, "prices": prices[:i]})
        if not series:
            return {"rows": [], "rule_version": sig_mod.params_version(merged), "as_of": now_iso, "sample_size": 0,
                    "note": "本地暂无 K 线历史，无法回放（不会补造历史）。"}
        # replay step through a sample of cut points using backtest.replay over the last item series
        rows: list[dict] = []
        try:
            from .analytics import backtest as bt

            sample_names = names[:5]
            for name in sample_names:
                bars = conn.execute("SELECT time, close FROM kline_bars WHERE market_hash_name=? AND period_type=2 AND platform='ALL' AND time <= ? ORDER BY time ASC", (name, now_iso)).fetchall()
                prices = [{"time": r["time"], "close": float(r["close"])} for r in bars]
                if len(prices) < 5:
                    continue
                for cut in range(2, len(prices) + 1, max(1, len(prices) // 8)):
                    sub = prices[:cut]
                    at = sub[-1]["time"]
                    try:
                        sigs = sig_mod.evaluate_item(
                            name, "discovered", prices=sub, benchmark_prices=bench or None, quotes=None, now=at, params=merged,
                        )
                    except Exception:
                        sigs = []
                    for s in sigs:
                        rows.append({"as_of": at, "subject": name, "signal_type": s.get("signal_type"), "direction": s.get("direction"),
                                     "trigger_text": s.get("trigger_text"), "rule_version": s.get("rule_version"), "degraded": s.get("degraded")})
        except Exception as e:  # noqa: BLE001
            return {"rows": rows, "rule_version": sig_mod.params_version(merged), "as_of": now_iso, "sample_size": 0, "note": f"回放失败：{type(e).__name__}"}
        return {"rows": rows[-200:], "rule_version": sig_mod.params_version(merged), "as_of": now_iso, "sample_size": len(rows),
                "note": "按时间截断回放，每一步只使用该时点及之前的数据。"}

    def settings_view(self) -> dict[str, Any]:
        s = self._settings()
        st = self.scheduler.state(_now_dt(self.clock))
        usage = self.ai_budget.usage_today()
        ai_settings = get_kv(self.db.conn, "ai_settings", {}) or {}
        key = config.steamdt_key() if not self.demo else None
        return {
            "ai": {"enabled": bool(ai_settings.get("enabled")), "paused": bool(ai_settings.get("paused", False)),
                   "configured": ai_is_configured(), "model": config.ai_model(), "token_plan": credential()[0]=="token-plan",
                   "daily_limit": self.ai_budget.daily_limit, "digest_reserve": self.ai_budget.digest_reserve,
                   "used_today": usage["used"], "digest_used_today": usage["digest_used"]},
            "notifications": s.get("notifications", {"browser": False, "cooldown_minutes": 60}),
            "refresh": s.get("refresh", self.refresh),
            "fees": s.get("fees", {}),
            "signal_params": sig_mod.merge_params(s.get("signal_params") or {}),
            "default_signal_params": sig_mod.DEFAULT_SIGNAL_PARAMS,
            "rule_version": sig_mod.params_version(sig_mod.merge_params(s.get("signal_params") or {})),
            "steamdt": {"configured": bool(key), "auth_disabled": bool(st.get("auth_disabled")), "demo": self.demo},
            "usage": self.ai_budget.recent_usage(30),
            "scheduler": st,
        }

    def settings_patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        allowed = {"ai", "notifications", "refresh", "fees", "signal_params"}
        clean: dict[str, Any] = {}
        for k, v in (patch or {}).items():
            if k not in allowed or not isinstance(v, dict):
                continue
            if k == "ai":
                if "enabled" in v:
                    if v["enabled"] and not ai_is_configured():
                        raise ValueError("未配置标准 API 密钥。Token Plan 请在 OpenCode 内交互复核。")
                    self.ai_budget.set_enabled(bool(v["enabled"]))
                if "paused" in v:
                    self.ai_budget.set_paused(bool(v["paused"]))
                continue  # never accept keys from client
            if k == "notifications":
                sub = {}
                if "browser" in v:
                    sub["browser"] = bool(v["browser"])
                if "cooldown_minutes" in v:
                    try:
                        cm = int(v["cooldown_minutes"])
                        if 1 <= cm <= 1440:
                            sub["cooldown_minutes"] = cm
                            self.notify.cooldown_minutes = cm
                    except Exception:
                        pass
                clean["notifications"] = sub
                continue
            if k == "refresh":
                sub = {}
                bounds = {"holdings_s": (60, 3600), "watchlist_s": (300, 3600), "discover_s": (900, 21600), "market_s": (60, 3600)}
                for kk, (lo, hi) in bounds.items():
                    if kk in v:
                        try:
                            x = int(v[kk])
                            if lo <= x <= hi:
                                sub[kk] = x
                        except Exception:
                            pass
                clean["refresh"] = sub
                continue
            if k == "fees":
                sub = {}
                for kk in ("buff", "youshu", "c5", "haloskins"):
                    if kk in v:
                        if v[kk] in (None, ""):
                            sub[kk] = None
                        else:
                            try:
                                x = float(v[kk])
                                if 0 <= x < 1:
                                    sub[kk] = x
                            except Exception:
                                pass
                clean["fees"] = sub
                continue
            if k == "signal_params":
                try:
                    merged = sig_mod.merge_params({**(self._signal_params() or {}), **v})
                except Exception:
                    continue
                clean["signal_params"] = merged
                continue
        self._save_settings(clean)
        return self.settings_view()

    # ------------------------------------------------------------------ AI entry points
    def ai_digest(self, *, business_date: str | None = None, request_id: str | None = None) -> dict[str, Any]:
        day = business_date or self.clock.today_cn()
        dash = self.compute_dashboard("7d")
        signals = self._evaluate_signals(dash["as_of"])
        summary = {**dash, "signals": signals, "business_date": day}
        report = self.digest.generate(summary, day, allow_ai=True, request_id=request_id)
        return report

    def ai_analyze(self, *, subject: str | None = None, request_id: str | None = None) -> dict[str, Any]:
        """Manual analysis of current signals (budget-guarded). Always returns rules content on degrade."""
        if subject is not None:
            if not isinstance(subject,str) or not subject.strip() or len(subject)>200:
                raise ValueError("请选择单个饰品")
            info = self.research_item(subject)
            evidence = info["advice"]
            rules = " ".join([evidence["title"], *evidence["reasons"], *evidence["blockers"], evidence["trigger"]])
            if self.demo or evidence["blockers"] or not info["ai_enabled"]:
                return {"mode":"rules","content":rules,"degraded":True,"status":"disabled",
                        "note":"数据受限或未启用标准 API，已保留规则结论。","copyable_summary":info["prompt"]}
            previous = info.get("last_review")
            model = config.ai_model()
            if previous and not previous["changed"] and previous["model"] == model:
                at = _parse_dt(previous["at"])
                if at and 0 <= (_now_dt(self.clock)-at).total_seconds() < 900:
                    return {**previous,"cached":True,"status":"ok","degraded":False,"subject":subject}
            res = call_with_budget(self.ai_budget,kind="analyze",prompt=info["prompt"],fallback_rules=rules,
                                   dedupe_key="item:"+subject+":"+self.clock.now_iso()[:16],request_id=request_id)
            if res.ok:
                review = {"mode":"ai","model":model,"at":evidence["as_of"],"content":res.content,"schema":2,
                          "snapshot":research.review_key(evidence)}
                set_kv(self.db.conn, "review:"+subject, review)
                return {**review,"status":"ok","degraded":False,"cached":False,"subject":subject}
            return {"mode":res.mode,"content":res.content,"degraded":not res.ok,"status":res.status,"note":res.note,
                    "copyable_summary":info["prompt"],"model":config.ai_model(),"subject":subject}
        dash = self.compute_dashboard("7d")
        signals = self._evaluate_signals(dash["as_of"])
        safe = redact_metrics({**dash, "signals": signals})
        rules_text = build_rules_digest({**dash, "signals": signals, "business_date": self.clock.today_cn()})
        prompt = ("请基于以下脱敏量化摘要，用不超过250字解释最值得复核的变化与风险，不得编造数据或给下单指令：\n"
                  + json.dumps(safe, ensure_ascii=False)[:6000])
        rid = request_id or ("ana_" + uuid.uuid4().hex[:16])
        dkey = f"analyze:{self.clock.today_cn()}:{subject or 'all'}:{dash['as_of'][:16]}"
        res: AIResult = call_with_budget(self.ai_budget, kind="analyze", prompt=prompt, fallback_rules=rules_text,
                                         dedupe_key=dkey, request_id=rid)
        return {"degraded": not res.ok, "mode": res.mode, "status": res.status, "note": res.note, "content": res.content,
                "copyable_summary": rules_text, "model": config.ai_model(), "subject": subject}

    def ai_usage_view(self) -> dict[str, Any]:
        return {"usage_today": self.ai_budget.usage_today(), "recent": self.ai_budget.recent_usage(50), "budget": self.ai_budget.status()}

    def report_scheduled(self, summary: dict[str, Any], business_date: str) -> dict[str, Any]:
        return self.digest.generate(summary, business_date, allow_ai=False)

    # ------------------------------------------------------------------ files
    def backup(self) -> dict[str, Any]:
        import sqlite3

        config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = _now_dt(self.clock).strftime("%Y%m%d-%H%M%S")
        dest = config.BACKUP_DIR / f"cs2radar-{'demo-' if self.demo else ''}{ts}.db"
        with self.db._lock:  # noqa: SLF001
            dst = sqlite3.connect(str(dest))
            try:
                self.db.conn.backup(dst)
            finally:
                dst.close()
        return {"path": f"backups/{dest.name}", "bytes": dest.stat().st_size}

    def list_backups(self) -> list[dict[str, Any]]:
        if not config.BACKUP_DIR.exists():
            return []
        out = []
        for p in sorted(config.BACKUP_DIR.glob("*.db"), reverse=True):
            out.append({"name": p.name, "path": f"backups/{p.name}", "bytes": p.stat().st_size,
                        "modified_at": to_iso(datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc))})
        return out
