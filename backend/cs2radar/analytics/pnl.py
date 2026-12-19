"""持仓损益归因、成本/跟踪基准与大盘对齐。纯函数，无 I/O。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, TypedDict

from cs2radar.analytics.valuation import parse_iso

CN_TZ = timezone(timedelta(hours=8))
RANGE_SECONDS = {
    "1d": 86400,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "90d": 90 * 86400,
    "all": None,
}


class DayReturn(TypedDict):
    business_date: str
    market_change_cents: int | None
    inflow_cents: int
    outflow_cents: int
    start_value_cents: int | None
    end_value_cents: int | None
    market_return: float | None
    benchmark_return: float | None
    excess_return: float | None
    flow_adjusted: bool
    reasons: list[str]
    cost_known_cents: int
    cost_unknown_market_value_cents: int
    cost_coverage: float
    tracking_pnl_cents: int | None
    tracking_base_coverage: float


def business_date_of(iso_utc: str) -> str:
    dt = parse_iso(iso_utc)
    if dt is None:
        raise ValueError("iso_utc must be an ISO-8601 timestamp")
    local = dt.astimezone(CN_TZ)
    return local.date().isoformat()


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _positions_value(positions: list[dict] | None) -> tuple[int | None, dict[str, int]]:
    prices: dict[str, int] = {}
    if not positions:
        return None, prices
    total = 0
    any_price = False
    missing = False
    for pos in positions:
        item_id = str(pos.get("item_id") or pos.get("market_hash_name") or "")
        price = pos.get("price_cents")
        qty = int(pos.get("quantity") or 0)
        if price is None:
            missing = True
            continue
        any_price = True
        price_i = int(price)
        prices[item_id] = price_i
        if pos.get("market_hash_name"):
            prices[str(pos["market_hash_name"])] = price_i
        total += qty * price_i
    if not any_price:
        return None, prices
    if missing:
        return total, prices
    return total, prices


def _segment_value(seg: dict) -> tuple[int | None, dict[str, int]]:
    if seg.get("market_value_cents") is not None:
        value = int(seg["market_value_cents"])
        _, prices = _positions_value(seg.get("positions"))
        return value, prices
    return _positions_value(seg.get("positions"))


def _flow_price(
    flow: dict,
    *,
    prev_prices: dict[str, int],
    next_prices: dict[str, int],
) -> int | None:
    if flow.get("price_cents") is not None:
        return int(flow["price_cents"])
    keys = [
        str(flow.get("item_id") or ""),
        str(flow.get("market_hash_name") or ""),
    ]
    for key in keys:
        if key and key in next_prices:
            return next_prices[key]
        if key and key in prev_prices:
            return prev_prices[key]
    return None


def _collect_flows(segments: list[dict], flows: list[dict] | None) -> list[dict]:
    collected: list[dict] = []
    for flow in flows or []:
        collected.append(dict(flow))
    for seg in segments:
        at = seg.get("at")
        for flow in seg.get("flows") or []:
            item = dict(flow)
            item.setdefault("at", at)
            collected.append(item)
    return collected


def _index_at(points: list[tuple[datetime, float]], at: datetime) -> float | None:
    chosen: float | None = None
    for ts, idx in points:
        if ts <= at:
            chosen = idx
        else:
            break
    return chosen


def compute_day_pnl(
    segments: list[dict],
    flows: list[dict],
    *,
    business_date: str,
    benchmark: list[dict] | None = None,
    sample_insufficient: bool = False,
) -> DayReturn:
    reasons: list[str] = []
    segs = sorted(list(segments or []), key=lambda s: parse_iso(s.get("at")) or datetime.min.replace(tzinfo=timezone.utc))
    all_flows = _collect_flows(segs, flows)

    empty: DayReturn = {
        "business_date": business_date,
        "market_change_cents": None,
        "inflow_cents": 0,
        "outflow_cents": 0,
        "start_value_cents": None,
        "end_value_cents": None,
        "market_return": None,
        "benchmark_return": None,
        "excess_return": None,
        "flow_adjusted": False,
        "reasons": [],
        "cost_known_cents": 0,
        "cost_unknown_market_value_cents": 0,
        "cost_coverage": 0.0,
        "tracking_pnl_cents": None,
        "tracking_base_coverage": 0.0,
    }

    if not segs:
        empty["reasons"] = ["no_baseline"] + (["flow_without_segment"] if all_flows else [])
        if sample_insufficient:
            empty["reasons"].append("insufficient_samples")
        if not benchmark:
            empty["reasons"].append("no_benchmark")
        empty["reasons"] = _dedupe(empty["reasons"])
        return empty

    parsed_segs: list[dict] = []
    for seg in segs:
        at = parse_iso(seg.get("at"))
        value, prices = _segment_value(seg)
        parsed_segs.append({"at": at, "raw_at": seg.get("at"), "value": value, "prices": prices, "seg": seg})

    start_value = parsed_segs[0]["value"]
    end_value = parsed_segs[-1]["value"]
    if start_value is None:
        reasons.append("no_baseline")

    inflow = 0
    outflow = 0
    market_change = 0
    market_change_known = start_value is not None
    returns: list[float] = []
    bench_returns: list[float] = []
    any_flow = bool(all_flows)
    flow_priced = True
    used_zero = False

    bench_points: list[tuple[datetime, float]] = []
    if benchmark:
        for pt in benchmark:
            ts = parse_iso(pt.get("at") or pt.get("time"))
            idx = pt.get("index", pt.get("value", pt.get("close")))
            if ts is None or idx is None:
                continue
            bench_points.append((ts, float(idx)))
        bench_points.sort(key=lambda x: x[0])

    assigned_flow_ids: set[int] = set()

    def flows_for_interval(start_at: datetime | None, end_at: datetime | None, is_last: bool) -> list[dict]:
        picked: list[dict] = []
        for i, flow in enumerate(all_flows):
            if i in assigned_flow_ids:
                continue
            fat = parse_iso(flow.get("at"))
            if fat is None:
                if is_last:
                    assigned_flow_ids.add(i)
                    picked.append(flow)
                continue
            if start_at is None or end_at is None:
                continue
            if start_at < fat <= end_at or (is_last and fat > end_at):
                assigned_flow_ids.add(i)
                picked.append(flow)
            elif fat == start_at and start_at == parsed_segs[0]["at"] and fat <= end_at:
                # 日初快照之后立刻发生的流，归入第一段末端之前的区间末端
                if fat == end_at:
                    assigned_flow_ids.add(i)
                    picked.append(flow)
        return picked

    if len(parsed_segs) == 1:
        only = parsed_segs[0]
        interval_flows = flows_for_interval(only["at"], only["at"], True)
        for flow in interval_flows:
            price = _flow_price(flow, prev_prices=only["prices"], next_prices=only["prices"])
            qty = int(flow.get("quantity") or 0)
            if price is None:
                flow_priced = False
                reasons.append("flow_without_price")
                continue
            value = qty * price
            if str(flow.get("type")) == "out":
                outflow += value
            else:
                inflow += value
        if only["value"] == 0:
            reasons.append("zero_denominator")
            used_zero = True
        market_change_cents = 0 if only["value"] is not None else None
        market_return = None if sample_insufficient or only["value"] in (None, 0) else 0.0
        if sample_insufficient:
            reasons.append("insufficient_samples")
            market_return = None
    else:
        for i in range(len(parsed_segs) - 1):
            left = parsed_segs[i]
            right = parsed_segs[i + 1]
            is_last = i == len(parsed_segs) - 2
            interval_flows = flows_for_interval(left["at"], right["at"], is_last)
            in_v = 0
            out_v = 0
            for flow in interval_flows:
                price = _flow_price(flow, prev_prices=left["prices"], next_prices=right["prices"])
                qty = int(flow.get("quantity") or 0)
                if price is None:
                    flow_priced = False
                    reasons.append("flow_without_price")
                    continue
                value = qty * price
                if str(flow.get("type")) == "out":
                    out_v += value
                    outflow += value
                else:
                    in_v += value
                    inflow += value
            if left["value"] is None or right["value"] is None:
                market_change_known = False
                reasons.append("no_baseline")
                continue
            end_before_flows = right["value"] - in_v + out_v
            delta = end_before_flows - left["value"]
            market_change += delta
            v_start = left["value"]
            if v_start == 0:
                reasons.append("zero_denominator")
                used_zero = True
            elif v_start > 0:
                returns.append(delta / v_start)
            if bench_points and left["at"] and right["at"]:
                b0 = _index_at(bench_points, left["at"])
                b1 = _index_at(bench_points, right["at"])
                if b0 is None or b1 is None or b0 == 0:
                    reasons.append("no_baseline")
                else:
                    bench_returns.append(b1 / b0 - 1.0)
        market_change_cents = market_change if market_change_known else None
        if sample_insufficient:
            reasons.append("insufficient_samples")
            market_return = None
        elif not returns:
            market_return = None
            if used_zero:
                reasons.append("zero_denominator")
            elif start_value is None:
                reasons.append("no_baseline")
        else:
            acc = 1.0
            for r in returns:
                acc *= 1.0 + r
            market_return = acc - 1.0

    leftover = [all_flows[i] for i in range(len(all_flows)) if i not in assigned_flow_ids]
    if leftover:
        reasons.append("flow_without_segment")
        for flow in leftover:
            price = flow.get("price_cents")
            qty = int(flow.get("quantity") or 0)
            if price is None:
                flow_priced = False
                reasons.append("flow_without_price")
                continue
            value = qty * int(price)
            if str(flow.get("type")) == "out":
                outflow += value
            else:
                inflow += value

    benchmark_return: float | None
    if not benchmark:
        benchmark_return = None
        reasons.append("no_benchmark")
    elif not bench_returns:
        benchmark_return = None
        reasons.append("no_baseline")
    else:
        acc_b = 1.0
        for r in bench_returns:
            acc_b *= 1.0 + r
        benchmark_return = acc_b - 1.0

    excess = None
    if market_return is not None and benchmark_return is not None:
        excess = market_return - benchmark_return

    flow_adjusted = bool(
        any_flow
        and flow_priced
        and len(parsed_segs) >= 1
        and "flow_without_segment" not in reasons
        and "flow_without_price" not in reasons
    )

    return {
        "business_date": business_date,
        "market_change_cents": market_change_cents if len(parsed_segs) != 1 else (0 if start_value is not None else None),
        "inflow_cents": inflow,
        "outflow_cents": outflow,
        "start_value_cents": start_value,
        "end_value_cents": end_value,
        "market_return": market_return,
        "benchmark_return": benchmark_return,
        "excess_return": excess,
        "flow_adjusted": flow_adjusted,
        "reasons": _dedupe(reasons),
        "cost_known_cents": 0,
        "cost_unknown_market_value_cents": 0,
        "cost_coverage": 0.0,
        "tracking_pnl_cents": None,
        "tracking_base_coverage": 0.0,
    }


def compute_cost_and_tracking(
    holdings: list[dict],
    valuations: dict[str, Any],
    *,
    now: str,
) -> dict:
    del now
    items: dict[str, dict] = {}
    cost_known = 0
    cost_unknown_mv = 0
    priced_mv = 0
    known_cost_mv = 0
    tracking_pnl = 0
    tracking_any = False
    tracking_base_mv = 0
    floating = 0
    floating_any = False

    for holding in holdings or []:
        item_id = str(holding.get("item_id") or "")
        name = str(holding.get("market_hash_name") or "")
        qty = int(holding.get("quantity") or 0)
        val = (valuations or {}).get(name) or {}
        median = val.get("median_sell_price_cents")
        market_value = None if median is None else int(median) * qty
        acquired = holding.get("acquired_price_cents")
        cost_known_flag = acquired is not None
        pnl = None
        if cost_known_flag and market_value is not None:
            pnl = market_value - int(acquired) * qty
            floating += pnl
            floating_any = True
            cost_known += int(acquired) * qty
            known_cost_mv += market_value
        elif (not cost_known_flag) and market_value is not None:
            cost_unknown_mv += market_value
        if market_value is not None:
            priced_mv += market_value

        tracking_base = holding.get("tracking_base_price_cents")
        t_pnl = None
        t_pct = None
        if tracking_base is not None and median is not None:
            t_pnl = (int(median) - int(tracking_base)) * qty
            tracking_pnl += t_pnl
            tracking_any = True
            if market_value is not None:
                tracking_base_mv += market_value
            if int(tracking_base) != 0:
                t_pct = (int(median) - int(tracking_base)) / int(tracking_base)
        items[item_id] = {
            "market_value_cents": market_value,
            "pnl_cents": pnl,
            "cost_known": cost_known_flag,
            "tracking_pnl_cents": t_pnl,
            "tracking_pct": t_pct,
        }

    cost_coverage = 0.0 if priced_mv <= 0 else known_cost_mv / priced_mv
    tracking_coverage = 0.0 if priced_mv <= 0 else tracking_base_mv / priced_mv
    return {
        "cost_known_cents": cost_known,
        "cost_unknown_market_value_cents": cost_unknown_mv,
        "cost_coverage": float(cost_coverage),
        "floating_pnl_cents": floating if floating_any else None,
        "tracking_pnl_cents": tracking_pnl if tracking_any else None,
        "tracking_base_coverage": float(tracking_coverage),
        "items": items,
    }


def _point_time(pt: dict) -> datetime | None:
    return parse_iso(pt.get("at") or pt.get("time"))


def _point_value(pt: dict) -> float | None:
    for key in ("market_value_cents", "value", "index", "close", "portfolio_value_cents"):
        if pt.get(key) is not None:
            return float(pt[key])
    return None


def _filter_range(
    points: list[dict],
    *,
    start: str | None,
    range_key: str,
) -> list[tuple[datetime, float, str]]:
    parsed: list[tuple[datetime, float, str]] = []
    for pt in points or []:
        ts = _point_time(pt)
        val = _point_value(pt)
        raw = str(pt.get("at") or pt.get("time") or "")
        if ts is None or val is None:
            continue
        parsed.append((ts, val, raw))
    parsed.sort(key=lambda x: x[0])
    if not parsed:
        return []
    start_dt = parse_iso(start) if start else None
    end_dt = parsed[-1][0]
    seconds = RANGE_SECONDS.get(range_key, RANGE_SECONDS["7d"])
    if start_dt is None and seconds is not None:
        start_dt = end_dt - timedelta(seconds=seconds)
    out = []
    for ts, val, raw in parsed:
        if start_dt is not None and ts < start_dt:
            continue
        out.append((ts, val, raw))
    return out


def _nearest(
    series: list[tuple[datetime, float, str]],
    at: datetime,
    *,
    max_delta: timedelta,
) -> float | None:
    best = None
    best_delta = None
    for ts, val, _raw in series:
        delta = abs(ts - at)
        if best_delta is None or delta < best_delta:
            best_delta = delta
            best = val
    if best is None or best_delta is None or best_delta > max_delta:
        return None
    return best


def benchmark_series(
    benchmark_points: list[dict],
    portfolio_points: list[dict],
    *,
    start: str | None = None,
    range_key: str = "7d",
) -> dict:
    port = _filter_range(portfolio_points, start=start, range_key=range_key)
    bench = _filter_range(benchmark_points, start=start, range_key=range_key)
    if len(port) < 2 or len(bench) < 2:
        return {"range": range_key, "series": [], "gaps": True}

    stamps: dict[datetime, str] = {}
    for ts, _v, raw in port + bench:
        stamps.setdefault(ts, raw)
    ordered = sorted(stamps)
    p0 = port[0][1]
    b0 = bench[0][1]
    series = []
    gaps = False
    max_delta = timedelta(hours=12)
    for ts in ordered:
        pv = _nearest(port, ts, max_delta=max_delta)
        bv = _nearest(bench, ts, max_delta=max_delta)
        # 同日对齐兜底
        if pv is None:
            day = ts.astimezone(CN_TZ).date()
            same = [val for t, val, _ in port if t.astimezone(CN_TZ).date() == day]
            pv = same[-1] if same else None
        if bv is None:
            day = ts.astimezone(CN_TZ).date()
            same = [val for t, val, _ in bench if t.astimezone(CN_TZ).date() == day]
            bv = same[-1] if same else None
        pr = None if pv is None or p0 == 0 else pv / p0 - 1.0
        br = None if bv is None or b0 == 0 else bv / b0 - 1.0
        if pr is None or br is None:
            gaps = True
        series.append(
            {
                "at": stamps[ts],
                "portfolio_return": pr,
                "benchmark_return": br,
            }
        )
    return {"range": range_key, "series": series, "gaps": gaps}


def _flow_kind(flow: dict) -> str | None:
    raw = str(flow.get("type") or flow.get("event_type") or "").strip().lower()
    if raw in ("in", "added", "inflow"):
        return "in"
    if raw in ("out", "removed", "outflow"):
        return "out"
    return None


def _snapshot_prices(seg: dict) -> dict[str, int]:
    _, prices = _positions_value(seg.get("positions"))
    return prices


def _snapshot_market_value(seg: dict) -> int | None:
    if seg.get("market_value_cents") is not None:
        return int(seg["market_value_cents"])
    if seg.get("portfolio_value_cents") is not None:
        return int(seg["portfolio_value_cents"])
    if seg.get("value") is not None:
        return int(seg["value"])
    positions = seg.get("positions")
    if not positions:
        return None
    missing = False
    any_price = False
    total = 0
    for pos in positions:
        price = pos.get("price_cents")
        qty = int(pos.get("quantity") or 0)
        if price is None:
            missing = True
            continue
        any_price = True
        total += qty * int(price)
    if missing or not any_price:
        return None
    return total


def _parse_snapshots(snapshots: list[dict] | None) -> list[dict]:
    parsed: list[dict] = []
    for snap in snapshots or []:
        ts = parse_iso(snap.get("at") or snap.get("time"))
        if ts is None:
            continue
        raw = str(snap.get("at") or snap.get("time") or "")
        parsed.append(
            {
                "at": ts,
                "raw_at": raw,
                "value": _snapshot_market_value(snap),
                "prices": _snapshot_prices(snap),
                "snap": snap,
            }
        )
    parsed.sort(key=lambda row: row["at"])
    deduped: list[dict] = []
    for row in parsed:
        if deduped and deduped[-1]["at"] == row["at"]:
            deduped[-1] = row
        else:
            deduped.append(row)
    return deduped


def _collect_series_flows(snapshots: list[dict], flows: list[dict] | None) -> list[dict]:
    collected: list[dict] = []
    for flow in flows or []:
        collected.append(dict(flow))
    for snap in snapshots or []:
        at = snap.get("at") or snap.get("time")
        for flow in snap.get("flows") or []:
            item = dict(flow)
            item.setdefault("at", at)
            collected.append(item)
    return collected


def _price_at_or_before(
    flow: dict,
    snapshots: list[dict],
    *,
    flow_at: datetime | None,
) -> int | None:
    if flow.get("price_cents") is not None:
        return int(flow["price_cents"])
    if flow_at is None:
        return None
    keys = [
        str(flow.get("item_id") or ""),
        str(flow.get("market_hash_name") or ""),
    ]
    for snap in reversed(snapshots):
        if snap["at"] > flow_at:
            continue
        prices = snap["prices"]
        for key in keys:
            if key and key in prices:
                return prices[key]
    return None


def _parse_benchmark_points(benchmark_points: list[dict] | None) -> list[tuple[datetime, float]]:
    points: list[tuple[datetime, float]] = []
    for pt in benchmark_points or []:
        ts = _point_time(pt)
        val = _point_value(pt)
        if ts is None or val is None:
            continue
        points.append((ts, float(val)))
    points.sort(key=lambda item: item[0])
    return points


def _index_at_or_before(points: list[tuple[datetime, float]], at: datetime) -> float | None:
    chosen: float | None = None
    for ts, idx in points:
        if ts <= at:
            chosen = idx
        else:
            break
    return chosen


def _window_bounds(
    parsed: list[dict],
    *,
    range_key: str,
    start: str | None,
    end: str | None = None,
) -> tuple[datetime | None, datetime | None]:
    if not parsed:
        return None, None
    end_dt = parse_iso(end) if end else parsed[-1]["at"]
    start_dt = parse_iso(start) if start else None
    seconds = RANGE_SECONDS.get(range_key, RANGE_SECONDS["7d"])
    if start_dt is None and seconds is not None and end_dt is not None:
        start_dt = end_dt - timedelta(seconds=seconds)
    return start_dt, end_dt


def _empty_flow_series(range_key: str, reasons: list[str]) -> dict:
    return {
        "range": range_key,
        "series": [],
        "gaps": True,
        "total_portfolio_return": None,
        "total_benchmark_return": None,
        "market_change_cents": None,
        "inflow_cents": 0,
        "outflow_cents": 0,
        "reasons": _dedupe(reasons),
    }


def flow_adjusted_return(
    snapshots: list[dict],
    flows: list[dict],
    *,
    start: str | None = None,
    end: str | None = None,
) -> dict:
    result = flow_adjusted_series(
        snapshots,
        flows,
        [],
        range_key="all",
        start=start,
        end=end,
    )
    port_gaps = (not result["series"]) or any(pt["portfolio_return"] is None for pt in result["series"])
    reasons = [r for r in result["reasons"] if r != "no_benchmark"]
    return {
        "total_portfolio_return": result["total_portfolio_return"],
        "market_change_cents": result["market_change_cents"],
        "inflow_cents": result["inflow_cents"],
        "outflow_cents": result["outflow_cents"],
        "reasons": reasons,
        "gaps": port_gaps,
        "series": result["series"],
    }


def flow_adjusted_series(
    snapshots: list[dict],
    flows: list[dict],
    benchmark_points: list[dict],
    *,
    range_key: str = "7d",
    start: str | None = None,
    end: str | None = None,
) -> dict:
    """Time-weighted, flow-adjusted portfolio vs benchmark series.

    Segment return uses r = (V1 - V0 - inflow + outflow) / V0.
    Flow prices never look ahead of the event timestamp.
    Benchmark values use the latest index at or before each point.
    """
    range_key = range_key if range_key in RANGE_SECONDS else "7d"
    parsed_all = _parse_snapshots(snapshots)
    if not parsed_all:
        return _empty_flow_series(range_key, ["missing_price"])

    start_dt, end_dt = _window_bounds(parsed_all, range_key=range_key, start=start, end=end)
    window = [
        row
        for row in parsed_all
        if (start_dt is None or row["at"] >= start_dt) and (end_dt is None or row["at"] <= end_dt)
    ]
    if not window:
        return _empty_flow_series(range_key, ["missing_price"])

    all_flows = _collect_series_flows(snapshots, flows)
    bench_points = _parse_benchmark_points(benchmark_points)
    reasons: list[str] = []
    gaps = False

    first = window[0]
    point_state: dict[datetime, dict] = {}
    cum_in = 0
    cum_out = 0
    market_change = 0
    market_known = first["value"] is not None
    acc = 1.0
    chain_ok = first["value"] is not None
    restart_next = False
    if first["value"] is None:
        reasons.append("missing_price")
        gaps = True
        chain_ok = False

    first_return = 0.0 if first["value"] is not None else None
    point_state[first["at"]] = {
        "raw_at": first["raw_at"],
        "portfolio_return": first_return,
        "portfolio_value_cents": first["value"],
        "net_flow_cents": 0,
        "flow_in_cents": 0,
        "flow_out_cents": 0,
        "linked_snapshot": True,
    }

    assigned: set[int] = set()
    for i in range(len(window) - 1):
        left = window[i]
        right = window[i + 1]
        in_v = 0
        out_v = 0
        segment_unpriced = False
        for fi, flow in enumerate(all_flows):
            if fi in assigned:
                continue
            fat = parse_iso(flow.get("at"))
            if fat is None:
                continue
            if not (left["at"] < fat <= right["at"]):
                continue
            assigned.add(fi)
            kind = _flow_kind(flow)
            if kind is None:
                continue
            qty = int(flow.get("quantity") or 0)
            price = _price_at_or_before(flow, parsed_all, flow_at=fat)
            if price is None:
                segment_unpriced = True
                reasons.append("flow_without_price")
                continue
            value = qty * price
            if kind == "out":
                out_v += value
            else:
                in_v += value

        cum_in += in_v
        cum_out += out_v
        net = in_v - out_v
        seg_return: float | None
        if left["value"] is None or right["value"] is None:
            reasons.append("missing_price")
            market_known = False
            seg_return = None
            chain_ok = False
        elif segment_unpriced:
            market_known = False
            seg_return = None
            chain_ok = False
        else:
            delta_v = right["value"] - left["value"]
            seg_market = delta_v - in_v + out_v
            market_change += seg_market
            if left["value"] == 0:
                reasons.append("zero_denominator")
                seg_return = None
                restart_next = True
            else:
                seg_return = (delta_v - net) / left["value"]

        if seg_return is None:
            port_ret = None
            gaps = True
            if restart_next and right["value"] is not None:
                # Zero base is undefined; later segments restart on the new value.
                acc = 1.0
                restart_next = False
                chain_ok = True
        else:
            if restart_next:
                acc = 1.0
                restart_next = False
                chain_ok = True
            if chain_ok:
                acc *= 1.0 + seg_return
                port_ret = acc - 1.0
            else:
                port_ret = None
                gaps = True

        point_state[right["at"]] = {
            "raw_at": right["raw_at"],
            "portfolio_return": port_ret,
            "portfolio_value_cents": right["value"],
            "net_flow_cents": net,
            "flow_in_cents": in_v,
            "flow_out_cents": out_v,
            "linked_snapshot": True,
        }

    stamps: dict[datetime, str] = {row["at"]: row["raw_at"] for row in window}
    for pt in benchmark_points or []:
        ts = _point_time(pt)
        raw = str(pt.get("at") or pt.get("time") or "")
        if ts is None:
            continue
        if ts < window[0]["at"] or ts > window[-1]["at"]:
            continue
        stamps.setdefault(ts, raw)

    b0: float | None = None
    series: list[dict] = []
    last_snap_at = window[0]["at"]
    for ts in sorted(stamps):
        snap_ts = None
        for row in window:
            if row["at"] <= ts:
                snap_ts = row["at"]
                last_snap_at = row["at"]
            else:
                break
        state = point_state.get(snap_ts or last_snap_at) or point_state[window[0]["at"]]
        idx = _index_at_or_before(bench_points, ts)
        if b0 is None and idx is not None and idx != 0:
            b0 = idx
        if idx is None or b0 is None or b0 == 0:
            br = None
            gaps = True
        else:
            br = idx / b0 - 1.0
        pr = state["portfolio_return"]
        if pr is None:
            gaps = True
        excess = None if pr is None or br is None else pr - br
        is_snap = ts in point_state
        series.append(
            {
                "at": stamps[ts],
                "portfolio_return": pr,
                "benchmark_return": br,
                "excess_return": excess,
                "linked": pr is not None and br is not None,
                "portfolio_value_cents": state["portfolio_value_cents"] if is_snap or snap_ts == ts else state["portfolio_value_cents"],
                "net_flow_cents": state["net_flow_cents"] if is_snap else 0,
                "flow_in_cents": state["flow_in_cents"] if is_snap else 0,
                "flow_out_cents": state["flow_out_cents"] if is_snap else 0,
            }
        )

    last_port = series[-1]["portfolio_return"] if series else None
    last_bench = series[-1]["benchmark_return"] if series else None
    if not bench_points:
        reasons.append("no_benchmark")
        last_bench = None

    return {
        "range": range_key,
        "series": series,
        "gaps": gaps,
        "total_portfolio_return": last_port,
        "total_benchmark_return": last_bench,
        "total_excess_return": None if last_port is None or last_bench is None else last_port - last_bench,
        "market_change_cents": market_change if market_known else None,
        "inflow_cents": cum_in,
        "outflow_cents": cum_out,
        "reasons": _dedupe(reasons),
    }
