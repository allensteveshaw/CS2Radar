"""四类信号纯函数、参数版本与冲突综合。无未来数据、无 I/O。"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from cs2radar.analytics.valuation import (
    PLATFORM_KEYS,
    normalize_platform,
    parse_iso,
    yuan_to_cents,
)

DEFAULT_SIGNAL_PARAMS: dict[str, Any] = {
    "version": "signals-v1",
    "low_percentile": {
        "window": 60,
        "threshold": 0.20,
        "stabilize_bars": 3,
        "stabilize_rebound": 0.01,
    },
    "breakout": {"window": 30, "min_break_pct": 0.01, "persist_bars": 2},
    "relative_strength": {"window": 20, "strong_threshold": 0.05},
    "spread": {"min_net_spread": 0.02},
    "common": {"stale_after_hours": 24.0, "min_bars": 20},
}

_BULLISH = {"hold", "accumulate", "buy"}
_BEARISH = {"trim", "sell", "avoid_default"}


def merge_params(overrides: dict | None) -> dict:
    merged = deepcopy(DEFAULT_SIGNAL_PARAMS)
    if not overrides:
        return merged
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    if "version" not in merged or not merged.get("version"):
        merged["version"] = DEFAULT_SIGNAL_PARAMS["version"]
    return merged


def params_version(params: dict) -> str:
    payload = deepcopy(params or {})
    payload.pop("version", None)
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8]
    base = (params or {}).get("version") or DEFAULT_SIGNAL_PARAMS["version"]
    return f"{base}:{digest}"


def _bar_time(bar: dict) -> str | None:
    value = bar.get("time") or bar.get("at")
    return None if value is None else str(value)


def _bar_close(bar: dict) -> float | None:
    for key in ("close", "value", "price", "price_cents"):
        if bar.get(key) is not None:
            try:
                return float(bar[key])
            except (TypeError, ValueError):
                return None
    return None


def _bar_high(bar: dict) -> float | None:
    if bar.get("high") is not None:
        try:
            return float(bar["high"])
        except (TypeError, ValueError):
            return _bar_close(bar)
    return _bar_close(bar)


def _visible_bars(prices: list[dict] | None, now: str) -> list[dict]:
    now_dt = parse_iso(now)
    out: list[dict] = []
    for bar in prices or []:
        ts = parse_iso(_bar_time(bar))
        close = _bar_close(bar)
        if ts is None or close is None or now_dt is None:
            continue
        if ts <= now_dt:
            item = dict(bar)
            item["_ts"] = ts
            item["_close"] = close
            item["_high"] = _bar_high(bar)
            out.append(item)
    out.sort(key=lambda x: x["_ts"])
    return out


def _stale_bars(bars: list[dict], now: str, stale_after_hours: float) -> bool:
    if not bars:
        return True
    now_dt = parse_iso(now)
    if now_dt is None:
        return True
    return (now_dt - bars[-1]["_ts"]) > timedelta(hours=float(stale_after_hours))


def _confidence(*, degraded: bool, sample_size: int, min_bars: int, multi: bool) -> str:
    if degraded or sample_size < min_bars:
        return "low"
    if multi and sample_size >= min_bars:
        return "high"
    return "medium"


def _base_signal(
    *,
    signal_type: str,
    direction: str,
    subject: str,
    relation: str,
    trigger_text: str,
    metrics: dict,
    counter_evidence: list[str],
    sample_size: int,
    source_times: dict,
    risks: list[str],
    invalidation: str,
    next_review: str,
    rule_version: str,
    confidence: str,
    degraded: bool,
    degrade_reasons: list[str],
    as_of: str,
) -> dict:
    if degraded and direction not in {"observe", "trim", "avoid_default", "sell"}:
        direction = "observe"
    if degraded:
        direction = "observe"
    counters = list(counter_evidence) or ["样本或来源有限，结论可能被后续报价修正"]
    return {
        "signal_type": signal_type,
        "direction": direction,
        "subject": subject,
        "holdings_relation": relation,
        "trigger_text": trigger_text,
        "metrics": metrics,
        "counter_evidence": counters,
        "sample_size": sample_size,
        "source_times": {
            "price": source_times.get("price"),
            "history": source_times.get("history"),
            "market": source_times.get("market"),
        },
        "risks": risks,
        "invalidation": invalidation,
        "next_review": next_review,
        "rule_version": rule_version,
        "confidence": confidence,
        "degraded": degraded,
        "degrade_reasons": degrade_reasons,
        "as_of": as_of,
    }


def _percentile(close: float, low: float, high: float) -> float | None:
    if high == low:
        return None
    return (close - low) / (high - low)


def _stabilized(bars: list[dict], stabilize_bars: int, rebound: float) -> bool:
    if len(bars) < stabilize_bars + 1:
        return False
    recent = bars[-stabilize_bars:]
    not_lower = all(recent[i]["_close"] >= recent[i - 1]["_close"] for i in range(1, len(recent)))
    if not_lower and recent[-1]["_close"] >= bars[-stabilize_bars - 1]["_close"]:
        return True
    if len(bars) >= 6:
        last_mean = sum(b["_close"] for b in bars[-3:]) / 3.0
        prev_mean = sum(b["_close"] for b in bars[-6:-3]) / 3.0
        if last_mean >= prev_mean:
            return True
    window_low = min(b["_close"] for b in recent)
    if window_low > 0 and (recent[-1]["_close"] - window_low) / window_low >= rebound:
        return True
    return False


def _bids_declining(bids: list[dict] | None, now: str) -> bool:
    now_dt = parse_iso(now)
    rows = []
    for bid in bids or []:
        ts = parse_iso(bid.get("time") or bid.get("at"))
        price = bid.get("bid_price_cents")
        if ts is None or price is None or now_dt is None or ts > now_dt:
            continue
        rows.append((ts, int(price)))
    rows.sort(key=lambda x: x[0])
    if len(rows) < 2:
        return False
    return rows[-1][1] < rows[-2][1]


def signal_low_percentile(
    prices: list[dict],
    *,
    subject: str,
    relation: str,
    now: str,
    params: dict | None = None,
    bids: list[dict] | None = None,
    target_price_cents: int | None = None,
) -> dict | None:
    cfg = merge_params(params)
    p = cfg["low_percentile"]
    common = cfg["common"]
    bars = _visible_bars(prices, now)
    min_bars = int(common["min_bars"])
    if len(bars) < min_bars:
        return None
    window = int(p["window"])
    used = bars[-window:]
    closes = [b["_close"] for b in used]
    pct = _percentile(closes[-1], min(closes), max(closes))
    if pct is None or pct > float(p["threshold"]):
        return None
    if not _stabilized(bars, int(p["stabilize_bars"]), float(p["stabilize_rebound"])):
        return None

    degraded = False
    degrade_reasons: list[str] = []
    if len(bars) < window:
        degraded = True
        degrade_reasons.append("insufficient_window")
    if _stale_bars(bars, now, float(common["stale_after_hours"])):
        degraded = True
        degrade_reasons.append("stale")

    current = closes[-1]
    hit_target = False
    first_hit = False
    if target_price_cents is not None:
        target = float(target_price_cents)
        # 收盘若明显小于目标分价，按元转分；否则视为已是分
        scale = 100.0 if current < target / 5.0 else 1.0
        current_cents = current * scale
        hit_target = current_cents <= target
        if hit_target and len(bars) >= 2:
            first_hit = bars[-2]["_close"] * scale > target
        elif hit_target:
            first_hit = True

    declining = _bids_declining(bids, now)
    direction = "observe"
    if hit_target and declining:
        trigger = "首次跌至目标价，但求购价仍在下行，仅提示到价"
        counters = ["求购价仍在下行，到价不等于可成交反转"]
        risks = ["目标价触发但买盘走弱", "低分位可能继续下行"]
    else:
        trigger = (
            f"近{len(used)}根价格分位为{pct:.2%}，低于阈值{float(p['threshold']):.0%}，"
            f"且近{int(p['stabilize_bars'])}根收盘企稳，仅作观察"
        )
        counters = ["低分位企稳并不构成买入依据，后续仍可能再创新低"]
        risks = ["分位回升前仍可能继续回撤", "缺少成交活跃度数据"]

    if degraded:
        direction = "observe"
    rule_version = params_version(cfg)
    return _base_signal(
        signal_type="low_percentile_reversal",
        direction=direction,
        subject=subject,
        relation=relation,
        trigger_text=trigger,
        metrics={
            "percentile": round(pct, 6),
            "close": current,
            "window": len(used),
            "threshold": float(p["threshold"]),
            "target_hit": hit_target,
            "first_hit": first_hit,
            "bids_declining": declining,
        },
        counter_evidence=counters,
        sample_size=len(bars),
        source_times={"price": _bar_time(bars[-1]), "history": _bar_time(bars[-1]), "market": None},
        risks=risks,
        invalidation="收盘重新跌破近端低点，或分位升至阈值上方",
        next_review="下一根收盘后复核分位与求购价方向",
        rule_version=rule_version,
        confidence=_confidence(degraded=degraded, sample_size=len(bars), min_bars=min_bars, multi=False),
        degraded=degraded,
        degrade_reasons=degrade_reasons,
        as_of=now,
    )


def signal_breakout(
    prices: list[dict],
    *,
    subject: str,
    relation: str,
    now: str,
    params: dict | None = None,
    bids: list[dict] | None = None,
    target_price_cents: int | None = None,
) -> dict | None:
    del bids, target_price_cents
    cfg = merge_params(params)
    p = cfg["breakout"]
    common = cfg["common"]
    bars = _visible_bars(prices, now)
    min_bars = int(common["min_bars"])
    if len(bars) < min_bars:
        return None
    window = int(p["window"])
    persist = int(p["persist_bars"])
    if len(bars) < persist + 1:
        return None
    persist_bars = bars[-persist:]
    lookback = bars[-(window + persist) : -persist]
    if not lookback:
        return None
    prev_high = max(b["_high"] if b["_high"] is not None else b["_close"] for b in lookback)
    if prev_high <= 0:
        return None
    if not all(b["_close"] > prev_high for b in persist_bars):
        return None
    last_close = persist_bars[-1]["_close"]
    break_pct = last_close / prev_high - 1.0
    if break_pct < float(p["min_break_pct"]):
        return None

    degraded = False
    degrade_reasons: list[str] = []
    if len(lookback) < window:
        degraded = True
        degrade_reasons.append("insufficient_window")
    if _stale_bars(bars, now, float(common["stale_after_hours"])):
        degraded = True
        degrade_reasons.append("stale")

    trigger = "突破且连续收于突破位上方，持续性待复核"
    return _base_signal(
        signal_type="breakout_persistence",
        direction="observe",
        subject=subject,
        relation=relation,
        trigger_text=trigger,
        metrics={
            "close": last_close,
            "breakout_level": prev_high,
            "break_pct": round(break_pct, 6),
            "persist_bars": persist,
            "window": len(lookback),
        },
        counter_evidence=["缺少成交活跃度确认，突破后仍可能迅速回到突破位下方"],
        sample_size=len(bars),
        source_times={"price": _bar_time(bars[-1]), "history": _bar_time(bars[-1]), "market": None},
        risks=["无成交量数据", "突破持续性尚未经过更多交易日验证"],
        invalidation="随后收盘跌回突破位下方",
        next_review="下一根收盘后复核是否仍站上突破位",
        rule_version=params_version(cfg),
        confidence=_confidence(degraded=degraded, sample_size=len(bars), min_bars=min_bars, multi=False),
        degraded=degraded,
        degrade_reasons=degrade_reasons,
        as_of=now,
    )


def _series_return(bars: list[dict], window: int) -> float | None:
    if len(bars) < window + 1:
        if len(bars) < 2:
            return None
        start = bars[0]["_close"]
        end = bars[-1]["_close"]
    else:
        start = bars[-(window + 1)]["_close"]
        end = bars[-1]["_close"]
    if start == 0:
        return None
    return end / start - 1.0


def signal_relative_strength(
    asset_prices: list[dict],
    benchmark_points: list[dict],
    *,
    subject: str,
    relation: str,
    now: str,
    params: dict | None = None,
    bids: list[dict] | None = None,
    target_price_cents: int | None = None,
) -> dict | None:
    del bids, target_price_cents
    cfg = merge_params(params)
    p = cfg["relative_strength"]
    common = cfg["common"]
    bars = _visible_bars(asset_prices, now)
    bench = _visible_bars(benchmark_points, now)
    min_bars = int(common["min_bars"])
    window = int(p["window"])
    if len(bars) < min_bars:
        return None
    if len(bench) < 2:
        return None
    asset_ret = _series_return(bars, window)
    bench_ret = _series_return(bench, window)
    if asset_ret is None or bench_ret is None:
        return None
    diff = asset_ret - bench_ret
    threshold = float(p["strong_threshold"])
    if abs(diff) < threshold:
        return None

    degraded = False
    degrade_reasons: list[str] = []
    if len(bars) < window + 1 or len(bench) < window + 1:
        degraded = True
        degrade_reasons.append("insufficient_window")
    if _stale_bars(bars, now, float(common["stale_after_hours"])) or _stale_bars(
        bench, now, float(common["stale_after_hours"])
    ):
        degraded = True
        degrade_reasons.append("stale")

    strong = diff >= threshold
    if strong:
        direction = "hold" if relation == "holding" else "observe"
        trigger = f"近{window}日相对大盘收益差为{diff:.2%}，强于阈值{threshold:.0%}"
        counters = ["相对强势可能来自大盘更弱，并不保证后续继续领先"]
    else:
        direction = "trim" if relation == "holding" else "avoid_default"
        trigger = f"近{window}日相对大盘收益差为{diff:.2%}，弱于阈值{-threshold:.0%}"
        counters = ["相对弱势可能是短期波动，并不等于基本面恶化"]
    if degraded:
        direction = "observe"

    return _base_signal(
        signal_type="relative_strength",
        direction=direction,
        subject=subject,
        relation=relation,
        trigger_text=trigger,
        metrics={
            "asset_return": round(asset_ret, 6),
            "benchmark_return": round(bench_ret, 6),
            "excess": round(diff, 6),
            "window": window,
            "threshold": threshold,
        },
        counter_evidence=counters,
        sample_size=min(len(bars), len(bench)),
        source_times={
            "price": _bar_time(bars[-1]),
            "history": _bar_time(bars[-1]),
            "market": _bar_time(bench[-1]),
        },
        risks=["相对强弱依赖大盘样本对齐", "窗口不足时结论不稳定"],
        invalidation="收益差回到阈值区间内",
        next_review="下一交易日收盘后复核相对收益差",
        rule_version=params_version(cfg),
        confidence=_confidence(
            degraded=degraded,
            sample_size=min(len(bars), len(bench)),
            min_bars=min_bars,
            multi=len(bench) >= min_bars,
        ),
        degraded=degraded,
        degrade_reasons=degrade_reasons,
        as_of=now,
    )


def _quote_stamp(quote: dict) -> tuple[Any, str | None]:
    fetched_raw = quote.get("fetched_at")
    update_raw = quote.get("update_time")
    fetched_dt = parse_iso(fetched_raw)
    update_dt = parse_iso(update_raw)
    if fetched_dt is None and update_dt is None:
        return None, None
    if fetched_dt is None:
        return update_dt, None if update_raw is None else str(update_raw)
    if update_dt is None:
        return fetched_dt, None if fetched_raw is None else str(fetched_raw)
    if update_dt >= fetched_dt:
        return update_dt, str(update_raw)
    return fetched_dt, str(fetched_raw)


def _quote_fresh(quote: dict, now: str, stale_after_hours: float) -> bool:
    now_dt = parse_iso(now)
    latest, _stamp = _quote_stamp(quote)
    if latest is None or now_dt is None:
        return False
    if latest > now_dt:
        return False
    return (now_dt - latest) <= timedelta(hours=float(stale_after_hours))


def _optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _quote_cents(quote: dict, yuan_key: str, cents_key: str) -> int | None:
    if quote.get(cents_key) is not None:
        try:
            return int(quote[cents_key])
        except (TypeError, ValueError):
            return None
    return yuan_to_cents(quote.get(yuan_key))


def _fee_rate(fee_rates: dict | None, platform: str) -> Decimal | None:
    if not fee_rates or platform not in fee_rates or fee_rates[platform] is None:
        return None
    try:
        rate = Decimal(str(fee_rates[platform]))
    except (InvalidOperation, ValueError):
        return None
    if rate < 0:
        return None
    return rate


def signal_cross_platform_spread(
    quotes: list[dict],
    *,
    subject: str,
    relation: str,
    now: str,
    params: dict | None = None,
    fee_rates: dict | None = None,
    bids: list[dict] | None = None,
    target_price_cents: int | None = None,
) -> dict | None:
    del bids, target_price_cents
    cfg = merge_params(params)
    common = cfg["common"]
    min_spread = float(cfg["spread"]["min_net_spread"])
    stale_after = float(common["stale_after_hours"])

    now_dt = parse_iso(now)
    latest_by_platform: dict[str, dict] = {}
    for raw in quotes or []:
        platform, _raw_p = normalize_platform(raw.get("platform") or raw.get("raw_platform"))
        if platform not in PLATFORM_KEYS:
            continue
        currency = str(raw.get("currency") or "UNKNOWN").upper()
        if currency != "CNY":
            continue
        ts, stamp = _quote_stamp(raw)
        if ts is not None and now_dt is not None and ts > now_dt:
            continue
        prev = latest_by_platform.get(platform)
        if prev is None:
            latest_by_platform[platform] = {
                "raw": raw,
                "ts": ts,
                "stamp": stamp,
                "platform": platform,
            }
            continue
        prev_ts = prev["ts"]
        if ts is None:
            continue
        if prev_ts is None or ts >= prev_ts:
            latest_by_platform[platform] = {
                "raw": raw,
                "ts": ts,
                "stamp": stamp,
                "platform": platform,
            }

    asks: list[dict] = []
    bid_rows: list[dict] = []
    latest_quote_time = None
    latest_quote_dt = None
    stale_any = False
    for item in latest_by_platform.values():
        raw = item["raw"]
        platform = item["platform"]
        fresh = _quote_fresh(raw, now, stale_after)
        if not fresh:
            stale_any = True
            continue
        ts = item["ts"]
        stamp = item["stamp"]
        if ts is not None and (latest_quote_dt is None or ts > latest_quote_dt):
            latest_quote_dt = ts
            latest_quote_time = stamp
        sell = _quote_cents(raw, "sell_price", "sell_price_cents")
        bid = _quote_cents(raw, "bid_price", "bid_price_cents")
        if sell is not None and sell > 0:
            asks.append({"platform": platform, "sell": sell, "quote": raw})
        if bid is not None and bid > 0:
            bid_rows.append(
                {
                    "platform": platform,
                    "bid": bid,
                    "bid_count": raw.get("bid_count"),
                    "quote": raw,
                }
            )
    if not asks or not bid_rows:
        return None
    best_ask = min(asks, key=lambda x: (x["sell"], x["platform"]))
    other_bids = [b for b in bid_rows if b["platform"] != best_ask["platform"]]
    if not other_bids:
        return None
    best_bid = max(other_bids, key=lambda x: (x["bid"], x["platform"]))

    rate = _fee_rate(fee_rates, best_bid["platform"])
    fee_known = rate is not None
    bid_count = _optional_int(best_bid["bid_count"])
    depth_known = bid_count is not None and bid_count > 0
    bid_net = Decimal(best_bid["bid"])
    if fee_known:
        bid_net = (bid_net * (Decimal(1) - rate)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    ask = Decimal(best_ask["sell"])
    if ask <= 0:
        return None
    net_spread = float((bid_net - ask) / ask)
    if net_spread < min_spread:
        return None

    degraded = False
    degrade_reasons: list[str] = []
    risks = ["跨平台价差受锁定、到账时间和深度影响，并非确定利润"]
    fee_label = "扣费后" if fee_known else "税费前"
    sell_count = _optional_int(best_ask["quote"].get("sell_count"))
    if sell_count is None or sell_count <= 0:
        risks.append("在售数量未知或不足")
    if not fee_known:
        degraded = True
        degrade_reasons.append("fee_unknown")
        risks.append("手续费未知")
    if not depth_known:
        degraded = True
        degrade_reasons.append("depth_unknown")
        risks.append("求购深度未知")
    if stale_any:
        degraded = True
        degrade_reasons.append("stale")
        risks.append("部分报价已陈旧")
    if relation == "holding":
        risks.append("持仓若不可交易则无法按该价差执行")

    pct_text = f"{net_spread:.2%}"
    trigger = f"{fee_label}理论价差 {pct_text}，非确定利润"
    if not fee_known:
        trigger = f"税费前理论价差 {pct_text}，非确定利润"

    return _base_signal(
        signal_type="cross_platform_spread",
        direction="observe",
        subject=subject,
        relation=relation,
        trigger_text=trigger,
        metrics={
            "ask_platform": best_ask["platform"],
            "bid_platform": best_bid["platform"],
            "ask_cents": int(best_ask["sell"]),
            "bid_cents": int(best_bid["bid"]),
            "net_bid_cents": int(bid_net),
            "net_spread": round(net_spread, 6),
            "fee_basis": fee_label,
            "min_net_spread": min_spread,
        },
        counter_evidence=["即使价差达到阈值，锁定、深度不足或费用变化都可能使价差消失"],
        sample_size=len(asks) + len(bid_rows),
        source_times={"price": latest_quote_time, "history": None, "market": None},
        risks=risks,
        invalidation="有效买价回落或在售价上升导致净价差低于阈值",
        next_review="下次报价刷新后复核费用、深度与锁定状态",
        rule_version=params_version(cfg),
        confidence=_confidence(
            degraded=degraded,
            sample_size=len(asks),
            min_bars=1,
            multi=len({a['platform'] for a in asks}) >= 2,
        ),
        degraded=degraded,
        degrade_reasons=degrade_reasons,
        as_of=now,
    )


_SPREAD_INELIGIBLE_REASONS = frozenset({"fee_unknown", "depth_unknown", "stale"})


def spread_eligible(sig: dict | None) -> bool:
    """Discover spread filter: valid, non-degraded cross-platform spread only."""
    if not isinstance(sig, dict):
        return False
    if sig.get("signal_type") != "cross_platform_spread":
        return False
    if bool(sig.get("degraded")):
        return False
    reasons = sig.get("degrade_reasons") or []
    if any(reason in _SPREAD_INELIGIBLE_REASONS for reason in reasons):
        return False
    metrics = sig.get("metrics") or {}
    try:
        net_spread = float(metrics["net_spread"])
        min_net_spread = float(metrics["min_net_spread"])
    except (KeyError, TypeError, ValueError):
        return False
    return net_spread >= min_net_spread


def evaluate_item(
    subject: str,
    relation: str,
    *,
    prices: list[dict] | None = None,
    benchmark_prices: list[dict] | None = None,
    quotes: list[dict] | None = None,
    bids: list[dict] | None = None,
    target_price_cents: int | None = None,
    now: str,
    params: dict | None = None,
    fee_rates: dict | None = None,
) -> list[dict]:
    out: list[dict] = []
    low = signal_low_percentile(
        prices or [],
        subject=subject,
        relation=relation,
        now=now,
        params=params,
        bids=bids,
        target_price_cents=target_price_cents,
    )
    if low:
        out.append(low)
    brk = signal_breakout(
        prices or [],
        subject=subject,
        relation=relation,
        now=now,
        params=params,
    )
    if brk:
        out.append(brk)
    if benchmark_prices is not None:
        rel = signal_relative_strength(
            prices or [],
            benchmark_prices,
            subject=subject,
            relation=relation,
            now=now,
            params=params,
        )
        if rel:
            out.append(rel)
    if quotes is not None:
        spr = signal_cross_platform_spread(
            quotes,
            subject=subject,
            relation=relation,
            now=now,
            params=params,
            fee_rates=fee_rates,
        )
        if spr:
            out.append(spr)
    return out


def evaluate_all(items: list[dict], *, now: str, params: dict | None = None, fee_rates: dict | None = None) -> list[dict]:
    signals: list[dict] = []
    for item in items or []:
        signals.extend(
            evaluate_item(
                item.get("subject") or item.get("market_hash_name") or "",
                item.get("relation") or item.get("holdings_relation") or "discovered",
                prices=item.get("prices"),
                benchmark_prices=item.get("benchmark_prices"),
                quotes=item.get("quotes"),
                bids=item.get("bids"),
                target_price_cents=item.get("target_price_cents"),
                now=now,
                params=params,
                fee_rates=fee_rates,
            )
        )
    return resolve_conflicts(signals)


def resolve_conflicts(signals: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for sig in signals or []:
        grouped.setdefault(str(sig.get("subject") or ""), []).append(sig)
    resolved: list[dict] = []
    for _subject, group in grouped.items():
        directions = {str(s.get("direction")) for s in group}
        degraded = any(bool(s.get("degraded")) for s in group)
        bullish = bool(directions & _BULLISH)
        bearish = bool(directions & _BEARISH)
        conflict = bullish and bearish
        if degraded or conflict:
            summary = "observe"
        elif len(directions) == 1:
            summary = next(iter(directions))
        elif directions <= {"observe"}:
            summary = "observe"
        else:
            summary = "observe" if "observe" in directions else next(iter(directions))
        for sig in group:
            item = dict(sig)
            item["direction_summary"] = summary
            counters = list(item.get("counter_evidence") or [])
            if conflict:
                note = "同品种同时出现看多与风险降级信号，综合方向降为观察"
                if note not in counters:
                    counters.append(note)
            if degraded and "存在降级信号，综合方向不超过观察" not in counters:
                counters.append("存在降级信号，综合方向不超过观察")
            item["counter_evidence"] = counters
            resolved.append(item)
    return resolved
