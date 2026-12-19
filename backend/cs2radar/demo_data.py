"""Demo seed (isolated demo DB only, clearly labeled simulated). Never used in the production DB."""
from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from .clock import Clock, parse_iso, to_iso
from .db import get_kv, set_kv

DEMO_FLAG_KEY = "demo_seeded"


def how_yesterday(now) -> str:
    import datetime as _dt

    return (now.astimezone(_dt.timezone(_dt.timedelta(hours=8))) - _dt.timedelta(days=1)).strftime("%Y-%m-%d")

DEMO_HOLDINGS = [
    # asset_id, market_hash_name, qty, tradable, acquired_date, acquired_price_cents, notes
    ("000123456789", "AK-47 | Case Hardened (Field-Tested)", 1, True, "2026-11-20", 118000, "演示：带前导零资产标识"),
    (("7656119" + "0" * 9 + "1"), "★ Karambit | Doppler (Factory New)", 1, True, "2026-10-05", 620000, "演示：大整数资产标识（同名不同件需区分）"),
    (("7656119" + "0" * 9 + "2"), "★ Karambit | Doppler (Factory New)", 1, False, "2026-10-08", None, "演示：锁定/不可交易，成本未知"),
    ("SKIN-0007", "AWP | Asiimov (Field-Tested)", 2, True, "2026-12-01", 41000, None),
    ("ST-0001", "StatTrak™ AK-47 | Redline (Field-Tested)", 1, True, None, None, "演示：无成本"),
]

# 模拟报价（元）：market_hash_name -> {platform: (sell, sell_count, bid, bid_count)}
DEMO_QUOTES: dict[str, dict[str, tuple[float, int, float, int]]] = {
    "AK-47 | Case Hardened (Field-Tested)": {
        "BUFF": (1288.0, 42, 1260.0, 18),
        "YOUPIN": (1295.5, 30, 1255.0, 12),
        "C5": (1280.0, 11, 1248.0, 6),
        "HALOSKINS": (1302.0, 5, 1250.0, 3),
        "STEAM": (1899.0, 80, 1650.0, 40),
    },
    "★ Karambit | Doppler (Factory New)": {
        "BUFF": (6120.0, 20, 5980.0, 4),
        "YOUPIN": (6150.0, 15, 5960.0, 3),
        "C5": (6100.0, 8, 5950.0, 2),
        "HALOSKINS": (0.0, 0, 0.0, 0),
        "STEAM": (7450.0, 50, None, None),
    },
    "AWP | Asiimov (Field-Tested)": {
        "BUFF": (432.5, 120, 421.0, 60),
        "YOUPIN": (436.0, 90, 418.5, 40),
        "C5": (430.0, 33, 416.0, 20),
        "HALOSKINS": (439.0, 12, 419.0, 8),
        "STEAM": (610.0, 200, None, None),
    },
    "StatTrak™ AK-47 | Redline (Field-Tested)": {
        "BUFF": (218.0, 64, 209.0, 25),
        "YOUPIN": (220.5, 40, 207.5, 15),
        "C5": (216.0, 19, 206.0, 9),
        "HALOSKINS": (219.0, 6, 208.0, 4),
        "STEAM": (329.0, 110, None, None),
    },
    # 发现/自选候选（未持有）
    "AK-47 | Redline (Field-Tested)": {
        "BUFF": (168.0, 300, 160.0, 120),
        "YOUPIN": (171.0, 210, 159.0, 80),
        "C5": (166.5, 90, 158.0, 45),
        "HALOSKINS": (172.0, 30, 160.5, 15),
        "STEAM": (252.0, 400, None, None),
    },
    "USP-S | Kill Confirmed (Field-Tested)": {
        "BUFF": (338.0, 70, 326.0, 30),
        "YOUPIN": (342.0, 50, 324.0, 22),
        "C5": (336.0, 20, 322.0, 10),
        "HALOSKINS": (345.0, 8, 325.0, 4),
    },
    "AWP | Dragon Lore (Battle-Scarred)": {
        "BUFF": (9800.0, 3, 9500.0, 1),
        "YOUPIN": (9990.0, 2, 9400.0, 1),
    },
    "Desert Eagle | Printstream (Minimal Wear)": {
        "BUFF": (1210.0, 15, 1170.0, 6),
        "YOUPIN": (1225.0, 10, 1165.0, 5),
        "C5": (1205.0, 4, 1160.0, 2),
    },
    "Glock-18 | Fade (Factory New)": {
        "BUFF": (3950.0, 9, 3850.0, 3),
        "YOUPIN": (3990.0, 6, 3820.0, 2),
    },
    "M4A4 | Howl (Field-Tested)": {
        "BUFF": (26800.0, 1, 25500.0, 1),
        "YOUPIN": (27500.0, 1, 25000.0, 1),
    },
    "AK-47 | Fire Serpent (Field-Tested)": {
        "BUFF": (5900.0, 6, 5750.0, 2),
        "YOUPIN": (5950.0, 4, 5700.0, 2),
        "C5": (5880.0, 2, 5720.0, 1),
    },
    "Butterfly Knife | Crimson Web (Field-Tested)": {
        "BUFF": (7250.0, 5, 7050.0, 2),
        "YOUPIN": (7300.0, 3, 7000.0, 1),
    },
}

DEMO_KLINE_NAMES = [
    "AK-47 | Case Hardened (Field-Tested)",
    "★ Karambit | Doppler (Factory New)",
    "AWP | Asiimov (Field-Tested)",
    "AK-47 | Redline (Field-Tested)",
    "USP-S | Kill Confirmed (Field-Tested)",
    "Glock-18 | Fade (Factory New)",
]


def _cents(v: float | None) -> int | None:
    if v is None:
        return None
    return int(round(v * 100))


def is_seeded(conn: sqlite3.Connection) -> bool:
    return bool(get_kv(conn, DEMO_FLAG_KEY, False))


def seed_demo(conn: sqlite3.Connection, clock: Clock) -> bool:
    """Seed simulated data into the isolated demo DB (idempotent). Returns True if newly seeded."""
    if is_seeded(conn):
        return False
    import hashlib

    now = clock.now_utc()
    now_iso = to_iso(now)
    # 18 天历史，确定性伪随机波动（种子固定）
    def series(seed: int, base: float, drift: float, vol: float, n: int = 24, step_hours: int = 24) -> list[tuple[str, float]]:
        out = []
        import math

        for i in range(n):
            t = now.timestamp() - (n - 1 - i) * step_hours * 3600
            x = seed * 1.37 + i * 0.61
            factor = 1 + drift * (i / max(1, n - 1)) + vol * math.sin(x) + vol * 0.4 * math.sin(x * 2.3 + 1.1)
            out.append((to_iso(__import__("datetime").datetime.fromtimestamp(t, tz=__import__("datetime").timezone.utc)), round(base * factor, 2)))
        return out

    # 昨日的估值快照基线（使“今日行情损益”从昨日基线开始计算；仅在演示库）
    yest_iso = to_iso(__import__("datetime").datetime.fromtimestamp(now.timestamp() - 24 * 3600, tz=__import__("datetime").timezone.utc))
    yest_holdings = [h for h in DEMO_HOLDINGS if (h[4] or "") <= how_yesterday(now)]
    conn.execute("BEGIN IMMEDIATE")
    try:
        y_positions = []
        for asset_id, name, qty, tradable, adate, acents, notes in yest_holdings:
            plat = (DEMO_QUOTES.get(name) or {}).get("BUFF")
            if plat and plat[0]:
                y_positions.append({"item_id": asset_id, "market_hash_name": name, "quantity": qty, "price_cents": _cents(plat[0] * 0.97)})
        if y_positions:
            y_mv = sum(p["price_cents"] * p["quantity"] for p in y_positions)
            conn.execute(
                "INSERT INTO valuation_snapshots(at, market_value_cents, median_value_cents, quick_sale_cents, payload_json) VALUES (?,?,?,?,?)",
                (yest_iso, y_mv, y_mv, None, json.dumps({"at": yest_iso, "market_value_cents": y_mv, "positions": y_positions}, ensure_ascii=False)),
            )
        # holdings
        for idx, (asset_id, name, qty, tradable, adate, acents, notes) in enumerate(DEMO_HOLDINGS):
            item_id = asset_id
            bid = _cents((DEMO_QUOTES.get(name) or {}).get("BUFF", (None,))[0])
            conn.execute(
                "INSERT OR IGNORE INTO holdings(item_id, asset_id, market_hash_name, quantity, tradable, locked_until, acquired_date, acquired_price_cents, "
                "tracking_base_price_cents, tracking_base_at, local_only, needs_manual_match, notes, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item_id, asset_id, name, qty, 1 if tradable else 0, None, adate, acents,
                 bid, to_iso(now) if bid else None, 0, 0, notes, now_iso),
            )
            if idx == 0:
                conn.execute(
                    "INSERT INTO inventory_events(at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json) VALUES (?,?,?,?,?,?,?,?)",
                    (now_iso, "added", item_id, asset_id, name, qty, acents, json.dumps({"demo": True, "source": "demo_seed"})),
                )
        # quotes（多时点，便于展示与回放）
        for name, platforms in DEMO_QUOTES.items():
            for hours_ago, scale in ((0, 1.0), (6, 0.985), (24, 0.97)):
                fetched = to_iso(__import__("datetime").datetime.fromtimestamp(now.timestamp() - hours_ago * 3600, tz=__import__("datetime").timezone.utc))
                for plat, (sell, sc, bid, bc) in platforms.items():
                    conn.execute(
                        "INSERT INTO quotes(market_hash_name, platform, raw_platform, platform_item_id, sell_price_cents, sell_count, bid_price_cents, bid_count, "
                        "currency, currency_assumed, update_time, fetched_at, source, raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (name, {"BUFF": "buff", "YOUPIN": "youshu", "C5": "c5", "HALOSKINS": "haloskins", "STEAM": "steam"}[plat], plat,
                         f"demo-{hashlib.sha1((name + plat).encode()).hexdigest()[:8]}",
                         _cents(sell * scale) if sell else None, sc if sell else 0, _cents(bid * scale) if bid else None, bc if bid else 0,
                         "CNY", 1, fetched, fetched, "demo:simulated", json.dumps({"simulated": True, "demo": True})),
                    )
        # kline history for signals（日K，含当日）
        for i, name in enumerate(DEMO_KLINE_NAMES):
            base = DEMO_QUOTES[name]["BUFF"][0] * 0.95
            pts = series(i + 1, base, 0.04 if i % 2 == 0 else -0.03, 0.03, n=40)
            if i == 3:  # AK-47 | Redline: 低位企稳形态（先跌至低位，最后 4 根不再新低且小幅反弹）
                def _ts(hours_ago: int) -> str:
                    return to_iso(__import__("datetime").datetime.fromtimestamp(now.timestamp() - hours_ago * 3600, tz=__import__("datetime").timezone.utc))
                pts = [(_ts((39 - k) * 24), round(base * (1.05 - 0.10 * k / 35), 2)) for k in range(36)]
                last = pts[-1][1]
                for j in range(4):
                    pts.append((_ts((3 - j) * 24 + 1), round(last * (1.0 + 0.012 * (j + 1)), 2)))
                # 低价企稳形态：末值低于目标 165.15 元，收盘位于 60 根窗口低位
            if i == 5:  # Glock-18 Fade: 高位突破形态（连续收于突破位上方；无成交量数据）
                def _ts2(hours_ago: int) -> str:
                    return to_iso(__import__("datetime").datetime.fromtimestamp(now.timestamp() - hours_ago * 3600, tz=__import__("datetime").timezone.utc))
                peak = max(v for _, v in pts[:-4])
                for j in range(4):
                    pts[-4 + j] = (_ts2((3 - j) * 24 + 2), round(peak * (1.0 + 0.012 * (j + 1)), 2))
            for t, close in pts:
                conn.execute(
                    "INSERT OR REPLACE INTO kline_bars(market_hash_name, period_type, platform, time, open, high, low, close, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (name, 2, "ALL", t, f"{close:.2f}", f"{close * 1.01:.2f}", f"{close * 0.99:.2f}", f"{close:.2f}", now_iso),
                )
        # broad index history
        idx_base = 1180.0
        bench = []
        for k, (t, _) in enumerate(series(99, 1.0, 0.02, 0.012, n=40)):
            val = round(idx_base * (k / 39 * 0.02 + 1 + 0.01 * __import__("math").sin(k * 0.6)), 2)
            conn.execute("INSERT OR REPLACE INTO market_index_history(at, value, source) VALUES (?,?,?)", (t, val, "demo:simulated"))
            opening = bench[-1]["value"] if bench else round(val * .997, 2)
            bench.append({"time": t, "value": val})
            conn.execute(
                "INSERT OR REPLACE INTO broad_kline_bars(period_type, time, value, open, high, low, fetched_at) VALUES (?,?,?,?,?,?,?)",
                (2, t, val, opening, round(max(val, opening) * 1.003, 2), round(min(val, opening) * 0.997, 2), now_iso),
            )
        # watchlist
        for i, (name, target) in enumerate([
            ("AK-47 | Redline (Field-Tested)", 160.0),
            ("USP-S | Kill Confirmed (Field-Tested)", 300.0),
            ("Glock-18 | Fade (Factory New)", 3900.0),
        ]):
            conn.execute(
                "INSERT OR IGNORE INTO watchlist(id, market_hash_name, target_price_cents, created_at, note) VALUES (?,?,?,?,?)",
                (f"watch_demo_{i + 1}", name, _cents(target), now_iso, "演示自选"),
            )
        # base catalog
        for name in DEMO_QUOTES:
            conn.execute(
                "INSERT OR IGNORE INTO base_catalog(market_hash_name, name, platform_list_json, fetched_at) VALUES (?,?,?,?)",
                (name, name.split(" | ")[0] if " | " in name else name, json.dumps([{"name": p, "itemId": ""} for p in DEMO_QUOTES[name]]), now_iso),
            )
        set_kv(conn, DEMO_FLAG_KEY, True)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return True
